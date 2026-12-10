"""Minimal parser for Valve's text KeyValues format (libraryfolders.vdf, appmanifest_*.acf).

Only what RefluxLoader needs, so we don't depend on the `vdf` package.
"""

import re

_TOKEN = re.compile(
    r'(?P<comment>//[^\n]*)|"(?P<str>(?:[^"\\]|\\.)*)"|(?P<brace>[{}])'
)
_ESCAPES = {"n": "\n", "t": "\t", "\\": "\\", '"': '"'}


def _unescape(text: str) -> str:
    return re.sub(r"\\(.)", lambda m: _ESCAPES.get(m.group(1), m.group(1)), text)


def loads(text: str) -> dict:
    tokens: list[str] = []
    for m in _TOKEN.finditer(text):
        if m.group("str") is not None:
            tokens.append(("s", _unescape(m.group("str"))))
        elif m.group("brace"):
            tokens.append(("b", m.group("brace")))

    def parse(i: int) -> tuple[dict, int]:
        out: dict = {}
        while i < len(tokens):
            kind, tok = tokens[i]
            if kind == "b":
                if tok == "}":
                    return out, i + 1
                i += 1  # stray "{"
                continue
            key = tok
            i += 1
            if i >= len(tokens):
                break
            kind, tok = tokens[i]
            if kind == "b" and tok == "{":
                value, i = parse(i + 1)
            elif kind == "s":
                value, i = tok, i + 1
            else:
                continue
            out[key] = value
        return out, i

    return parse(0)[0]


def load(path) -> dict:
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return loads(f.read())


def get_ci(mapping: dict, key: str, default=None):
    """Case-insensitive dict lookup (Steam has changed key casing over time)."""
    if key in mapping:
        return mapping[key]
    lowered = key.lower()
    for k, v in mapping.items():
        if isinstance(k, str) and k.lower() == lowered:
            return v
    return default

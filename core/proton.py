"""Linux/Proton helper: make Wine load the UE4SS proxy DLL (dwmapi.dll).

UE4SS is injected by a proxy DLL named dwmapi.dll placed next to the game exe.
Under Wine/Proton the "builtin" dwmapi wins unless a DLL override says to try
the native (game-folder) one first. Two ways to set that:

* Steam launch option:   WINEDLLOVERRIDES="dwmapi=n,b" %command%
* Registry override in the game's Proton prefix (what apply_override does):
      [Software\\Wine\\DllOverrides]
      "dwmapi"="native,builtin"
  This is the same key winecfg's Libraries tab writes, and it persists, so no
  launch option is needed.
"""

import os
import re
import sys
import time
from pathlib import Path

LAUNCH_OPTION = 'WINEDLLOVERRIDES="dwmapi=n,b" %command%'  # Steam launch options
ENV_OVERRIDE = "WINEDLLOVERRIDES=dwmapi=n,b"  # Lutris/Heroic/Bottles/shell env var
_SECTION = "[Software\\\\Wine\\\\DllOverrides]"  # literally Software\\Wine\\DllOverrides
BACKUP_SUFFIX = ".refluxloader.bak"


class ProtonError(RuntimeError):
    pass


def user_reg(prefix: Path) -> Path:
    """Path to user.reg for a prefix folder.

    Accepts a plain Wine prefix (Lutris, Bottles, ~/.wine: user.reg directly
    inside) or a Steam compatdata/<appid> folder (user.reg inside pfx/)."""
    prefix = Path(prefix)
    for candidate in (prefix / "user.reg", prefix / "pfx" / "user.reg"):
        if candidate.exists():
            return candidate
    return prefix / "user.reg"


def wine_running() -> bool:
    """True if any wineserver is alive (Wine rewrites user.reg when it exits,
    which would silently undo an edit made while it runs)."""
    if not sys.platform.startswith("linux"):
        return False
    try:
        for entry in os.scandir("/proc"):
            if not entry.name.isdigit():
                continue
            try:
                with open(f"/proc/{entry.name}/comm", "r") as f:
                    if f.read().strip().startswith("wineserver"):
                        return True
            except OSError:
                continue
    except OSError:
        pass
    return False


def _read_lines(path: Path) -> list[str]:
    data = path.read_bytes().decode("utf-8", errors="surrogateescape")
    return data.split("\n")


def _entry_re(dll: str) -> re.Pattern:
    return re.compile(r'^"' + re.escape(dll) + r'"\s*=\s*"(.*)"\s*$', re.IGNORECASE)


def override_status(prefix: Path | None, dll: str = "dwmapi") -> str:
    """'no_prefix' | 'unset' | 'set'"""
    if not prefix:
        return "no_prefix"
    reg = user_reg(prefix)
    if not reg.exists():
        return "no_prefix"
    pattern = _entry_re(dll)
    in_section = False
    for line in _read_lines(reg):
        if line.startswith("["):
            in_section = line.startswith(_SECTION)
            continue
        if in_section:
            m = pattern.match(line)
            if m:
                value = m.group(1).lower()
                return "set" if value.startswith("native") else "unset"
    return "unset"


def apply_override(
    prefix: Path, dll: str = "dwmapi", value: str = "native,builtin"
) -> str:
    reg = user_reg(prefix)
    if not reg.exists():
        raise ProtonError(
            "No Wine prefix found there (no user.reg). Launch the game once so "
            "Wine creates it (it can be closed straight away), or pick the right "
            "prefix folder in Settings."
        )
    if wine_running():
        raise ProtonError(
            "A Wine/Proton process is running. Close the game (and wait a few "
            "seconds) before changing the prefix, otherwise Wine overwrites the edit."
        )

    backup = reg.with_name(reg.name + BACKUP_SUFFIX)
    if not backup.exists():
        backup.write_bytes(reg.read_bytes())

    lines = _read_lines(reg)
    entry = f'"{dll}"="{value}"'
    pattern = _entry_re(dll)

    header = next((i for i, l in enumerate(lines) if l.startswith(_SECTION)), None)
    if header is None:
        while lines and lines[-1] == "":
            lines.pop()
        lines += ["", f"{_SECTION} {int(time.time())}", entry, ""]
    else:
        end = next(
            (i for i in range(header + 1, len(lines)) if lines[i].startswith("[")),
            len(lines),
        )
        replaced = False
        for i in range(header + 1, end):
            if pattern.match(lines[i]):
                lines[i] = entry
                replaced = True
                break
        if not replaced:
            insert_at = end
            while insert_at - 1 > header and lines[insert_at - 1] == "":
                insert_at -= 1
            lines.insert(insert_at, entry)

    tmp = reg.with_name(reg.name + ".refluxloader.tmp")
    tmp.write_bytes("\n".join(lines).encode("utf-8", errors="surrogateescape"))
    os.replace(tmp, reg)
    return f"Set {dll}={value} in the Wine prefix."

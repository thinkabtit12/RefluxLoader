"""Decide how to start the game. No GUI code, so it can be tested."""

import os
import shlex
from pathlib import Path


def build_launch_args(command: str, exe_path=None) -> list[str]:
    """Split a user-typed command. `{exe}` becomes the game's exe path."""
    tokens = shlex.split(command, posix=(os.name != "nt"))
    exe = str(exe_path) if exe_path else ""
    return [t.strip('"').replace("{exe}", exe) for t in tokens]


def resolve_launch(paths: dict, settings: dict, is_windows: bool) -> dict | None:
    """Pick a launch method, in priority order:

    1. the user's own command (Settings)
    2. a Lutris game that points at this folder
    3. Steam, if the install has an app id
    4. the game exe directly (Windows only; on Linux a bare `wine` would use the
       wrong prefix, so we don't guess)

    Returns {"kind": "url", "url": ...} or {"kind": "command", "args": [...], "cwd": ...}
    or None when there is nothing safe to run."""
    exe = paths.get("exe_path")
    cwd = str(Path(exe).parent) if exe else None

    command = (settings.get("launch_command") or "").strip()
    if command:
        args = build_launch_args(command, exe)
        if args:
            return {"kind": "command", "args": args, "cwd": cwd, "source": "custom"}

    slug = paths.get("lutris_slug")
    if slug:
        return {
            "kind": "command",
            "args": ["xdg-open", f"lutris:rungame/{slug}"],
            "cwd": None,
            "source": "lutris",
        }

    app_id = paths.get("app_id")
    if app_id:
        return {"kind": "url", "url": f"steam://rungameid/{app_id}", "source": "steam"}

    if is_windows and exe and Path(exe).exists():
        return {"kind": "command", "args": [str(exe)], "cwd": cwd, "source": "exe"}
    return None

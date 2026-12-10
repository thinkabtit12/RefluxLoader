"""Small shared helpers: per-user data folder and case-insensitive lookups."""

import os
import sys
from pathlib import Path


def data_dir() -> Path:
    """Per-user folder for config, staging and state (never the CWD).

    Windows: %APPDATA%/RefluxLoader
    Linux:   ~/.local/share/RefluxLoader  (or $XDG_DATA_HOME)
    Set REFLUXLOADER_DATA_DIR to override (handy for testing).
    """
    override = os.environ.get("REFLUXLOADER_DATA_DIR")
    if override:
        base = Path(override)
    else:
        try:
            from platformdirs import user_data_dir

            base = Path(user_data_dir("RefluxLoader", appauthor=False))
        except ImportError:
            if sys.platform == "win32":
                root = Path(
                    os.environ.get("APPDATA")
                    or Path.home() / "AppData" / "Roaming"
                )
            elif sys.platform == "darwin":
                root = Path.home() / "Library" / "Application Support"
            else:
                root = Path(
                    os.environ.get("XDG_DATA_HOME")
                    or Path.home() / ".local" / "share"
                )
            base = root / "RefluxLoader"
    base.mkdir(parents=True, exist_ok=True)
    return base


def child_ci(parent: Path, name: str) -> Path | None:
    """Find parent/name ignoring case (Linux filesystems are case-sensitive,
    Windows ones are not, and mod authors are not consistent)."""
    direct = parent / name
    if direct.exists():
        return direct
    try:
        for child in parent.iterdir():
            if child.name.lower() == name.lower():
                return child
    except OSError:
        pass
    return None

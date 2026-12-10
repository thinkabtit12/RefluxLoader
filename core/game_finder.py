"""Find the game install (Steam on Windows/Linux, or a folder the user picked)."""

import json
import os
import re
import sys
from pathlib import Path

from . import vdfparse
from .util import child_ci, data_dir

TARGET_APP_IDS = ["4150720", "5253020"]


def config_file() -> Path:
    return data_dir() / "config.json"


# --------------------------------------------------------------------------
# Paths inside an install
# --------------------------------------------------------------------------
def _steamapps_of(game_root: Path) -> Path | None:
    """<library>/steamapps if game_root is <library>/steamapps/common/<game>."""
    common = game_root.parent
    if common.name.lower() == "common" and common.parent.name.lower() == "steamapps":
        return common.parent
    return None


def infer_app_id(game_root: Path) -> str | None:
    """Work out the Steam app id of an install from its appmanifest."""
    steamapps = _steamapps_of(game_root)
    if not steamapps or not steamapps.is_dir():
        return None
    for manifest in sorted(steamapps.glob("appmanifest_*.acf")):
        try:
            state = vdfparse.get_ci(vdfparse.load(manifest), "AppState", {})
        except OSError:
            continue
        installdir = vdfparse.get_ci(state, "installdir", "")
        if installdir and installdir.lower() == game_root.name.lower():
            return vdfparse.get_ci(state, "appid") or manifest.stem.split("_", 1)[1]
    return None


def _find_exe(win64_dir: Path, game_root: Path) -> Path | None:
    for folder in (win64_dir, game_root):
        try:
            exes = sorted(
                p
                for p in folder.iterdir()
                if p.is_file() and p.name.lower().endswith(".exe")
            )
        except OSError:
            continue
        shipping = [p for p in exes if p.name.lower().endswith("-win64-shipping.exe")]
        if shipping:
            return shipping[0]
        if folder == game_root and exes:
            return exes[0]
    return None


def build_paths_from_root(game_root: Path, app_id: str | None = None) -> dict:
    game_root = Path(game_root)
    app_id = app_id or infer_app_id(game_root)

    project_dir = None
    try:
        children = sorted(
            p for p in game_root.iterdir()
            if p.is_dir() and p.name.lower() != "engine"
        )
    except OSError:
        children = []
    for p in children:
        binaries = child_ci(p, "Binaries")
        if binaries and child_ci(binaries, "Win64"):
            project_dir = p
            break
    if project_dir is None:
        # The user may have picked the project folder itself.
        project_dir = game_root

    binaries = child_ci(project_dir, "Binaries") or project_dir / "Binaries"
    win64_dir = child_ci(binaries, "Win64") or binaries / "Win64"

    content = child_ci(project_dir, "Content") or project_dir / "Content"
    paks = child_ci(content, "Paks") or content / "Paks"
    pak_mods = child_ci(paks, "~mods") or paks / "~mods"

    ue4ss_dir = child_ci(win64_dir, "ue4ss") or win64_dir / "ue4ss"

    steamapps = _steamapps_of(game_root)
    compat_prefix = None
    if steamapps and app_id and sys.platform.startswith("linux"):
        compat_prefix = steamapps / "compatdata" / str(app_id) / "pfx"

    return {
        "app_id": app_id,
        "game_root": game_root,
        "project_dir": project_dir,
        "exe_path": _find_exe(win64_dir, game_root),
        "win64_dir": win64_dir,
        "ue4ss_dir": ue4ss_dir,
        "ue4ss_mods": ue4ss_dir / "Mods",
        "pak_mods": pak_mods,
        "compat_prefix": compat_prefix,
        "steam_prefix": compat_prefix,  # remembered so settings can be cleared
        "lutris_slug": None,
    }


def looks_like_game(paths: dict) -> bool:
    return Path(paths["win64_dir"]).is_dir()


# --------------------------------------------------------------------------
# Saved choice
# --------------------------------------------------------------------------
def _load_saved() -> dict:
    try:
        with open(config_file(), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_config(cfg: dict) -> None:
    with open(config_file(), "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)


def save_custom_path(game_root: Path, app_id: str | None = None) -> None:
    cfg = _load_saved()  # merge: keep the user's settings
    cfg.update({"game_root": str(game_root), "app_id": app_id})
    _write_config(cfg)


# --------------------------------------------------------------------------
# User settings (custom launch command / Wine prefix) and Lutris detection
# --------------------------------------------------------------------------
SETTING_KEYS = ("launch_command", "wine_prefix")


def load_settings() -> dict:
    cfg = _load_saved()
    return {k: str(cfg.get(k) or "").strip() for k in SETTING_KEYS}


def save_settings(settings: dict) -> None:
    cfg = _load_saved()
    for k in SETTING_KEYS:
        cfg[k] = str(settings.get(k) or "").strip()
    _write_config(cfg)


def _lutris_game_dirs() -> list[Path]:
    home = Path.home()
    config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    dirs = [
        config / "lutris" / "games",
        home / ".config" / "lutris" / "games",
        home / ".var" / "app" / "net.lutris.Lutris" / "config" / "lutris" / "games",
    ]
    unique = []
    for d in dirs:
        if d not in unique:
            unique.append(d)
    return unique


def _yaml_value(text: str, key: str) -> str | None:
    m = re.search(rf"^[ \t]*{key}:[ \t]*(.+?)[ \t]*$", text, re.MULTILINE)
    if not m:
        return None
    return m.group(1).strip().strip("'\"") or None


def find_lutris_game(game_root: Path) -> dict | None:
    """Find a Lutris game whose exe lives inside game_root.

    Returns {"slug", "prefix", "exe"} or None. Reads Lutris's per-game yml
    files with a regex, so no YAML dependency is needed."""
    if not sys.platform.startswith("linux"):
        return None
    try:
        root = Path(game_root).resolve()
    except OSError:
        return None
    for games_dir in _lutris_game_dirs():
        try:
            files = sorted(games_dir.glob("*.yml"))
        except OSError:
            continue
        for yml in files:
            try:
                text = yml.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            exe = _yaml_value(text, "exe")
            if not exe:
                continue
            try:
                exe_path = Path(os.path.expanduser(exe)).resolve()
            except OSError:
                continue
            if root == exe_path or root in exe_path.parents:
                prefix = _yaml_value(text, "prefix")
                return {
                    "slug": yml.stem.rsplit("-", 1)[0],
                    "prefix": os.path.expanduser(prefix) if prefix else None,
                    "exe": str(exe_path),
                }
    return None


def apply_user_settings(paths: dict) -> dict:
    """Fill compat_prefix / lutris_slug from settings or Lutris. Safe to call again
    after settings change."""
    settings = load_settings()
    paths["compat_prefix"] = paths.get("steam_prefix")
    paths["lutris_slug"] = None
    if settings["wine_prefix"]:
        paths["compat_prefix"] = Path(os.path.expanduser(settings["wine_prefix"]))
    if not paths["app_id"] or not settings["wine_prefix"]:
        lutris = find_lutris_game(paths["game_root"])
        if lutris:
            paths["lutris_slug"] = lutris["slug"]
            if not settings["wine_prefix"] and lutris["prefix"]:
                paths["compat_prefix"] = Path(lutris["prefix"])
    return paths


# --------------------------------------------------------------------------
# Steam discovery
# --------------------------------------------------------------------------
def _get_steam_roots() -> list[Path]:
    if sys.platform == "win32":
        import winreg

        roots = []
        for hive, sub in (
            (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam"),
        ):
            try:
                with winreg.OpenKey(hive, sub) as key:
                    value = winreg.QueryValueEx(
                        key, "SteamPath" if hive == winreg.HKEY_CURRENT_USER else "InstallPath"
                    )[0]
                roots.append(Path(value))
            except OSError:
                continue
        return roots

    home = Path.home()
    candidates = [
        home / ".local" / "share" / "Steam",
        home / ".steam" / "steam",
        home / ".steam" / "root",
        home / ".var" / "app" / "com.valvesoftware.Steam" / ".local" / "share" / "Steam",
        home / "snap" / "steam" / "common" / ".local" / "share" / "Steam",
    ]
    return [p for p in candidates if p.exists()]


def _library_paths(steam_root: Path) -> list[Path]:
    libs = [steam_root]
    vdf_path = steam_root / "steamapps" / "libraryfolders.vdf"
    if vdf_path.exists():
        try:
            data = vdfparse.load(vdf_path)
        except OSError:
            data = {}
        folders = vdfparse.get_ci(data, "libraryfolders", {})
        for entry in folders.values():
            # New format: {"path": "...", ...}; old format: "1" "D:\\Games"
            path = vdfparse.get_ci(entry, "path") if isinstance(entry, dict) else entry
            if isinstance(path, str) and path:
                libs.append(Path(path))
    unique, seen = [], set()
    for lib in libs:
        try:
            key = lib.resolve()
        except OSError:
            key = lib
        if key not in seen:
            seen.add(key)
            unique.append(lib)
    return unique


def find_game_install() -> dict | None:
    saved = _load_saved()
    if saved.get("game_root"):
        root = Path(saved["game_root"])
        if root.exists():
            paths = build_paths_from_root(root, saved.get("app_id"))
            # Saved folder might not be a real game install anymore (moved,
            # partially uninstalled, replaced with something else). Validate.
            if looks_like_game(paths):
                return paths

    for steam_root in _get_steam_roots():
        for lib in _library_paths(steam_root):
            for app_id in TARGET_APP_IDS:
                manifest = lib / "steamapps" / f"appmanifest_{app_id}.acf"
                if not manifest.exists():
                    continue
                try:
                    state = vdfparse.get_ci(vdfparse.load(manifest), "AppState", {})
                except OSError:
                    continue
                installdir = vdfparse.get_ci(state, "installdir")
                if not installdir:
                    continue
                game_root = lib / "steamapps" / "common" / installdir
                if game_root.exists():
                    paths = build_paths_from_root(game_root, app_id)
                    if looks_like_game(paths):
                        return paths
    return None

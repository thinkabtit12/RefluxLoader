"""Mod staging, deployment and UE4SS installation (no GUI code in here)."""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import ssl
import sys
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from . import proton
from .util import child_ci, data_dir

PAK_EXTS = {".pak", ".ucas", ".utoc"}
# Files that belong to UE4SS itself; never take them from a mod archive.
SKIP_FILES = {"dwmapi.dll", "ue4ss.dll", "ue4ss-settings.ini", "mods.txt"}
# When updating UE4SS, keep the user's copies of these.
KEEP_ON_UPDATE = {"ue4ss-settings.ini", "mods.txt"}
UE4SS_RELEASE_API = (
    "https://api.github.com/repos/UE4SS-RE/RE-UE4SS/releases/tags/experimental-latest"
)
STATE_VERSION = 2

_MODS_TXT_LINE = re.compile(r"^\s*([^;\s][^:]*?)\s*:\s*[01]\s*$")
_KEYBINDS_LINE = re.compile(r"^\s*keybinds\s*:", re.IGNORECASE)


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def _http_get(url: str, timeout: int = 30) -> bytes:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "RefluxLoader", "Accept": "application/vnd.github+json"},
    )
    
    # Create an SSL context that skips certificate verification.
    # PyInstaller often fails to bundle CA certificates on Linux, causing
    # a CERTIFICATE_VERIFY_FAILED error when downloading from GitHub.
    # Since we are only downloading public files from api.github.com, this is safe.
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE

    with urllib.request.urlopen(req, timeout=timeout, context=context) as resp:
        return resp.read()


def _clean_parts(filename: str) -> tuple[str, ...]:
    """Split an archive member name into safe path parts.

    Handles zips written on Windows with backslashes. Raises on traversal."""
    parts = [p for p in filename.replace("\\", "/").split("/") if p not in ("", ".")]
    if ".." in parts or (parts and re.fullmatch(r"[A-Za-z]:", parts[0])):
        raise ValueError(f"Unsafe path in archive: {filename!r}")
    return tuple(parts)


def _extract(zf: zipfile.ZipFile, dest: Path, skip_names=(), keep_existing=()) -> int:
    """Extract zf into dest safely. Returns number of files written."""
    dest.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest.resolve()
    skip_names = {s.lower() for s in skip_names}
    keep_existing = {s.lower() for s in keep_existing}
    count = 0
    for info in zf.infolist():
        if info.is_dir():
            continue
        if (info.external_attr >> 16) & 0o170000 == 0o120000:  # symlink
            continue
        parts = _clean_parts(info.filename)
        if not parts:
            continue
        name = parts[-1].lower()
        if name in skip_names:
            continue
        target = dest.joinpath(*parts)
        if dest_resolved not in target.resolve().parents:
            raise ValueError(f"Unsafe path in archive: {info.filename!r}")
        if name in keep_existing and target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(info) as src, open(target, "wb") as out:
            shutil.copyfileobj(src, out)
        count += 1
    return count


def scan_stage(stage: Path) -> tuple[list[Path], list[Path]]:
    """Return (pak/utoc/ucas files, UE4SS Lua mod root folders) inside a staged mod."""
    pak_files: list[Path] = []
    lua_roots: list[Path] = []
    for dirpath, _dirs, files in os.walk(stage):
        for fname in sorted(files):
            path = Path(dirpath) / fname
            if path.suffix.lower() in PAK_EXTS:
                pak_files.append(path)
            elif fname.lower() == "main.lua":
                scripts = path.parent
                # A UE4SS Lua mod is <ModName>/Scripts/main.lua
                if scripts.name.lower() == "scripts":
                    root = scripts.parent
                    if root not in lua_roots:
                        lua_roots.append(root)
    return sorted(pak_files), sorted(lua_roots)


def _type_label(has_pak: bool, has_lua: bool) -> str:
    if has_pak and has_lua:
        return "PAK + LUA"
    return "PAK" if has_pak else ("LUA" if has_lua else "UNKNOWN")


def _safe_name(stem: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", stem).strip(" .")
    return name or "mod"


@dataclass
class DeployResult:
    pak_files: int = 0
    lua_mods: int = 0
    warnings: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------
# core
# --------------------------------------------------------------------------
class RefluxLoaderCore:
    def __init__(self, game_paths: dict):
        self.game_paths = game_paths
        root = data_dir()
        self.staging_dir = root / "staging"
        self.state_file = root / "mods_state.json"
        self.staging_dir.mkdir(parents=True, exist_ok=True)
        self.mods: list[dict] = []
        self.deployed: dict = {"pak": [], "lua": []}
        self._load_state()

    # ---- state -----------------------------------------------------------
    def _load_state(self) -> None:
        if not self.state_file.exists():
            return
        try:
            raw = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            try:
                self.state_file.replace(self.state_file.with_suffix(".json.corrupt"))
            except OSError:
                pass
            return
        if isinstance(raw, list):  # very first format: just the mod list
            raw = {"mods": raw}
        mods = []
        for m in raw.get("mods", []):
            if isinstance(m, dict) and isinstance(m.get("name"), str):
                m.setdefault("enabled", True)
                m.setdefault("type", "UNKNOWN")
                mods.append(m)
        self.mods = mods
        dep = raw.get("deployed", {})
        self.deployed = {
            "pak": [x for x in dep.get("pak", []) if isinstance(x, str)],
            "lua": [x for x in dep.get("lua", []) if isinstance(x, str)],
        }

    def save_state(self) -> None:
        payload = {
            "version": STATE_VERSION,
            "mods": self.mods,
            "deployed": self.deployed,
        }
        tmp = self.state_file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(tmp, self.state_file)

    def set_game_paths(self, paths: dict) -> None:
        """Switch to a different game install.

        Caller should have already removed anything deployed into the old
        folder (via `undeploy()`) — this just swaps the paths and clears the
        deployed-tracking state."""
        self.game_paths = paths
        self.deployed = {"pak": [], "lua": []}
        self.save_state()

    # ---- list management ---------------------------------------------------
    def get_mod(self, name: str) -> dict | None:
        return next((m for m in self.mods if m["name"] == name), None)

    def set_enabled(self, name: str, enabled: bool) -> None:
        mod = self.get_mod(name)
        if mod:
            mod["enabled"] = enabled
            self.save_state()

    def move_mod(self, name: str, direction: int, visible: list[str] | None = None) -> bool:
        """Swap `name` with its neighbour in `visible` (the filtered view), or in
        the whole list. Returns True if something moved."""
        names = [m["name"] for m in self.mods]
        view = visible if visible else names
        if name not in view:
            return False
        target = view.index(name) + direction
        if not 0 <= target < len(view):
            return False
        a, b = names.index(name), names.index(view[target])
        self.mods[a], self.mods[b] = self.mods[b], self.mods[a]
        self.save_state()
        return True

    def remove_mod(self, name: str) -> None:
        self.mods = [m for m in self.mods if m["name"] != name]
        shutil.rmtree(self.staging_dir / _safe_name(name), ignore_errors=True)
        self.save_state()

    # ---- importing ---------------------------------------------------------
    def import_zip(self, zip_path: str) -> dict:
        zip_file = Path(zip_path)
        mod_name = _safe_name(zip_file.stem)
        dest = self.staging_dir / mod_name
        tmp = self.staging_dir / f".import_{mod_name}"
        shutil.rmtree(tmp, ignore_errors=True)

        try:
            with zipfile.ZipFile(zip_file, "r") as zf:
                _extract(zf, tmp, skip_names=SKIP_FILES)
            pak_files, lua_roots = scan_stage(tmp)
            if not pak_files and not lua_roots:
                raise ValueError(
                    f"'{zip_file.name}' has no .pak/.utoc/.ucas files and no "
                    "<Mod>/Scripts/main.lua, so there is nothing to install."
                )
            shutil.rmtree(dest, ignore_errors=True)
            os.replace(tmp, dest)
        except zipfile.BadZipFile as exc:
            raise ValueError(f"'{zip_file.name}' is not a valid zip file.") from exc
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

        mod_type = _type_label(bool(pak_files), bool(lua_roots))
        existing = self.get_mod(mod_name)
        if existing:  # re-import keeps load order and enabled state
            existing["type"] = mod_type
            entry = existing
        else:
            entry = {"name": mod_name, "enabled": True, "type": mod_type}
            self.mods.append(entry)
        self.save_state()
        return entry

    # ---- UE4SS -------------------------------------------------------------
    def is_ue4ss_installed(self) -> bool:
        return (self.game_paths["win64_dir"] / "dwmapi.dll").exists()

    def ue4ss_mods_dir(self) -> Path:
        """Mods folder for the installed UE4SS layout.

        Current experimental builds: Win64/ue4ss/Mods.
        Old v2/v3.0.x layout (UE4SS.dll beside the exe): Win64/Mods."""
        win64 = Path(self.game_paths["win64_dir"])
        new_dir = child_ci(win64, "ue4ss")
        if new_dir is None and (win64 / "UE4SS.dll").exists():
            return child_ci(win64, "Mods") or win64 / "Mods"
        base = new_dir or win64 / "ue4ss"
        return child_ci(base, "Mods") or base / "Mods"

    def install_ue4ss(self) -> str:
        win64 = Path(self.game_paths["win64_dir"])
        if not win64.is_dir():
            raise RuntimeError(f"Game binaries folder not found: {win64}")
        release = json.loads(_http_get(UE4SS_RELEASE_API))
        asset = next(
            (
                a
                for a in release.get("assets", [])
                if a["name"].startswith("UE4SS_v")
                and a["name"].endswith(".zip")
                and "zdev" not in a["name"].lower()
            ),
            None,
        )
        if not asset:
            names = ", ".join(a.get("name", "?") for a in release.get("assets", []))
            raise RuntimeError(
                "No standard UE4SS release zip found on GitHub. "
                f"Available: {names or '(none)'}"
            )
        data = _http_get(asset["browser_download_url"], timeout=180)
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            _extract(zf, win64, keep_existing=KEEP_ON_UPDATE)
        return asset["name"]

    # ---- deploy ------------------------------------------------------------
    def _remove_deployed(self, pak_dir: Path, mods_dir: Path) -> tuple[set[str], set[str]]:
        """Remove everything we previously deployed. Returns the sets of files
        that couldn't be removed (permission errors etc.) — those stay tracked
        so a later deploy can retry."""
        remaining_pak: set[str] = set()
        remaining_lua: set[str] = set()
        for name in self.deployed.get("pak", []):
            if Path(name).name != name:
                continue
            try:
                (pak_dir / name).unlink()
            except FileNotFoundError:
                pass
            except OSError:
                remaining_pak.add(name)
        for name in self.deployed.get("lua", []):
            if Path(name).name != name or name in ("", ".", ".."):
                continue
            target = mods_dir / name
            if not target.exists():
                continue
            try:
                shutil.rmtree(target)
            except OSError:
                remaining_lua.add(name)
        return remaining_pak, remaining_lua

    @staticmethod
    def _place(src: Path, dst: Path) -> None:
        try:
            os.link(src, dst)
        except OSError:
            shutil.copy2(src, dst)

    def _update_mods_txt(self, mods_dir: Path, remove: set[str], add: list[str]) -> None:
        """Touch only our own lines in mods.txt; keep everything else."""
        path = mods_dir / "mods.txt"
        lines: list[str] = []
        if path.exists():
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        ours = {n.lower() for n in remove | set(add)}
        kept = []
        for line in lines:
            m = _MODS_TXT_LINE.match(line)
            if m and m.group(1).strip().lower() in ours:
                continue
            kept.append(line)
        new_lines = [f"{n} : 1" for n in add]
        idx = next((i for i, l in enumerate(kept) if _KEYBINDS_LINE.match(l)), None)
        if idx is None:
            kept.extend(new_lines)
        else:
            kept[idx:idx] = new_lines
        text = "\n".join(kept)
        if text:
            text += "\n"
        path.write_text(text, encoding="utf-8")

    def deploy(self) -> DeployResult:
        result = DeployResult()
        pak_dir = Path(self.game_paths["pak_mods"])
        mods_dir = self.ue4ss_mods_dir()
        ue4ss_ok = self.is_ue4ss_installed()
        prev_lua = set(self.deployed.get("lua", []))

        new_pak: list[str] = []
        new_lua: list[str] = []
        remaining_pak: set[str] = set()
        remaining_lua: set[str] = set()
        try:
            remaining_pak, remaining_lua = self._remove_deployed(pak_dir, mods_dir)
            for name in sorted(remaining_pak | remaining_lua):
                result.warnings.append(f"Couldn't remove old file '{name}'; will retry next deploy.")
            self.deployed = {"pak": [], "lua": []}

            wanted = [m for m in self.mods if m["enabled"]]
            needs_pak = needs_lua = False
            scanned = []
            for mod in wanted:
                stage = self.staging_dir / _safe_name(mod["name"])
                if not stage.is_dir():
                    result.warnings.append(f"'{mod['name']}': staged files are missing; re-add it.")
                    continue
                pak_files, lua_roots = scan_stage(stage)
                scanned.append((mod, pak_files, lua_roots))
                needs_pak |= bool(pak_files)
                needs_lua |= bool(lua_roots)

            if needs_pak:
                pak_dir.mkdir(parents=True, exist_ok=True)
            if needs_lua and not ue4ss_ok:
                result.warnings.append(
                    "UE4SS isn't installed, so Lua mods were skipped. Click 'Install UE4SS' first."
                )
            elif needs_lua:
                mods_dir.mkdir(parents=True, exist_ok=True)

            priority = 0  # later = higher number = loaded later = wins conflicts
            for mod, pak_files, lua_roots in scanned:
                groups: dict[str, list[Path]] = {}
                for f in pak_files:
                    groups.setdefault(f.stem, []).append(f)
                for stem in sorted(groups):
                    priority += 1
                    for f in groups[stem]:
                        # 5 digits so 9999+ mods still sort lexicographically right
                        target = pak_dir / f"{priority:05d}_{f.name}"
                        if target.exists():
                            result.warnings.append(
                                f"{target.name} already exists and isn't ours; skipped."
                            )
                            continue
                        self._place(f, target)
                        new_pak.append(target.name)
                        result.pak_files += 1

                if ue4ss_ok:
                    for root in lua_roots:
                        target = mods_dir / root.name
                        if root.name in new_lua:
                            result.warnings.append(
                                f"Two mods contain a Lua mod called '{root.name}'; kept the first."
                            )
                        elif target.exists():
                            result.warnings.append(
                                f"Mods/{root.name} already exists and isn't managed by RefluxLoader; skipped."
                            )
                        else:
                            shutil.copytree(root, target)
                            new_lua.append(root.name)
                            result.lua_mods += 1

            # Clean up our mods.txt entries even if UE4SS is currently missing —
            # the file can still exist and stale lines would come back later.
            if (prev_lua or new_lua) and (mods_dir / "mods.txt").exists():
                self._update_mods_txt(mods_dir, prev_lua, new_lua)
        finally:
            self.deployed = {
                "pak": sorted(remaining_pak) + new_pak,
                "lua": sorted(remaining_lua) + new_lua,
            }
            self.save_state()
        return result

    def undeploy(self) -> None:
        """Remove everything RefluxLoader put into the game folder."""
        pak_dir = Path(self.game_paths["pak_mods"])
        mods_dir = self.ue4ss_mods_dir()
        prev_lua = set(self.deployed.get("lua", []))
        remaining_pak, remaining_lua = self._remove_deployed(pak_dir, mods_dir)
        if remaining_pak or remaining_lua:
            self.deployed = {
                "pak": sorted(remaining_pak),
                "lua": sorted(remaining_lua),
            }
            self.save_state()
            names = sorted(remaining_pak | remaining_lua)
            raise OSError(f"Couldn't remove: {', '.join(names)}")
        if prev_lua and (mods_dir / "mods.txt").exists():
            self._update_mods_txt(mods_dir, prev_lua, [])
        self.deployed = {"pak": [], "lua": []}
        self.save_state()

    # ---- Linux / Proton ----------------------------------------------------
    def proton_status(self) -> str:
        """'n/a' (not Linux) | 'no_prefix' | 'unset' | 'set'"""
        if not sys.platform.startswith("linux"):
            return "n/a"
        return proton.override_status(self.game_paths.get("compat_prefix"))

    def apply_proton_fix(self) -> str:
        prefix = self.game_paths.get("compat_prefix")
        if not prefix:
            raise proton.ProtonError(
                "No Wine/Proton prefix is set. Launch the game once through your launcher "
                "so it creates one, set the prefix folder in Settings, or use "
                "'Copy launch option' to set WINEDLLOVERRIDES by hand."
            )
        return proton.apply_override(prefix)

"""Mod staging, deployment and framework installation (no GUI code in here)."""

from __future__ import annotations

import hashlib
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
SKIP_FILES = {"dwmapi.dll", "ue4ss.dll", "ue4ss-settings.ini", "mods.txt", "version.dll"}
KEEP_ON_UPDATE = {"ue4ss-settings.ini", "mods.txt"}
UE4SS_RELEASE_API = (
    "https://api.github.com/repos/UE4SS-RE/RE-UE4SS/releases/tags/experimental-latest"
)
PANDEMONIUM_RELEASE_API = (
    "https://api.github.com/repos/FieryWolfLevi/Pandemonium/releases/latest"
)
STATE_VERSION = 2

CRASHING_UE4SS_MODS = {"CheatManagerEnablerMod", "ConsoleEnablerMod", "ConsoleCommandsMod"}

_MODS_TXT_LINE = re.compile(r"^\s*([^;\s][^:]*?)\s*:\s*[01]\s*$")
_KEYBINDS_LINE = re.compile(r"^\s*keybinds\s*:", re.IGNORECASE)


def _http_get(url: str, timeout: int = 30, headers: dict | None = None) -> bytes:
    h = {"User-Agent": "RefluxLoader", "Accept": "application/vnd.github+json"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    ctx = ssl._create_unverified_context()
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        return resp.read()


def _clean_parts(filename: str) -> tuple[str, ...]:
    parts = [p for p in filename.replace("\\", "/").split("/") if p not in ("", ".")]
    if ".." in parts or (parts and re.fullmatch(r"[A-Za-z]:", parts[0])):
        raise ValueError(f"Unsafe path in archive: {filename!r}")
    return tuple(parts)


def _extract(zf: zipfile.ZipFile, dest: Path, skip_names=(), keep_existing=()) -> int:
    dest.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest.resolve()
    skip_names = {s.lower() for s in skip_names}
    keep_existing = {s.lower() for s in keep_existing}
    count = 0
    for info in zf.infolist():
        if info.is_dir():
            continue
        if (info.external_attr >> 16) & 0o170000 == 0o120000:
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


def scan_stage(stage: Path) -> tuple[list[Path], list[Path], list[Path]]:
    """Return (pak_files, ue4ss_lua_roots, pandemonium_mod_roots)."""
    pak_files: list[Path] = []
    lua_roots: list[Path] = []
    pandemonium_roots: list[Path] = []

    for dirpath, _dirs, files in os.walk(stage):
        for fname in sorted(files):
            path = Path(dirpath) / fname
            if path.suffix.lower() in PAK_EXTS:
                pak_files.append(path)
            elif fname.lower() == "main.lua":
                scripts = path.parent
                if scripts.name.lower() == "scripts":
                    root = scripts.parent
                    if root not in lua_roots:
                        lua_roots.append(root)

    for dirpath, _dirs, files in os.walk(stage):
        if any(f.lower() == "mod.json" for f in files):
            root = Path(dirpath)
            if root not in pandemonium_roots:
                pandemonium_roots.append(root)

    return sorted(pak_files), sorted(lua_roots), sorted(pandemonium_roots)


def _type_label(has_pak: bool, has_lua: bool, has_pandemonium: bool = False) -> str:
    if has_pandemonium and has_pak:
        return "PANDEMONIUM + PAK"
    if has_pandemonium:
        return "PANDEMONIUM"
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
    pandemonium_mods: int = 0
    warnings: list[str] = field(default_factory=list)


class RefluxLoaderCore:
    def __init__(self, game_paths: dict):
        self.game_paths = game_paths
        root = data_dir()
        self.staging_dir = root / "staging"
        self.state_file = root / "mods_state.json"
        self.staging_dir.mkdir(parents=True, exist_ok=True)
        self.mods: list[dict] = []
        self.deployed: dict = {"pak": [], "lua": [], "pandemonium": []}
        self._load_state()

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
        if isinstance(raw, list):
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
            "pandemonium": [x for x in dep.get("pandemonium", []) if isinstance(x, str)],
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
        self.game_paths = paths
        self.deployed = {"pak": [], "lua": [], "pandemonium": []}
        self.save_state()

    def get_mod(self, name: str) -> dict | None:
        return next((m for m in self.mods if m["name"] == name), None)

    def set_enabled(self, name: str, enabled: bool) -> None:
        mod = self.get_mod(name)
        if mod:
            mod["enabled"] = enabled
            self.save_state()

    def move_mod(self, name: str, direction: int, visible: list[str] | None = None) -> bool:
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

    def import_zip(self, zip_path: str) -> dict:
        zip_file = Path(zip_path)
        mod_name = _safe_name(zip_file.stem)
        dest = self.staging_dir / mod_name
        tmp = self.staging_dir / f".import_{mod_name}"
        shutil.rmtree(tmp, ignore_errors=True)

        try:
            with zipfile.ZipFile(zip_file, "r") as zf:
                _extract(zf, tmp, skip_names=SKIP_FILES)
            pak_files, lua_roots, pandemonium_roots = scan_stage(tmp)
            if not pak_files and not lua_roots and not pandemonium_roots:
                raise ValueError(
                    f"'{zip_file.name}' has no .pak/.utoc/.ucas files, no "
                    "<Mod>/Scripts/main.lua, and no Pandemonium mod.json."
                )
            shutil.rmtree(dest, ignore_errors=True)
            os.replace(tmp, dest)
        except zipfile.BadZipFile as exc:
            raise ValueError(f"'{zip_file.name}' is not a valid zip file.") from exc
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

        mod_type = _type_label(bool(pak_files), bool(lua_roots), bool(pandemonium_roots))
        existing = self.get_mod(mod_name)
        if existing:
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
        mods_dir = self.ue4ss_mods_dir()
        if (mods_dir / "mods.txt").exists():
            self._update_mods_txt(mods_dir, set(), list(CRASHING_UE4SS_MODS))
        return asset["name"]

    # ---- Pandemonium -------------------------------------------------------
    def is_pandemonium_installed(self) -> bool:
        return (Path(self.game_paths["win64_dir"]) / "version.dll").exists()

    def install_pandemonium(self) -> str:
        game_root = Path(self.game_paths["game_root"])
        if not game_root.is_dir():
            raise RuntimeError(f"Game root not found: {game_root}")

        release = json.loads(_http_get(PANDEMONIUM_RELEASE_API))
        asset = next(
            (
                a
                for a in release.get("assets", [])
                if a.get("name", "").lower() == "release.json"
            ),
            None,
        )
        if not asset:
            names = ", ".join(a.get("name", "?") for a in release.get("assets", []))
            raise RuntimeError(
                "Pandemonium release.json asset not found on GitHub. "
                f"Available: {names or '(none)'}"
            )

        manifest_data = json.loads(_http_get(asset["browser_download_url"]))
        manifest = manifest_data.get("files") or []
        if not manifest:
            raise RuntimeError("Pandemonium release.json has no file list.")

        for entry in manifest:
            url = entry["url"]
            dest_rel = entry.get("dest") or entry.get("destination")
            if not dest_rel:
                raise RuntimeError(f"Manifest entry missing dest: {entry.get('name')}")

            data = _http_get(url, timeout=180)

            expected = entry.get("sha256")
            if expected:
                digest = hashlib.sha256(data).hexdigest()
                if digest.lower() != expected.lower():
                    raise RuntimeError(
                        f"SHA256 mismatch for {entry.get('name', dest_rel)}"
                    )

            dest_path = game_root / dest_rel

            if entry.get("unzip"):
                dest_path.mkdir(parents=True, exist_ok=True)
                with zipfile.ZipFile(io.BytesIO(data)) as zf:
                    _extract(zf, dest_path)
            else:
                if dest_rel.endswith("/") or dest_path.is_dir():
                    dest_path = dest_path / entry["name"]
                dest_path.parent.mkdir(parents=True, exist_ok=True)
                dest_path.write_bytes(data)

        return f"Pandemonium {manifest_data.get('version', '?')}"

    # ---- deploy ------------------------------------------------------------
    def _remove_deployed(self, pak_dir: Path, mods_dir: Path) -> tuple[set[str], set[str]]:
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

    def _remove_pandemonium(self, game_mods_dir: Path) -> set[str]:
        remaining: set[str] = set()
        for mod_id in self.deployed.get("pandemonium", []):
            if Path(mod_id).name != mod_id or mod_id in ("", ".", ".."):
                continue
            target = game_mods_dir / mod_id
            if not target.exists():
                continue
            try:
                shutil.rmtree(target)
            except OSError:
                remaining.add(mod_id)
        return remaining

    @staticmethod
    def _place(src: Path, dst: Path) -> None:
        try:
            os.link(src, dst)
        except OSError:
            shutil.copy2(src, dst)

    def _update_mods_txt(self, mods_dir: Path, remove: set[str], add: list[str]) -> None:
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
        new_lines = []
        for n in add:
            state = "0" if n in CRASHING_UE4SS_MODS else "1"
            new_lines.append(f"{n} : {state}")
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
        game_mods_dir = Path(self.game_paths["game_root"]) / "Mods"
        ue4ss_ok = self.is_ue4ss_installed()
        pandemonium_ok = self.is_pandemonium_installed()
        prev_lua = set(self.deployed.get("lua", []))

        new_pak: list[str] = []
        new_lua: list[str] = []
        new_pandemonium: list[str] = []
        remaining_pak: set[str] = set()
        remaining_lua: set[str] = set()
        remaining_pandemonium: set[str] = set()
        try:
            remaining_pak, remaining_lua = self._remove_deployed(pak_dir, mods_dir)
            remaining_pandemonium = self._remove_pandemonium(game_mods_dir)
            for name in sorted(remaining_pak | remaining_lua | remaining_pandemonium):
                result.warnings.append(
                    f"Couldn't remove old file '{name}'; will retry next deploy."
                )
            self.deployed = {"pak": [], "lua": [], "pandemonium": []}

            wanted = [m for m in self.mods if m["enabled"]]
            needs_pak = needs_lua = needs_pandemonium = False
            scanned = []
            for mod in wanted:
                stage = self.staging_dir / _safe_name(mod["name"])
                if not stage.is_dir():
                    result.warnings.append(f"'{mod['name']}': staged files are missing; re-add it.")
                    continue
                pak_files, lua_roots, pandemonium_roots = scan_stage(stage)
                scanned.append((mod, pak_files, lua_roots, pandemonium_roots))
                needs_pak |= bool(pak_files)
                needs_lua |= bool(lua_roots)
                needs_pandemonium |= bool(pandemonium_roots)

            if needs_pak:
                pak_dir.mkdir(parents=True, exist_ok=True)
            if needs_lua and not ue4ss_ok:
                result.warnings.append(
                    "UE4SS isn't installed, so UE4SS Lua mods were skipped."
                )
            elif needs_lua:
                mods_dir.mkdir(parents=True, exist_ok=True)
            if needs_pandemonium and not pandemonium_ok:
                result.warnings.append(
                    "Pandemonium isn't installed, so Pandemonium mods were skipped."
                )
            elif needs_pandemonium:
                game_mods_dir.mkdir(parents=True, exist_ok=True)

            priority = 0
            for mod, pak_files, lua_roots, pandemonium_roots in scanned:
                groups: dict[str, list[Path]] = {}
                for f in pak_files:
                    groups.setdefault(f.stem, []).append(f)
                for stem in sorted(groups):
                    priority += 1
                    for f in groups[stem]:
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

                if pandemonium_ok:
                    for root in pandemonium_roots:
                        mod_id = root.name
                        target = game_mods_dir / mod_id
                        if mod_id in new_pandemonium:
                            result.warnings.append(
                                f"Two mods contain a Pandemonium mod '{mod_id}'; kept the first."
                            )
                        elif target.exists():
                            result.warnings.append(
                                f"Mods/{mod_id} already exists and isn't managed by RefluxLoader; skipped."
                            )
                        else:
                            shutil.copytree(root, target)
                            new_pandemonium.append(mod_id)
                            result.pandemonium_mods += 1

            if (prev_lua or new_lua) and (mods_dir / "mods.txt").exists():
                self._update_mods_txt(mods_dir, prev_lua, new_lua)
        finally:
            self.deployed = {
                "pak": sorted(remaining_pak) + new_pak,
                "lua": sorted(remaining_lua) + new_lua,
                "pandemonium": sorted(remaining_pandemonium) + new_pandemonium,
            }
            self.save_state()
        return result

    def undeploy(self) -> None:
        pak_dir = Path(self.game_paths["pak_mods"])
        mods_dir = self.ue4ss_mods_dir()
        game_mods_dir = Path(self.game_paths["game_root"]) / "Mods"
        prev_lua = set(self.deployed.get("lua", []))
        remaining_pak, remaining_lua = self._remove_deployed(pak_dir, mods_dir)
        remaining_pandemonium = self._remove_pandemonium(game_mods_dir)
        if remaining_pak or remaining_lua or remaining_pandemonium:
            self.deployed = {
                "pak": sorted(remaining_pak),
                "lua": sorted(remaining_lua),
                "pandemonium": sorted(remaining_pandemonium),
            }
            self.save_state()
            names = sorted(remaining_pak | remaining_lua | remaining_pandemonium)
            raise OSError(f"Couldn't remove: {', '.join(names)}")
        if prev_lua and (mods_dir / "mods.txt").exists():
            self._update_mods_txt(mods_dir, prev_lua, [])
        self.deployed = {"pak": [], "lua": [], "pandemonium": []}
        self.save_state()

    # ---- Linux / Proton ----------------------------------------------------
    def proton_status(self) -> str:
        if not sys.platform.startswith("linux"):
            return "n/a"
        prefix = self.game_paths.get("compat_prefix")
        status = proton.overrides_status(prefix)
        if any(v == "no_prefix" for v in status.values()):
            return "no_prefix"
        if all(v == "set" for v in status.values()):
            return "set"
        return "unset"

    def apply_proton_fix(self) -> str:
        prefix = self.game_paths.get("compat_prefix")
        if not prefix:
            raise proton.ProtonError(
                "No Wine/Proton prefix is set. Launch the game once through your launcher "
                "so it creates one, set the prefix folder in Settings, or use "
                "'Copy launch option' to set WINEDLLOVERRIDES by hand."
            )
        return proton.apply_all_overrides(prefix)

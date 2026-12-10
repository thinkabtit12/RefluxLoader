"""Run with:  python -m unittest discover -s tests -v   (from the RefluxLoader folder)

Uses a fake game folder in a temp dir; never touches a real install.
"""

import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import game_finder, mod_manager, proton, vdfparse  # noqa: E402


def make_zip(path: Path, files: dict[str, bytes | str]) -> str:
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return str(path)


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        env = mock.patch.dict(os.environ, {"REFLUXLOADER_DATA_DIR": str(self.tmp / "data")})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self._tmp.cleanup)

        # <lib>/steamapps/common/Game with a decoy Engine folder
        self.lib = self.tmp / "lib"
        self.root = self.lib / "steamapps" / "common" / "DGR"
        (self.root / "Engine" / "Binaries" / "Win64").mkdir(parents=True)
        win64 = self.root / "DGR" / "Binaries" / "Win64"
        win64.mkdir(parents=True)
        (win64 / "DGR-Win64-Shipping.exe").write_bytes(b"MZ")
        (self.root / "DGR" / "Content" / "Paks").mkdir(parents=True)
        (self.lib / "steamapps" / "appmanifest_4150720.acf").write_text(
            '"AppState"\n{\n\t"appid"\t\t"4150720"\n\t"installdir"\t\t"DGR"\n}\n'
        )
        self.paths = game_finder.build_paths_from_root(self.root)
        self.win64 = win64
        self.pak_dir = self.root / "DGR" / "Content" / "Paks" / "~mods"

    def install_fake_ue4ss(self):
        (self.win64 / "dwmapi.dll").write_bytes(b"proxy")
        mods = self.win64 / "ue4ss" / "Mods"
        mods.mkdir(parents=True)
        (self.win64 / "ue4ss" / "UE4SS.dll").write_bytes(b"x")
        (mods / "BPModLoaderMod").mkdir()
        (mods / "mods.txt").write_text(
            "; comment\nBPModLoaderMod : 1\nConsoleCommandsMod : 0\nKeybinds : 1\n"
        )
        return mods


class GameFinderTests(Base):
    def test_picks_project_not_engine(self):
        self.assertEqual(self.paths["project_dir"].name, "DGR")
        self.assertEqual(self.paths["exe_path"].name, "DGR-Win64-Shipping.exe")
        self.assertEqual(self.paths["pak_mods"], self.pak_dir)

    def test_infers_app_id_from_manifest(self):
        self.assertEqual(self.paths["app_id"], "4150720")

    def test_steam_discovery_via_manifest(self):
        steam = self.tmp / "steam"
        (steam / "steamapps").mkdir(parents=True)
        # libraryfolders points at the other library, with backslash-escaped path
        (steam / "steamapps" / "libraryfolders.vdf").write_text(
            '"libraryfolders"\n{\n "0"\n {\n  "path"\t"%s"\n  "apps" { "4150720" "1" }\n }\n}\n'
            % str(self.lib).replace("\\", "\\\\")
        )
        with mock.patch.object(game_finder, "_get_steam_roots", return_value=[steam]):
            found = game_finder.find_game_install()
        self.assertIsNotNone(found)
        self.assertEqual(found["game_root"], self.root)
        self.assertEqual(found["app_id"], "4150720")

    def test_saved_path_keeps_app_id(self):
        game_finder.save_custom_path(self.root, "4150720")
        with mock.patch.object(game_finder, "_get_steam_roots", return_value=[]):
            found = game_finder.find_game_install()
        self.assertEqual(found["app_id"], "4150720")

    def test_vdf_parser_comments_and_escapes(self):
        data = vdfparse.loads('"a" { "p" "C:\\\\Games" // note\n "u" "http://x//y" }')
        self.assertEqual(data["a"]["p"], "C:\\Games")
        self.assertEqual(data["a"]["u"], "http://x//y")


class ModManagerTests(Base):
    def setUp(self):
        super().setUp()
        self.mods = self.install_fake_ue4ss()
        self.core = mod_manager.RefluxLoaderCore(self.paths)

    def zip(self, name, files):
        return make_zip(self.tmp / name, files)

    def test_import_types_and_backslash_paths(self):
        z = self.zip("Cool Mod.zip", {
            "Paks\\~mods\\foo.pak": b"p", "Paks\\~mods\\foo.utoc": b"t",
            "Paks\\~mods\\foo.ucas": b"c", "dwmapi.dll": b"evil",
        })
        entry = self.core.import_zip(z)
        self.assertEqual(entry["type"], "PAK")
        self.assertFalse(any(self.core.staging_dir.rglob("dwmapi.dll")))

        z2 = self.zip("LuaThing.zip", {"LuaThing/Scripts/main.lua": "print(1)"})
        self.assertEqual(self.core.import_zip(z2)["type"], "LUA")
        z3 = self.zip("Both.zip", {"Both/Scripts/Main.lua": "x", "a.pak": b"1"})
        self.assertEqual(self.core.import_zip(z3)["type"], "PAK + LUA")

    def test_rejects_junk_traversal_and_badzip(self):
        with self.assertRaises(ValueError):
            self.core.import_zip(self.zip("junk.zip", {"readme.txt": "hi"}))
        with self.assertRaises(ValueError):
            self.core.import_zip(self.zip("evil.zip", {"../evil.pak": b"x"}))
        self.assertFalse((self.tmp / "evil.pak").exists())
        bad = self.tmp / "bad.zip"
        bad.write_bytes(b"not a zip")
        with self.assertRaises(ValueError):
            self.core.import_zip(str(bad))
        self.assertEqual(self.core.mods, [])

    def test_reimport_keeps_order_and_enabled(self):
        for n in ("a", "b"):
            self.core.import_zip(self.zip(f"{n}.zip", {f"{n}.pak": b"1"}))
        self.core.set_enabled("a", False)
        self.core.import_zip(self.zip("a.zip", {"a.pak": b"2"}))
        self.assertEqual([m["name"] for m in self.core.mods], ["a", "b"])
        self.assertFalse(self.core.mods[0]["enabled"])

    def test_deploy_paks_priority_and_manual_files_survive(self):
        self.pak_dir.mkdir(parents=True)
        (self.pak_dir / "manual.pak").write_bytes(b"mine")
        self.core.import_zip(self.zip("first.zip", {"x/first.pak": b"1", "x/first.utoc": b"2", "x/first.ucas": b"3"}))
        self.core.import_zip(self.zip("second.zip", {"second.pak": b"4"}))
        res = self.core.deploy()
        self.assertEqual(res.pak_files, 4)
        names = sorted(p.name for p in self.pak_dir.iterdir())
        self.assertEqual(names, ["001_first.pak", "001_first.ucas", "001_first.utoc",
                                 "002_second.pak", "manual.pak"])
        # reorder: second now first -> priorities swap
        self.core.move_mod("second", -1)
        self.core.deploy()
        names = sorted(p.name for p in self.pak_dir.iterdir())
        self.assertIn("001_second.pak", names)
        self.assertIn("002_first.pak", names)
        self.assertIn("manual.pak", names)
        # disable
        self.core.set_enabled("first", False)
        self.core.deploy()
        self.assertEqual(sorted(p.name for p in self.pak_dir.iterdir()), ["001_second.pak", "manual.pak"])

    def test_lua_deploy_preserves_mods_txt(self):
        self.core.import_zip(self.zip("MyLua.zip", {"MyLua/Scripts/main.lua": "x"}))
        res = self.core.deploy()
        self.assertEqual(res.lua_mods, 1)
        self.assertTrue((self.mods / "MyLua" / "Scripts" / "main.lua").exists())
        text = (self.mods / "mods.txt").read_text()
        lines = text.splitlines()
        self.assertEqual(lines, ["; comment", "BPModLoaderMod : 1", "ConsoleCommandsMod : 0",
                                 "MyLua : 1", "Keybinds : 1"])
        self.assertTrue((self.mods / "BPModLoaderMod").exists())
        # disabling removes folder and line, leaves the rest
        self.core.set_enabled("MyLua", False)
        self.core.deploy()
        self.assertFalse((self.mods / "MyLua").exists())
        self.assertEqual((self.mods / "mods.txt").read_text().splitlines(),
                         ["; comment", "BPModLoaderMod : 1", "ConsoleCommandsMod : 0", "Keybinds : 1"])

    def test_lua_skipped_without_ue4ss_and_does_not_precreate_mods_txt(self):
        (self.win64 / "dwmapi.dll").unlink()
        self.core.import_zip(self.zip("MyLua.zip", {"MyLua/Scripts/main.lua": "x"}))
        res = self.core.deploy()
        self.assertEqual(res.lua_mods, 0)
        self.assertTrue(any("UE4SS isn't installed" in w for w in res.warnings))

    def test_does_not_clobber_unmanaged_lua_folder(self):
        (self.mods / "MyLua").mkdir()
        (self.mods / "MyLua" / "keep.txt").write_text("hand installed")
        self.core.import_zip(self.zip("MyLua.zip", {"MyLua/Scripts/main.lua": "x"}))
        res = self.core.deploy()
        self.assertTrue((self.mods / "MyLua" / "keep.txt").exists())
        self.assertTrue(res.warnings)

    def test_undeploy_restores_state(self):
        self.core.import_zip(self.zip("MyLua.zip", {"MyLua/Scripts/main.lua": "x", "m.pak": b"1"}))
        before = (self.mods / "mods.txt").read_text()
        self.core.deploy()
        self.core.undeploy()
        self.assertEqual(list(self.pak_dir.iterdir()), [])
        self.assertFalse((self.mods / "MyLua").exists())
        self.assertEqual((self.mods / "mods.txt").read_text(), before)

    def test_state_survives_restart_and_tracks_deploy(self):
        self.core.import_zip(self.zip("m.zip", {"m.pak": b"1"}))
        self.core.deploy()
        again = mod_manager.RefluxLoaderCore(self.paths)
        self.assertEqual(again.deployed["pak"], ["001_m.pak"])
        again.set_enabled("m", False)
        again.deploy()
        self.assertEqual(list(self.pak_dir.iterdir()), [])

    def test_move_with_filter_uses_real_names(self):
        for n in ("alpha", "beta", "gamma"):
            self.core.import_zip(self.zip(f"{n}.zip", {f"{n}.pak": b"1"}))
        # filter shows alpha + gamma only; moving gamma up swaps with alpha
        self.assertTrue(self.core.move_mod("gamma", -1, ["alpha", "gamma"]))
        self.assertEqual([m["name"] for m in self.core.mods], ["gamma", "beta", "alpha"])
        self.assertFalse(self.core.move_mod("gamma", -1, ["gamma", "alpha"]))

    def test_install_ue4ss_keeps_user_config(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("dwmapi.dll", "proxy-new")
            zf.writestr("ue4ss/UE4SS.dll", "new")
            zf.writestr("ue4ss/UE4SS-settings.ini", "default settings")
            zf.writestr("ue4ss/Mods/mods.txt", "BPModLoaderMod : 1\nKeybinds : 1\n")
        release = json.dumps({"assets": [
            {"name": "zDEV-UE4SS_v3.0.1.zip", "browser_download_url": "https://x/dev"},
            {"name": "zCustomGameConfigs.zip", "browser_download_url": "https://x/cfg"},
            {"name": "UE4SS_v3.0.1-1195-gabc.zip", "browser_download_url": "https://x/real"},
        ]}).encode()
        (self.win64 / "ue4ss" / "UE4SS-settings.ini").write_text("my settings")
        calls = []

        def fake_get(url, timeout=30):
            calls.append(url)
            return release if "api.github.com" in url else buf.getvalue()

        with mock.patch.object(mod_manager, "_http_get", fake_get):
            name = self.core.install_ue4ss()
        self.assertEqual(name, "UE4SS_v3.0.1-1195-gabc.zip")
        self.assertEqual(calls[1], "https://x/real")
        self.assertEqual((self.win64 / "dwmapi.dll").read_text(), "proxy-new")
        self.assertEqual((self.win64 / "ue4ss" / "UE4SS-settings.ini").read_text(), "my settings")
        self.assertIn("ConsoleCommandsMod", (self.mods / "mods.txt").read_text())


class ProtonTests(unittest.TestCase):
    REG = (
        "WINE REGISTRY Version 2\n;; All keys relative to \\\\User\\\\S-1-5-21\n\n#arch=win64\n\n"
        "[Software\\\\Wine\\\\Debug] 1700000000\n\"RelayExclude\"=\"x\"\n\n"
        "[Software\\\\Wine\\\\DllOverrides] 1700000001\n#time=1\n\"winhttp\"=\"native,builtin\"\n\n"
        "[Software\\\\Wine\\\\Drivers] 1700000002\n\"Audio\"=\"pulse\"\n"
    )

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.prefix = Path(self._tmp.name) / "pfx"
        self.prefix.mkdir()
        self.reg = self.prefix / "user.reg"
        self.reg.write_text(self.REG)
        p = mock.patch.object(proton, "wine_running", return_value=False)
        p.start()
        self.addCleanup(p.stop)

    def test_adds_entry_inside_section_and_is_idempotent(self):
        self.assertEqual(proton.override_status(self.prefix), "unset")
        proton.apply_override(self.prefix)
        proton.apply_override(self.prefix)
        text = self.reg.read_text()
        self.assertEqual(text.count('"dwmapi"="native,builtin"'), 1)
        self.assertEqual(proton.override_status(self.prefix), "set")
        lines = text.split("\n")
        i = lines.index('"dwmapi"="native,builtin"')
        sect = max(j for j in range(i) if lines[j].startswith("["))
        self.assertTrue(lines[sect].startswith("[Software\\\\Wine\\\\DllOverrides]"))
        self.assertIn('"winhttp"="native,builtin"', text)
        self.assertIn('"Audio"="pulse"', text)
        self.assertTrue((self.prefix / "user.reg.refluxloader.bak").exists())
        self.assertEqual((self.prefix / "user.reg.refluxloader.bak").read_text(), self.REG)

    def test_creates_section_when_missing(self):
        self.reg.write_text("#arch=win64\n\n[Software\\\\Wine\\\\Drivers] 1\n\"Audio\"=\"pulse\"\n")
        proton.apply_override(self.prefix)
        self.assertEqual(proton.override_status(self.prefix), "set")

    def test_replaces_existing_builtin_value(self):
        self.reg.write_text(self.REG.replace('"winhttp"="native,builtin"', '"dwmapi"="builtin"'))
        self.assertEqual(proton.override_status(self.prefix), "unset")
        proton.apply_override(self.prefix)
        self.assertEqual(proton.override_status(self.prefix), "set")
        self.assertNotIn('"dwmapi"="builtin"', self.reg.read_text())

    def test_refuses_when_wine_running_or_no_prefix(self):
        with mock.patch.object(proton, "wine_running", return_value=True):
            with self.assertRaises(proton.ProtonError):
                proton.apply_override(self.prefix)
        self.assertEqual(self.reg.read_text(), self.REG)
        self.assertEqual(proton.override_status(self.prefix / "nope"), "no_prefix")
        with self.assertRaises(proton.ProtonError):
            proton.apply_override(self.prefix / "nope")


class NonSteamTests(Base):
    """Lutris detection, custom settings and launch selection."""

    def make_lutris(self, exe=None, prefix="/home/u/Games/dgr"):
        games = self.tmp / "lutris" / "games"
        games.mkdir(parents=True)
        exe = exe or str(self.win64 / "DGR-Win64-Shipping.exe")
        (games / "drunken-goddess-reflux-1700000000.yml").write_text(
            f"game:\n  exe: {exe}\n  prefix: {prefix}\nwine:\n  version: ge-proton\n"
        )
        (games / "other-1.yml").write_text("game:\n  exe: /elsewhere/other.exe\n  prefix: /x\n")
        return games

    def test_finds_lutris_game_and_prefix(self):
        games = self.make_lutris()
        with mock.patch.object(game_finder, "_lutris_game_dirs", return_value=[games]), \
                mock.patch.object(game_finder.sys, "platform", "linux"):
            found = game_finder.find_lutris_game(self.root)
        self.assertEqual(found["slug"], "drunken-goddess-reflux")
        self.assertEqual(found["prefix"], "/home/u/Games/dgr")

    def test_no_lutris_match(self):
        games = self.make_lutris(exe="/somewhere/else/game.exe")
        with mock.patch.object(game_finder, "_lutris_game_dirs", return_value=[games]), \
                mock.patch.object(game_finder.sys, "platform", "linux"):
            self.assertIsNone(game_finder.find_lutris_game(self.root))

    def test_settings_survive_save_custom_path(self):
        game_finder.save_settings({"launch_command": "  ./start.sh {exe} ", "wine_prefix": "~/p"})
        game_finder.save_custom_path(self.root, None)
        s = game_finder.load_settings()
        self.assertEqual(s, {"launch_command": "./start.sh {exe}", "wine_prefix": "~/p"})

    def test_apply_settings_prefix_override_and_reset(self):
        paths = game_finder.build_paths_from_root(self.root)
        paths["steam_prefix"] = Path("/steam/pfx")
        with mock.patch.object(game_finder, "find_lutris_game", return_value=None):
            game_finder.save_settings({"wine_prefix": str(self.tmp / "mine")})
            game_finder.apply_user_settings(paths)
            self.assertEqual(paths["compat_prefix"], self.tmp / "mine")
            game_finder.save_settings({"wine_prefix": ""})
            game_finder.apply_user_settings(paths)
            self.assertEqual(paths["compat_prefix"], Path("/steam/pfx"))

    def test_apply_settings_uses_lutris(self):
        paths = game_finder.build_paths_from_root(self.root)
        lut = {"slug": "dgr", "prefix": "/home/u/Games/dgr", "exe": "x"}
        with mock.patch.object(game_finder, "find_lutris_game", return_value=lut):
            game_finder.apply_user_settings(paths)
        self.assertEqual(paths["lutris_slug"], "dgr")
        self.assertEqual(paths["compat_prefix"], Path("/home/u/Games/dgr"))

    def test_launch_priority(self):
        from core import launcher
        exe = self.paths["exe_path"]
        paths = dict(self.paths, lutris_slug="dgr")
        plan = launcher.resolve_launch(paths, {"launch_command": 'run.sh "{exe}" --x'}, False)
        self.assertEqual(plan["args"], ["run.sh", str(exe), "--x"])
        plan = launcher.resolve_launch(paths, {}, False)
        self.assertEqual(plan["args"], ["xdg-open", "lutris:rungame/dgr"])
        plan = launcher.resolve_launch(self.paths, {}, False)
        self.assertEqual(plan, {"kind": "url", "url": "steam://rungameid/4150720", "source": "steam"})
        no_id = dict(self.paths, app_id=None)
        self.assertIsNone(launcher.resolve_launch(no_id, {}, False))  # never bare wine
        self.assertEqual(launcher.resolve_launch(no_id, {}, True)["args"], [str(exe)])

    def test_user_reg_accepts_both_prefix_layouts(self):
        flat = self.tmp / "flat"
        flat.mkdir()
        (flat / "user.reg").write_text("x")
        self.assertEqual(proton.user_reg(flat), flat / "user.reg")
        steam = self.tmp / "compatdata" / "1"
        (steam / "pfx").mkdir(parents=True)
        (steam / "pfx" / "user.reg").write_text("x")
        self.assertEqual(proton.user_reg(steam), steam / "pfx" / "user.reg")


if __name__ == "__main__":
    unittest.main()

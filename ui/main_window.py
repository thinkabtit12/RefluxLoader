import os
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QListWidgetItem,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CardWidget,
    FluentIcon as FIF,
    FluentWindow,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    ListWidget,
    PrimaryPushButton,
    PushButton,
    SearchLineEdit,
    SwitchButton,
    Theme,
    TitleLabel,
    setTheme,
    setThemeColor,
)

from core import game_finder, launcher, proton

IS_WIN = sys.platform == "win32"
IS_LINUX = sys.platform.startswith("linux")


class Worker(QThread):
    """Runs a callable off the UI thread."""

    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self._fn = fn

    def run(self):
        try:
            result = self._fn()
        except Exception as exc:
            self.failed.emit(str(exc) or exc.__class__.__name__)
            return
        self.succeeded.emit(result)


class ModItemWidget(QWidget):
    def __init__(self, mod: dict, on_toggle):
        super().__init__()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        info = QVBoxLayout()
        title = BodyLabel(mod["name"])
        title.setStyleSheet("font-weight: bold; font-size: 14px;")
        badge = BodyLabel(f"Type: {mod['type']}")
        badge.setStyleSheet("color: #9ca3af; font-size: 12px;")
        info.addWidget(title)
        info.addWidget(badge)
        layout.addLayout(info)
        layout.addStretch()

        self.switch = SwitchButton()
        self.switch.setChecked(mod["enabled"])
        name = mod["name"]
        self.switch.checkedChanged.connect(lambda state, n=name: on_toggle(n, state))
        layout.addWidget(self.switch)


class ModsPage(QWidget):
    change_folder_requested = Signal()

    def __init__(self, manager, parent=None):
        super().__init__(parent)
        self.manager = manager
        self._worker = None
        self.setObjectName("ModsPage")
        self.setAcceptDrops(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(12)

        # ---- header ------------------------------------------------------
        layout.addWidget(TitleLabel("RefluxLoader"))
        path_row = QHBoxLayout()
        self.path_lbl = BodyLabel(f"Game folder: {self.manager.game_paths['game_root']}")
        self.path_lbl.setStyleSheet("color: #4ade80;")
        self.path_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        change_btn = PushButton(FIF.SYNC, "Change...")
        change_btn.setToolTip("Point RefluxLoader at a different game install")
        change_btn.clicked.connect(self.change_folder_requested)
        path_row.addWidget(self.path_lbl, 1)
        path_row.addWidget(change_btn)
        layout.addLayout(path_row)

        if IS_LINUX:
            row = QHBoxLayout()
            self.proton_lbl = BodyLabel("")
            self.proton_lbl.setStyleSheet("color: #fbbf24; font-size: 12px;")
            self.proton_lbl.setWordWrap(True)
            self.proton_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
            row.addWidget(self.proton_lbl, 1)
            self.proton_btn = PushButton(FIF.DEVELOPER_TOOLS, "Apply Wine fix")
            self.proton_btn.clicked.connect(self.apply_proton_fix)
            copy_btn = PushButton(FIF.COPY, "Copy launch option")
            copy_btn.clicked.connect(self.copy_launch_option)
            row.addWidget(self.proton_btn)
            row.addWidget(copy_btn)
            layout.addLayout(row)

        actions = QHBoxLayout()
        self.ue4ss_btn = PushButton(FIF.DOWNLOAD, "Install UE4SS")
        self.ue4ss_btn.clicked.connect(self.handle_ue4ss)
        self.pandemonium_btn = PushButton(FIF.DOWNLOAD, "Install Pandemonium")
        self.pandemonium_btn.clicked.connect(self.handle_pandemonium)
        self.clean_btn = PushButton(FIF.CLOSE, "Remove from game")
        self.clean_btn.setToolTip("Remove everything RefluxLoader deployed into the game folder")
        self.clean_btn.clicked.connect(self.clean_game)
        self.deploy_btn = PushButton(FIF.SYNC, "Deploy")
        self.deploy_btn.clicked.connect(lambda: self.start_deploy(launch=False))
        self.launch_btn = PrimaryPushButton(FIF.PLAY, "Deploy && Launch")
        self.launch_btn.setFixedHeight(36)
        self.launch_btn.clicked.connect(lambda: self.start_deploy(launch=True))
        actions.addWidget(self.ue4ss_btn)
        actions.addWidget(self.pandemonium_btn)
        actions.addWidget(self.clean_btn)
        actions.addStretch()
        actions.addWidget(self.deploy_btn)
        actions.addWidget(self.launch_btn)
        layout.addLayout(actions)

        # ---- toolbar -----------------------------------------------------
        toolbar = QHBoxLayout()
        self.search_box = SearchLineEdit()
        self.search_box.setPlaceholderText("Search installed mods...")
        self.search_box.textChanged.connect(self.refresh_list)
        toolbar.addWidget(self.search_box)

        add_btn = PushButton(FIF.ADD, "Add Mod (.zip)")
        add_btn.clicked.connect(self.add_mod_dialog)
        remove_btn = PushButton(FIF.DELETE, "Remove")
        remove_btn.clicked.connect(self.remove_selected)
        up_btn = PushButton(FIF.UP, "")
        up_btn.clicked.connect(lambda: self.move_mod(-1))
        down_btn = PushButton(FIF.DOWN, "")
        down_btn.clicked.connect(lambda: self.move_mod(1))
        for b in (add_btn, remove_btn, up_btn, down_btn):
            toolbar.addWidget(b)
        layout.addLayout(toolbar)

        hint = BodyLabel(
            "Load order: mods lower in the list are loaded later and win conflicts. "
            "Drop .zip files anywhere on this window to add them."
        )
        hint.setStyleSheet("color: #9ca3af; font-size: 12px;")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        # ---- mod list ----------------------------------------------------
        card = CardWidget()
        card_layout = QVBoxLayout(card)
        self.mod_list = ListWidget()
        card_layout.addWidget(self.mod_list)
        layout.addWidget(card, 1)

        self.update_ue4ss_status()
        self.update_pandemonium_status()
        self.update_proton_status()
        self.refresh_list()

    # ---- helpers -----------------------------------------------------------
    def is_busy(self) -> bool:
        return self._worker is not None

    def _notify(self, kind: str, title: str, text: str, duration: int = 5000):
        getattr(InfoBar, kind)(
            title, text, parent=self, position=InfoBarPosition.TOP_RIGHT, duration=duration
        )

    def _run(self, fn, on_ok, on_fail) -> bool:
        if self._worker is not None:
            self._notify("warning", "Busy", "Wait for the current task to finish.")
            return False
        worker = Worker(fn, self)
        worker.succeeded.connect(on_ok)
        worker.failed.connect(on_fail)
        worker.finished.connect(self._worker_finished)
        self._worker = worker
        worker.start()
        return True

    def _worker_finished(self):
        if self._worker is not None:
            self._worker.deleteLater()
        self._worker = None

    def _visible_names(self) -> list[str]:
        names = []
        for i in range(self.mod_list.count()):
            names.append(self.mod_list.item(i).data(Qt.UserRole))
        return names

    def _selected_name(self) -> str | None:
        item = self.mod_list.currentItem()
        return item.data(Qt.UserRole) if item else None

    def refresh_paths(self):
        self.path_lbl.setText(f"Game folder: {self.manager.game_paths['game_root']}")
        self.update_ue4ss_status()
        self.update_pandemonium_status()
        self.update_proton_status()

    # ---- UE4SS -------------------------------------------------------------
    def update_ue4ss_status(self):
        if self.manager.is_ue4ss_installed():
            self.ue4ss_btn.setText("Reinstall UE4SS")
            self.ue4ss_btn.setToolTip("UE4SS is already installed. Click to reinstall or update.")
        else:
            self.ue4ss_btn.setText("Install UE4SS")
            self.ue4ss_btn.setToolTip("Download and install the UE4SS mod loader.")
        self.ue4ss_btn.setEnabled(True)

    def handle_ue4ss(self):
        self.ue4ss_btn.setText("Downloading...")
        self.ue4ss_btn.setEnabled(False)
        if not self._run(self.manager.install_ue4ss, self._ue4ss_ok, self._ue4ss_failed):
            self.update_ue4ss_status()

    def _ue4ss_ok(self, asset_name):
        self.update_ue4ss_status()
        self.update_proton_status()
        self._notify("success", "UE4SS installed", f"{asset_name} is in Binaries/Win64.")

    def _ue4ss_failed(self, message):
        self.update_ue4ss_status()
        self._notify("error", "UE4SS error", message, 10000)

    # ---- Pandemonium -------------------------------------------------------
    def update_pandemonium_status(self):
        if self.manager.is_pandemonium_installed():
            self.pandemonium_btn.setText("Reinstall Pandemonium")
            self.pandemonium_btn.setToolTip("Pandemonium is already installed. Click to reinstall or update.")
        else:
            self.pandemonium_btn.setText("Install Pandemonium")
            self.pandemonium_btn.setToolTip("Download and install the Pandemonium mod loader.")
        self.pandemonium_btn.setEnabled(True)

    def handle_pandemonium(self):
        self.pandemonium_btn.setText("Downloading...")
        self.pandemonium_btn.setEnabled(False)
        if not self._run(
            self.manager.install_pandemonium,
            self._pandemonium_ok,
            self._pandemonium_failed,
        ):
            self.update_pandemonium_status()

    def _pandemonium_ok(self, name):
        self.update_pandemonium_status()
        self.update_proton_status()
        self._notify("success", "Pandemonium installed", f"{name} is in the game root.")

    def _pandemonium_failed(self, message):
        self.update_pandemonium_status()
        self._notify("error", "Pandemonium error", message, 10000)

    # ---- Proton ------------------------------------------------------------
    def update_proton_status(self):
        if not IS_LINUX:
            return
        state = self.manager.proton_status()
        text = {
            "set": "Wine: dwmapi + version overrides are set. UE4SS and Pandemonium mods will load.",
            "unset": "Wine: overrides NOT set. Click 'Apply Wine fix' so mods can load.",
            "no_prefix": "Wine: no prefix found yet. Launch the game once so Wine creates one, "
            "set the prefix folder in Settings, or use 'Copy launch option'.",
        }.get(state, "")
        self.proton_lbl.setText(text)
        self.proton_lbl.setStyleSheet(
            f"color: {'#4ade80' if state == 'set' else '#fbbf24'}; font-size: 12px;"
        )
        if state == "set":
            self.proton_btn.setText("Wine fix applied")
            self.proton_btn.setEnabled(False)
        else:
            self.proton_btn.setText("Apply Wine fix")
            self.proton_btn.setEnabled(True)

    def apply_proton_fix(self):
        try:
            message = self.manager.apply_proton_fix()
        except proton.ProtonError as exc:
            self._notify("error", "Proton fix", str(exc), 12000)
        else:
            self._notify("success", "Proton fix applied", message)
        self.update_proton_status()

    def copy_launch_option(self):
        paths = self.manager.game_paths
        if paths.get("app_id") and not paths.get("lutris_slug"):
            QApplication.clipboard().setText(proton.LAUNCH_OPTION)
            where = "Paste into Steam > game > Properties > Launch Options."
        elif paths.get("lutris_slug"):
            QApplication.clipboard().setText(proton.ENV_OVERRIDE)
            where = (
                "Lutris: Configure > System options > Environment variables. "
                "Heroic / Bottles: same idea, look for an Environment / Env vars tab."
            )
        else:
            QApplication.clipboard().setText(proton.ENV_OVERRIDE)
            where = (
                "Set as an environment variable in whatever launches the game, or in "
                "a shell: WINEDLLOVERRIDES=\"dwmapi=n,b;version=n,b\" <launch-command>"
            )
        self._notify("success", "Copied", where, 10000)

    # ---- list ----------------------------------------------------------------
    def refresh_list(self, *_):
        keep = self._selected_name()
        query = self.search_box.text().lower()
        self.mod_list.clear()
        for mod in self.manager.mods:
            if query and query not in mod["name"].lower():
                continue
            item = QListWidgetItem()
            item.setData(Qt.UserRole, mod["name"])
            widget = ModItemWidget(mod, self.on_toggle)
            item.setSizeHint(widget.sizeHint())
            self.mod_list.addItem(item)
            self.mod_list.setItemWidget(item, widget)
            if mod["name"] == keep:
                self.mod_list.setCurrentItem(item)

    def on_toggle(self, name: str, state: bool):
        self.manager.set_enabled(name, state)

    def move_mod(self, direction: int):
        name = self._selected_name()
        if name and self.manager.move_mod(name, direction, self._visible_names()):
            self.refresh_list()

    def remove_selected(self):
        name = self._selected_name()
        if not name:
            self._notify("info", "Remove", "Select a mod in the list first.")
            return
        if QMessageBox.question(
            self, "Remove mod",
            f"Remove '{name}' from RefluxLoader? The .zip has to be re-added to undo this.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        self.manager.remove_mod(name)
        self.refresh_list()
        self._notify("success", "Removed", f"{name} removed. Deploy to update the game folder.")

    # ---- importing -----------------------------------------------------------
    def add_mod_dialog(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Select Mod Archives", "", "Zip Archives (*.zip)"
        )
        self.import_paths(paths)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        paths = [u.toLocalFile() for u in event.mimeData().urls()]
        self.import_paths([p for p in paths if p.lower().endswith(".zip")])

    def import_paths(self, paths):
        if not paths:
            return

        def job():
            added, errors = [], []
            for p in paths:
                try:
                    added.append(self.manager.import_zip(p)["name"])
                except Exception as exc:
                    errors.append(f"{Path(p).name}: {exc}")
            return added, errors

        self._run(job, self._import_ok, self._import_failed)

    def _import_failed(self, message):
        self._notify("error", "Import failed", message, 10000)

    def _import_ok(self, result):
        added, errors = result
        self.refresh_list()
        if added:
            self._notify("success", "Imported", f"Added {len(added)} mod(s).")
        if errors:
            self._notify("error", "Some mods were skipped", "\n".join(errors), 12000)

    # ---- deploy / launch -------------------------------------------------------
    def start_deploy(self, launch: bool):
        self._run(
            lambda: (launch, self.manager.deploy()), self._deploy_ok, self._deploy_failed
        )

    def _deploy_failed(self, message):
        self._notify("error", "Deploy error", message, 10000)

    def _deploy_ok(self, payload):
        launch, result = payload
        self._notify(
            "success",
            "Deployed",
            f"{result.pak_files} pak file(s), {result.lua_mods} Lua mod(s), "
            f"{result.pandemonium_mods} Pandemonium mod(s).",
        )
        if result.warnings:
            self._notify("warning", "Heads up", "\n".join(result.warnings[:4]), 12000)
        if launch:
            self.launch_game()

    def launch_game(self):
        if IS_LINUX and (self.manager.is_ue4ss_installed() or self.manager.is_pandemonium_installed()):
            if self.manager.proton_status() != "set":
                self._notify(
                    "warning",
                    "Wine override missing",
                    "Mods won't load until you click 'Apply Wine fix' or set "
                    "WINEDLLOVERRIDES=\"dwmapi=n,b;version=n,b\" in your launcher.",
                    10000,
                )
        plan = launcher.resolve_launch(
            self.manager.game_paths, game_finder.load_settings(), IS_WIN
        )
        if plan is None:
            self._notify(
                "info",
                "Deployed",
                "Mods are deployed. Start the game yourself, or set a launch command in Settings.",
                8000,
            )
        elif plan["kind"] == "url":
            if not QDesktopServices.openUrl(QUrl(plan["url"])):
                self._notify("error", "Launch failed", "Couldn't open Steam. Start the game from Steam.")
        else:
            try:
                env = os.environ.copy()
                env.pop("LD_LIBRARY_PATH", None)
                env.pop("LD_PRELOAD", None)
                env.pop("PYTHONHOME", None)
                env.pop("PYTHONPATH", None)
                subprocess.Popen(
                    plan["args"],
                    cwd=plan["cwd"],
                    start_new_session=not IS_WIN,
                    env=env,
                )
            except (OSError, ValueError) as exc:
                self._notify("error", "Launch failed", f"{plan['args'][0]}: {exc}", 10000)

    def clean_game(self):
        try:
            self.manager.undeploy()
        except OSError as exc:
            self._notify("error", "Couldn't clean up", str(exc), 10000)
        else:
            self._notify("success", "Cleaned", "Removed everything RefluxLoader deployed.")

    def closeEvent(self, event):
        if self.is_busy():
            self._notify("warning", "Busy", "Wait for the current task to finish.", 3000)
            event.ignore()
            return
        super().closeEvent(event)


class SettingsPage(QWidget):
    change_folder_requested = Signal()

    def __init__(self, manager, on_change, parent=None):
        super().__init__(parent)
        self.manager = manager
        self.on_change = on_change
        self.setObjectName("SettingsPage")
        settings = game_finder.load_settings()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(10)
        layout.addWidget(TitleLabel("Settings"))

        layout.addWidget(BodyLabel("Game folder"))
        folder_row = QHBoxLayout()
        self.folder_edit = LineEdit()
        self.folder_edit.setText(str(self.manager.game_paths["game_root"]))
        self.folder_edit.setReadOnly(True)
        change_btn = PushButton(FIF.SYNC, "Change...")
        change_btn.clicked.connect(self.change_folder_requested)
        folder_row.addWidget(self.folder_edit, 1)
        folder_row.addWidget(change_btn)
        layout.addLayout(folder_row)
        folder_hint = BodyLabel(
            "Where the game is installed. RefluxLoader only needs this folder — "
            "Steam, Lutris, Heroic, GOG, Epic, or a plain folder all work."
        )
        folder_hint.setWordWrap(True)
        folder_hint.setStyleSheet("color: #9ca3af; font-size: 12px;")
        layout.addWidget(folder_hint)

        layout.addSpacing(8)
        layout.addWidget(BodyLabel("Launch command (optional)"))
        self.command_edit = LineEdit()
        self.command_edit.setText(settings["launch_command"])
        self.command_edit.setPlaceholderText(
            "e.g. xdg-open lutris:rungame/<game-slug>   or   /path/to/start.sh"
        )
        layout.addWidget(self.command_edit)
        hint = BodyLabel(
            "Used by 'Deploy & Launch' instead of Steam. {exe} is replaced by the game's exe path. "
            "Leave empty to auto-detect (custom command > Lutris > Steam > exe on Windows)."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #9ca3af; font-size: 12px;")
        layout.addWidget(hint)

        if IS_LINUX:
            layout.addSpacing(8)
            layout.addWidget(BodyLabel("Wine prefix folder (optional, Linux)"))
            row = QHBoxLayout()
            self.prefix_edit = LineEdit()
            self.prefix_edit.setText(settings["wine_prefix"])
            self.prefix_edit.setPlaceholderText(
                "Folder that contains user.reg. "
                "Steam: <library>/steamapps/compatdata/<appid>/pfx"
            )
            browse = PushButton(FIF.FOLDER, "Browse")
            browse.clicked.connect(self.browse_prefix)
            row.addWidget(self.prefix_edit, 1)
            row.addWidget(browse)
            layout.addLayout(row)
            hint2 = BodyLabel(
                "Only needed on Linux/Proton. Leave empty to auto-detect from Steam "
                "compatdata or Lutris. Bottles, Heroic, or plain Wine: point it at "
                "the prefix folder (the one with drive_c and user.reg inside)."
            )
            hint2.setWordWrap(True)
            hint2.setStyleSheet("color: #9ca3af; font-size: 12px;")
            layout.addWidget(hint2)
        else:
            self.prefix_edit = None

        self.detect_lbl = BodyLabel("")
        self.detect_lbl.setWordWrap(True)
        self.detect_lbl.setStyleSheet("color: #fbbf24; font-size: 12px;")
        layout.addWidget(self.detect_lbl)

        save = PrimaryPushButton(FIF.SAVE, "Save")
        save.clicked.connect(self.save)
        layout.addWidget(save, 0, Qt.AlignLeft)
        layout.addStretch()
        self.refresh_detection()

    def browse_prefix(self):
        folder = QFileDialog.getExistingDirectory(self, "Select Wine prefix folder")
        if folder:
            self.prefix_edit.setText(folder)

    def refresh_detection(self):
        paths = self.manager.game_paths
        lines = []
        if paths.get("lutris_slug"):
            lines.append(f"Detected Lutris game: {paths['lutris_slug']}")
        if paths.get("app_id"):
            lines.append(f"Detected Steam app id: {paths['app_id']}")
        if paths.get("compat_prefix"):
            lines.append(f"Wine prefix in use: {paths['compat_prefix']}")
        self.detect_lbl.setText("\n".join(lines) if lines else "No Steam or Lutris install detected.")
        self.folder_edit.setText(str(paths["game_root"]))

    def save(self):
        game_finder.save_settings(
            {
                "launch_command": self.command_edit.text(),
                "wine_prefix": self.prefix_edit.text() if self.prefix_edit else "",
            }
        )
        game_finder.apply_user_settings(self.manager.game_paths)
        self.refresh_detection()
        self.on_change()
        InfoBar.success(
            "Saved", "Settings saved.", parent=self, position=InfoBarPosition.TOP_RIGHT
        )


class MainWindow(FluentWindow):
    def __init__(self, manager):
        super().__init__()
        setTheme(Theme.DARK)
        setThemeColor("#ec4899")
        self.setWindowTitle("RefluxLoader")
        self.resize(960, 660)
        self.mods_page = ModsPage(manager, self)
        self.settings_page = SettingsPage(manager, self.mods_page.update_proton_status, self)
        self.mods_page.change_folder_requested.connect(self.change_game_folder)
        self.settings_page.change_folder_requested.connect(self.change_game_folder)
        self.addSubInterface(self.mods_page, FIF.APPLICATION, "Installed Mods")
        self.addSubInterface(self.settings_page, FIF.SETTING, "Settings")

    def change_game_folder(self):
        while True:
            folder = QFileDialog.getExistingDirectory(self, "Select Game Folder")
            if not folder:
                return
            paths = game_finder.build_paths_from_root(Path(folder))
            if game_finder.looks_like_game(paths):
                break
            QMessageBox.warning(
                self, "Wrong folder?",
                f"No Binaries/Win64 folder found under:\n{folder}\n\n"
                "Pick the game's install folder (the one that has the project folder with "
                "Binaries/ and Content/ inside).",
            )

        has_deployed = bool(
            self.mods_page.manager.deployed.get("pak")
            or self.mods_page.manager.deployed.get("lua")
            or self.mods_page.manager.deployed.get("pandemonium")
        )
        if has_deployed:
            resp = QMessageBox.question(
                self, "Old mod files",
                "Mods are still deployed in the old game folder. Remove them before switching?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes,
            )
            if resp == QMessageBox.Yes:
                try:
                    self.mods_page.manager.undeploy()
                except OSError as exc:
                    QMessageBox.warning(
                        self, "Couldn't clean up old folder",
                        f"{exc}\n\nSwitching anyway. You may need to remove leftover "
                        "files from the old folder manually.",
                    )

        game_finder.save_custom_path(paths["game_root"], paths["app_id"])
        game_finder.apply_user_settings(paths)
        self.mods_page.manager.set_game_paths(paths)
        self.mods_page.refresh_paths()
        self.settings_page.refresh_detection()
        InfoBar.success(
            "Folder changed",
            f"Now using: {paths['game_root']}",
            parent=self, position=InfoBarPosition.TOP_RIGHT, duration=6000,
        )

    def closeEvent(self, event):
        if self.mods_page.is_busy():
            self.mods_page._notify(
                "warning", "Busy", "Wait for the current task to finish.", 3000
            )
            event.ignore()
            return
        super().closeEvent(event)

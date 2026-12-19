import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox
from PySide6.QtGui import QIcon

from core.game_finder import (
    apply_user_settings,
    build_paths_from_root,
    find_game_install,
    looks_like_game,
    save_custom_path,
)
from core.mod_manager import RefluxLoaderCore
from ui.main_window import MainWindow


def pick_game_folder() -> dict | None:
    QMessageBox.information(
        None,
        "Select Game Folder",
        "Couldn't find Drunken Goddess Reflux automatically.\n\n"
        "Select the game's install folder — the one that contains the game's "
        "project folder (with Binaries/ and Content/ inside).\n\n"
        "Examples:\n"
        "  Steam: <library>/steamapps/common/<game>\n"
        "  Lutris: <Lutris games dir>/<game>/\n"
        "You can change this later from Settings.",
    )
    while True:
        folder = QFileDialog.getExistingDirectory(None, "Select Drunken Goddess Reflux Folder")
        if not folder:
            return None
        paths = build_paths_from_root(Path(folder))
        if looks_like_game(paths):
            save_custom_path(paths["game_root"], paths["app_id"])
            return paths
        QMessageBox.warning(
            None,
            "Wrong folder?",
            f"No Binaries/Win64 folder found under:\n{folder}\n\n"
            "Pick the game's install folder, or the project folder inside it "
            "(the one that directly contains Binaries/ and Content/).",
        )


def resource_path(relative: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / relative


def main():
    app = QApplication(sys.argv)

    # Set the app icon
    icon_path = resource_path("assets/logo.png")
    if icon_path.exists():
        app.setWindowIcon(QIcon(str(icon_path)))


    game_paths = find_game_install() or pick_game_folder()
    if not game_paths:
        sys.exit(0)
    apply_user_settings(game_paths)

    manager = RefluxLoaderCore(game_paths)
    window = MainWindow(manager)
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()

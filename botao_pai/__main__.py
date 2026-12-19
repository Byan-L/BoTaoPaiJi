"""python -m botao_pai"""

import sys
from multiprocessing import freeze_support
from pathlib import Path

from PySide6.QtCore import QStandardPaths
from PySide6.QtWidgets import QApplication

from . import DISPLAY_NAME
from .ui.window import MainWindow


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("BoTaoPai")
    app.setApplicationDisplayName(DISPLAY_NAME)
    app.setStyle("Fusion")
    folder = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation)
    window = MainWindow(Path(folder) / "matches")
    window.show()
    return app.exec()


if __name__ == "__main__":
    freeze_support()
    sys.exit(main())

"""Render a sample of the task summary without starting any polling."""

import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "src"))
from tripet.core.task_demo import preview
from tripet.ui.style import STYLE

if __name__ == "__main__":
    app = QApplication([])
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    preview(root / "docs" if len(sys.argv) < 2 else Path(sys.argv[1]))

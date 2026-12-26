"""Render preview pages from fictional counters without touching local chats."""

import sys
import tempfile
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from tripet.core.controller import Controller
from tripet.core.models import BalanceItem, Snapshot, WindowBucket
from tripet.storage import Store
from tripet.ui.style import STYLE
from tripet.ui.window import PetWindow

app = QApplication([])
app.setStyle("Fusion")
app.setStyleSheet(STYLE)
with tempfile.TemporaryDirectory() as d:
    store = Store(d)
    store.set("scheme", "light")
    store.set("theme", "樱花")
    store.set("pet", "Gemini")
    c = Controller(store)
    with closing(store.connect()) as db, db:
        for i, count in enumerate(
            [
                81,
                33,
                61,
                99,
                42,
                18,
                75,
                36,
                53,
                19,
                94,
                13,
                22,
                35,
                19,
                7,
                65,
                3,
                6,
                65,
                0,
                0,
                18,
                92,
                58,
                7,
                86,
                18,
                59,
                74,
            ]
        ):
            if not count:
                continue
            day = date.today() - timedelta(days=i)
            for n, name in enumerate(("TriPet", "Notes", "Calendar")):
                factor = [316, 134, 47][n] * count
                db.execute(
                    "INSERT INTO usage_event VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        str(n),
                        str(n),
                        i,
                        0,
                        str(day),
                        name,
                        "gpt-6.2-sol",
                        factor * 14,
                        factor * 10,
                        0,
                        factor * 2,
                        factor,
                        "Codex",
                    ),
                )
    import time

    for provider in ("Codex", "Antigravity"):
        group = "Codex" if provider == "Codex" else "Gemini"
        remaining, weekly = (68, 42) if provider == "Codex" else (85, 73)
        c.burn.record(
            provider,
            Snapshot([WindowBucket(group, "5 小时", remaining + 3)], timestamp=time.time() - 900),
        )
        c.publish(
            provider,
            Snapshot(
                [
                    WindowBucket(group, "5 小时", remaining, reset=time.time() + 8800),
                    WindowBucket(group, "每周", weekly, reset=time.time() + 160000),
                ]
            ),
        )
    for i, (total, paid, gift) in enumerate(
        [("15", "10", "5"), ("10", "10", "0"), ("8.75", "8.75", "0")]
    ):
        c.receive(
            "DeepSeek",
            Snapshot(
                balances=[BalanceItem("CNY", total, paid, gift)], timestamp=time.time() - (2 - i) * 600
            ),
        )
    c.track("Codex", "logs", True)
    win = PetWindow(c)
    win.setAttribute(Qt.WA_DontShowOnScreen)
    win.bubble.setAttribute(Qt.WA_DontShowOnScreen)
    win.panel.setAttribute(Qt.WA_DontShowOnScreen)
    win.show()
    for n, label in [
        (0, "active-quota"),
        (1, "usage"),
        (1, "calendar"),
        (1, "balance"),
        (5, "chat"),
        (3, "settings"),
    ]:
        if n == 1:
            win.panel.dashboard.month = None
            win.panel.dashboard.platform = "DeepSeek" if label == "balance" else "Codex"
        win.show_panel(n)
        if label == "calendar":
            win.panel.dashboard.calendar(date.today())
        app.processEvents()
        print(label, win.panel.size(), win.panel.scroll.horizontalScrollBar().maximum())
        win.panel.grab().save("docs/" + label + ".png")
    for section in ("appearance", "desktop", "account", "monitor", "companion", "motion", "system"):
        win.panel.settings.open(section)
        app.processEvents()
        print(section, win.panel.scroll.horizontalScrollBar().maximum())
        if section == "appearance":
            win.panel.grab().save("docs/appearance.png")
    win.behavior.change_scheme("dark")
    win.panel.select(0)
    app.processEvents()
    win.panel.grab().save("docs/active-dark.png")
    win.behavior.change_mode("capsule")
    from PySide6.QtGui import QPainter, QPixmap

    from tripet.ui.capsule import MODES

    sheet = QPixmap(366, 330)
    sheet.fill(Qt.transparent)
    y = 8
    with QPainter(sheet) as painter:
        for mode in MODES:
            win.capsule.configure(mode=mode)
            app.processEvents()
            painter.drawPixmap((sheet.width() - win.width()) // 2, y, win.grab())
            y += win.height() + 10
    sheet.save("docs/capsules.png")
    win.hide()
    c.diagnostics.close()

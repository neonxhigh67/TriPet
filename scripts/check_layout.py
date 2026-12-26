"""Render 20 panel and setup states per theme and scheme without starting the controller.

Run once per Qt screen scale, optionally passing the expected ratio as argv[1].
"""

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import QApplication

from tripet.core.controller import Controller
from tripet.storage import Store
from tripet.system import credentials
from tripet.ui.health import HealthDialog
from tripet.ui.onboarding import Wizard
from tripet.ui.settings import SECTIONS
from tripet.ui.style import STYLE, THEMES
from tripet.ui.updates import UpdateDialog
from tripet.ui.window import PetWindow


def main():
    app = QApplication([])
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    app.setQuitOnLastWindowClosed(False)
    credentials.api_key = lambda *a: ""
    credentials.active_deepseek_id = lambda *a: ""
    n = 0
    over = {}
    out = Path(".local/v094/screens")
    out.mkdir(exist_ok=True, parents=True)

    def capture(win, key, scroll=None):
        nonlocal n
        ident = (theme, mode, key)
        app.processEvents()
        app.processEvents()
        screen = win.screen().availableGeometry()
        pic = win.grab()
        assert not pic.isNull()
        if win.width() > screen.width() or win.height() > screen.height():
            over[ident] = "bounds"
        if scroll and scroll.isVisible() and scroll.horizontalScrollBar().maximum() > 1:
            over[ident] = scroll.horizontalScrollBar().maximum()
        if win.minimumSizeHint().width() > win.width():
            over[ident] = ("min", win.minimumSizeHint().width(), win.width())
        if j == 0:
            assert pic.save(str(out / f"{scale}-{mode}-{key}.png"))
        n += 1
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    with tempfile.TemporaryDirectory() as d:
        store = Store(Path(d))
        store.set_many(
            {"privacy/logs": False, "local_packs": False, "music_link": False, "chat_model": "local"}
        )
        with store.settings_session():
            c = Controller(store, migrate_keys=False)
            w = PetWindow(c)
            panel = w.panel
            for v in (w, panel, w.bubble):
                v.setAttribute(Qt.WA_DontShowOnScreen)
            scale = w.devicePixelRatioF()
            print("scale", scale)
            if len(sys.argv) > 1 and abs(float(sys.argv[1]) - scale) > 0.01:
                raise RuntimeError("Unexpected Qt screen scale")
            for j, theme in enumerate(THEMES):
                w.behavior.change_theme(theme)
                for mode in ["light", "dark"]:
                    w.behavior.change_scheme(mode)
                    wizard = Wizard(panel, first=True)
                    wizard.setAttribute(Qt.WA_DontShowOnScreen)
                    wizard.found = (
                        {"Codex": (["test"], "xx", True), "Antigravity": ([], "", False)},
                        False,
                    )
                    wizard.enabled = {"Codex", "Antigravity", "DeepSeek"}
                    wizard.show()
                    for i in range(5):
                        wizard.show_step(i)
                        capture(wizard, "wizard" + str(i), wizard.area)
                    wizard.accept()
                    wizard.deleteLater()
                    dlg = HealthDialog(panel)
                    dlg.setAttribute(Qt.WA_DontShowOnScreen)
                    dlg.show()
                    dlg.safe = {
                        "tools": {
                            "Codex": {"version": "1.2.3", "on_path": True},
                            "Antigravity": {"version": "missing", "on_path": False},
                        },
                        "credential_present": False,
                        "cpu_pct": 0.108,
                        "sample_s": 2,
                        "rss_mib": 85,
                        "handles": 620,
                        "quick_check": True,
                        "schema": 7,
                        "clips": 48,
                        "unreadable_assets": 0,
                    }
                    dlg.paths = {"Codex": "D:/" + ("exampleDirectory/" * 9) + "codex.exe"}
                    dlg.test.results = {"Codex": ("ok", "已连接 · ChatGPT")}
                    dlg.render()
                    capture(dlg, "health", dlg.area)
                    dlg.accept()
                    dlg.deleteLater()
                    updates = UpdateDialog(panel)
                    updates.setAttribute(Qt.WA_DontShowOnScreen)
                    updates.show()
                    capture(updates, "updates")
                    updates.close()
                    updates.deleteLater()
                    c.busy.discard("Antigravity")
                    c.errors.clear()
                    panel.show_page(0)
                    capture(panel, "empty", panel.scroll)
                    c.errors["Codex"] = "当前无法同步，请检查网络和账号状态。" * 6
                    c.busy.add("Antigravity")
                    for name, index in [("quota", 0), ("usage", 1), ("chat", 5), ("pets", 2)]:
                        panel.select(index)
                        capture(panel, name, panel.scroll)
                    c.busy.discard("Antigravity")
                    c.errors.clear()
                    for key in [None, *SECTIONS]:
                        panel.settings.open(key)
                        capture(panel, str(key), panel.scroll)
                    panel.hide()
                    print(theme, mode, n, len(over), flush=True)

            w.closing = True
            c.pause(True)
            w.multipet.close_all()
            w.sprite.release()
            c.pool.waitForDone()
            c.diagnostics.close()
    if over or n != 336:
        raise RuntimeError(f"layout errors: {over}, rendered {n}/336")


if __name__ == "__main__":
    main()

"""Isolated portable-package smoke test, reachable only from --check."""

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QCheckBox

from tripet.system.health import PLATFORMS
from tripet.ui.onboarding import Wizard


def exercise(app, win, scenario):
    c = win.controller
    for widget in (win, win.panel, win.bubble):
        widget.setAttribute(Qt.WA_DontShowOnScreen)
    wizard = Wizard(win.panel, first=True)
    wizard.setAttribute(Qt.WA_DontShowOnScreen)
    stages = []
    sent = False
    timer = QTimer(wizard, interval=75)

    def step():
        nonlocal sent
        if wizard.isVisible():
            index = wizard.step
            if index == 2 and wizard.found is None:
                return
            if index == 3 and wizard.test.pending:
                return
            if not stages or stages[-1] != index:
                stages.append(index)
            if index == 2:
                if any(entry[0] for entry in wizard.found[0].values()):
                    app.exit(11)
                    return
                if scenario == "skip":
                    wizard.skip.click()
                    return
                if scenario == "deepseek":
                    check = next(b for b in wizard.findChildren(QCheckBox) if b.text() == "DeepSeek")
                    check.click()
            if index == 3 and scenario == "deepseek":
                if not wizard.test.results:
                    wizard.test_btn.click()
                    return
                if wizard.test.results["DeepSeek"][0] != "ok":
                    app.exit(12)
                    return
            wizard.next.click()
            if index == 4:
                win.show()
                win.panel.show_page(5)
            return
        if not sent:
            sent = True
            if not c.chat.send("休息", "local"):
                app.exit(13)
            return
        if c.chat.ticket:
            return
        active = set(PLATFORMS) - c.disabled_platforms
        valid = (
            stages == ([0, 1, 2, 4] if scenario == "skip" else [0, 1, 2, 3, 4])
            and active == ({"DeepSeek"} if scenario == "deepseek" else set())
            and not c.store.get("welcome_pending", True)
            and win.sprite.cache
            and c.chat.history
            and c.chat.history[-1].get("local")
            and not c.chat.error
        )
        app.exit(0 if valid else 14)

    wizard.show()
    timer.timeout.connect(step)
    timer.start()
    QTimer.singleShot(45000, lambda: app.exit(15))
    result = app.exec()
    timer.stop()
    c.pool.waitForDone()
    win.panel.hide()
    win.sprite.release()
    win.hide()
    return result

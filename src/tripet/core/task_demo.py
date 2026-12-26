"""Render the task UI with synthetic sessions and isolated, non-polling storage."""

import time
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from tripet.core.controller import Controller
from tripet.core.models import Task
from tripet.providers.activity.external import Activity
from tripet.storage import Store
from tripet.ui.window import PetWindow


def preview(out):
    with TemporaryDirectory() as directory:
        store = Store(Path(directory))
        for k, v in {
            "local_packs": False,
            "music_link": False,
            "sound": False,
            "auto_pet": True,
        }.items():
            store.set(k, v)
        controller = Controller(store)
        w = PetWindow(controller)
        for widget in (w, w.bubble, w.panel):
            widget.setAttribute(Qt.WA_DontShowOnScreen)
        w.show()
        now = time.time()
        controller.receive(
            "tasks",
            [
                Task("demo", "检查部署方案", "", "waiting", "a", now - 96),
                Task("test", "补齐用量统计测试", "", "editing", "b", now - 52),
                Task("older", "复核日报导出", "", "done", "c", now - 300, True),
            ],
        )
        controller.receive(
            "external",
            Activity(
                {"Antigravity", "DeepSeek"}, states={"Antigravity": "searching", "DeepSeek": "replying"}
            ),
        )
        if w.name != "GPT" or w.sprite.state.task != "waiting":
            raise RuntimeError("Waiting task lost priority")
        controller.follow(("Antigravity", "", ""))
        if w.name != "Gemini" or w.sprite.state.task != "searching":
            raise RuntimeError("Pinned task and pet diverged")
        w.clear_note()
        out.mkdir(parents=True, exist_ok=True)

        def save(widget, name):
            if not widget.grab().save(str(out / (name + ".png"))):
                raise RuntimeError(name)

        save(w.bubble, "tasks-compact")
        w.bubble.live.expanded = True
        w.sync_bubble()
        save(w.bubble, "tasks-expanded")
        w.show_panel(6)
        QApplication.processEvents()
        assert w.panel.scroll.horizontalScrollBar().maximum() == 0
        save(w.panel, "tasks-list")
        w.behavior.change_scheme("dark")
        save(w.bubble, "tasks-dark")
        controller.follow()
        if w.name != "GPT" or controller.timer.isActive() or controller.busy:
            raise RuntimeError("Offline task routing failed")
        w.hide()
        w.panel.hide()
        w.sprite.release()
        controller.diagnostics.close()

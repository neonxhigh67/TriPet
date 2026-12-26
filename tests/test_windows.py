"""Use isolated Qt widgets and simulated Windows notifications, never suspend the user's PC."""

import ctypes
import uuid
from ctypes import wintypes

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication

from tripet.core.controller import Controller
from tripet.core.models import Task
from tripet.storage import Store
from tripet.system.power import PowerMonitor
from tripet.ui import window
from tripet.ui.window import PetWindow


def test_native_messages(qtbot, tmp_path, monkeypatch):
    c = Controller(Store(tmp_path))
    w = PetWindow(c)
    w.closing = True
    w.setAttribute(Qt.WA_DontShowOnScreen)
    qtbot.addWidget(w)
    w.show()
    monitor = PowerMonitor(w, w.pause)
    polls = []
    monkeypatch.setattr(c, "poll", lambda force: polls.append(force))

    def dispatch(msg, num):
        value = wintypes.MSG()
        value.hWnd = int(w.winId())
        value.message = msg
        value.wParam = num
        monitor.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(value))
        QApplication.processEvents()

    try:
        dispatch(0x2B1, 7)
        assert not w.isVisible() and c.paused
        dispatch(0x218, 4)
        dispatch(0x218, 18)
        assert c.paused and polls == []
        dispatch(0x2B1, 8)
        assert w.isVisible() and w.sprite.timer.isActive()
        assert polls == [True]
        dispatch(0x218, 7)
        assert len(polls) == 1
    finally:
        monitor.close()
        c.pause(True)
        c.pool.waitForDone()
        c.diagnostics.close()


def test_navigation(qtbot, tmp_path, monkeypatch):
    c = Controller(Store(tmp_path))
    monkeypatch.setattr(c.pool, "start", lambda worker: None)
    w = PetWindow(c)
    w.closing = True
    w.setAttribute(Qt.WA_DontShowOnScreen)
    w.panel.setAttribute(Qt.WA_DontShowOnScreen)
    qtbot.addWidget(w)
    w.show()
    qtbot.mouseClick(w, Qt.LeftButton, pos=QPoint(134, 31))
    assert w.panel.isVisible()
    qtbot.mouseClick(w, Qt.LeftButton, pos=QPoint(134, 31))
    assert not w.panel.isVisible()
    t = Task(str(uuid.uuid4()), "test", "", "done", "x", 1234, True)
    c.store.update([t])
    c.receive("tasks", [t])
    resumed = []
    monkeypatch.setattr(window, "copy_resume", lambda item: resumed.append(item.sid))
    monkeypatch.setattr(window, "open_thread", lambda item: False)
    w.jump(t)
    assert resumed == [t.sid] and c.store.recent()[0].unread
    monkeypatch.setattr(window, "open_thread", lambda item: True)
    w.jump(t)
    assert not c.store.recent()[0].unread
    assert not c.tasks[0].unread
    w.make_menu()
    assert len(w.menu.actions()) >= 6

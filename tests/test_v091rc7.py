import ctypes
import sys
import time
from ctypes import wintypes
from types import SimpleNamespace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget

from tripet.core import checks
from tripet.core.controller import Controller
from tripet.storage import Store
from tripet.system.power import PowerMonitor
from tripet.system.process_runner import run
from tripet.ui.window import PetWindow


def test_usage_job_limit_is_scoped_to_owned_process():
    code = """
import subprocess, sys
try:
    subprocess.run([sys.executable, '-c', 'pass'], check=True)
except (OSError, subprocess.CalledProcessError):
    print("blocked")
else:
    print("spawned")
"""
    # The Windows venv redirector needs a child itself. Test the native interpreter.
    args = [sys._base_executable, "-c", code]
    assert run(args, single_process=True).strip() == b"blocked"
    assert run(args).strip() == b"spawned"


def test_power_events_coalesced_and_no_handles_recorded(qtbot):
    w = QWidget()
    qtbot.addWidget(w)
    changes = []
    monitor = PowerMonitor(w, lambda *args: changes.append(args))
    monitor.trace(time.perf_counter())

    def dispatch(message, code):
        event = wintypes.MSG()
        event.hWnd = int(w.winId())
        event.message = message
        event.wParam = code
        event.lParam = 456789
        monitor.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(event))

    try:
        dispatch(0x007E, 32)
        dispatch(0x02B1, 7)
        dispatch(0x02B1, 7)
        qtbot.waitUntil(lambda: len(changes) == 1)
        dispatch(0x02B1, 8)
        dispatch(0x0218, 18)
        qtbot.waitUntil(lambda: len(changes) == 2)
        assert changes == [(True, "locked"), (False, "")]
        assert monitor.events[0]["state"] is None
        assert "456789" not in str(monitor.events)
    finally:
        monitor.close()


def test_short_resume_cancels_deferred_watch(qapp, tmp_path, monkeypatch):
    c = Controller(Store(tmp_path), migrate_keys=False)
    monkeypatch.setattr(c, "poll", lambda force: None)
    try:
        c.pause(True)
        c.pause(False)
        assert c._restart_watch.isActive() and not c.watcher.active
        c.pause(True)
        assert not c._restart_watch.isActive() and not c.watcher.active
    finally:
        c.timer.stop()
        c.diagnostics.close()


def test_display_burst_defers_moves_while_dragging(qtbot, tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.set("local_packs", False)
    c = Controller(store, migrate_keys=False)
    win = PetWindow(c)
    qtbot.addWidget(win)
    win.setAttribute(Qt.WA_DontShowOnScreen)
    manager = win.multipet
    try:
        win.move(20000, 20000)
        win.sprite.press = object()
        manager.relocate_all()
        assert manager._relocate.isActive() and win.x() == 20000
        win.sprite.press = None
        manager.relocate_all()
        assert win.x() != 20000
        moved = []
        monkeypatch.setattr(win, "clamp", lambda: moved.append(True))
        manager.relocate_all()
        assert not moved
    finally:
        win.closing = True
        manager.close_all()
        win.sprite.release()
        c.diagnostics.close()


def test_probe_distinguishes_long_wait_from_cpu_time(monkeypatch):
    now = iter([0.0, 1.0, 1.6])
    cpu = iter([0.125, 0.140])
    clocks = SimpleNamespace(
        time=lambda: 0, perf_counter=lambda: next(now), thread_time=lambda: next(cpu)
    )
    monkeypatch.setattr(checks, "time", clocks)
    probe = checks.StallProbe(0)
    probe.pulse()
    probe.pulse()
    assert list(probe.delays) == [{"end_s": 1.6, "interval_ms": 600, "ui_cpu_ms": 15.0}]

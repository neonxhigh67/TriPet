"""Isolated desktop and provider transitions. No workstation settings are changed."""

import ctypes
import sys
import time
from ctypes import wintypes
from datetime import date, timedelta
from email.utils import formatdate
from types import SimpleNamespace

import httpx
import psutil
import pytest
from PySide6.QtCore import QRect
from PySide6.QtWidgets import QWidget

from tripet.core.controller import Controller
from tripet.core.models import Snapshot, WindowBucket
from tripet.providers.quota import (
    Antigravity,
    Codex,
    DeepSeek,
    UnsupportedCLI,
    diagnostic,
    error_code,
    retry_delay,
)
from tripet.storage import Store
from tripet.system.desktop import bounded_position
from tripet.system.power import PowerMonitor
from tripet.system.process_runner import run


@pytest.mark.parametrize("scale", [1, 1.25, 1.5, 1.75, 2])
def test_mixed_dpi_gaps(scale):
    main = QRect(0, 0, 1536, 824)
    left = QRect(-2560, -90, round(1920 / scale), round(1080 / scale))
    # A drag to the right of the secondary leaves the center in a Qt coordinate gap.
    r = QRect(left.right() - 40, 20, 200, 140)
    assert bounded_position(r, [main, left]) == (left.right() - 199, 20)
    assert bounded_position(r, [main]) == (0, 20)
    assert bounded_position(r, [QRect()]) is None
    assert bounded_position(QRect(1900, 1000, 200, 140), [main]) == (1336, 684)


def test_native_display_and_explorer_bursts(qtbot):
    w = QWidget()
    qtbot.addWidget(w)
    w.closing = False
    events = []
    w.multipet = SimpleNamespace(schedule_relocation=lambda: events.append("bounds"))
    w.tray = SimpleNamespace(
        isVisible=lambda: True,
        isSystemTrayAvailable=lambda: False,
        show=lambda: events.append("show"),
        hide=lambda: events.append("hide"),
    )
    changes = []
    m = PowerMonitor(w, lambda *args: changes.append(args))
    m.trace(time.perf_counter())

    def send(code, arg=0):
        msg = wintypes.MSG()
        msg.hWnd, msg.message, msg.wParam = w.winId(), code, arg
        m.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(msg))

    try:
        for _ in range(20):
            send(0x007E)
            send(0x02E0)
            send(0x001A, 47)
        qtbot.waitUntil(lambda: events == ["bounds"])
        assert 0 <= m.events[0]["thread_ms"] and 0 <= m.events[0]["dispatch_ms"]
        send(0x02B1, 7)
        send(0x0218, 4)
        qtbot.waitUntil(lambda: changes == [(True, "suspended")])
        send(0x0218, 18)
        qtbot.waitUntil(lambda: changes[-1] == (True, "locked"))
        send(0x02B1, 8)
        qtbot.waitUntil(lambda: changes[-1] == (False, ""))
        assert m.taskbar_created
        send(m.taskbar_created)
        send(m.taskbar_created)
        m._restore_tray()
        assert m._shell_timer.isActive() and events == ["bounds"]
        w.tray.isSystemTrayAvailable = lambda: True
        m._shell_timer.start(1)
        qtbot.waitUntil(lambda: events == ["bounds", "hide", "show"])
        send(m.taskbar_created)
    finally:
        m.close()
    assert not m._shell_timer.isActive()


@pytest.fixture
def controller(tmp_path, qapp):
    c = Controller(Store(tmp_path), migrate_keys=False)
    try:
        yield c
    finally:
        c.pause(True)
        c.pool.waitForDone()
        c.diagnostics.close()


def quota(now):
    return Snapshot([WindowBucket("Codex", "5h", 54, reset=now + 120)], timestamp=now, account="test")


@pytest.mark.parametrize("elapsed,shift", [(7200, 0), (2, -3600), (2, 3600)])
def test_wake_or_clock_jump(controller, elapsed, shift):
    c = controller
    wall, mono = time.time(), time.monotonic()
    c._clock = (wall - elapsed - shift, mono - elapsed)
    c._local_day -= timedelta(days=1)
    old = quota(wall - elapsed - shift)
    c.publish("Codex", old)
    assert c.burn.windows
    c.query_started["Codex"] = mono - 1
    c._check_clock(wall, mono)
    assert c._local_day == date.today()
    assert not c.burn.windows
    assert c.connection_state("Codex") == "stale"
    assert not c.accept_local(quota(wall + 40))
    c.receive("Codex", old)
    assert "Codex" in c.pending
    c.receive("Codex", quota(wall))
    assert c.connection_state("Codex") == "ok" and c.burn.windows


def test_zone_change_refreshes_local_day_without_resetting_quota(controller):
    c = controller
    wall, mono = c._clock
    c.publish("Codex", quota(wall))
    c._utc_offset = timedelta(hours=25)
    c._check_clock(wall + 1, mono + 1)
    assert c._utc_offset != timedelta(hours=25)
    assert c.due["usage"] == 0 and c.burn.windows


def test_reset_boundary_does_not_bypass_backoff(controller):
    c = controller
    wall, mono = time.time(), time.monotonic()
    c.publish("Codex", quota(wall - 130))
    c.fail["Codex"], c.due["Codex"] = 2, mono + 50
    c._check_clock(wall, mono)
    assert c.due["Codex"] == mono + 50
    assert not c.burn.windows


def status_error(status, after):
    request = httpx.Request("GET", "https://example.invalid/private")
    response = httpx.Response(status, headers={"Retry-After": after}, request=request)
    return httpx.HTTPStatusError("redacted", request=request, response=response)


def test_provider_throttle_and_recovery(controller, monkeypatch):
    c = controller
    key = "Antigravity"
    submitted = []
    monkeypatch.setattr(c, "submit", lambda name, fn: submitted.append(name))
    for error, seconds in [
        (httpx.ConnectError("private"), 30),
        (httpx.ProxyError("private"), 60),
        (httpx.ReadTimeout("private"), 120),
        (status_error(429, "400"), 400),
        (status_error(503, "bogus"), 480),
        (status_error(502, "xyz"), 900),
    ]:
        c.receive(key, error)
        assert seconds - 2 <= c.retry_eta(key) <= seconds
        assert "private" not in c.errors[key]
        c.refresh_quotas(only=key)
        assert not submitted
    c.due[key] = 0
    c.refresh_quotas(only=key)
    assert submitted == [key]
    c.receive(key, Snapshot([WindowBucket("Gemini", "5h", 78)], account="test"))
    assert c.connection_state(key) == "ok" and not c.retry_eta(key)
    assert 170 < retry_delay(status_error(429, formatdate(time.time() + 180, usegmt=True)), 1) <= 180
    assert retry_delay(status_error(503, "9999999"), 1) == 3600
    assert "PATH" in diagnostic(key, FileNotFoundError())
    assert error_code(UnsupportedCLI()) == "cli_version"


def test_partial_response_and_invalid_fields():
    rows = [
        None,
        {"currency": "CNY"},
        {
            "currency": "USD",
            "total_balance": "1.5",
            "topped_up_balance": "1.0",
            "granted_balance": "0.5",
        },
    ]
    assert DeepSeek.parse({"balance_infos": rows}).balances[0].currency == "USD"
    with pytest.raises(TypeError):
        DeepSeek.parse({"balance_infos": rows, "is_available": "false"})
    with pytest.raises(ValueError):
        DeepSeek.parse({"balance_infos": rows[:2]})
    buckets = [None, {"remaining_fraction": 0.5, "reset_time": 10**1000}]
    groups = [None, {"buckets": buckets}]
    snap = Antigravity.parse({"command": {"data": {"groups": groups}}})
    assert snap.windows[0].reset is None and snap.windows[0].percent == 50
    data = {"primary": [], "secondary": {"usedPercent": 32, "windowDurationMins": {}}}
    assert Codex.parse({"rateLimits": data}).windows[0].percent == 68


def test_timeout_reaps_child_tree(tmp_path):
    path = tmp_path / "owned.txt"
    script = """
import subprocess, sys, time
from pathlib import Path
p = subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(12)'])
Path(sys.argv[1]).write_text(str(p.pid))
time.sleep(12)
"""
    with pytest.raises(TimeoutError):
        run([sys._base_executable, "-c", script, str(path)], timeout=2)
    pid = int(path.read_text())
    if psutil.pid_exists(pid):
        try:
            psutil.Process(pid).wait(timeout=2)
        except psutil.NoSuchProcess:
            pass

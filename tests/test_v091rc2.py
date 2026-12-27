import sys
import time
from concurrent.futures import CancelledError, ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import pytest

from tripet.core import controller
from tripet.core.models import Snapshot, WindowBucket
from tripet.storage import Store
from tripet.system import process_runner
from tripet.system.process_runner import CliRequest


@pytest.fixture
def resumed(qapp, tmp_path, monkeypatch):
    c = controller.Controller(Store(tmp_path), migrate_keys=False)
    t = SimpleNamespace(now=500, jobs=[])
    monkeypatch.setattr(controller, "time", SimpleNamespace(monotonic=lambda: t.now, time=time.time))
    monkeypatch.setattr(c.pool, "start", lambda worker: t.jobs.append(worker.key))
    # The controller has already connected its resume timer to watcher.start.
    # Keep real timer teardown, but never enumerate the user's log directories.
    monkeypatch.setattr(c.watcher, "_candidate_paths", set)
    c.timer.start(60000)
    try:
        yield c, t
    finally:
        c.pause(True)
        assert not c.timer.isActive() and not c._restart_watch.isActive()
        assert not c.watcher.active
        c.diagnostics.close()
        c.deleteLater()


def test_fullscreen_debounce_covers_watcher_and_queue(resumed):
    c, t = resumed
    for seconds in (1.2, 6, 1.2):
        c.pause(True, fullscreen=True)
        c.pause(False)
        c.track("Codex", "logs", True)
        t.now += seconds
        c.poll()
        assert not set(t.jobs).intersection(controller.CLI_PEERS)
    t.now += 9
    c.poll()
    first = next(k for k in t.jobs if k in controller.CLI_PEERS)
    token = c._cli_requests[first]
    c.pause(True, fullscreen=True)
    assert token.cancelled and not c._waiting_cli
    c.receive(first, TimeoutError())
    assert first not in c.errors and first not in c.busy
    c.pause(False)
    t.now += 9
    c.poll()
    assert len([k for k in t.jobs if k in controller.CLI_PEERS]) == 2


def test_fullscreen_failure_then_success_same_controller(resumed):
    c, t = resumed
    c.pause(True, fullscreen=True)
    c.pause(False)
    t.now += 9
    c.refresh_quotas(only="Codex")
    c._cli_requests["Codex"].phase = "account/rateLimits/read"
    c.receive("Codex", TimeoutError())
    assert c.fail["Codex"] == 1
    assert c.diagnostics.provider_events[-1]["phase"] == "account/rateLimits/read"
    assert c.due["Codex"] == t.now + controller.RESUME_RETRY_SECONDS
    t.now += controller.RESUME_RETRY_SECONDS
    c.refresh_quotas(only="Codex")
    assert t.jobs.count("Codex") == 2
    c.receive("Codex", Snapshot([WindowBucket("Codex", "5h", 44)], account="test"))
    assert "Codex" not in c.errors and c.fail["Codex"] == 0
    assert c.diagnostics.provider_stats["Codex"]["last_recovery_s"] >= 0


def test_fullscreen_does_not_bypass_existing_backoff(resumed):
    c, t = resumed
    c.receive("Codex", TimeoutError())
    deadline = c.due["Codex"]
    c.pause(True, fullscreen=True)
    c.pause(False)
    t.now += 10
    c.refresh_quotas(only="Codex")
    assert "Codex" not in t.jobs and c.due["Codex"] == deadline


def test_cli_job_interrupt_and_worker_reuse(qapp):
    import gc

    from PySide6.QtCore import QEvent

    # Previous window tests leave cyclic Python wrappers and queued Qt deletes.
    # Finish them on the GUI thread before the executor can trigger collection.
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    gc.collect()
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    ready = Event()

    def wait(proc):
        ready.set()
        return proc.stdout.readline()

    req = CliRequest(
        lambda: process_runner.run([sys.executable, "-c", "import time;time.sleep(30)"], wait)
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        fut = pool.submit(req)
        assert ready.wait(5)
        req.cancel()
        with pytest.raises(CancelledError):
            fut.result(timeout=4)
        assert (
            pool.submit(process_runner.run, [sys.executable, "-c", "print(42)"])
            .result(timeout=5)
            .strip()
            == b"42"
        )


def test_heavy_windows_reopen_after_deferred_release(qtbot, tmp_path, monkeypatch):
    from tripet.ui import panel
    from tripet.ui.window import PetWindow

    releases = []
    monkeypatch.setattr(panel.memory, "release_working_set", lambda: releases.append(1))
    store = Store(tmp_path)
    store.set("local_packs", False)
    c = controller.Controller(store, migrate_keys=False)
    win = PetWindow(c)
    qtbot.addWidget(win)
    win.show()
    center = win.task_center
    qtbot.addWidget(center)
    for _ in range(2):
        win.show_panel(3)
        assert win.panel.isVisible()
        win.panel.hide()
        win.panel._release_surface()
        center.open_center()
        assert center.isVisible()
        center.hide()
        center._release_surface()
    assert not releases
    win.panel._trim_if_quiet()
    win.panel._trim_if_quiet()
    assert releases == [1]
    win.show_panel(5)
    win.panel.chat.entry.setPlainText("draft")
    win.panel.hide()
    win.panel._release_surface()
    win.show_panel(5)
    assert win.panel.chat.entry.toPlainText() == "draft"
    win.panel.hide()
    c.diagnostics.close()


def test_no_fullscreen_report_requires_consistent_evidence():
    from scripts.report import validate_fullscreen

    policy = {"fullscreen_yield": False}
    beat = dict(policy, heartbeat=True)
    validate_fullscreen({}, [{}])
    validate_fullscreen(policy, [policy, beat])
    for bad in (
        [{}],
        [policy, {"heartbeat": True}],
        [policy, beat, {"animation_event": {"reason": "fullscreen"}}],
    ):
        with pytest.raises(ValueError):
            validate_fullscreen(policy, bad)

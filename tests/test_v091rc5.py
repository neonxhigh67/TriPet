"""v0.9.1 RC5 regressions: CPU/paint-gap fixes, stepped startup check, and AGY transient auth."""

import json
import time

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage

from tripet.core import checks
from tripet.core.checks import StallProbe
from tripet.core.controller import Controller
from tripet.core.models import Task
from tripet.pet.character import ASSETS
from tripet.pet.frame_cache import ROTATION_FILE_LIMIT, RotationCache
from tripet.pet.local_packs import BUNDLED_STARCAT, STARCAT, find_pack
from tripet.providers import quota
from tripet.providers.quota import Antigravity
from tripet.providers.quota.identity import AuthIssue
from tripet.storage import Store
from tripet.system.process_runner import CliExitError
from tripet.ui.window import PetWindow


def _login_bytes(who: str) -> bytes:
    return f"Signed in as {who}@example.test (Google OAuth).\n".encode()


def _usage_bytes(pct: float = 0.75) -> bytes:
    bucket = {"window": "5h", "remaining_fraction": pct}
    return json.dumps({"command": {"data": {"groups": [{"buckets": [bucket]}]}}}).encode()


def test_agy_after_timeout_is_transient_not_account_changed(monkeypatch, tmp_path):
    """Timeout during post-usage identity check must raise TimeoutError, never account_changed."""
    binary = tmp_path / "agy.exe"
    binary.touch()
    status_calls = 0

    def fake_run(argv, **kwargs):
        nonlocal status_calls
        assert 0 < kwargs["timeout"] <= 20
        if argv[1:] == ["login", "--status"]:
            status_calls += 1
            if status_calls == 1:
                return _login_bytes("user1")
            raise TimeoutError("查询超时")
        assert argv[1:] == ["usage", "--json"]
        return _usage_bytes(0.8)

    monkeypatch.setattr(quota, "resolve", lambda tool: [str(binary)])
    monkeypatch.setattr(quota, "run", fake_run)
    with pytest.raises(TimeoutError):
        Antigravity().fetch()
    assert status_calls == 2


def test_agy_ambiguous_cli_exit_is_transient_while_explicit_signed_out_raises(monkeypatch, tmp_path):
    """Non-zero exit without signed-out text retries once and raises CliExitError, not AuthIssue."""
    binary = tmp_path / "agy.exe"
    binary.touch()
    monkeypatch.setattr(quota.time, "sleep", lambda _: None)
    monkeypatch.setattr(quota, "resolve", lambda tool: [str(binary)])

    # 1) Transient exit code 1 with generic error -> retries once and recovers!
    calls = []

    def recover_run(argv, **kwargs):
        calls.append(argv[1:])
        if argv[1:] == ["login", "--status"] and len(calls) == 1:
            raise CliExitError(1, b"temporary ipc lock busy\n")
        if argv[1:] == ["login", "--status"]:
            return _login_bytes("user1")
        return _usage_bytes(0.65)

    monkeypatch.setattr(quota, "run", recover_run)
    snap = Antigravity().fetch()
    assert snap.windows[0].percent == pytest.approx(65.0)
    assert calls == [["login", "--status"], ["login", "--status"], ["usage", "--json"], ["login", "--status"]]

    # 2) Repeated ambiguous exit code 1 -> raises CliExitError (cli_exit), NOT AuthIssue("signed_out").
    calls.clear()

    def ambiguous_fail(argv, **kwargs):
        calls.append(argv[1:])
        raise CliExitError(1, b"connection reset by peer\n")

    monkeypatch.setattr(quota, "run", ambiguous_fail)
    with pytest.raises(CliExitError) as err:
        Antigravity().fetch()
    assert quota.error_code(err.value) == "cli_exit"
    assert calls == [["login", "--status"], ["login", "--status"]]

    # 3) Explicit signed-out message on exit code 1 -> immediately raises AuthIssue("signed_out").
    calls.clear()

    def explicit_signed_out(argv, **kwargs):
        calls.append(argv[1:])
        raise CliExitError(1, b"Error: Not signed in. Run agy login.\n")

    monkeypatch.setattr(quota, "run", explicit_signed_out)
    with pytest.raises(AuthIssue) as issue:
        Antigravity().fetch()
    assert issue.value.code == "signed_out"
    assert calls == [["login", "--status"]]


def test_agy_after_unparseable_identity_fails_closed_without_account_changed(monkeypatch, tmp_path):
    """Unparseable post-usage status must fail closed without misclassifying as account_changed."""
    binary = tmp_path / "agy.exe"
    binary.touch()
    status_calls = 0

    def fake_run(argv, **kwargs):
        nonlocal status_calls
        if argv[1:] == ["login", "--status"]:
            status_calls += 1
            return _login_bytes("user1") if status_calls == 1 else b"warning: transient\n"
        return _usage_bytes(0.5)

    monkeypatch.setattr(quota, "resolve", lambda tool: [str(binary)])
    monkeypatch.setattr(quota, "run", fake_run)
    with pytest.raises(ChildProcessError) as exc:
        Antigravity().fetch()
    assert not isinstance(exc.value, AuthIssue)
    assert quota.error_code(exc.value) == "cli_exit"


def test_secondary_early_coarse_wake_does_not_sleep_extra_166ms(qtbot, tmp_path):
    """When CoarseTimer wakes slightly before player.due, Sprite must wait only remaining ms."""
    store = Store(tmp_path)
    store.set("local_packs", False)
    c = Controller(store, migrate_keys=False)
    win = PetWindow(c)
    win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    qtbot.addWidget(win)
    win.sprite.idle_throttle = True
    pack = find_pack(STARCAT, BUNDLED_STARCAT)
    win.sprite.load(pack)
    win.show()
    # Simulate waking 10 ms before next frame is due (changed=False).
    win.sprite.player.prev_frame = None
    win.sprite.player.due = time.perf_counter() + 0.010
    win.sprite._force_paint = False
    win.sprite.tick()
    assert win.sprite.timer.isSingleShot()
    assert 4 <= win.sprite.timer.interval() <= 25
    win.closing = True
    win.sprite.release()
    c.diagnostics.close()


def test_bubble_skips_redundant_layout_when_task_signature_unchanged(qtbot, tmp_path, monkeypatch):
    """Repeated controller.changed emits with identical task text must not re-measure Bubble."""
    store = Store(tmp_path)
    store.set("local_packs", False)
    c = Controller(store, migrate_keys=False)
    win = PetWindow(c)
    win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    win.bubble.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    qtbot.addWidget(win)
    win.show()
    measures = []
    orig = win.bubble._measure
    monkeypatch.setattr(win.bubble, "_measure", lambda: (measures.append(1), orig()))

    c.tasks = [Task("s1", "Work", "", "working", "t1", time.time())]
    c.changed.emit()
    first = len(measures)
    assert first >= 1
    # Same task with refreshed stamp must not re-run _measure().
    c.tasks = [Task("s1", "Work", "", "working", "t1", time.time() + 2)]
    c.changed.emit()
    assert len(measures) == first
    win.closing = True
    win.sprite.release()
    c.diagnostics.close()


def test_rotation_cache_unbuffered_and_ready_fastpath(qapp):
    assert ROTATION_FILE_LIMIT >= 192 * 1024 * 1024
    store = RotationCache()
    img = QImage(str(ASSETS / "sample.png")).convertToFormat(QImage.Format_ARGB32_Premultiplied)
    store.append("k", 0, img, 0.04)
    assert store.ready("k", 1)
    assert ("k", 1) in store._ready
    frame, delay = store.read("k", 0, 1)
    assert frame == img and delay == 0.04
    store.close()
    assert not store._ready


def test_stall_probe_separates_150ms_and_300ms_samples():
    probe = StallProbe(1.0)
    probe.last = 2.0
    probe.sample(2.10)
    assert not probe.samples and not probe.mid_samples
    probe.sample(2.20)
    assert not probe.samples and len(probe.mid_samples) == 1
    assert probe.mid_samples[0]["pulse_age_ms"] == 200
    probe.sample(2.40)
    assert len(probe.samples) == 1 and probe.samples[0]["pulse_age_ms"] == 400


def test_stepped_soak_exercise_does_not_starve_event_loop(qtbot, tmp_path, monkeypatch):
    """Startup exercise() must yield between steps and emit phase timings cleanly."""
    store = Store(tmp_path)
    store.set("local_packs", False)
    c = Controller(store, migrate_keys=False)
    monkeypatch.setattr(c, "start", lambda: None)
    win = PetWindow(c)
    qtbot.addWidget(win)
    monkeypatch.setenv("TRIPET_MULTIPET_MODE", "single")
    monkeypatch.delenv("TRIPET_CHECK_CENTER", raising=False)
    monkeypatch.delenv("TRIPET_IDLE_ROTATION", raising=False)

    # Track that a 200ms timer fires while stepped exercise runs.
    ticks = []
    from PySide6.QtCore import QTimer

    t = QTimer(win)
    t.timeout.connect(lambda: ticks.append(time.monotonic()))
    t.start(200)

    checks.soak(win, 5, "a" * 32)
    diag = tmp_path / "diagnostics.jsonl"
    qtbot.waitUntil(
        lambda: diag.exists() and "exercise_phases_ms" in diag.read_text(encoding="utf8"),
        timeout=15000,
    )
    t.stop()
    win.heartbeat.stop()
    win.closing = True
    win.sprite.release()
    c.diagnostics.close()
    rows = [json.loads(line) for line in diag.read_text(encoding="utf8").splitlines() if line.strip()]
    summary = next(r for r in rows if "exercise_phases_ms" in r)
    assert {"characters", "pages", "settings", "capsule"} <= summary["exercise_phases_ms"].keys()
    assert len(ticks) >= 3


def test_primary_idle_loop_reused_across_random_clip_without_redecode(qapp):
    """Returning from a random idle clip must reuse the completed primary idle RAM loop."""
    from PySide6.QtCore import QSize

    from tripet.pet.player import Player

    pack = find_pack(STARCAT, BUNDLED_STARCAT)
    p = Player(pack, QSize(175, 175))
    idle_cache = p.cache
    assert idle_cache.loop is not None
    for _ in range(idle_cache.count - 1):
        idle_cache.advance()
    assert len(idle_cache.loop) == idle_cache.count
    other = next(k for k in pack.clips if k != "idle")
    p.start(other)
    assert p._idle_cache is idle_cache and p.warm_bytes > 0
    p.start("idle")
    assert p.cache is idle_cache and p._idle_cache is None
    p.close()
    assert p._idle_cache is None

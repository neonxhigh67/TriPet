import json
from types import SimpleNamespace

import pytest
from PySide6.QtGui import QImage

from tripet.pet.frame_cache import RotationCache
from tripet.providers import quota
from tripet.system.process_runner import CliExitError


def test_ready_cache_invalidated_on_growth(qapp):
    frame = QImage(4, 4, QImage.Format_ARGB32_Premultiplied)
    frame.fill(0)
    cache = RotationCache()
    cache.append("k", 0, frame, 0.04)
    assert cache.ready("k", 1)
    cache.append("k", 2, frame, 0.04)
    assert not cache.ready("k", 1) and not cache.ready("k", 3)
    cache.append("k", 1, frame, 0.04)
    assert cache.ready("k", 3)
    cache.close()


@pytest.mark.parametrize("delay", [0.001, 4.0, 8.0])
def test_status_retries_share_one_deadline(tmp_path, monkeypatch, delay):
    binary = tmp_path / "agy.exe"
    binary.touch()
    elapsed = 0.0
    calls = []

    def wait(seconds):
        nonlocal elapsed
        elapsed += seconds

    def run(argv, timeout, **kwargs):
        assert 0 < timeout <= 20 - elapsed
        calls.append(argv[1])
        if len(calls) == 1:
            wait(3)
            return b"Signed in as test@example.test (Google OAuth)."
        if len(calls) == 2:
            wait(17 - delay)
            return json.dumps(
                {"command": {"data": {"groups": [{"buckets": [{"remaining_fraction": 0.8}]}]}}}
            ).encode()
        if len(calls) == 3 and delay > 2:
            wait(1)
            raise CliExitError(1, b"temporary error")
        wait(timeout)
        raise TimeoutError

    monkeypatch.setattr(quota, "time", SimpleNamespace(monotonic=lambda: elapsed, sleep=wait))
    monkeypatch.setattr(quota, "resolve", lambda _: [str(binary)])
    monkeypatch.setattr(quota, "run", run)
    with pytest.raises(TimeoutError):
        quota.Antigravity().fetch()
    assert elapsed == pytest.approx(20)
    assert len(calls) == (4 if delay > 2 else 3)


def test_old_screen_worker_cannot_undo_drag_or_newer_correction(tmp_path):
    from tripet.storage import Store

    store = Store(tmp_path)
    cat = "multipet/pos/Gemini"
    whale = "multipet/pos/DeepSeek"
    old = store.position_batch({cat: [1, 2], whale: [3, 4]})
    new = store.position_batch({whale: [5, 6]})
    store.set(cat, [7, 8])
    new()
    old()
    assert store.get(cat) == [7, 8]
    assert store.get(whale) == [5, 6]


def test_screen_storm_coalesces_and_uses_worker(qtbot, tmp_path, monkeypatch):
    import threading

    from PySide6.QtCore import Qt

    from tripet.core.controller import Controller
    from tripet.storage import Store
    from tripet.ui.window import PetWindow

    store = Store(tmp_path)
    store.set("local_packs", False)
    c = Controller(store, migrate_keys=False)
    win = PetWindow(c)
    qtbot.addWidget(win)
    win.setAttribute(Qt.WA_DontShowOnScreen)
    manager = win.multipet
    manager.set_mode("triple")
    children = [manager.summon(role) for role in ("Gemini", "DeepSeek")]
    threads = []
    original = store.position_batch

    def batch(positions):
        persist = original(positions)

        def save():
            persist()
            threads.append((threading.get_ident(), len(positions)))

        return save

    monkeypatch.setattr(store, "position_batch", batch)
    try:
        for child in children:
            child.move(20000, 20000)
        for _ in range(15):
            manager._on_screen_change()
        assert not threads and manager._relocate.isActive()
        qtbot.waitUntil(lambda: bool(threads), timeout=3500)
        assert len(threads) == 1 and threads[0][0] != threading.get_ident() and threads[0][1] == 2
        manager.relocate_all()
        c.pool.waitForDone()
        assert len(threads) == 1
    finally:
        win.closing = True
        manager.close_all()
        win.sprite.release()
        c.diagnostics.close()


def test_late_stall_visible_after_early_burst():
    from tripet.core.checks import StallProbe

    probe = StallProbe(0)
    for i in range(200):
        probe.last = i
        probe.sample(i + 0.5)
    assert len(probe.samples) == 64
    assert probe.samples[0]["at_s"] == 0.5 and probe.samples[-1]["at_s"] == 199.5


def test_settings_session_thread_isolation_and_durability(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    from tripet.storage import Store

    store = Store(tmp_path)
    with store.settings_session(), ThreadPoolExecutor(1) as pool:
        store.set("k", 1)
        assert pool.submit(store.get, "k").result() == 1
        pool.submit(store.set, "k", 2).result()
        assert store.get("k") == 2
        with pytest.raises(TypeError):
            store.set_many({"k": 3, "bad": object()})
        assert store.get("k") == 2
    assert Store(tmp_path).get("k") == 2


def test_only_explicit_complete_one_hour_runs_use_the_one_hour_report():
    from scripts.report import report_kind

    assert report_kind({"target_duration": 3600}, 3599.99) == "preflight"
    assert report_kind({"target_duration": 3600}, 3600) == "1h-test"
    assert report_kind({"target_duration": 3600}, 3610) == "1h-test"
    assert report_kind({"target_duration": 180}, 190) == "preflight"
    assert report_kind({"target_duration": 7200}, 3610) == "preflight"
    assert report_kind({"target_duration": 7200}, 7200) == "test"


def test_reject_incomplete_replay():
    from scripts.report import validate_workload

    header = {"working_150": True, "target_duration": 20}
    beat = {
        "heartbeat": True,
        "working_s": 20,
        "elapsed": 25,
        "active": ["Codex"],
        "animation": True,
        "replay_working": True,
        "targets_match": True,
        "clip_counts": [25, 48, 106],
        "dprs": [1.5] * 3,
        "pet_count": 3,
        "secondary_roles": ["Gemini", "DeepSeek"],
        "secondary_timers": 2,
        "paint_counts": [480, 120, 120],
    }
    end = {"paint_gaps": {k: {"bad_work": 0, "bad_scale": 0} for k in "abc"}}
    validate_workload(header, [header, beat, end])
    bundled = header | {"bundled_packs": True}
    packs = {name: [name, "bundled", "2.0.0", 24, 0] for name in ("GPT", "Gemini", "DeepSeek")}
    verified = beat | {"clip_counts": [24] * 3, "packs": packs}
    validate_workload(bundled, [bundled, verified, end])
    for field, bad in enumerate(["DeepSeek", "local", "1.0.0", 12, 1]):
        wrong = list(packs["GPT"])
        wrong[field] = bad
        with pytest.raises(ValueError):
            validate_workload(bundled, [bundled, verified | {"packs": packs | {"GPT": wrong}}, end])
    with pytest.raises(ValueError):
        validate_workload(header, [bundled, verified, end])
    with pytest.raises(ValueError):
        validate_workload(bundled, [bundled, beat, end])
    for overrides in (
        {"working_s": 19},
        {"replay_working": False},
        {"dprs": [1, 1.5, 1.5]},
        {"paint_counts": [480, 0, 120]},
        {"targets_match": False},
    ):
        with pytest.raises(ValueError):
            validate_workload(header, [header, beat | overrides, end])
    end["paint_gaps"]["b"]["bad_scale"] = 1
    with pytest.raises(ValueError):
        validate_workload(header, [header, beat, end])


def test_task_center_reuses_ui_connection(tmp_path, monkeypatch):
    from tripet.core.tasks import TaskHistoryStore
    from tripet.storage import Store

    store = Store(tmp_path)
    history = TaskHistoryStore(store)
    with store.settings_session():
        monkeypatch.setattr(store, "connect", lambda: pytest.fail("Unexpected connection"))
        assert history.unread_count() == 0
        assert not history.history()

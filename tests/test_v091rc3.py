import time
from types import SimpleNamespace

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QWidget

from scripts.report import paint_details
from tripet.core import checks
from tripet.core.controller import Controller
from tripet.core.models import Task
from tripet.storage import Store
from tripet.system import memory
from tripet.ui.window import PetWindow


def test_windows_heap_compaction_is_reachable_and_independent(monkeypatch):
    calls = []

    def compact(handle, mode, arg, size):
        calls.append((handle, mode, list(arg._obj), size))
        return 1

    kernel = SimpleNamespace(HeapSetInformation=compact)
    monkeypatch.setattr(memory.ctypes, "windll", SimpleNamespace(kernel32=kernel))
    assert memory.compact_heaps()
    assert calls == [(None, 3, [1, 0], 8)]
    assert not memory.release_working_set()


def test_paint_probe_keeps_bounded_timestamps(qtbot, monkeypatch):
    sprite = QWidget()
    qtbot.addWidget(sprite)
    now = 100.0
    monkeypatch.setattr(checks, "time", SimpleNamespace(perf_counter=lambda: now))
    probe = checks.PaintGaps(sprite, now, lambda: {"center": True})
    event = QEvent(QEvent.Type.Paint)
    probe.eventFilter(sprite, event)
    for gap in [42, 250, 1010] + [500] * 130:
        now += gap / 1000
        probe.eventFilter(sprite, event)
    stats = probe.summary()
    assert stats["slow"][1] == {"end_s": 1.302, "gap_ms": 1010, "center": True}
    assert stats["intervals"] == 133 and stats["over_499_ms"] == 131
    assert len(stats["slow"]) == 128 and stats["omitted"] == 4
    lines = paint_details([{"paint_gaps": {"primary": stats}}])
    assert any("1.302s / 1010ms" in line for line in lines)
    assert paint_details([{}]) == []


def test_progressive_task_cards_retarget_and_release(qtbot, tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.set("local_packs", False)
    c = Controller(store, migrate_keys=False)
    w = PetWindow(c)
    tc = w.task_center
    for obj in (w, tc):
        obj.setAttribute(Qt.WA_DontShowOnScreen)
        qtbot.addWidget(obj)
    c.task_history.record_codex_tasks(
        [Task(str(i), "done", "", "done", "turn", time.time() - i) for i in range(120)]
    )
    tc.prepare_native(offscreen=True)
    hwnd = int(tc.winId())
    assert not tc.isVisible() and not tc._records
    tc.open_center()
    qtbot.waitUntil(lambda: not tc._card_timer.isActive() and len(tc._cards) >= 3)
    bar = tc.scroll.verticalScrollBar()
    bar.setValue(6000)
    assert tc._card_timer.isActive()
    bar.setValue(2400)
    qtbot.waitUntil(lambda: not tc._card_timer.isActive())
    assert set(tc._cards) <= {r.task_key for r in tc._records[17:26]}
    tc.set_platform("Antigravity")
    qtbot.waitUntil(lambda: not tc._cards and not tc._card_timer.isActive())
    tc.set_platform("all")
    tc.hide()
    assert not tc._cards and not tc._card_timer.isActive()
    tc._release_surface()
    assert int(tc.winId()) == hwnd
    c.diagnostics.close()

"""Regression checks for v0.7.2 idle CPU/memory optimizations and sleep-aware monitoring."""

import json
import os
import runpy
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QImage

from tripet.core import controller
from tripet.pet.character import ASSETS
from tripet.pet.frame_cache import FrameCache
from tripet.pet.local_packs import BUNDLED_STARCAT, STARCAT, Clip, find_pack
from tripet.pet.player import Player, Sequence
from tripet.providers.activity.external import ExternalActivity
from tripet.storage import Store
from tripet.storage.usage import UsageIndex
from tripet.ui import icons
from tripet.ui.window import PetWindow


def test_usage_dirty_gating_and_agy_project_cache(qapp, tmp_path, monkeypatch):
    store = Store(tmp_path / "db")
    agy_home = tmp_path / "agy"
    agy_home.mkdir()
    db_path = agy_home / "conversation_summaries.db"
    with sqlite3.connect(db_path) as db:
        db.execute(
            "CREATE TABLE conversation_summaries(conversation_id TEXT, workspace_uris TEXT, parent_conversation_id TEXT)"
        )
        db.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?, ?)",
            ("c1", json.dumps(["file:///D:/sample-project"]), None),
        )
    idx = UsageIndex(store, tmp_path / "codex", [agy_home])
    first = idx.agy_projects(agy_home)
    assert first["c1"].lower().endswith("sample-project")
    # Cached dict should be reused when db mtime/size is unchanged.
    second = idx.agy_projects(agy_home)
    assert second is first

    c = controller.Controller(store)
    now = [1000.0]
    submitted = []
    monkeypatch.setattr(controller, "time", SimpleNamespace(monotonic=lambda: now[0], time=time.time))
    monkeypatch.setattr(c, "submit", lambda key, fn: submitted.append(key))

    # First forced poll scans usage and schedules long idle fallback.
    c.poll(force=True)
    assert submitted.count("usage") == 1
    assert c.due["usage"] == 1000.0 + controller.USAGE_IDLE_FALLBACK

    # Completely idle polls for 5 minutes must NOT rescan usage.
    for _ in range(10):
        now[0] += 30.0
        c.poll()
    assert submitted.count("usage") == 1

    # Filesystem dirty signal schedules a debounced usage scan.
    c.on_fs_dirty("tasks")
    assert c._usage_dirty is True
    assert c.due["usage"] == now[0] + controller.USAGE_DIRTY_DEBOUNCE
    now[0] += controller.USAGE_DIRTY_DEBOUNCE
    c.poll()
    assert submitted.count("usage") == 2
    assert c._usage_dirty is False
    c.diagnostics.close()


def test_external_hot_cold_and_dirty_refresh(tmp_path):
    agy = tmp_path / "agy"
    cold = agy / "brain" / "old-conv" / ".system_generated" / "logs" / "transcript.jsonl"
    hot = agy / "brain" / "new-conv" / ".system_generated" / "logs" / "transcript.jsonl"
    cold.parent.mkdir(parents=True)
    hot.parent.mkdir(parents=True)
    old_ts = time.time() - 7200
    cold.write_text(
        json.dumps({"created_at": datetime.fromtimestamp(old_ts, UTC).isoformat(), "type": "USER_INPUT"})
        + "\n",
        encoding="utf8",
    )
    os.utime(cold, (old_ts, old_ts))
    now_iso = datetime.now(UTC).isoformat()
    hot.write_text(json.dumps({"created_at": now_iso, "type": "USER_INPUT"}) + "\n", encoding="utf8")

    ext = ExternalActivity([agy], tmp_path / "bridge", tmp_path / "sessions")
    act = ext.scan()
    assert act.active == {"Antigravity"}
    assert hot in ext._hot_agy
    assert cold not in ext._hot_agy

    # Touching cold file after mark_dirty() must detect it immediately.
    cold.write_text(
        json.dumps({"created_at": now_iso, "type": "PLANNER_RESPONSE", "status": "DONE"}) + "\n",
        encoding="utf8",
    )
    ext.mark_dirty()
    ext.scan()
    assert cold in ext._hot_agy


def test_idle_12fps_halves_frames_and_preserves_speed(qapp, monkeypatch, tmp_path):
    pack = find_pack(STARCAT, BUNDLED_STARCAT)
    full = FrameCache(pack.clips["idle"].path, local_animation=True, display_size=QSize(262, 262))
    idle = FrameCache(
        pack.clips["idle"].path, local_animation=True, display_size=QSize(262, 262), idle_fps=True
    )
    assert idle.stride == 2
    assert idle.count == (full.raw_count + 1) // 2
    assert idle.delay >= 0.075
    for _ in range(idle.count - 1):
        idle.advance()
    assert idle.packed is not None and idle.packed.ready
    full.close()
    idle.close()

    # Active clips keep full framerate (stride == 1).
    player = Player(pack, QSize(344, 175))
    assert player.cache.stride == 2
    player.start("working")
    assert player.cache.stride == 1
    player.close()

    # Sequence skips intermediate frames when stride=2.
    opened = []

    def fake_still(path, size):
        opened.append(path.name)
        return QImage(str(ASSETS / "sample.png"))

    from tripet.pet import player as player_mod

    monkeypatch.setattr(player_mod, "still", fake_still)
    seq = Sequence(Clip("idle", tmp_path, "待机", 12, 24), QSize(175, 175), stride=2)
    assert seq.count == 6
    assert abs(seq.delay - 2 / 24) < 1e-6
    for _ in range(seq.count - 1):
        seq.advance()
    assert opened == [
        "f_0001.webp",
        "f_0003.webp",
        "f_0005.webp",
        "f_0007.webp",
        "f_0009.webp",
        "f_0011.webp",
    ]
    seq.close()


def test_panel_hide_releases_idle_chat_and_preserves_drafts(qtbot, qapp, tmp_path):
    store = Store(tmp_path)
    store.set("local_packs", False)
    store.set("music_link", False)
    c = controller.Controller(store)
    w = PetWindow(c)
    qtbot.addWidget(w)
    for widget in (w, w.panel, w.bubble):
        widget.setAttribute(Qt.WA_DontShowOnScreen)
    w.show()
    w.show_panel(5)
    assert w.panel._chat is not None
    assert icons.pix.cache_info().currsize > 0
    # Empty chat is released on hide, along with icon cache.
    w.panel.hide()
    qapp.processEvents()
    assert w.panel._chat is None
    assert icons.pix.cache_info().currsize == 0

    # Non-empty draft keeps chat widget intact across hide.
    w.show_panel(5)
    w.panel.chat.entry.setPlainText("keep my draft")
    w.panel.hide()
    qapp.processEvents()
    assert w.panel._chat is not None
    assert w.panel._chat.entry.toPlainText() == "keep my draft"
    w.hide()
    w.sprite.release()
    c.diagnostics.close()


def test_monitor_sleep_aware_clock():
    mod = runpy.run_path(str(Path(__file__).parents[1] / "scripts/monitor.py"))
    clock = mod["SleepAwareClock"](start=100.0, grace=120.0)
    # Normal 2s ticks up to 3900s awake.
    assert clock.tick(102.0) == 0.0
    clock.last = 4000.0
    assert not clock.timed_out(4000.0, 7200)
    # System sleeps for 9775s (similar to the v0.7.1 interrupted soak).
    gap = clock.tick(13775.0)
    assert gap == 9775.0
    # Awake time is still ~3902s, and post-wake grace prevents false kill.
    assert 3890.0 <= clock.awake(13775.0) <= 3910.0
    assert not clock.timed_out(13775.0, 7200)
    # After running the remaining awake time + grace, timeout triggers properly.
    clock.last = 17200.0
    assert clock.timed_out(17200.0, 7200)

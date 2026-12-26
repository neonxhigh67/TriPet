"""Acceptance and regression tests for v0.8.1 optional multi-pet collaboration and pet relations."""

from __future__ import annotations

import sqlite3
import sys
import time
from contextlib import closing
from datetime import datetime, timedelta
from threading import Event
from unittest.mock import patch

import pytest
import win32con
import win32gui
from PySide6.QtCore import QObject, QPoint, QRect, Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QPushButton

from tripet.core.controller import Controller
from tripet.core.focus import LiveTask
from tripet.core.models import Snapshot, Task, WindowBucket
from tripet.providers.activity.external import Activity
from tripet.storage import SCHEMA_VERSION, Store
from tripet.system import desktop
from tripet.ui.window import PetWindow


def _make_window(tmp_path):
    store = Store(tmp_path)
    store.set("local_packs", False)
    store.set("sound", False)
    controller = Controller(store)
    win = PetWindow(controller)
    win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    win.panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    win.bubble.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    return win, controller, store


def test_schema_v4_to_v5_migration_and_backup(tmp_path):
    db_path = tmp_path / "tripet.sqlite3"
    with closing(sqlite3.connect(db_path)) as db, db:
        db.executescript("""
            CREATE TABLE kv(k TEXT PRIMARY KEY, v TEXT);
            CREATE TABLE tasks(sid TEXT PRIMARY KEY, record TEXT, stamp REAL, seen TEXT, viewed REAL);
            INSERT INTO kv VALUES('pet', '"GPT"');
            PRAGMA user_version = 4;
        """)

    store = Store(tmp_path)
    assert store.schema_version == SCHEMA_VERSION and store.schema_version >= 5
    assert (tmp_path / "tripet.sqlite3.v4.bak").is_file()
    assert store.get("pet") == "GPT"
    with closing(store.connect()) as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "pet_relations" in tables


def test_default_single_pet_and_dual_auto_summon(tmp_path, qapp):
    win, c, _ = _make_window(tmp_path)
    try:
        win.choose("GPT")
        win.show()
        qapp.processEvents()

        # Default mode is strictly single pet with 0 secondary windows.
        assert win.multipet.mode == "single"
        assert win.multipet.metrics()["pet_count"] == 1
        assert win.multipet.metrics()["secondary_count"] == 0

        # External Antigravity activity in single mode must NOT auto-spawn a secondary pet.
        c.receive(
            "external",
            Activity(
                active={"Antigravity"},
                states={"Antigravity": "working"},
                finished=set(),
                errored=set(),
                observed=time.time(),
            ),
        )
        qapp.processEvents()
        assert win.multipet.metrics()["secondary_count"] == 0

        # Switching to dual mode auto-summons Gemini while primary stays GPT and shares one tray/panel/capsule.
        win.multipet.set_mode("dual")
        qapp.processEvents()
        assert win.name == "GPT"
        assert "Gemini" in win.multipet.companions
        gem = win.multipet.companions["Gemini"]
        assert gem.sprite.state.task == "working"
        assert not hasattr(gem, "tray")
        assert not hasattr(gem, "panel")
        assert not hasattr(gem, "capsule")
    finally:
        win.multipet.close_all()
        win.hide()


def test_ten_round_summon_dismiss_resource_release_and_pos_persistence(tmp_path, qapp):
    win, _, store = _make_window(tmp_path)
    try:
        win.choose("GPT")
        win.show()
        qapp.processEvents()

        area = QGuiApplication.primaryScreen().availableGeometry()
        target_x = area.left() + 120
        target_y = area.top() + 140

        for i in range(10):
            comp = win.multipet.summon("Gemini")
            qapp.processEvents()
            assert comp is not None
            assert win.multipet.metrics()["secondary_count"] == 1
            if i == 0:
                comp.move(target_x, target_y)
                comp.save_position(snap=False)
            else:
                assert (comp.x(), comp.y()) == (target_x, target_y)
            assert comp.sprite.cache is not None

            win.multipet.dismiss("Gemini")
            qapp.processEvents()
            assert comp.disposed is True
            assert not comp.isVisible()
            assert comp.sprite.cache is None
            assert not comp.sprite.timer.isActive()
            m = win.multipet.metrics()
            assert m["secondary_count"] == 0
            assert m["secondary_cache_bytes"] == 0
            assert m["secondary_active_timers"] == 0
            assert store.get("multipet/pos/Gemini") == [target_x, target_y]

        # Temporary hide also releases resources, and return_to_single clears all secondaries.
        win.multipet.summon("Gemini")
        win.multipet.summon("DeepSeek")
        qapp.processEvents()
        assert win.multipet.metrics()["pet_count"] == 3

        win.multipet.hide_pet("Gemini")
        qapp.processEvents()
        assert "Gemini" not in win.multipet.companions
        assert "Gemini" in win.multipet.config["hidden"]

        win.multipet.return_to_single()
        qapp.processEvents()
        assert win.multipet.mode == "single"
        assert win.multipet.metrics()["secondary_count"] == 0
        assert win.multipet.metrics()["secondary_cache_bytes"] == 0
        assert win.multipet.metrics()["secondary_active_timers"] == 0
    finally:
        win.multipet.close_all()
        win.hide()


def test_same_task_sequence_query_and_alert_counts_invariant_1_2_3_pets(tmp_path, qapp, monkeypatch):
    def run_sequence(sub_dir, mode: str):
        win, c, _ = _make_window(tmp_path / sub_dir)
        queries = []
        alerts = []
        try:
            win.choose("GPT")
            win.show()
            if mode == "dual":
                win.multipet.summon("Gemini")
            elif mode == "triple":
                win.multipet.summon("Gemini")
                win.multipet.summon("DeepSeek")
            qapp.processEvents()

            # Spy on submit() to count platform quota queries and alert emissions.
            orig_submit = c.submit

            def spy_submit(key, fn):
                if key in ("Codex", "Antigravity", "DeepSeek"):
                    queries.append(key)
                    return
                return orig_submit(key, fn)

            monkeypatch.setattr(c, "submit", spy_submit)
            c.alert.connect(lambda m, msg: alerts.append((m, msg)))

            now = time.time()
            # 1. Codex working + Antigravity working
            t1 = Task(sid="s1", title="重构", cwd="", state="working", turn="t1", stamp=now)
            c.receive("tasks", ([t1], None, (t1,)))
            c.receive(
                "external",
                Activity(
                    active={"Antigravity"},
                    states={"Antigravity": "working"},
                    finished=set(),
                    errored=set(),
                    observed=now,
                ),
            )
            # 2. Both finish + low quota alert
            c.receive(
                "tasks",
                (
                    [
                        Task(
                            sid="s1",
                            title="重构",
                            cwd="",
                            state="done",
                            turn="t1",
                            stamp=now + 1,
                            unread=True,
                        )
                    ],
                    None,
                    (),
                ),
            )
            c.receive(
                "external",
                Activity(
                    active=set(),
                    states={},
                    finished={"Antigravity"},
                    errored=set(),
                    observed=now + 2,
                ),
            )
            c.publish("Codex", Snapshot([WindowBucket("Codex", "5 小时", 10)]))
            qapp.processEvents()
            return queries, alerts
        finally:
            win.multipet.close_all()
            win.hide()

    q1, a1 = run_sequence("p1", "single")
    q2, a2 = run_sequence("p2", "dual")
    q3, a3 = run_sequence("p3", "triple")
    assert q1 == q2 == q3
    assert a1 == a2 == a3
    assert len(a1) == 3  # Codex done, Antigravity done, Codex low quota (each once)


def test_secondary_idle_throttle_and_active_full_speed(tmp_path, qapp):
    win, _, _ = _make_window(tmp_path)
    try:
        win.choose("GPT")
        win.show()
        comp = win.multipet.summon("Gemini")
        qapp.processEvents()
        assert comp is not None

        # Force idle state past initial flash: secondary sprite throttles to >= 166ms CoarseTimer.
        comp.sprite.state.until = 0
        comp.sprite.state.task = "idle"
        comp.sprite.tick()
        assert comp.sprite.timer.interval() >= 166
        assert comp.sprite.timer.timerType() == Qt.TimerType.CoarseTimer

        # Entering waiting or working immediately switches back to crisp full-speed PreciseTimer.
        for active_state in ("waiting", "working"):
            comp.set_task_state(active_state)
            assert comp.sprite.timer.interval() <= 50
            assert comp.sprite.timer.timerType() == Qt.TimerType.PreciseTimer
    finally:
        win.multipet.close_all()
        win.hide()


def test_triple_gather_restore_layout_screen_relocate_and_pause(tmp_path, qapp, monkeypatch):
    win, _, _ = _make_window(tmp_path)
    monkeypatch.setattr(win.controller, "submit", lambda *_: None)
    try:
        win.choose("GPT")
        win.show()
        g = win.multipet.summon("Gemini")
        d = win.multipet.summon("DeepSeek")
        qapp.processEvents()
        assert g is not None and d is not None

        area = QGuiApplication.primaryScreen().availableGeometry()
        p_g = (area.left() + 40, area.top() + 50)
        p_d = (area.right() - d.width() - 40, area.top() + 70)
        g.move(*p_g)
        d.move(*p_d)
        g.save_position(snap=False)
        d.save_position(snap=False)

        # Gather moves both beside primary, restore_layout puts them back.
        win.multipet.gather()
        qapp.processEvents()
        assert win.multipet.saved_layout["Gemini"] == list(p_g)
        assert win.multipet.saved_layout["DeepSeek"] == list(p_d)

        win.multipet.restore_layout()
        qapp.processEvents()
        assert (g.x(), g.y()) == p_g
        assert (d.x(), d.y()) == p_d

        # Simulate monitor disconnect placing companions outside valid bounds -> relocate_all clamps back.
        g.move(area.right() + 2000, area.bottom() + 2000)
        win.multipet.relocate_all()
        assert area.contains(g.geometry())

        # System sleep / fullscreen pause hides & stops secondary sprites; resume restores visibility.
        win.pause(True, "suspended")
        qapp.processEvents()
        assert not g.isVisible() and not d.isVisible()
        assert not g.sprite.timer.isActive() and not d.sprite.timer.isActive()

        win.pause(False)
        qapp.processEvents()
        assert g.isVisible() and d.isVisible()
    finally:
        win.controller.pause(True)
        win.multipet.close_all()
        win.hide()


def test_pet_relations_separate_from_user_affection_and_privacy_boundary(tmp_path, qapp):
    win, c, _ = _make_window(tmp_path)
    try:
        # Plant sensitive memory and private chat content that pet interactions MUST NEVER read.
        c.memory.add("SECRET_PROJECT_TOKEN_9981", scope="project", role="GPT", project="D:/secret")
        c.memory.add("SECRET_ROLE_MEM_7721", scope="role", role="Gemini")
        c.chat.select("GPT", "")
        c.chat.history = [{"role": "user", "content": "SECRET_PRIVATE_CHAT_4455"}]
        c.chat.tid = "priv1"
        c.chat.save()

        user_aff_gpt_before = c.nurture.state("GPT").affection
        user_aff_gem_before = c.nurture.state("Gemini").affection

        dt = datetime(2026, 12, 19, 15, 0, 0)
        # Cowork deduplicates by event_id and updates pet-to-pet affinity only.
        assert c.relations.record_cowork("GPT", "Gemini", "ev1", now=dt) is True
        assert c.relations.record_cowork("GPT", "Gemini", "ev1", now=dt) is False
        st = c.relations.state("GPT", "Gemini")
        assert st.coop_count == 1
        assert st.affinity == 22
        assert c.nurture.state("GPT").affection == user_aff_gpt_before
        assert c.nurture.state("Gemini").affection == user_aff_gem_before

        # Each interaction kind can be toggled independently; output uses local templates only.
        for kind in ("greet", "celebrate", "banter"):
            inter = c.relations.interact(kind, "GPT", "Gemini", event_id=f"k-{kind}", now=dt)
            assert inter is not None
            joined = inter.speaker_line + inter.partner_line
            assert "SECRET_PROJECT_TOKEN_9981" not in joined
            assert "SECRET_ROLE_MEM_7721" not in joined
            assert "SECRET_PRIVATE_CHAT_4455" not in joined

            c.relations.set_option(kind, False)
            assert c.relations.interact(kind, "GPT", "Gemini", event_id=f"k2-{kind}", now=dt) is None
            c.relations.set_option(kind, True)

        # Master switch disables all interactions and cowork bumps.
        c.relations.set_option("enabled", False)
        assert c.relations.record_cowork("GPT", "DeepSeek", "off-ev", now=dt) is False
        assert c.relations.interact("greet", "GPT", "DeepSeek", event_id="off-g", now=dt) is None
    finally:
        win.multipet.close_all()
        win.hide()


def test_v081_ui_settings_multipet_and_no_overflow(tmp_path, qapp):
    win, _, _ = _make_window(tmp_path)
    try:
        assert [b.text() for b in win.panel.tabs] == ["额度", "用量", "聊天", "换宠", "设置"]
        win.show_panel(3)
        win.multipet.summon("Gemini")
        for scheme in ("light", "dark"):
            win.behavior.change_scheme(scheme)
            win.panel.settings.open("companion")
            qapp.processEvents()
            assert win.panel.scroll.horizontalScrollBar().maximum() == 0
            assert not win.panel.grab().isNull()
            texts = " ".join(b.text() for b in win.panel.scroll.widget().findChildren(QPushButton))
            assert "白龙娘" not in texts and "星猫娘" not in texts and "鲸鱼女仆" not in texts
    finally:
        win.multipet.close_all()
        win.panel.hide()
        win.hide()


def test_secondary_pet_chat_target_persists_across_sync_and_full_window(tmp_path, qapp):
    win, c, _ = _make_window(tmp_path)
    try:
        win.choose("GPT")
        win.show()
        win.chat_bubble.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)

        # Save distinct chat histories for GPT and Gemini.
        c.chat.select("GPT", "")
        c.chat.tid = "gpt-thread"
        c.chat.history = [{"role": "user", "content": "GPT专属记录"}]
        c.chat.save()
        c.chat.select("Gemini", "")
        c.chat.tid = "gem-thread"
        c.chat.history = [{"role": "user", "content": "Gemini专属记录"}]
        c.chat.save()
        c.chat.select("GPT", None)

        gem = win.multipet.summon("Gemini")
        qapp.processEvents()
        assert gem is not None

        gem.sprite.double_clicked.emit()
        qapp.processEvents()
        assert c.chat.role == "Gemini"
        assert win.chat_bubble.target_role == "Gemini"
        assert win.chat_bubble.title.text() == "Gemini · 气泡聊天"
        assert c.chat.history and c.chat.history[0]["content"] == "Gemini专属记录"

        # Subsequent sync_view / changed must keep Gemini target & history intact.
        win.chat_bubble.sync_view()
        c.chat.changed.emit()
        qapp.processEvents()
        assert c.chat.role == "Gemini"
        assert win.chat_bubble.title.text() == "Gemini · 气泡聊天"
        assert c.chat.history and c.chat.history[0]["content"] == "Gemini专属记录"

        # Switching to full chat panel and back preserves Gemini target & history.
        win.chat_bubble.open_full_chat()
        qapp.processEvents()
        assert c.chat.role == "Gemini"
        assert win.panel.chat.target_role == "Gemini"
        assert c.chat.history and c.chat.history[0]["content"] == "Gemini专属记录"

        win.panel.chat.open_bubble()
        qapp.processEvents()
        assert c.chat.role == "Gemini"
        assert win.chat_bubble.title.text() == "Gemini · 气泡聊天"
    finally:
        win.multipet.close_all()
        if win._chat_bubble is not None:
            win._chat_bubble.hide()
        win.panel.hide()
        win.hide()


def test_startup_restore_shows_pinned_companion_and_respects_pause(tmp_path, qapp, monkeypatch):
    store = Store(tmp_path)
    store.set("pet", "GPT")
    store.set("local_packs", False)
    store.set("sound", False)
    store.set("auto_pet", False)
    store.set("fullscreen", False)
    store.set("multipet_config", {"mode": "dual", "pinned": ["Gemini"]})
    c = Controller(store)
    monkeypatch.setattr(c, "submit", lambda *_: None)
    win = PetWindow(c)
    try:
        for w in (win, win.panel, win.bubble):
            w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        win.show()
        c.changed.emit()
        qapp.processEvents()

        assert "Gemini" in win.multipet.companions
        gem = win.multipet.companions["Gemini"]
        assert win.isVisible()
        assert gem.isVisible()
        assert gem.sprite.timer.isActive()
        assert win.multipet.metrics()["pet_count"] == 2

        # Pausing hides secondary and keeps it hidden across changed emissions.
        win.pause(True, "locked")
        c.changed.emit()
        qapp.processEvents()
        assert not gem.isVisible()
        assert not gem.sprite.timer.isActive()

        win.pause(False)
        qapp.processEvents()
        assert gem.isVisible()
        assert gem.sprite.timer.isActive()
    finally:
        c.pause(True)
        win.multipet.close_all()
        win.hide()


def test_triple_placement_and_gather_no_overlap_near_right_edge(tmp_path, qapp):
    win, _, _ = _make_window(tmp_path)
    try:
        win.choose("GPT")
        area = (win.screen() or QGuiApplication.primaryScreen()).availableGeometry()
        win.move(area.right() - win.width() - 20, area.bottom() - win.height() - 24)
        win.show()
        qapp.processEvents()

        g = win.multipet.summon("Gemini")
        d = win.multipet.summon("DeepSeek")
        qapp.processEvents()
        assert g is not None and d is not None

        for label_pair in (
            (g.geometry(), d.geometry()),
            (g.geometry(), win.geometry()),
            (d.geometry(), win.geometry()),
        ):
            assert not label_pair[0].intersects(label_pair[1])
        assert area.contains(g.geometry())
        assert area.contains(d.geometry())

        win.multipet.gather()
        qapp.processEvents()
        assert not g.geometry().intersects(d.geometry())
        assert not g.geometry().intersects(win.geometry())
        assert not d.geometry().intersects(win.geometry())
        assert area.contains(g.geometry())
        assert area.contains(d.geometry())
    finally:
        win.multipet.close_all()
        win.hide()


def test_multipet_per_platform_priority_and_primary_delegation(tmp_path, qapp):
    win, c, _ = _make_window(tmp_path)
    try:
        win.choose("GPT")
        win.behavior.option("auto_pet", False)
        win.show()
        qapp.processEvents()

        # Case A: Dual auto-summon -> Antigravity working delegates to Gemini, primary GPT stays idle.
        win.multipet.set_mode("dual")
        c.ext_states = {"Antigravity": "working"}
        c.changed.emit()
        qapp.processEvents()
        assert "Gemini" in win.multipet.companions
        assert win.sprite.state.task == "idle"
        assert win.multipet.companions["Gemini"].sprite.state.task == "working"

        # Case B: Parallel Codex thinking + Antigravity waiting -> GPT thinks, Gemini waits.
        c.tasks = [Task(sid="s1", title="demo", cwd="", state="thinking", turn="t1", stamp=time.time())]
        c.ext_states = {"Antigravity": "waiting"}
        c.changed.emit()
        qapp.processEvents()
        assert c.focus.primary is not None and c.focus.primary.platform == "Antigravity"
        assert win.sprite.state.task == "thinking"
        assert win.multipet.companions["Gemini"].sprite.state.task == "waiting"

        # Case C: Same platform older thinking + newer working -> both focus.primary and Gemini pick working.
        c.tasks = []
        c.ext_states = {}
        now = time.time()
        c.ext_rows = (
            LiveTask("Antigravity", "s1", "t1", "thinking", now - 3),
            LiveTask("Antigravity", "s2", "t2", "working", now - 1),
        )
        c.changed.emit()
        qapp.processEvents()
        assert c.focus.primary is not None and c.focus.primary.state == "working"
        assert win.multipet.companions["Gemini"].sprite.state.task == "working"
        assert win.sprite.state.task == "idle"
    finally:
        win.multipet.close_all()
        win.hide()


def test_completion_event_no_misattribution_and_dedup_real_participants(tmp_path, qapp, monkeypatch):
    win, c, _ = _make_window(tmp_path)
    try:
        monkeypatch.setattr(c, "submit", lambda *_: None)
        win.choose("GPT")
        win.show()
        win.multipet.set_mode("triple")
        win.multipet.summon("Gemini")
        qapp.processEvents()

        now = time.time()
        # Solo DeepSeek works, auto-summons, then finishes and auto-exits before alert delivery.
        c.receive(
            "external",
            Activity(
                active={"DeepSeek"},
                states={"DeepSeek": "working"},
                finished=set(),
                errored=set(),
                observed=now,
            ),
        )
        c.receive(
            "external",
            Activity(active=set(), states={}, finished={"DeepSeek"}, errored=set(), observed=now + 1),
        )
        qapp.processEvents()
        assert c.relations.state("GPT", "Gemini").coop_count == 0
        assert c.relations.state("DeepSeek", "GPT").coop_count == 0
        assert c.relations.state("DeepSeek", "Gemini").coop_count == 0

        # Real cowork: Codex (GPT) + DeepSeek work together, then DeepSeek finishes & auto-exits.
        collab_task = Task(sid="s1", title="collab", cwd="", state="working", turn="t1", stamp=now + 2)
        c.receive("tasks", ([collab_task], None, (collab_task,)))
        c.receive(
            "external",
            Activity(
                active={"DeepSeek"},
                states={"DeepSeek": "working"},
                finished=set(),
                errored=set(),
                observed=now + 2,
            ),
        )
        qapp.processEvents()
        assert c.relations.state("DeepSeek", "GPT").coop_count == 1
        assert c.relations.state("GPT", "Gemini").coop_count == 0

        c.receive(
            "external",
            Activity(
                active=set(),
                states={},
                finished={"DeepSeek"},
                errored=set(),
                observed=now + 3,
            ),
        )
        qapp.processEvents()
        assert c.relations.state("DeepSeek", "GPT").coop_count == 2
        assert c.relations.state("GPT", "Gemini").coop_count == 0

        # Replaying the exact same completion event_id must NOT double-count.
        ev_id = c.last_task_event["DeepSeek"]
        win.multipet._recent_participants["DeepSeek"] = (time.monotonic(), {"GPT"})
        win.multipet.on_task_completed("DeepSeek", event_id=ev_id)
        assert c.relations.state("DeepSeek", "GPT").coop_count == 2
    finally:
        win.multipet.close_all()
        win.hide()


def test_secondary_dismiss_suppression_and_stale_pinned_capacity(tmp_path, qapp, monkeypatch):
    win, c, _ = _make_window(tmp_path)
    try:
        monkeypatch.setattr(c, "submit", lambda *_: None)
        win.choose("GPT")
        win.show()
        win.multipet.set_mode("dual")

        # Dismissing an auto-summoned pet while its platform is active stays dismissed on next sync.
        c.ext_states = {"Antigravity": "working"}
        c.changed.emit()
        qapp.processEvents()
        assert "Gemini" in win.multipet.companions

        win.multipet.dismiss("Gemini")
        assert "Gemini" not in win.multipet.companions
        c.changed.emit()
        qapp.processEvents()
        assert "Gemini" not in win.multipet.companions

        # Once platform goes idle and starts a fresh task, auto-summon works again.
        c.ext_states = {}
        c.changed.emit()
        c.ext_states = {"Antigravity": "working"}
        c.changed.emit()
        qapp.processEvents()
        assert "Gemini" in win.multipet.companions
        c.ext_states = {}
        c.changed.emit()

        # Switching primary and hiding pets must never leave stale pinned entries blocking summon().
        win.multipet.return_to_single()
        win.multipet.summon("Gemini")
        win.pick_pet("Gemini")
        assert "Gemini" not in win.multipet.config["pinned"]

        win.pick_pet("GPT")
        win.multipet.summon("DeepSeek")
        win.multipet.hide_pet("Gemini")
        win.pick_pet("DeepSeek")
        assert "DeepSeek" not in win.multipet.config["pinned"]
        gpt = win.multipet.summon("GPT")
        qapp.processEvents()
        assert gpt is not None
        assert "GPT" in win.multipet.companions
    finally:
        win.multipet.close_all()
        win.hide()


def test_idle_banter_respects_proactive_dnd_and_daily_cap(tmp_path, qapp):
    win, c, _ = _make_window(tmp_path)
    try:
        win.choose("GPT")
        win.show()
        g = win.multipet.summon("Gemini")
        qapp.processEvents()
        assert g is not None
        win.clear_note()
        g.clear_note()

        # Active DND suppresses idle banter completely.
        c.proactive.clock = lambda: datetime(2026, 12, 19, 12, 0, 0)
        c.proactive.config.update(dnd_enabled=True, dnd_start="00:00", dnd_end="23:59")
        win.multipet._last_banter_mono = time.monotonic() - 200
        win.multipet.maybe_banter()
        assert not win.note and not g.note

        # Daily proactive limit also suppresses idle banter.
        c.proactive.config.update(dnd_enabled=False, daily_limit=1)
        c.proactive._record_event(
            "cap-test", "2026-12-19", "proactive_sent", datetime(2026, 12, 19, 8, 0, 0).timestamp()
        )
        win.multipet._last_banter_mono = time.monotonic() - 200
        win.multipet.maybe_banter()
        assert not win.note and not g.note
    finally:
        win.multipet.close_all()
        win.hide()


def test_secondary_mouse_passthrough_applied_after_hwnd_creation(tmp_path, qapp):
    win, _, _ = _make_window(tmp_path)
    try:
        win.choose("GPT")
        win.show()
        win.behavior.flags["passthrough"] = True

        with patch.object(desktop, "mouse_passthrough", wraps=desktop.mouse_passthrough) as spy:
            g = win.multipet.summon("Gemini")
            qapp.processEvents()
            assert g is not None
            assert g.isVisible()
            assert g.testAttribute(Qt.WidgetAttribute.WA_WState_Created)
            assert spy.call_count == 1
            exstyle = win32gui.GetWindowLong(int(g.winId()), win32con.GWL_EXSTYLE)
            assert bool(exstyle & win32con.WS_EX_TRANSPARENT)

        win.multipet.set_passthrough(False)
        exstyle_off = win32gui.GetWindowLong(int(g.winId()), win32con.GWL_EXSTYLE)
        assert not bool(exstyle_off & win32con.WS_EX_TRANSPARENT)

        # Verify pixel hit_test behavior on transparent corner vs note band.
        g.clear_note()
        assert g.hit_test(QPoint(2, 2)) is False
        g.show_note("测试提示")
        assert g.hit_test(QPoint(g.width() // 2, 12)) is True
    finally:
        win.multipet.close_all()
        win.hide()


def test_chat_bubble_and_panel_tab_switch_no_recursion_preserves_draft_and_stream(tmp_path, qapp):
    win, c, _ = _make_window(tmp_path)
    try:
        win.choose("GPT")
        win.show()
        win.chat_bubble.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        gem = win.multipet.summon("Gemini")
        assert gem is not None
        win.show_panel(3)
        gem.sprite.double_clicked.emit()
        qapp.processEvents()
        assert win.panel.isVisible() and win.chat_bubble.isVisible() and c.chat.role == "Gemini"

        # Draft typed in Gemini bubble must be preserved when switching via real Panel "聊天" tab.
        win.chat_bubble.entry.setPlainText("Gemini草稿保留")
        qapp.processEvents()
        select_calls = []
        orig_select = c.chat.select

        def spy_select(role, tid=None):
            select_calls.append(role)
            return orig_select(role, tid)

        c.chat.select = spy_select
        old_limit = sys.getrecursionlimit()
        try:
            sys.setrecursionlimit(160)
            win.panel.tabs[2].click()
            qapp.processEvents()
        finally:
            sys.setrecursionlimit(old_limit)
            c.chat.select = orig_select

        assert not win.chat_bubble.isVisible()
        assert win.panel.isVisible() and win.panel.page == 5
        assert c.chat.role == "GPT"
        assert select_calls == ["GPT"]
        assert c.chat.drafts.get(("Gemini", "")) == "Gemini草稿保留"

        # Switching back to Gemini bubble restores its saved draft and hides full chat panel.
        gem.sprite.double_clicked.emit()
        qapp.processEvents()
        assert win.chat_bubble.isVisible() and not win.panel.isVisible()
        assert c.chat.role == "Gemini"
        assert win.chat_bubble.entry.toPlainText() == "Gemini草稿保留"

        # Active stream survives bubble -> panel -> bubble switches with 1 request and no role fighting.
        calls = []
        gate = Event()
        started = Event()

        class StreamStub:
            def __init__(self, model):
                calls.append(model)

            def stream(self, messages):
                yield "流式片段"
                started.set()
                gate.wait(2.0)
                yield "结束"

        c.chat.provider = StreamStub
        win.chat_bubble.send()
        assert started.wait(2.0)
        qapp.processEvents()
        assert len(calls) == 1 and c.chat.ticket and c.chat.replying_role == "Gemini"

        # Open Settings panel then click "聊天" tab during active stream: no error, single stream intact.
        win.show_panel(3)
        win.panel.tabs[2].click()
        qapp.processEvents()
        assert not win.chat_bubble.isVisible()
        assert win.panel.isVisible() and win.panel.page == 5
        assert len(calls) == 1 and c.chat.ticket and c.chat.replying_role == "Gemini"

        win.panel.chat.open_bubble()
        qapp.processEvents()
        assert win.chat_bubble.isVisible() and not win.panel.isVisible()
        assert len(calls) == 1 and c.chat.ticket

        c.chat.stop()
        gate.set()
        c.pool.waitForDone(3000)
        qapp.processEvents()
        assert c.chat.ticket == ""
    finally:
        win.multipet.close_all()
        if win._chat_bubble is not None:
            win._chat_bubble.hide()
        win.panel.hide()
        win.hide()


def test_stream_finish_keeps_picker_and_saved_history_with_owner(tmp_path, qapp, monkeypatch):
    win, c, _ = _make_window(tmp_path)
    monkeypatch.setattr(c, "submit", lambda *_: None)
    chat = c.chat

    def finish_reply():
        chat.append(chat.ticket, "reply")
        chat.finish(chat.ticket, None)
        qapp.processEvents()

    try:
        win.choose("GPT")
        win.show()
        win.chat_bubble.setAttribute(Qt.WA_DontShowOnScreen)
        win.multipet.summon("Gemini").sprite.double_clicked.emit()
        assert chat.send("first", "Flash")
        finish_reply()
        first = chat.tid
        chat.select("Gemini", "")
        assert chat.send("second", "Flash")
        chat.append(chat.ticket, "partial")
        win.show_panel(3)
        win.panel.tabs[2].click()
        finish_reply()
        page = win.panel.chat
        assert page.target_role == chat.role == "Gemini"
        i = page.threads.findData(first)
        assert i >= 0
        page.threads.setCurrentIndex(i)
        page.threads.activated.emit(i)
        assert chat.tid == first and len(chat.history) == 2
        assert chat.send("continue", "Flash")
        finish_reply()
        chat.select("Gemini", first)
        assert [m["content"] for m in chat.history] == ["first", "reply", "continue", "reply"]
        chat.select("GPT", "")
        assert not chat.threads()
    finally:
        win.multipet.close_all()
        win.panel.hide()
        win.hide()


def test_dialogue_rejects_stale_and_foreign_ids(tmp_path, qapp):
    chat = Controller(Store(tmp_path)).chat
    chat.select("Gemini", "")
    chat.tid = "owner"
    chat.history = [{"role": "user", "content": "original"}]
    chat.save()
    for tid in ("owner", "missing"):
        chat.select("GPT", tid)
        assert not chat.tid and not chat.history and chat.error
    chat.tid = "owner"
    with pytest.raises(sqlite3.IntegrityError):
        chat.save()
    chat.delete()
    chat.select("Gemini", "owner")
    assert chat.history == [{"role": "user", "content": "original"}]


def test_auto_banter_consumes_proactive_daily_limit_and_min_interval(tmp_path, qapp):
    win, c, _ = _make_window(tmp_path)
    try:
        win.choose("GPT")
        win.show()
        g = win.multipet.summon("Gemini")
        qapp.processEvents()
        assert g is not None

        pro = c.proactive
        pro.config.update(dnd_enabled=False, daily_limit=2, min_interval_min=30)
        base = datetime(2026, 12, 19, 12, 0, 0)

        # 1st auto banter succeeds and records both daily count and last timestamp.
        pro.clock = lambda: base
        win.clear_note()
        g.clear_note()
        win.multipet._last_banter_mono = time.monotonic() - 200
        win.multipet.maybe_banter()
        assert bool(win.note) and bool(g.note)
        assert pro.daily_lifestyle_count(base) == 1
        assert pro._last_lifestyle_at == base.timestamp()

        # 200s later (< 30 min interval): auto banter is blocked.
        t1 = base + timedelta(seconds=200)
        pro.clock = lambda: t1
        win.clear_note()
        g.clear_note()
        win.multipet._last_banter_mono = time.monotonic() - 200
        win.multipet.maybe_banter()
        assert not win.note and not g.note
        assert pro.daily_lifestyle_count(t1) == 1

        # Manual touch interaction stays separate and does not consume daily proactive quota.
        win.multipet.on_pet_touched("Gemini")
        assert pro.daily_lifestyle_count(t1) == 1

        # 35 min later (>= 30 min interval, under daily_limit=2): 2nd auto banter succeeds.
        t2 = base + timedelta(minutes=35)
        pro.clock = lambda: t2
        win.clear_note()
        g.clear_note()
        win.multipet._last_banter_mono = time.monotonic() - 200
        win.multipet.maybe_banter()
        assert bool(win.note) and bool(g.note)
        assert pro.daily_lifestyle_count(t2) == 2

        # 70 min later (hits daily_limit=2): 3rd auto banter is blocked.
        t3 = base + timedelta(minutes=70)
        pro.clock = lambda: t3
        win.clear_note()
        g.clear_note()
        win.multipet._last_banter_mono = time.monotonic() - 200
        win.multipet.maybe_banter()
        assert not win.note and not g.note
        assert pro.daily_lifestyle_count(t3) == 2
    finally:
        win.multipet.close_all()
        win.hide()


def test_dual_auto_summon_deterministic_priority(tmp_path, qapp, monkeypatch):
    win, c, _ = _make_window(tmp_path)
    try:
        monkeypatch.setattr(c, "submit", lambda *_: None)
        win.choose("GPT")
        win.behavior.option("auto_pet", False)
        win.show()
        win.multipet.set_mode("dual")

        # Waiting always outranks working regardless of platform hash order.
        for agy, ds, expected_role in (
            ("working", "waiting", "DeepSeek"),
            ("waiting", "working", "Gemini"),
        ):
            c.ext_states = {"Antigravity": agy, "DeepSeek": ds}
            c.changed.emit()
            qapp.processEvents()
            assert list(win.multipet.companions) == [expected_role]
            assert win.sprite.state.task == "working"
            c.ext_states = {}
            c.changed.emit()

        # Working outranks thinking.
        c.ext_states = {"Antigravity": "thinking", "DeepSeek": "working"}
        c.changed.emit()
        qapp.processEvents()
        assert list(win.multipet.companions) == ["DeepSeek"]

        # Explicit user focus outranks waiting on another platform.
        now = time.time()
        agy_task = LiveTask("Antigravity", "s1", "t1", "thinking", now - 2)
        ds_task = LiveTask("DeepSeek", "s2", "t2", "waiting", now - 1)
        c.ext_states = {}
        c.ext_rows = (agy_task, ds_task)
        c.refresh_focus()
        assert c.focus.select(agy_task.key)
        c.changed.emit()
        qapp.processEvents()
        assert list(win.multipet.companions) == ["Gemini"]
        assert win.multipet.companions["Gemini"].sprite.state.task == "thinking"
        assert win.sprite.state.task == "waiting"
    finally:
        win.multipet.close_all()
        win.hide()


def test_multipet_report_validation_catches_missing_secondaries():
    from scripts.report import metrics, multipet_beat_ok

    def run_pair(mp_mode, beat_override):
        m = [
            {"elapsed": 0.0, "cores": 32, "multipet": mp_mode},
            {
                "elapsed": 20.0,
                "cpu": 1.0,
                "rss": 110.0,
                "peak_rss": 120.0,
                "children": [],
                "children_rss": 0.0,
            },
            {"elapsed": 90.0, "exit_code": 0},
        ]
        beat = {
            "elapsed": 20.0,
            "heartbeat": True,
            "connected": 3,
            "errors": [],
            "animation": True,
            "pause_reason": "",
            "pet_count": 2 if mp_mode == "dual" else 3,
            "secondary_roles": ["Gemini"] if mp_mode == "dual" else ["Gemini", "DeepSeek"],
            "secondary_visible": 1 if mp_mode == "dual" else 2,
            "secondary_timers": 1 if mp_mode == "dual" else 2,
        }
        beat.update(beat_override)
        d = [
            {"elapsed": 0.0, "multipet": mp_mode},
            beat,
            {"elapsed": 90.0, "finished": True},
        ]
        return metrics(m, d)["healthy"]

    assert run_pair("dual", {}) == 1
    assert run_pair("triple", {}) == 1
    # Missing secondary, wrong role, zero visible, or stopped timer must fail health check.
    assert (
        run_pair(
            "dual",
            {"pet_count": 1, "secondary_roles": [], "secondary_visible": 0, "secondary_timers": 0},
        )
        == 0
    )
    assert (
        run_pair(
            "triple",
            {
                "pet_count": 2,
                "secondary_roles": ["Gemini"],
                "secondary_visible": 1,
                "secondary_timers": 1,
            },
        )
        == 0
    )
    assert run_pair("dual", {"secondary_visible": 0}) == 0
    assert run_pair("dual", {"secondary_timers": 0}) == 0
    # Legitimately paused heartbeat remains healthy.
    assert (
        multipet_beat_ok({"pause_reason": "locked", "pet_count": 2, "secondary_timers": 0}, "dual")
        is True
    )


def test_screen_geometry_and_available_geometry_signals_relocate_pets(tmp_path, qapp, qtbot):
    class FakeScreen(QObject):
        geometryChanged = Signal(QRect)
        availableGeometryChanged = Signal(QRect)

    win, _, _ = _make_window(tmp_path)
    try:
        win.choose("GPT")
        win.show()
        g = win.multipet.summon("Gemini")
        qapp.processEvents()
        assert g is not None

        for screen in QGuiApplication.screens():
            assert id(screen) in win.multipet._watched_screens

        area = QGuiApplication.primaryScreen().availableGeometry()
        fake = FakeScreen()
        win.multipet._on_screen_added(fake)
        assert id(fake) in win.multipet._watched_screens

        g.move(area.right() + 1800, area.bottom() + 1200)
        fake.geometryChanged.emit(area)
        qtbot.waitUntil(lambda: area.contains(g.geometry()), timeout=3000)

        g.move(area.right() + 1800, area.bottom() + 1200)
        fake.availableGeometryChanged.emit(area)
        qtbot.waitUntil(lambda: area.contains(g.geometry()), timeout=3000)

        win.multipet._on_screen_removed(fake)
        assert id(fake) not in win.multipet._watched_screens
    finally:
        win.multipet.close_all()
        win.hide()


def test_codex_activity_recent_cache_and_hot_cold_split(tmp_path, monkeypatch):
    import json
    import os
    from datetime import UTC

    from tripet.providers.activity import CodexActivityProvider

    codex_home = tmp_path / "codex"
    sessions = codex_home / "sessions"
    sessions.mkdir(parents=True)
    sid_hot = "11111111-1111-1111-1111-111111111111"
    sid_cold = "22222222-2222-2222-2222-222222222222"
    hot_file = sessions / "hot.jsonl"
    cold_file = sessions / "cold.jsonl"
    now_iso = datetime.now(UTC).isoformat()
    hot_file.write_text(
        json.dumps({"type": "session_meta", "payload": {"id": sid_hot, "cwd": "D:/sample-project"}})
        + "\n"
        + json.dumps(
            {
                "type": "event_msg",
                "timestamp": now_iso,
                "payload": {"type": "turn_complete", "turn_id": "t1"},
            }
        )
        + "\n",
        encoding="utf8",
    )
    cold_file.write_text(
        json.dumps({"type": "session_meta", "payload": {"id": sid_cold, "cwd": "D:/old"}}) + "\n",
        encoding="utf8",
    )
    old_ts = time.time() - 7200
    os.utime(cold_file, (old_ts, old_ts))

    store = Store(tmp_path / "db")
    prov = CodexActivityProvider(store, home=codex_home)
    recent_calls = []
    orig_recent = store.recent

    def spy_recent():
        recent_calls.append(1)
        return orig_recent()

    monkeypatch.setattr(store, "recent", spy_recent)
    first = prov.scan()
    assert len(first) == 1 and first[0].sid == sid_hot
    assert len(recent_calls) == 1
    assert hot_file in prov._hot_paths and cold_file not in prov._hot_paths

    # Repeated no-op scans reuse the revision-keyed recent cache without hitting SQLite.
    second = prov.scan()
    assert len(second) == 1 and second[0].sid == sid_hot
    assert len(recent_calls) == 1

    # Marking a task read increments Store._tasks_rev and invalidates the cache.
    store.read(second[0])
    third = prov.scan()
    assert third[0].unread is False
    assert len(recent_calls) == 2


def test_controller_uses_5s_active_poll_when_watcher_active(tmp_path, qapp, monkeypatch):
    store = Store(tmp_path)
    c = Controller(store)
    submitted = []
    monkeypatch.setattr(c, "submit", lambda key, fn: submitted.append(key))
    c.sources["Codex"].add("logs")
    c.watcher._active = True
    c.due["tasks"] = 0
    before = time.monotonic()
    c.poll(force=False)
    assert "tasks" in submitted
    assert 4.0 <= c.due["tasks"] - before <= 6.0

    # Without watcher active, active tasks keep the 2s fallback cadence.
    submitted.clear()
    c.watcher._active = False
    c.due["tasks"] = 0
    before2 = time.monotonic()
    c.poll(force=False)
    assert "tasks" in submitted
    assert 1.0 <= c.due["tasks"] - before2 <= 3.0
    c.diagnostics.close()

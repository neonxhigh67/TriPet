"""Regression tests for v0.8.0 single-pet intelligent companion features."""

from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta
from threading import Event

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QPushButton

from tripet.core.companion import DailyEnergy
from tripet.core.controller import Controller
from tripet.core.journal import CompanionJournal, NurtureSystem
from tripet.core.memory import MemoryStore
from tripet.core.models import Snapshot, Task, WindowBucket
from tripet.core.proactive import ProactiveEngine
from tripet.storage import SCHEMA_VERSION, Store
from tripet.ui.companion_settings import MemoryDialog
from tripet.ui.window import PetWindow


def test_proactive_hot_set_evicts_without_duplicate_alerts(tmp_path):
    pro = ProactiveEngine(Store(tmp_path))
    assert pro._record_event("first", "2026-12-20", "proactive_sent", 1)
    for n in range(512):
        pro._remember_event(str(n))
    assert len(pro._seen_events) <= 512 and "proactive:first" not in pro._seen_events
    assert pro._has_event("first")
    assert not pro._record_event("first", "2026-12-20", "proactive_sent", 2)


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


def test_schema_v3_to_v4_migration_and_backup(tmp_path):
    db_path = tmp_path / "tripet.sqlite3"
    with closing(sqlite3.connect(db_path)) as db, db:
        db.executescript("""
            CREATE TABLE kv(k TEXT PRIMARY KEY, v TEXT);
            CREATE TABLE tasks(sid TEXT PRIMARY KEY, record TEXT, stamp REAL, seen TEXT, viewed REAL);
            INSERT INTO kv VALUES('pet', '"GPT"');
            PRAGMA user_version = 3;
        """)

    store = Store(tmp_path)
    assert store.schema_version == SCHEMA_VERSION
    assert store.schema_version >= 4
    assert (tmp_path / "tripet.sqlite3.v3.bak").is_file()
    assert store.get("pet") == "GPT"
    with closing(store.connect()) as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"memories", "companion_daily", "companion_events", "companion_state"} <= tables


def test_memory_scope_isolation_two_projects_three_roles_shared_nickname(tmp_path):
    store = Store(tmp_path)
    mem = MemoryStore(store)

    mem.add("用户希望被称为「阿明」", scope="shared", kind="nickname", source="chat_confirmed")
    mem.add("偏好简明步骤", scope="role", role="GPT", kind="preference")
    mem.add("喜欢听轻快电音", scope="role", role="Gemini", kind="preference")
    mem.add("提醒喝海盐奶茶", scope="role", role="DeepSeek", kind="habit")
    mem.add(
        "正在完成 v0.8.0 记忆隔离", scope="project", role="GPT", project="D:/work/alpha", kind="progress"
    )
    mem.add("重构渲染管线", scope="project", role="Gemini", project="D:/work/beta", kind="progress")
    mem.add("未确认候选不应泄露", scope="role", role="GPT", approved=False)

    gpt_alpha = mem.build_prompt_context("GPT", "D:/work/alpha")
    assert "阿明" in gpt_alpha
    assert "偏好简明步骤" in gpt_alpha
    assert "v0.8.0 记忆隔离" in gpt_alpha
    assert "轻快电音" not in gpt_alpha
    assert "海盐奶茶" not in gpt_alpha
    assert "重构渲染管线" not in gpt_alpha
    assert "未确认候选不应泄露" not in gpt_alpha

    assert "v0.8.0 记忆隔离" not in mem.build_prompt_context("Gemini", "D:/work/alpha")
    assert "v0.8.0 记忆隔离" not in mem.build_prompt_context("GPT", "D:/other/alpha")
    gem_beta = mem.build_prompt_context("Gemini", "D:/work/beta")
    assert "阿明" in gem_beta
    assert "轻快电音" in gem_beta
    assert "重构渲染管线" in gem_beta
    assert "偏好简明步骤" not in gem_beta
    assert "v0.8.0 记忆隔离" not in gem_beta

    ds_none = mem.build_prompt_context("DeepSeek", "")
    assert "阿明" in ds_none
    assert "海盐奶茶" in ds_none
    assert "v0.8.0 记忆隔离" not in ds_none
    assert "重构渲染管线" not in ds_none


def test_memory_delete_and_disable_clears_cache_and_next_request(tmp_path, qapp):
    store = Store(tmp_path)
    c = Controller(store)
    captured: list[list[dict]] = []

    class FakeChat:
        def __init__(self, model):
            self.model = model

        def stream(self, messages):
            captured.append(messages)
            yield "收到啦"

    c.chat.provider = FakeChat
    c.chat.select("GPT", "")
    c.chat.active_project = "alpha"

    m_shared = c.memory.add("称呼我为阿明", scope="shared", kind="nickname")
    m_role = c.memory.add("先给结论再给细节", scope="role", role="GPT", kind="preference")

    assert c.chat.send("你好", "Flash")
    c.pool.waitForDone(3000)
    qapp.processEvents()
    assert len(captured) == 1
    sys_msg = captured[0][0]["content"]
    assert "阿明" in sys_msg and "先给结论再给细节" in sys_msg
    assert c.memory._cache  # populated

    # Deleting one entry must immediately invalidate retrieval cache and disappear from next request.
    assert c.memory.delete(m_role.id)
    assert not c.memory._cache
    assert c.chat.send("下一句", "Flash")
    c.pool.waitForDone(3000)
    qapp.processEvents()
    sys_msg_2 = captured[1][0]["content"]
    assert "阿明" in sys_msg_2
    assert "先给结论再给细节" not in sys_msg_2

    # Disabling memory clears cache, stops extraction, and prevents all injection.
    c.memory.set_enabled(False)
    assert not c.memory._cache
    assert c.chat.send("以后叫我星河", "Flash")
    c.pool.waitForDone(3000)
    qapp.processEvents()
    assert c.chat.pending_candidate is None
    sys_msg_3 = captured[2][0]["content"]
    assert "阿明" not in sys_msg_3
    assert m_shared.content not in sys_msg_3


def test_memory_candidate_requires_explicit_confirmation(tmp_path, qapp):
    store = Store(tmp_path)
    c = Controller(store)

    class FakeChat:
        def __init__(self, model):
            pass

        def stream(self, messages):
            yield "好的"

    c.chat.provider = FakeChat
    c.chat.select("Gemini", "")
    assert c.chat.send("以后叫我星辰，帮我想个点子", "Flash")
    c.pool.waitForDone(3000)
    qapp.processEvents()

    assert c.chat.pending_candidate is not None
    assert "星辰" in c.chat.pending_candidate.content
    # Before explicit confirmation, nothing is persisted or injected.
    assert c.memory.list_items() == []
    assert "星辰" not in c.memory.build_prompt_context("Gemini")

    # Confirming into shared scope makes it visible to all three roles.
    saved = c.chat.confirm_candidate("shared")
    assert saved is not None and saved.scope == "shared"
    assert c.chat.pending_candidate is None
    for role in ("GPT", "Gemini", "DeepSeek"):
        assert "星辰" in c.memory.build_prompt_context(role)


def test_proactive_midnight_dnd_sleep_dedup_and_no_ai_calls(tmp_path, qapp):
    store = Store(tmp_path)
    now_box = [datetime(2026, 12, 18, 23, 30, 0)]
    mono_box = [1000.0]

    pro = ProactiveEngine(store, clock=lambda: now_box[0], mono=lambda: mono_box[0])
    cfg = dict(pro.config)
    cfg["dnd_enabled"] = True
    cfg["dnd_start"] = "23:00"
    cfg["dnd_end"] = "08:00"
    cfg["daily_limit"] = 2
    cfg["min_interval_min"] = 10
    cfg["ai_lines_enabled"] = False
    pro.save_config(cfg)

    # Inside overnight DND (23:30 and 07:15 next morning): lifestyle reminders are silently dropped and never replayed.
    assert pro.in_dnd(now_box[0]) is True
    assert pro.trigger("break_nudge", "break:ev1", "GPT", now=now_box[0]) is None

    # Advance past midnight to 07:15 (still inside DND): still suppressed.
    now_box[0] = datetime(2026, 12, 19, 7, 15, 0)
    assert pro.in_dnd(now_box[0]) is True
    assert pro.trigger("late_night", "late:ev2", "GPT", now=now_box[0]) is None

    # After leaving DND (09:00): replaying dropped ev1/ev2 must NOT catch up or emit.
    now_box[0] = datetime(2026, 12, 19, 9, 0, 0)
    assert pro.in_dnd(now_box[0]) is False
    assert pro.trigger("break_nudge", "break:ev1", "GPT", now=now_box[0]) is None
    assert pro.trigger("late_night", "late:ev2", "GPT", now=now_box[0]) is None

    # Simulate fullscreen/sleep suppression: dropped and not replayed after waking.
    assert (
        pro.trigger("discount", "disc:suppressed", "DeepSeek", suppressed=True, now=now_box[0]) is None
    )
    assert (
        pro.trigger("discount", "disc:suppressed", "DeepSeek", suppressed=False, now=now_box[0]) is None
    )

    # Simulate a 3-hour sleep jump on monotonic clock: periodic check resets focus anchor instead of firing stale break nudge.
    mono_box[0] += 10800.0
    assert pro.check_periodic("GPT", active_work=False, suppressed=False, now=now_box[0]) is None

    # Normal lifestyle event fires once, and replaying across midnight does NOT duplicate.
    m1 = pro.trigger(
        "discount", "disc:ok1", "DeepSeek", context={"countdown": "距高峰 2 小时"}, now=now_box[0]
    )
    assert m1 is not None and "5 折" in m1.text and m1.ai_prompt == ""
    assert pro.trigger("discount", "disc:ok1", "DeepSeek", now=now_box[0] + timedelta(days=1)) is None

    # Respect min_interval_min (10 min): too soon returns None, after 15 min succeeds, 3rd hits daily_limit=2.
    assert (
        pro.trigger("idle_care", "idle:too_soon", "Gemini", now=now_box[0] + timedelta(minutes=3))
        is None
    )
    m2 = pro.trigger(
        "break_nudge",
        "break:ok2",
        "Gemini",
        context={"energy": DailyEnergy(tokens=5_000_000)},
        now=now_box[0] + timedelta(minutes=15),
    )
    assert m2 is not None and "5M" in m2.text
    assert (
        pro.trigger("idle_care", "idle:over_limit", "Gemini", now=now_box[0] + timedelta(minutes=40))
        is None
    )

    # AI generation is strictly disabled by default: controller.polish_proactive must make 0 model calls.
    c = Controller(store)
    ai_calls = []

    class SpyChat:
        def __init__(self, model):
            ai_calls.append(model)

        def stream(self, messages):
            yield "ai"

    c.chat.provider = SpyChat
    assert c.polish_proactive(m1) is False
    assert ai_calls == []

    # Waiting & error alerts continue using the task channel regardless of lifestyle DND.
    alerts = []
    c.alert.connect(lambda mode, msg: alerts.append((mode, msg)))
    c.receive(
        "tasks",
        (
            [Task(sid="s1", title="需要确认", cwd="", state="waiting", turn="t1", stamp=time.time())],
            None,
            (),
        ),
    )
    assert ("waiting", "Codex 正等待确认") in alerts


def test_proactive_discount_late_night_and_festival_birthday(tmp_path):
    store = Store(tmp_path)
    now_box = [datetime(2026, 10, 24, 17, 55, 0)]
    mono_box = [100.0]
    pro = ProactiveEngine(store, clock=lambda: now_box[0], mono=lambda: mono_box[0])
    cfg = dict(pro.config)
    cfg["min_interval_min"] = 1
    cfg["birthday"] = "05-20"
    pro.save_config(cfg)

    # Programmer's Day festival egg triggers once per day.
    egg = pro.check_periodic("GPT", off_peak=False, now=now_box[0])
    assert egg is not None and egg.category == "festival" and "程序员节" in egg.text
    assert pro.check_periodic("GPT", off_peak=False, now=now_box[0] + timedelta(minutes=2)) is None

    # Peak -> off-peak transition triggers DeepSeek 50% off reminder.
    now_box[0] = datetime(2026, 10, 24, 18, 1, 0)
    mono_box[0] += 10.0
    disc = pro.check_periodic("DeepSeek", off_peak=True, countdown="距高峰 15 小时", now=now_box[0])
    assert disc is not None and disc.category == "discount" and "5 折" in disc.text

    # Late-night work triggers once when active at 23:20.
    now_box[0] = datetime(2026, 10, 24, 23, 20, 0)
    mono_box[0] += 10.0
    night = pro.check_periodic("Gemini", active_work=True, off_peak=True, now=now_box[0])
    assert night is not None and night.category == "late_night"
    assert (
        pro.check_periodic(
            "Gemini", active_work=True, off_peak=True, now=now_box[0] + timedelta(minutes=5)
        )
        is None
    )

    # Birthday egg on configured MM-DD.
    now_box[0] = datetime(2026, 5, 20, 10, 0, 0)
    mono_box[0] += 10.0
    bday = pro.check_periodic("DeepSeek", off_peak=False, now=now_box[0])
    assert bday is not None and bday.category == "festival" and "生日快乐" in bday.text


def test_bubble_chat_shared_session_single_stream_stop_regen_and_pet_switch(tmp_path, qapp):
    win, c, _ = _make_window(tmp_path)
    try:
        win.choose("GPT")
        # Double-clicking sprite opens the quick chat bubble cleanly without spurious touch.
        ev = QMouseEvent(
            QMouseEvent.Type.MouseButtonDblClick,
            QPointF(80, 80),
            QPointF(80, 80),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        win.sprite.mouseDoubleClickEvent(ev)
        qapp.processEvents()
        assert win._chat_bubble is not None and win.chat_bubble.isVisible()

        # Draft typed in bubble transfers seamlessly to full panel chat and back.
        win.chat_bubble.entry.setPlainText("草稿同步测试")
        qapp.processEvents()
        win.chat_bubble.open_full_chat()
        qapp.processEvents()
        assert not win.chat_bubble.isVisible()
        assert win.panel.isVisible() and win.panel.page == 5
        assert win.panel.chat.entry.toPlainText() == "草稿同步测试"

        win.panel.chat.open_bubble()
        qapp.processEvents()
        assert win.chat_bubble.isVisible()
        assert win.chat_bubble.entry.toPlainText() == "草稿同步测试"

        # Single shared streaming request across entry switches, pet switch labeling, and cancellation.
        calls = []
        gate = Event()
        first_chunk_sent = Event()

        class ControlledChat:
            def __init__(self, model):
                calls.append(model)

            def stream(self, messages):
                yield "第一段"
                first_chunk_sent.set()
                gate.wait(10.0)
                yield "第二段"

        c.chat.provider = ControlledChat
        win.chat_bubble.send()
        assert first_chunk_sent.wait(2.0)
        qapp.processEvents()
        assert len(calls) == 1
        assert c.chat.ticket != ""

        # Switch desktop pet during streaming -> replying role stays labeled as GPT, no second request.
        win.choose("Gemini")
        qapp.processEvents()
        assert "GPT" in win.chat_bubble.replying_tag.text()

        # Switch from bubble to full chat panel during active stream -> still exactly 1 request.
        win.chat_bubble.open_full_chat()
        qapp.processEvents()
        assert len(calls) == 1
        assert "GPT" in win.panel.chat.name.text()

        # Stopping cancels streaming cleanly.
        win.panel.chat.toggle()
        gate.set()
        c.pool.waitForDone(3000)
        qapp.processEvents()
        assert c.chat.ticket == ""
        assert "停止" in c.chat.error

        # Complete one full turn, then regenerate replaces the last reply.
        replies = iter(["初版回答", "重写回答"])

        class SequencedChat:
            def __init__(self, model):
                pass

            def stream(self, messages):
                yield next(replies)

        c.chat.provider = SequencedChat
        win.choose("GPT")
        win.panel.chat.entry.setPlainText("帮我总结一下")
        win.panel.chat.send()
        c.pool.waitForDone(3000)
        qapp.processEvents()
        assert len(c.chat.history) == 2
        assert c.chat.history[-1]["content"] == "初版回答"
        assert c.chat.can_regenerate()

        win.panel.chat.open_bubble()
        qapp.processEvents()
        win.chat_bubble.regenerate()
        c.pool.waitForDone(3000)
        qapp.processEvents()
        assert len(c.chat.history) == 2
        assert c.chat.history[-1]["content"] == "重写回答"
    finally:
        win.panel.hide()
        if win._chat_bubble is not None:
            win._chat_bubble.hide()
        win.hide()


def test_journal_dedup_sleep_clamp_disable_clear_and_report_integration(tmp_path, qapp):
    win, c, store = _make_window(tmp_path)
    try:
        dt = datetime(2026, 12, 18, 14, 0, 0)
        journal = CompanionJournal(store, clock=lambda: dt)
        # Sleep-length jump (3600s) is clamped to <= 30s per tick.
        journal.record_presence("GPT", 3600.0, now=dt)
        journal.record_presence("GPT", 25.0, now=dt)
        journal.record_turn("GPT", "codex:s1:t1", now=dt)
        # Replaying same event_id even after midnight must NOT double count.
        assert journal.record_turn("GPT", "codex:s1:t1", now=dt + timedelta(days=1)) is False
        journal.record_interaction("GPT", kind="touch", event_id="touch:1", now=dt)
        assert journal.record_interaction("GPT", kind="touch", event_id="touch:1", now=dt) is False

        rows = journal.daily_rows(dt.date())
        assert len(rows) == 1
        assert rows[0].role == "GPT"
        assert rows[0].active_seconds == pytest.approx(55.0)
        assert rows[0].turns == 1
        assert rows[0].interactions == 1
        assert "1 轮" in rows[0].summary

        # Daily report UI & text include companion journal when enabled.
        c.journal.record_presence("GPT", 30.0)
        c.journal.record_turn("GPT", "codex:today:1")
        win.show_panel(1)
        qapp.processEvents()
        rep = c.usage.report(datetime.now().date(), datetime.now().date(), "all")
        txt = win.panel.dashboard._report_text(rep)
        assert "陪伴手账" in txt and "GPT" in txt

        # Disabling hides journal; clearing removes stored rows.
        c.journal.set_enabled(False)
        assert c.journal.daily_rows() == []
        c.journal.set_enabled(True)
        c.journal.clear()
        assert c.journal.daily_rows() == []
    finally:
        win.panel.hide()
        win.hide()


def test_nurture_unlock_and_disable_keeps_core_features_working(tmp_path, qapp):
    win, c, store = _make_window(tmp_path)
    try:
        d1 = datetime(2026, 12, 18, 10, 0, 0)
        d2 = datetime(2026, 12, 19, 10, 0, 0)
        nurture = NurtureSystem(store, clock=lambda: d1)

        # Interactions increase affection/mood, deduplicate by event_id, and advance companion days once per day.
        for i in range(6):
            nurture.on_interaction("Gemini", kind="touch", event_id=f"e{i}", now=d1)
        nurture.on_interaction("Gemini", kind="touch", event_id="e0", now=d1)  # duplicate ignored
        nurture.on_interaction("Gemini", kind="chat", event_id="c1", now=d2)
        st = nurture.state("Gemini")
        assert st.days == 2
        assert st.affection >= 30
        assert "spark" in st.unlocked
        assert nurture.unlocked_actions("Gemini", {"happy": 1, "idle": 1}) == [("元气互动", "happy")]

        # Turning off nurture system leaves task actions, manual play, and quota alerts fully functional.
        c.nurture.set_enabled(False)
        assert c.nurture.on_interaction("Gemini", kind="touch", event_id="after_off") == []
        win.choose("Gemini")
        win.perform("happy")
        assert win.sprite.state.action() == "happy"

        win.sprite.state.until = 0
        win.sprite.state.task = "working"
        assert win.sprite.state.action() == "working"

        alerts = []
        c.alert.connect(lambda m, msg: alerts.append((m, msg)))
        c.publish("Codex", Snapshot([WindowBucket("Codex", "5 小时", 5)]))
        assert ("warning", "Codex 剩余额度偏低") in alerts
    finally:
        win.panel.hide()
        win.hide()


def test_v080_ui_settings_memory_dialog_dark_light_and_no_overflow(tmp_path, qapp):
    win, c, _ = _make_window(tmp_path)
    try:
        # 5 main nav tabs preserved.
        assert [b.text() for b in win.panel.tabs] == ["额度", "用量", "聊天", "换宠", "设置"]

        # Add a memory through MemoryDialog.
        dlg = MemoryDialog(win.panel, c.memory, "GPT", default_project="pet")
        dlg.content_edit.setPlainText("回复保持简洁")
        dlg.save()
        assert dlg.saved is not None and dlg.saved.role == "GPT"

        # Check Settings -> 智能陪伴 in both light and dark themes without horizontal overflow.
        win.show_panel(3)
        for scheme in ("light", "dark"):
            win.behavior.change_scheme(scheme)
            win.panel.settings.open("companion")
            qapp.processEvents()
            assert win.panel.scroll.horizontalScrollBar().maximum() == 0
            assert not win.panel.grab().isNull()
            # Ensure no legacy character names appear in visible settings labels.
            texts = " ".join(b.text() for b in win.panel.scroll.widget().findChildren(QPushButton))
            assert "白龙娘" not in texts and "星猫娘" not in texts and "鲸鱼女仆" not in texts
    finally:
        win.panel.hide()
        win.hide()


def test_neutral_platform_icons_rendered(tmp_path, qapp):
    from tripet.ui.icons import PLATFORMS, pix

    assert PLATFORMS == {"Codex", "Antigravity", "DeepSeek"}
    images = [pix(name, "#087f71", 24).toImage() for name in PLATFORMS]
    for i, img in enumerate(images):
        assert not img.isNull() and img not in images[:i]
        assert any(img.pixelColor(x, y).alpha() for x in range(48) for y in range(48))

    win, c, _ = _make_window(tmp_path)
    try:
        c.data["Codex"] = Snapshot([WindowBucket("Codex", "5 小时", 90)])
        c.data["Antigravity"] = Snapshot([WindowBucket("Gemini", "5 小时", 80)])
        for scheme in ("light", "dark"):
            win.behavior.change_scheme(scheme)
            for mode in ("compact", "standard", "detail"):
                win.capsule.configure(mode=mode)
                win.sync()
                assert not win.grab().isNull()
    finally:
        win.hide()

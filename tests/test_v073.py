"""Offline task routing regressions. No controller pollers or real quota requests."""

import time

import pytest
from PySide6.QtCore import Qt

from tripet.core.controller import Controller
from tripet.core.models import Task
from tripet.pet.local_packs import DRAGON, STARCAT
from tripet.providers.activity.external import Activity
from tripet.storage import Store
from tripet.ui.window import PetWindow


@pytest.fixture
def pet(tmp_path, qtbot):
    store = Store(tmp_path)
    for name, value in {
        "auto_pet": True,
        "local_packs": False,
        "music_link": False,
        "sound": False,
    }.items():
        store.set(name, value)
    controller = Controller(store)
    w = PetWindow(controller)
    qtbot.addWidget(w)
    for widget in (w, w.bubble, w.panel):
        widget.setAttribute(Qt.WA_DontShowOnScreen)
    w.show()
    yield w
    w.hide()
    w.sprite.release()
    controller.diagnostics.close()


def task(sid="alpha", state="waiting", turn="1", stamp=None):
    return Task(
        sid, "检查项目 " + sid, "", state, turn, stamp or time.time(), state in ("done", "error")
    )


def external(**states):
    return Activity(set(states), states=states)


@pytest.mark.parametrize("codex_first", [True, False])
def test_waiting_keeps_priority_and_releases(pet, codex_first):
    c = pet.controller
    events = [("tasks", [task()]), ("external", external(Antigravity="working"))]
    for event in events if codex_first else reversed(events):
        c.receive(*event)
    assert pet.name == DRAGON
    assert pet.sprite.state.task == "waiting"
    assert "Codex" in pet.bubble.text
    c.receive("tasks", [task(state="done")])
    assert pet.name == STARCAT
    assert pet.sprite.state.task == "working"
    assert "Antigravity" in pet.bubble.text
    assert pet.unread == 1


def test_parallel_pin_closes_and_no_io(pet, monkeypatch):
    c = pet.controller
    c.receive("tasks", [task("a", "editing"), task("b")])
    c.receive("external", external(Antigravity="searching", DeepSeek="working"))
    assert c.focus.primary.sid == "b"
    b = pet.bubble
    b.grab()
    assert len(c.focus.rows) == 4 and not b.live.expanded
    monkeypatch.setattr(c, "refresh_quotas", lambda *a, **kw: pytest.fail("selection polled quota"))
    monkeypatch.setattr(c, "submit", lambda *a: pytest.fail("selection started background work"))

    def click(point):
        from PySide6.QtTest import QTest

        b.grab()
        QTest.mouseClick(b, Qt.LeftButton, pos=point)
        b.grab()

    click(b.body_rect.center().toPoint())
    assert b.live.expanded and b.live.clock.isActive()
    agy = ("Antigravity", "", "")
    click(b.live.hits[agy].center().toPoint())
    assert c.focus.pinned == agy and pet.name == STARCAT
    assert "待确认" in b.text and "Antigravity" in b.text
    assert pet.sprite.state.task == "searching"
    assert c.active_harness == "Antigravity"
    old = pet.sprite.cache
    c.changed.emit()
    assert pet.sprite.cache is old
    click(b.live.hits["auto"].center().toPoint())
    assert c.focus.pinned is None and c.focus.primary.sid == "b"
    c.follow(agy)
    c.receive("external", external(DeepSeek="working"))
    assert c.focus.pinned is None and c.focus.primary.sid == "b"
    b.grab()  # A task ended. Use coordinates from the new, shorter bubble.
    click(b.live.hits["list"].center().toPoint())
    assert pet.panel.page == 6 and not b.live.clock.isActive()


def test_manual_appearance_two_waits_and_release(pet):
    c = pet.controller
    c.receive("external", external(DeepSeek="waiting"))
    c.receive("tasks", [task()])
    assert c.focus.primary.platform == "DeepSeek"
    pet.pick_pet(STARCAT)
    assert not pet.behavior.flags["auto_pet"]
    assert "待确认" in pet.bubble.text
    c.receive("external", Activity())
    assert c.focus.primary.platform == "Codex" and pet.name == STARCAT
    assert pet.sprite.state.task == "waiting" and "Codex" in pet.bubble.text
    pet.behavior.option("auto_pet", True)
    assert pet.name == DRAGON
    c.receive("tasks", [])
    assert not c.focus.rows and not c.focus.primary and pet.sprite.state.task == "idle"


def test_late_tasks_duplicate_notification_and_unread(pet):
    c = pet.controller
    alerts = []
    c.alert.connect(lambda mode, msg: alerts.append(msg))
    now = time.time()
    new = task("a", "working", "2", now - 2)
    c.receive("tasks", [new])
    c.receive("tasks", [task("a", "done", "1", now - 3)])
    assert not alerts and c.focus.primary.turn == "2"
    done = [task("a", "done", "2", now), task("b", "error", "1", now)]
    c.receive("tasks", done)
    c.receive("tasks", done)
    assert alerts == ["Codex 任务完成", "Codex 任务异常"]
    assert pet.unread == 2
    pet.clear_note()
    b = pet.bubble
    b.grab()
    from PySide6.QtTest import QTest

    QTest.mouseClick(b, Qt.LeftButton, pos=b.read_rect.center().toPoint())
    assert not done[0].unread and done[1].unread and pet.unread == 1


def test_focus_expiry_and_same_rank():
    from tripet.core.focus import TaskFocus

    f = TaskFocus()
    a, b = task("a", "editing", stamp=20), task("b", "working", stamp=19)
    f.refresh([a], [], {}, now=20)
    f.refresh([b, a], [], {}, now=22)
    assert f.primary.sid == "a"
    f.select(f.primary.key)
    f.refresh([a, b], [], {}, now=1200)
    assert f.primary.sid == "b" and f.pinned is None
    f.refresh([b], [], {}, now=2400)
    assert not f.primary


@pytest.mark.parametrize(
    ("name", "mode", "fallback"),
    [
        ("read_file", "reading", "thinking"),
        ("web_search", "searching", "working"),
        ("compact_context", "compacting", "thinking"),
        ("spawn_agent", "delegating", "working"),
        ("run_command", "working", "working"),
        ("edit_file", "editing", "working"),
    ],
)
def test_tool_mapping(name, mode, fallback):
    from tripet.pet.local_packs import Pack
    from tripet.pet.state_machine import State
    from tripet.providers.activity import status
    from tripet.providers.activity.external import agy_pet_state, dsh_pet_state

    assert status({"type": "response_item", "payload": {"type": "function_call", "name": name}}) == mode
    assert agy_pet_state({"type": "PLANNER_RESPONSE", "tool_calls": [{"name": name}]}) == mode
    assert dsh_pet_state({"event": "tool/call", "name": name}) == mode
    s = State()
    s.task = mode
    assert s.action() == fallback and s.pack_mode() == mode
    assert Pack("demo", {fallback: None}, {}).choices(mode) == [fallback]


def test_ext_sessions_and_delayed_terminal(tmp_path):
    import json

    from tripet.providers.activity.external import ExternalActivity

    f = tmp_path / "dsh-live.jsonl"
    now = time.time()
    rows = [
        {"ts": now - 6, "event": "turn/start", "sessionId": "a", "turnId": "1"},
        {"ts": now - 4, "event": "tool/call", "name": "read_file", "sessionId": "a", "turnId": "1"},
        {"ts": now - 5, "event": "turn/end", "sessionId": "a", "turnId": "1"},
        {"ts": now - 3, "event": "tool/call", "name": "ask_question", "sessionId": "b", "turnId": "2"},
    ]
    f.write_text("".join(json.dumps(r) + "\n" for r in rows))
    scan = ExternalActivity([], bridge=tmp_path, sessions=tmp_path / "missing")
    first = scan.scan()
    assert {(x.sid, x.turn, x.state) for x in first.rows} == {
        ("a", "1", "reading"),
        ("b", "2", "waiting"),
    }
    assert not first.finished
    with f.open("a") as out:
        for t in [now - 1, now - 2]:
            print(
                json.dumps(
                    {
                        "ts": t,
                        "event": "turn/end" if t == now - 1 else "turn/start",
                        "sessionId": "a",
                        "turnId": "1",
                    }
                ),
                file=out,
            )
    second = scan.scan()
    assert second.finished == {"DeepSeek"} and [r.sid for r in second.rows] == ["b"]
    assert not scan.scan().finished


def test_concurrent_codex_turns(pet, tmp_path):
    import json
    from datetime import UTC, datetime
    from uuid import uuid4

    from tripet.providers.activity import CodexActivityProvider

    c = pet.controller
    scanner = CodexActivityProvider(c.store, home=tmp_path)
    logs = tmp_path / "sessions"
    logs.mkdir()
    f = logs / "demo.jsonl"
    sid = str(uuid4())
    f.write_text(json.dumps({"type": "session_meta", "payload": {"id": sid}}) + "\n")
    now = time.time()

    def add(kind, turn, delta):
        with f.open("a") as out:
            print(
                json.dumps(
                    {
                        "type": "event_msg",
                        "timestamp": datetime.fromtimestamp(now + delta, UTC).isoformat(),
                        "payload": {"type": kind, "turn_id": turn},
                    }
                ),
                file=out,
            )

    add("request_user_input", "A", -6)
    add("web_search_begin", "B", -4)
    c.receive("tasks", scanner.scan_live())
    assert len(c.focus.rows) == 2 and c.focus.primary.turn == "A"
    add("turn_complete", "A", -3)
    c.receive("tasks", scanner.scan_live())
    assert len(c.focus.rows) == 1 and c.focus.primary.state == "searching"
    assert c.store.recent()[0].state == "working"


def test_full_list_and_attention_during_drag(pet):
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QPushButton

    c = pet.controller
    c.receive("tasks", [task(str(i), "editing") for i in range(6)])
    c.follow(("Codex", "5", "1"))
    b = pet.bubble
    b.live.expanded = True
    pet.sync_bubble()
    b.grab()
    assert len(b.live.rows) == 4 and b.live.rows[-1].sid == "5"
    point = b.live.hits[("Codex", "0", "1")].center().toPoint()
    QTest.mousePress(b, Qt.LeftButton, pos=point)
    c.receive("tasks", c.tasks[1:])
    b.grab()
    QTest.mouseRelease(b, Qt.LeftButton, pos=point)
    assert c.focus.pinned == ("Codex", "5", "1")
    pet.show_panel(6)
    buttons = pet.panel.scroll.widget().findChildren(QPushButton)
    assert sum(x.text() == "关注" for x in buttons) == 4
    next(x for x in buttons if x.text() == "取消锁定").click()
    assert not c.focus.pinned
    pet.hide()
    assert not b.live.clock.isActive()


def test_real_snapshot_late_and_orphan(pet):
    c = pet.controller
    now = time.time()
    done = task("a", "done", "2", now)
    old = task("a", "editing", "1", now - 9)
    c.receive("tasks", ([done], None, ()))
    c.receive("tasks", ([old], None, (old,)))
    assert c.focus.primary is None and c.tasks[0].unread
    c.receive("external", Activity({"DeepSeek"}, observed=now))
    c.receive("external", Activity(set(), observed=now - 5))
    assert c.focus.primary.platform == "DeepSeek" and not c.focus.primary.sid
    c.receive("external", OSError())
    assert not c.focus.primary and not c.focus.pinned


def test_background_completion_keeps_waiting_animation(pet):
    c = pet.controller
    c.receive("tasks", [task()])
    c.receive("external", external(Antigravity="reading"))
    received = []
    c.alert.connect(lambda *a: received.append(a))
    done = Activity(set(), {"Antigravity"}, observed=time.time())
    c.receive("external", done)
    c.receive("external", done)
    assert len(received) == 1
    assert pet.sprite.state.pack_mode() == "waiting"
    assert "Codex" in pet.bubble.text and "Antigravity" in pet.note
    assert c.focus.primary.state == "waiting"


def test_automatic_focus_does_not_erase_a_saved_preference(pet):
    c = pet.controller
    c.receive("external", external(Antigravity="working"))
    pet.pick_pet(DRAGON)
    c.receive("external", external(Antigravity="waiting"))
    assert pet.name == DRAGON and c.store.get("auto_pet") is False
    assert pet.sprite.state.pack_mode() == "waiting"
    assert c.focus.primary.platform == "Antigravity"

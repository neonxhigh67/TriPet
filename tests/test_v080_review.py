"""Review regressions for the v0.8.0 companion integration."""

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QPushButton

from tripet.core.controller import Controller
from tripet.core.memory import MemoryCandidate
from tripet.core.models import BalanceItem, Snapshot, WindowBucket
from tripet.core.proactive import ProactiveEngine, normalize_birthday
from tripet.storage import Store
from tripet.ui.companion_settings import MemoryDialog
from tripet.ui.window import PetWindow


@pytest.fixture
def pet(tmp_path, qapp):
    store = Store(tmp_path)
    store.set("local_packs", False)
    store.set("sound", False)
    ctrl = Controller(store)
    win = PetWindow(ctrl)
    for ui in (win, win.panel, win.bubble, win.chat_bubble):
        ui.setAttribute(Qt.WA_DontShowOnScreen)
    yield win
    win.panel.hide()
    win.chat_bubble.hide()
    win.hide()
    ctrl.diagnostics.close()


def test_project_edit_is_private_and_does_not_send_local_paths(pet):
    c = pet.controller
    item = c.memory.add("alpha-note", scope="project", role="GPT", project="D:/team/app")
    edit = MemoryDialog(pet.panel, c.memory, "Gemini", item=item)
    edit.content_edit.setPlainText("edited")
    edit.save()
    assert edit.saved.role == "GPT"
    assert "edited" in c.memory.build_prompt_context("GPT", "d:/TEAM/app/")
    assert "team" not in c.memory.build_prompt_context("GPT", "d:/team/app")
    assert not c.memory.select_for_prompt("Gemini", "D:/team/app")
    assert not c.memory.select_for_prompt("GPT", "E:/team/app")
    with pytest.raises(ValueError):
        c.memory.update(item.id, role="")
    c.tasks = [SimpleNamespace(sid="old", cwd="D:/team/app")]
    assert not c.chat.current_project()
    c.focus.primary = SimpleNamespace(sid="old", platform="Antigravity")
    assert not c.chat.current_project()
    c.focus.primary = SimpleNamespace(sid="old", platform="Codex")
    assert c.chat.current_project() == edit.saved.project


def test_project_confirmation_does_not_follow_focus_change(pet):
    chat = pet.controller.chat
    chat.active_project = "D:/other/app"
    chat.pending_candidate = MemoryCandidate("progress", "draft", "role", "GPT")
    assert chat.confirm_candidate("project") is None
    assert not pet.controller.memory.list_items()
    chat.pending_candidate = MemoryCandidate("progress", "draft", "project", "GPT", "D:/team/app")
    saved = chat.confirm_candidate("project")
    assert saved.project != chat.current_project()
    assert not pet.controller.memory.select_for_prompt("GPT", chat.current_project())


def test_pagination_allows_editing_old_entries(pet, qapp):
    for i in range(21):
        pet.controller.memory.add(f"item-{i:02d}", role="GPT")
    pet.show_panel(3)
    pet.panel.settings.open("companion")
    qapp.processEvents()
    scroll = pet.panel.scroll
    next(b for b in scroll.widget().findChildren(QPushButton) if b.text() == "下一页").click()
    qapp.processEvents()
    assert any(w.text() == "item-00" for w in scroll.widget().findChildren(QLabel))
    assert scroll.horizontalScrollBar().maximum() == 0


def test_long_confirmation_does_not_cover_chat_log(pet, qapp):
    pet.open_chat_bubble()
    chat = pet.controller.chat
    text = "x" * 100
    chat.pending_candidate = MemoryCandidate("progress", text, "project", chat.role, "D:/team/app")
    chat.changed.emit()
    qapp.processEvents()
    bubble = pet.chat_bubble
    assert bubble.mem_bar.isVisible()
    assert text in bubble.mem_text.toPlainText()
    assert bubble.log.geometry().bottom() < bubble.mem_bar.y()
    assert bubble.mem_bar.geometry().bottom() < bubble.entry.y()


def test_cancelled_question_survives_reopen_and_old_polish_is_ignored(pet, monkeypatch):
    c = pet.controller
    monkeypatch.setattr(c, "submit", lambda *_: None)
    pet.open_chat_bubble()
    bubble = pet.chat_bubble
    bubble.entry.setPlainText("question")
    bubble.send()
    c.chat.stop()
    bubble.hide()
    pet.open_chat_bubble()
    assert bubble.entry.toPlainText() == c.chat.draft() == "question"
    c.proactive.config["ai_lines_enabled"] = True
    pet._proactive_event_id = "old"
    pet.clear_note()
    pet.note = "new"
    pet._apply_proactive_polish("old", "stale")
    assert pet.note == "new"


def test_ai_notice_does_not_send_private_memories_or_run_when_disabled(pet, monkeypatch):
    c = pet.controller
    c.proactive.config["ai_lines_enabled"] = True
    c.memory.add("private", scope="shared")
    captured = []
    queue = []

    class Fake:
        def __init__(self, *_):
            pass

        def stream(self, messages):
            captured.append(str(messages))
            yield "ok"

    c.chat.provider = Fake
    monkeypatch.setattr(c, "submit", lambda key, fn: queue.append(fn))
    msg = c.proactive.trigger("task", "test", "GPT")
    assert c.polish_proactive(msg)
    assert queue[0]() == "ok"
    assert "private" not in captured[0]
    c.proactive.config["ai_lines_enabled"] = False
    assert not queue[0]()
    assert len(captured) == 1


def test_quota_notice_identifies_triggering_limit(pet):
    c = pet.controller
    c.data["Codex"] = Snapshot(
        windows=[WindowBucket("model", "5 小时", 97), WindowBucket("model", "本周", 3)]
    )
    remaining, _ = c.quota_brief("Codex")
    assert "3%" in remaining and "本周" in remaining
    c.data["Codex"].windows.append(WindowBucket("count", "本日", count=0))
    c.data["Codex"].windows[1] = WindowBucket("model", "本周", 100)
    assert "0 次" in c.quota_brief("Codex")[0]
    c.data["DeepSeek"] = Snapshot(
        balances=[BalanceItem("CNY", "100", "100", "0"), BalanceItem("USD", "0.12", "0.12", "0")]
    )
    assert c.quota_brief("DeepSeek")[0] == "$0.12"


def test_journal_clear_and_disable_discard_pending_seconds(pet):
    b = pet.behavior
    j = pet.controller.journal
    b._presence_role = "GPT"
    b._presence_buf = 27
    j.clear()
    b.flush_presence()
    assert not j.daily_rows()
    b._presence_buf = 16
    j.set_enabled(False)
    j.set_enabled(True)
    b.flush_presence()
    assert not j.daily_rows()


def test_resume_and_restart_do_not_replay_reminders(tmp_path):
    store = Store(tmp_path)
    now = datetime(2026, 8, 9, 10)
    mono = [10]
    pro = ProactiveEngine(store, mono=lambda: mono[0])
    pro.check_periodic("GPT", off_peak=False, now=now)
    mono[0] += 4000
    assert not pro.check_periodic("GPT", off_peak=True, now=now, idle_seconds=4000)
    assert not pro.check_periodic("GPT", off_peak=True, now=now, idle_seconds=4015)
    assert pro.trigger("discount", "fresh", "GPT", now=now)
    other = ProactiveEngine(store)
    assert not other.trigger("idle_care", "next", "GPT", now=now + timedelta(minutes=2))
    assert normalize_birthday("2/29") == "02-29"
    assert not normalize_birthday("02-30")

import json
import threading
from contextlib import closing
from datetime import date
from uuid import uuid4

import httpx
import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QPushButton

from tripet.core.controller import Controller
from tripet.core.models import BalanceItem, Snapshot
from tripet.providers import chat
from tripet.storage import Store
from tripet.storage.usage import UsageIndex, difference, export_csv
from tripet.ui.window import PetWindow


def event(seq, amount, last=None):
    def counts(n):
        return {
            "input_tokens": n * 100,
            "cached_input_tokens": n * 60,
            "cache_write_input_tokens": n * 10,
            "output_tokens": n * 20,
            "reasoning_output_tokens": n * 8,
            "total_tokens": n * 120,
        }

    return (
        json.dumps(
            {
                "timestamp": f"2026-11-{seq:02d}T10:00:00+08:00",
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {"total_token_usage": counts(amount), "last_token_usage": counts(last or 1)},
                },
            }
        )
        + "\n"
    )


def test_index(tmp_path):
    store = Store(tmp_path / "data")
    index = UsageIndex(store, tmp_path)
    root = tmp_path / "sessions"
    root.mkdir()
    prefix = (
        json.dumps({"type": "session_meta", "payload": {"id": str(uuid4()), "cwd": "D:/demo"}}) + "\n"
    )
    context = json.dumps({"type": "turn_context", "payload": {"model": "gpt-6.2-sol"}}) + "\n"
    file = root / "first.jsonl"
    file.write_text(prefix + context + event(1, 1) + event(1, 1) + event(2, 2).rstrip())
    index.scan()

    def report():
        return index.report("2026-11-01", "2026-11-30")

    assert report().total.total == 120
    with file.open("a") as f:
        f.write("\n" + event(3, 4, 2))
    (root / "part2.jsonl").write_text(prefix + context + event(4, 81))
    index.scan()
    assert index.scan() == (2, 0)
    r = report()
    assert r.total.total == 600 and r.total.cached == 300 and r.total.reasoning == 40
    assert len(r.days) == 4 and len(r.threads) == 1
    assert r.total.usd == pytest.approx((30 * 2 + 60 * 0.1 + 10 * 2.5 + 20 * 10) * 5 / 1e6)
    assert "demo" in r.summary() and "¥" in r.summary(7)
    (root / "duplicate.jsonl").write_bytes(file.read_bytes())
    index.scan()
    assert report().total.total == 600
    file.write_text(prefix + context + event(1, 1))
    (root / "duplicate.jsonl").write_bytes(file.read_bytes())
    index.scan()
    assert report().total.total == 240
    csv = tmp_path / "export.csv"
    export_csv(r, csv)
    assert "demo" in csv.read_text(encoding="utf-8-sig")
    assert "D:" not in csv.read_text(encoding="utf-8-sig")


def test_agy_usage_index(tmp_path):
    import sqlite3

    store = Store(tmp_path / "data")
    codex_home = tmp_path / "codex"
    agy_home = tmp_path / "agy"
    agy_home.mkdir(parents=True)
    codex_root = codex_home / "sessions"
    codex_root.mkdir(parents=True)
    prefix = (
        json.dumps({"type": "session_meta", "payload": {"id": str(uuid4()), "cwd": "D:/demo"}}) + "\n"
    )
    context = json.dumps({"type": "turn_context", "payload": {"model": "gpt-6.2-sol"}}) + "\n"
    (codex_root / "c.jsonl").write_text(prefix + context + event(1, 1), encoding="utf8")

    sid = str(uuid4())
    sub_sid = str(uuid4())
    db = sqlite3.connect(agy_home / "conversation_summaries.db")
    db.execute(
        "CREATE TABLE conversation_summaries(conversation_id TEXT PRIMARY KEY, workspace_uris TEXT, parent_conversation_id TEXT)"
    )
    db.execute(
        "INSERT INTO conversation_summaries VALUES (?,?,?)",
        (sid, '["file:///d%3A/pet"]', ""),
    )
    db.execute(
        "INSERT INTO conversation_summaries VALUES (?,?,?)",
        (sub_sid, "", sid),
    )
    db.commit()
    db.close()

    t1 = agy_home / "brain" / sid / ".system_generated" / "logs" / "transcript.jsonl"
    t1.parent.mkdir(parents=True)
    t1.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-11-01T02:00:00Z",
                        "model": "gemini-4-neon-high",
                        "input_tokens": 500,
                        "cache_read_tokens": 1500,
                        "output_tokens": 200,
                    }
                ),
                json.dumps(
                    {
                        "type": "CHECKPOINT",
                        "created_at": "2026-11-01T02:05:00Z",
                        "model": None,
                        "input_tokens": 100,
                        "cache_read_tokens": 900,
                        "output_tokens": 50,
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf8",
    )
    t2 = agy_home / "brain" / sub_sid / ".system_generated" / "logs" / "transcript.jsonl"
    t2.parent.mkdir(parents=True)
    t2.write_text(
        json.dumps(
            {
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-11-01T02:06:00Z",
                "model": "claude-opus-5-5-medium",
                "input_tokens": 300,
                "cache_read_tokens": 0,
                "output_tokens": 100,
            }
        )
        + "\n",
        encoding="utf8",
    )

    index = UsageIndex(store, codex_home, [agy_home])
    assert index.scan() == (3, 0)
    # Incremental append on existing transcript
    with t1.open("a", encoding="utf8") as f:
        f.write(
            json.dumps(
                {
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-11-02T03:00:00Z",
                    "model": "gemini-4-neon-high",
                    "input_tokens": 200,
                    "cache_read_tokens": 800,
                    "output_tokens": 150,
                }
            )
            + "\n"
        )
    assert index.scan() == (3, 0)

    r_all = index.report("2026-11-01", "2026-11-30", "all")
    r_codex = index.report("2026-11-01", "2026-11-30", "Codex")
    r_agy = index.report("2026-11-01", "2026-11-30", "Antigravity")

    assert r_codex.total.total == 120
    # AGY: (500+1500+200) + (100+900+50) + (300+0+100) + (200+800+150) = 2200 + 1050 + 400 + 1150 = 4800
    assert r_agy.total.total == 4800
    assert r_agy.total.cached == 3200
    assert r_agy.total.out == 500
    assert r_all.total.total == 4920
    # Subagent inherited parent project from the fixture.
    assert len(r_agy.projects) == 1
    assert set(r_agy.models) == {"gemini-4-neon-high", "claude-opus-5-5-medium"}
    assert "Antigravity" in r_agy.summary()


def test_counter_reset():
    assert difference({"total_token_usage": {}}, None) == (None, None)
    d, prev = difference({"total_token_usage": {"input_tokens": 100, "output_tokens": 15}}, None)
    assert d[0] == 100
    d, _ = difference(
        {
            "total_token_usage": {"input_tokens": 10, "output_tokens": 1},
            "last_token_usage": {"input_tokens": 5, "output_tokens": 1},
        },
        prev,
    )
    assert d == [5, 0, 0, 1, 0]


def test_sse(monkeypatch):
    monkeypatch.setattr(chat, "api_key", lambda: "fake-key-not-real")

    def handle(request):
        obj = json.loads(request.content)
        assert request.url.host == "api.deepseek.com"
        assert obj["stream"] and obj["model"] == "deepseek-flash"
        body = [
            ":keep-alive",
            'data: {"choices":[{"delta":{"reasoning_content":"ignore"}}]}',
            'data: {"choices":[{"delta":{"content":"你"}}]}',
            'data: {"choices":[{"delta":{"content":"好"}}]}',
            "data: [DONE]",
        ]
        return httpx.Response(200, text="\n\n".join(body))

    provider = chat.DeepSeekChat(transport=httpx.MockTransport(handle))
    assert list(provider.stream([{"role": "user", "content": "test"}])) == ["你", "好"]
    with pytest.raises(chat.ChatError):
        list(provider.stream([{"role": "user", "content": "fake-key-not-real"}]))
    for code in [401, 402, 429, 500, 200]:
        provider = chat.DeepSeekChat(
            transport=httpx.MockTransport(lambda _, status=code: httpx.Response(status, text=""))
        )
        with pytest.raises(chat.ChatError):
            list(provider.stream([]))


@pytest.fixture
def window(qtbot, tmp_path):
    c = Controller(Store(tmp_path))
    win = PetWindow(c)
    win.setAttribute(Qt.WA_DontShowOnScreen)
    win.panel.setAttribute(Qt.WA_DontShowOnScreen)
    qtbot.addWidget(win)
    win.show()
    yield win
    c.chat.stop()
    c.pool.waitForDone()
    win.closing = True
    win.panel.hide()
    win.hide()


def test_tabs(window, qtbot):
    p = window.panel
    assert [b.text() for b in p.tabs] == ["额度", "用量", "聊天", "换宠", "设置"]
    window.show_panel(0)
    qtbot.mouseClick(p.tabs[1], Qt.LeftButton)
    assert p.page == 1
    p.dashboard.calendar(date.today())
    assert p.dashboard.month and p.scroll.horizontalScrollBar().maximum() == 0
    next(
        b for b in p.scroll.widget().findChildren(QPushButton) if b.text() == str(date.today().day)
    ).click()
    assert p.dashboard.month is None
    window.controller.receive("DeepSeek", Snapshot(balances=[BalanceItem("CNY", "15", "13", "2")]))
    assert window.controller.usage.balance_history("CNY")[0][1] == "15"
    p.dashboard.choose(date.today(), 30)
    assert p.dashboard.span == 30
    p.tabs[2].click()
    assert p.chat.isVisible()
    p.tabs[4].click()
    assert p.page == 3 and not p.chat.isVisible()


def test_chat_flow(window, qtbot):
    c = window.controller
    calls = []
    gate = threading.Event()

    class Fake:
        def __init__(self, model):
            self.model = model

        def stream(self, messages):
            calls.append(messages)
            yield "回复"
            gate.wait(3)
            yield "<img src='file:///x'>"

    c.chat.provider = Fake
    window.choose("Gemini")
    window.show_panel(5)
    ui = window.panel.chat
    ui.entry.setPlainText("SECRET_CHAT_TEST")
    ui.send_button.click()
    qtbot.waitUntil(lambda: c.chat.reply == "回复")
    assert len(calls) == 1 and len(calls[0]) == 2
    assert not c.chat.send("duplicate", "Flash")
    gate.set()
    qtbot.waitUntil(lambda: not c.chat.ticket)
    assert "<img" in ui.log.toPlainText()
    with closing(c.store.connect()) as db:
        raw = db.execute("SELECT body FROM dialogue").fetchone()[0]
    assert b"SECRET_CHAT_TEST" not in raw
    assert len(c.chat.history) == 2
    first = c.chat.tid
    ui.new.click()
    assert not c.chat.history
    ui.change(first)
    assert c.chat.history[0]["content"] == "SECRET_CHAT_TEST"
    window.choose("GPT")
    assert c.chat.role == "GPT" and not c.chat.history
    window.choose("Gemini")
    assert c.chat.tid == first
    gate.clear()
    ui.entry.setPlainText("cancel")
    qtbot.keyClick(ui.entry, Qt.Key_Return)
    qtbot.waitUntil(lambda: len(calls) == 2)
    assert len(calls[1]) == 4
    ui.send_button.click()
    gate.set()
    qtbot.waitUntil(lambda: not c.busy)
    assert c.chat.error and not c.chat.ticket
    assert len(c.chat.history) == 2
    c.chat.delete()
    assert not c.chat.threads()

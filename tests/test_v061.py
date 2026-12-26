import json
import sqlite3
import time
from contextlib import closing

import pytest

from tripet.core.controller import Controller
from tripet.providers import chat
from tripet.providers.activity.external import ExternalActivity
from tripet.storage import Store


def test_personality_migration(tmp_path, qapp):
    store = Store(tmp_path)
    store.set("personality/星猫娘", "old")
    store.set("personality/鲸鱼女仆", "earlier")
    store.set("personality/DeepSeek", "keep")
    with closing(store.connect()) as db, db:
        db.execute("CREATE TABLE dialogue(id TEXT PRIMARY KEY,role TEXT,stamp REAL,body BLOB)")
        db.execute("INSERT INTO dialogue VALUES('id','星猫娘',0,x'0102')")
    Controller(store)
    Controller(store)
    assert store.get("personality/Gemini") == "old"
    assert store.get("personality/DeepSeek") == "keep"
    with closing(store.connect()) as db:
        assert db.execute("SELECT role,body FROM dialogue").fetchone() == ("Gemini", b"\x01\x02")


def test_endpoint_change_and_save_failure(tmp_path, monkeypatch):
    store = Store(tmp_path)
    secrets = {}
    monkeypatch.setattr(chat, "get_secret", lambda slot: secrets.get(slot, ""))
    monkeypatch.setattr(chat, "set_secret", lambda slot, k: secrets.update({slot: k}))

    def save(url, key, mid=""):
        return chat.save_custom_model(store, name="API", base_url=url, key=key, model="m", model_id=mid)

    a, b = "https://a.invalid/v1", "https://b.invalid/v1"
    first = save(a, "one")
    assert save(a + "/", None, first.id) == first
    with pytest.raises(chat.ChatError):
        save(b, None, first.id)
    assert chat.resolve_model(store, first.id) == first

    def fail(*args):
        raise OSError()

    with monkeypatch.context() as m:
        m.setattr(chat, "set_secret", fail)
        with pytest.raises(chat.ChatError):
            save(b, "two", first.id)
    assert chat.resolve_model(store, first.id) == first

    def fail_sql(*args):
        raise sqlite3.OperationalError()

    with monkeypatch.context() as m:
        m.setattr(store, "set", fail_sql)
        with pytest.raises(chat.ChatError):
            save(a, "two", first.id)
    assert secrets[first.secret_slot] == "one"
    second = save(b, "two", first.id)
    assert secrets[second.secret_slot] == "two"
    assert not secrets[first.secret_slot]
    for bad in (
        "http://example.org",
        "https://user@host",
        "https://host/v1?key=token",
        "http://localhost.invalid",
    ):
        with pytest.raises(chat.ChatError):
            chat.normalize_endpoint(bad)


def test_parallel_and_short_turns(tmp_path, qapp, monkeypatch):
    c = Controller(Store(tmp_path))
    alerts = []
    c.alert.connect(lambda *a: alerts.append(a))
    monitor = ExternalActivity([], tmp_path, tmp_path / "native")
    path = tmp_path / "dsh-1.jsonl"

    def emit(kind, sid, turn):
        with path.open("a") as f:
            f.write(
                json.dumps({"ts": time.time(), "event": kind, "sessionId": sid, "sourceTurn": turn})
                + "\n"
            )

    emit("turn/start", "a", "1")
    emit("turn/start", "a", "2")
    emit("turn/start", "b", "1")
    emit("tool/call", "a", None)
    c.receive("external", monitor.scan())
    for sid, turn in [("a", "1"), ("b", "1")]:
        emit("turn/end", sid, turn)
        c.receive("external", monitor.scan())
        assert c.sources["DeepSeek"] == {"logs"}
    now = time.time()
    with monkeypatch.context() as m:
        m.setattr(time, "time", lambda: now + 240)
        assert monitor.scan().active == {"DeepSeek"}
    emit("turn/end", "a", "2")
    c.receive("external", monitor.scan())
    assert not c.sources["DeepSeek"]
    alerts.clear()
    emit("turn/start", "a", "3")
    emit("turn/end", "a", "3")
    c.receive("external", monitor.scan())
    c.receive("external", monitor.scan())
    assert alerts == [("happy", "DeepSeek 任务完成")]
    emit("turn/start", "a", "4")
    c.receive("external", monitor.scan())
    c.receive("external", OSError())
    assert not c.sources["DeepSeek"] and not c.ext_states
    path.unlink()
    assert not monitor.scan().active


def test_balance_scopes_and_gift_expiry(tmp_path, qapp):
    from datetime import date, datetime

    from tripet.core.models import BalanceItem, Snapshot
    from tripet.system.credentials import balance_scope

    c = Controller(Store(tmp_path))
    t = datetime.combine(date.today(), datetime.min.time()).timestamp() + 10

    def sample(dt, key, paid, gift):
        c.publish(
            "DeepSeek",
            Snapshot(
                balances=[BalanceItem("CNY", str(paid + gift), str(paid), str(gift))],
                timestamp=t + dt,
                account=balance_scope(key),
            ),
        )

    sample(0, "A", 50, 50)
    sample(1, "A", 50, 0)
    rep = c.usage.deepseek_spend(date.today(), date.today())
    assert rep.total_spend == 0 and rep.other == 50
    sample(2, "B", 5, 0)
    assert c.usage.deepseek_spend(date.today(), date.today()).total_spend == 0
    assert c.usage.balance_history("CNY") == [(t + 2, "5")]
    sample(3, "A", 48, 0)
    assert c.usage.deepseek_spend(date.today(), date.today()).total_spend == 2


def test_holiday():
    from datetime import datetime

    from tripet.core.companion import CST, deepseek_discount

    day = deepseek_discount(datetime(2026, 10, 1, 10, tzinfo=CST))
    assert day.off_peak and day.seconds_left == (7 * 24 - 1) * 3600
    assert deepseek_discount(datetime(2027, 2, 5, 10, tzinfo=CST)).off_peak
    assert not deepseek_discount(datetime(2027, 2, 15, 10, tzinfo=CST)).off_peak


def test_stream_interruption(tmp_path, qtbot):
    import httpx

    c = Controller(Store(tmp_path))
    reply = 'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n'

    def client(model):
        return chat.OpenAICompatibleChat(
            chat.BUILTIN_SPECS[0],
            key_getter=lambda: "dummy-key",
            transport=httpx.MockTransport(lambda req: httpx.Response(200, text=reply)),
        )

    c.chat.provider = client
    c.chat.select("Gemini")
    assert c.chat.send("hello", "Flash")
    qtbot.waitUntil(lambda: not c.chat.ticket)
    assert "中断" in c.chat.error
    assert not c.chat.threads() and not c.chat.history
    reply += 'data: {"choices":[{"finish_reason":"stop"}]}\n\n'
    assert list(client("Flash").stream([])) == ["partial"]


def test_disabled_media_ignores_inflight_result(tmp_path, qapp):
    from tripet.system.media import NowPlaying

    c = Controller(Store(tmp_path))
    c.set_music(False)
    c.receive("media", NowPlaying(True, "song"))
    assert not c.media.playing

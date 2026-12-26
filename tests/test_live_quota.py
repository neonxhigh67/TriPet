import json
import time
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest

from tripet.core import controller
from tripet.core.models import BalanceItem, Snapshot, Task, WindowBucket
from tripet.providers.activity import CodexActivityProvider
from tripet.providers.activity.external import Activity, ExternalActivity
from tripet.providers.quota import Codex
from tripet.storage import Store
from tripet.ui.window import summary


def append(path, row):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf8") as f:
        f.write(json.dumps(row) + "\n")


def test_external_activity(tmp_path):
    agy = tmp_path / "brain" / "abc" / ".system_generated/logs/transcript.jsonl"
    bridge = tmp_path / "bridge/dsh-99.jsonl"
    monitor = ExternalActivity([tmp_path], bridge.parent, tmp_path / "sessions")
    now = datetime.now(UTC).isoformat()
    append(agy, {"created_at": now, "type": "USER_INPUT"})
    append(bridge, {"ts": time.time() - 500, "event": "turn/start"})
    assert monitor.scan().active == {"Antigravity"}
    append(agy, {"created_at": now, "type": "PLANNER_RESPONSE", "tool_calls": [{}], "status": "DONE"})
    append(bridge, {"ts": time.time(), "event": "turn/start"})
    assert monitor.scan().active == {"Antigravity", "DeepSeek"}
    append(agy, {"created_at": now, "type": "PLANNER_RESPONSE", "status": "DONE"})
    with bridge.open("ab") as f:
        f.write(b'{"event":"turn/end",')
    assert monitor.scan() == Activity({"DeepSeek"}, {"Antigravity"})
    with bridge.open("ab") as f:
        f.write(f'"ts":{time.time()}}}\n'.encode())
    assert monitor.scan() == Activity(set(), {"DeepSeek"})
    assert monitor.scan() == Activity()
    append(bridge, {"ts": time.time(), "event": "turn/start"})
    append(bridge, {"ts": time.time(), "event": "turn/end"})
    assert monitor.scan().finished == {"DeepSeek"}


def test_external_activity_same_clock_tick_scans(tmp_path, qapp, monkeypatch):
    frozen = time.time()
    monkeypatch.setattr(time, "time", lambda: frozen)
    c = controller.Controller(Store(tmp_path / "db"))
    try:
        bridge = tmp_path / "bridge/dsh-tick.jsonl"
        monitor = ExternalActivity([], bridge.parent, tmp_path / "sessions")
        append(bridge, {"ts": frozen, "event": "turn/start"})
        c.receive("external", monitor.scan())
        assert c.sources["DeepSeek"] == {"logs"}
        append(bridge, {"ts": frozen, "event": "turn/end"})
        c.receive("external", monitor.scan())
        assert not c.sources["DeepSeek"]
        append(bridge, {"ts": frozen, "event": "turn/start"})
        append(bridge, {"ts": frozen, "event": "turn/end"})
        res = monitor.scan()
        assert res.finished == {"DeepSeek"}
        c.receive("external", res)
        assert not c.sources["DeepSeek"]
    finally:
        c.diagnostics.close()


def test_native_dsh_fallback(tmp_path, monkeypatch):
    monitor = ExternalActivity([], tmp_path / "absent", tmp_path)
    path = tmp_path / "project/one/session.v4.jsonl.zstd"
    path.parent.mkdir(parents=True)
    path.touch()
    assert monitor.scan().active == {"DeepSeek"}
    monkeypatch.setattr(time, "time", lambda: path.stat().st_mtime + 20)
    assert not monitor.scan().active


def test_codex_event_log(tmp_path):
    log = tmp_path / "sessions/log.jsonl"
    append(log, {"type": "session_meta", "payload": {"id": str(uuid4())}})
    provider = CodexActivityProvider(Store(tmp_path / "db"), tmp_path)

    def event(age, pct, group="codex"):
        append(
            log,
            {
                "type": "event_msg",
                "timestamp": datetime.fromtimestamp(time.time() - age, UTC).isoformat(),
                "payload": {
                    "type": "token_count",
                    "rate_limits": {
                        "limit_id": group,
                        "primary": {"used_percent": pct, "window_minutes": 300, "resets_at": 2000000000},
                        "secondary": {"used_percent": 19, "window_minutes": 10080},
                    },
                },
            },
        )

    event(100, 99)
    event(0, 50, "other")
    assert provider.scan_with_limits()[1] is None
    event(1, 24)
    event(2, 20)
    event(0, "bad")
    _, snap = provider.scan_with_limits()
    assert [w.value for w in snap.windows] == ["76%", "81%"]
    assert snap.windows[0].reset == 2000000000
    assert provider.scan_with_limits()[1] is None


@pytest.fixture
def clock(tmp_path, qapp, monkeypatch):
    c = controller.Controller(Store(tmp_path))
    t = SimpleNamespace(now=500, sent=[])
    monkeypatch.setattr(controller, "time", SimpleNamespace(monotonic=lambda: t.now, time=time.time))
    c.timer.start(60000)

    def submit(name, fn):
        t.sent.append(name)
        c.busy.add(name)

    monkeypatch.setattr(c, "submit", submit)
    for name in controller.PROVIDERS:
        c.due[name] = t.now + 300
    yield c, t
    c.timer.stop()


def test_timing(clock):
    c, t = clock
    c.receive("external", Activity({"Antigravity"}))
    assert t.sent == ["Antigravity"]
    c.receive("Antigravity", Snapshot([WindowBucket("Gemini", "5 小时", 50)]))
    c.chat.activity.emit("thinking")
    assert t.sent[-1] == "DeepSeek"
    balance = Snapshot(balances=[BalanceItem("CNY", "13.2321", "12", "1.2321")])
    assert summary("DeepSeek", balance)[0] == "¥13.2321"
    c.receive("DeepSeek", balance)
    t.now += 6
    c.refresh_quotas()
    assert t.sent == ["Antigravity", "DeepSeek", "DeepSeek"]
    c.chat.activity.emit("happy")
    c.receive("DeepSeek", balance)
    t.now += max(4, c.active_interval("Antigravity") - 6)
    c.refresh_quotas()
    assert t.sent[-2:] == ["Antigravity", "DeepSeek"]
    c.receive("DeepSeek", balance)
    t.now += 8
    c.refresh_quotas()
    assert t.sent.count("DeepSeek") == 4
    c.receive("DeepSeek", balance)
    t.now += 15
    c.refresh_quotas()
    assert t.sent.count("DeepSeek") == 4
    assert "Codex" not in t.sent


def test_pause_backoff_and_open(clock):
    c, t = clock
    c.refresh_quotas()
    assert not t.sent
    c.open_quota()
    assert len(t.sent) == 3
    c.open_quota()
    assert len(t.sent) == 3
    c.receive("Antigravity", TimeoutError())
    c.track("Antigravity", "logs", True)
    t.now += 15
    c.open_quota()
    assert len(t.sent) == 3
    t.now += 15
    c.refresh_quotas()
    assert t.sent.count("Antigravity") == 2
    c.receive("Antigravity", TimeoutError())
    t.now += 61
    c.pause(True)
    c.refresh_quotas(force=True)
    assert len(t.sent) == 4
    c.pause(False)
    assert t.sent.count("Antigravity") == 3


def test_live_wins_over_inflight_read(clock):
    c, _ = clock
    c.track("Codex", "logs", True)
    snap = Codex.from_log(
        {"limit_id": "codex", "primary": {"used_percent": 12, "window_minutes": 300}}, time.time() + 0.5
    )
    c.receive("tasks", ([], snap))
    c.receive("Codex", Snapshot([WindowBucket("Codex", "5 小时", 99)]))
    assert c.data["Codex"] == snap
    assert not c.accept_local(snap)
    assert not c.accept_local(Snapshot([WindowBucket("Codex", "每周", 90)], timestamp=time.time() + 1))
    assert c.store.get("quota/Codex") == snap.dump()


def test_codex_refresh_fallback_and_idle_timer(clock):
    c, t = clock
    task = Task("sid", "test", "", "working", "turn", time.time())
    c.receive("tasks", [task])
    assert t.sent == ["Codex"]
    c.receive("Codex", Snapshot([WindowBucket("Codex", "5 小时", 70)]))
    t.now += 15
    local = Snapshot([WindowBucket("Codex", "5 小时", 68)], timestamp=time.time() + 0.1)
    c.receive("tasks", ([task], local))
    t.now += 3
    c.refresh_quotas()
    assert t.sent == ["Codex"] and c.data["Codex"] == local
    t.now += 14
    c.refresh_quotas()
    assert t.sent == ["Codex", "Codex"]
    t.now = 800
    c.refresh_quotas()
    assert t.sent[-2:] == ["Antigravity", "DeepSeek"]


def test_idle_cli_deadlines_are_staggered_once(clock):
    c, t = clock
    t.now += 300
    c.refresh_quotas()
    assert t.sent == ["Codex", "DeepSeek"]
    assert "Antigravity" not in c.requested
    c.receive("Codex", Snapshot([WindowBucket("Codex", "5 小时", 70)]))
    t.now += 14
    c.refresh_quotas()
    assert t.sent == ["Codex", "DeepSeek"]
    t.now += 1
    c.refresh_quotas()
    assert t.sent == ["Codex", "DeepSeek", "Antigravity"]
    c.refresh_quotas()
    assert t.sent.count("Antigravity") == 1


@pytest.mark.parametrize("peer", ["Codex", "Antigravity"])
def test_active_poll_has_priority_over_idle_cli_in_either_order(clock, peer):
    c, t = clock
    idle = controller.CLI_PEERS[peer]
    c.sources[peer].add("logs")
    c.due[idle] = t.now
    c.refresh_quotas()
    assert t.sent == [peer]
    t.now += 2
    c.refresh_quotas()
    assert t.sent == [peer]
    c.receive(peer, Snapshot([WindowBucket("test", "5 小时", 70)]))
    c.refresh_quotas()
    assert t.sent == [peer, idle]


@pytest.mark.parametrize("reason", ["manual", "panel", "task", "settle", "retry"])
def test_priority_refresh_bypasses_idle_stagger(clock, reason):
    c, t = clock
    t.now += 300
    c.refresh_quotas()
    assert "Antigravity" not in t.sent
    if reason == "manual":
        c.refresh_quotas(force=True)
    elif reason == "panel":
        c.open_quota()
    elif reason == "task":
        c.track("Antigravity", "logs", True)
    elif reason == "settle":
        c.settle["Antigravity"] = t.now
        c.refresh_quotas()
        assert "Antigravity" not in c.settle
    else:
        c.fail["Antigravity"] = 1
        c.due["Antigravity"] = t.now + 4
        c.refresh_quotas()
        assert "Antigravity" not in t.sent
        t.now += 4
        c.refresh_quotas()
    assert t.sent.count("Antigravity") == 1


def test_cli_deadline_does_not_slide_during_repeated_peer_refreshes(clock):
    c, t = clock
    c.due["Codex"] = t.now
    for offset in (0, 5, 10, 15):
        t.now = 500 + offset
        c.requested["Antigravity"] = t.now
        c.refresh_quotas()
        assert t.sent == (["Codex"] if offset == 15 else [])


@pytest.mark.parametrize("first", ["Codex", "Antigravity"])
@pytest.mark.parametrize("failed", [False, True])
def test_cli_jobs_are_serial_even_for_forced_refresh(clock, monkeypatch, first, failed):
    c, t = clock
    second = controller.CLI_PEERS[first]
    monkeypatch.setattr(c, "submit", controller.Controller.submit.__get__(c))
    monkeypatch.setattr(c.pool, "start", lambda worker: t.sent.append(worker.key))
    c.refresh_quotas(force=True, only=first)
    c.refresh_quotas(force=True)
    c.refresh_quotas(force=True)
    assert t.sent == [first, "DeepSeek"]
    assert second in c.busy and second not in c.query_started
    c.track(second, "logs", False, finished=True)
    t.now += 20
    snap = Snapshot([WindowBucket("test", "5 小时", 70)])
    c.receive(first, TimeoutError() if failed else snap)
    assert t.sent == [first, "DeepSeek", second]
    assert c.query_started[second] == c.requested[second] == t.now
    assert c.settle[second] == t.now + 8 and second not in c.pending
    c.receive(second, snap)
    assert c.busy == {"DeepSeek"}
    assert c._waiting_cli is None


def test_cli_queue_cancels_on_pause_and_restarts_on_wake(clock, monkeypatch):
    c, t = clock
    monkeypatch.setattr(c, "submit", controller.Controller.submit.__get__(c))
    monkeypatch.setattr(c.pool, "start", lambda worker: t.sent.append(worker.key))
    c.refresh_quotas(force=True)
    c.pause(True)
    c.receive("Codex", TimeoutError())
    assert c._waiting_cli is None and "Antigravity" not in c.busy
    assert t.sent == ["Codex", "DeepSeek"]
    c.pause(False)
    assert t.sent.count("Codex") == 2 and "Antigravity" not in t.sent
    c.receive("Codex", TimeoutError())
    assert t.sent.count("Antigravity") == 1


def test_overlap_sources(clock):
    c, t = clock
    c.receive("external", Activity({"DeepSeek"}))
    c.chat.activity.emit("thinking")
    c.receive("external", Activity(set(), {"DeepSeek"}))
    assert c.sources["DeepSeek"] == {"chat"}
    assert t.sent == ["DeepSeek"]
    c.chat.activity.emit("idle")
    assert not c.sources["DeepSeek"]

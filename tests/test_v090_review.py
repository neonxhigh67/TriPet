"""Regressions from the v0.9.0 review. Use isolated stores and synthetic records."""

import json
import threading
import time
from contextlib import closing
from datetime import date, timedelta
from io import BytesIO
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt

from tripet.core.assistant import recommend_models
from tripet.core.burn import BurnTracker
from tripet.core.controller import REFRESH_PRESETS, Controller
from tripet.core.models import BalanceItem, Snapshot, Task, WindowBucket
from tripet.core.reports import _trend, build_work_report
from tripet.core.tasks import TaskHistoryStore
from tripet.providers.activity.external import ExternalActivity
from tripet.providers.quota import Antigravity, Codex, codex
from tripet.storage import Store
from tripet.storage.usage import Totals, UsageIndex
from tripet.ui import usage
from tripet.ui.window import PetWindow


@pytest.fixture
def pet(qtbot, tmp_path):
    c = Controller(Store(tmp_path))
    w = PetWindow(c)
    for widget in (w, w.panel, w.bubble, w.task_center):
        widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    qtbot.addWidget(w)
    yield w
    w.task_center.hide()
    w.panel.hide()
    w.closing = True
    w.hide()
    c.chat.stop()
    c.pool.waitForDone()
    c.diagnostics.close()


def test_historical_rate_preserves_today_and_missing_fx(pet):
    today = date.today()
    pricing = pet.controller.pricing
    pricing.set_exchange_rate(today, 7.5)
    d = usage.PricingDialog(pet.panel.dashboard)
    d.fx_day.setText(str(today - timedelta(days=2)))
    d.fx_rate.setValue(6.5)
    d.save_fx()
    assert pricing.rate_for(today) == 7.5
    assert pricing.rate_for(today - timedelta(days=1)) == 6.5
    assert pricing.rate_for(today - timedelta(days=3), fallback=6.5) == 0
    stats = Totals()
    for fx in (0, 7.5):
        stats.add("t", "demo", 1000000, 0, 0, 0, 0, rates=(1, 0, 0, 0), fx_rate=fx)
    assert "$2.00" in stats.cost(7.5) and "缺汇率" in stats.cost(7.5)


def test_agy_rounds_and_replay(tmp_path):
    path = tmp_path / "brain/demo/.system_generated/logs/transcript.jsonl"
    path.parent.mkdir(parents=True)
    now = time.time()
    path.write_text(
        "".join(
            json.dumps({"type": kind, "ts": now - offset, "status": "DONE"}) + "\n"
            for kind, offset in [
                ("USER_INPUT", 8),
                ("PLANNER_RESPONSE", 6),
                ("USER_INPUT", 4),
                ("PLANNER_RESPONSE", 1),
            ]
        ),
        encoding="utf8",
    )
    history = TaskHistoryStore(Store(tmp_path))
    for _ in range(2):
        rows = ExternalActivity([tmp_path], tmp_path / "bridge", tmp_path / "dsh").scan().finished_rows
        assert len(rows) == 2 and rows[0].turn != rows[1].turn
        for row in rows:
            history.record_external_finished(
                row.platform, sid=row.sid, turn=row.turn, started=row.started, stamp=row.stamp
            )
    assert sorted(r.duration_s for r in history.history()) == [2, 3]


def test_codex_read_exact_turn(pet):
    c = pet.controller
    old, new = (
        Task("s", "task", "", "done", t, time.time() + i, True) for i, t in enumerate(("a", "b"))
    )
    c.tasks = [new]
    c.task_history.record_codex_tasks([old, new])
    records = {r.turn: r for r in c.task_history.history()}
    c.mark_history_read(records["a"])
    assert new.unread and c.task_history.unread_count() == 1
    c.mark_history_read(records["b"])
    assert not new.unread and not c.task_history.unread_count()


def agy_snap(user, i):
    return Antigravity.parse(
        {
            "command": {
                "data": {
                    "account_id": user,
                    "groups": [
                        {
                            "name": "Gemini " + m,
                            "buckets": [{"id": m, "remaining_fraction": f - 0.1 * i, "window": "5h"}],
                        }
                        for m, f in (("Pro", 0.9), ("Flash", 0.3))
                    ],
                }
            }
        }
    )


def test_multiple_quotas_same_period():
    tracker = BurnTracker()
    for i in range(2):
        snap = agy_snap("person-one", i)
        snap.timestamp = 1000 + 300 * i
        tracker.record("Antigravity", snap)
    forecasts = [tracker.window_forecast("Antigravity", w, now=1300) for w in snap.windows]
    assert [f.estimated_seconds for f in forecasts] == pytest.approx([2400, 600])
    assert Snapshot.load(snap.dump()) == snap


def test_task_center_virtual_scroll_and_clock(pet, qtbot, monkeypatch):
    c, tc = pet.controller, pet.task_center
    now = time.time()
    rows = [Task("live", "now", "", "working", "t", now)]
    rows.extend(Task(str(i), "old", "", "done", "t", now - i, True) for i in range(119))
    c.receive("tasks", rows)
    tc.open_center()
    qtbot.waitUntil(lambda: tc.scroll.verticalScrollBar().maximum() > 800)
    assert len(tc._records) == 120 and len(tc._cards) < 12
    timer = tc._cards["Codex:live:t"][2]
    timer.setText("test")
    tc._tick_live()
    assert timer.text() != "test"
    bar = tc.scroll.verticalScrollBar()
    bar.setValue(800)
    visible = dict(tc._cards)
    monkeypatch.setattr(c, "task_records", lambda **kw: pytest.fail("clock hit SQLite"))
    for _ in range(12):
        tc._tick_live()
        c.changed.emit()
    assert tc._cards == visible and bar.value() == 800
    tc.hide()
    assert not tc.live_timer.isActive() and not tc._cards


def test_account_read_and_unknown_identity_isolation():
    proc = SimpleNamespace(
        stdin=BytesIO(),
        stdout=BytesIO(
            b'{"id":1,"result":{}}\n{"id":2,"result":{"rateLimits":{"primary":{"usedPercent":10}}}}\n'
            b'{"id":3,"result":{"account":{"email":"example@invalid.test"}}}\n'
        ),
    )
    snap = Codex.parse(codex.exchange(proc, identify=True))
    assert snap.account not in ("", "unverified") and "example" not in str(snap.dump())
    tracker = BurnTracker()
    for i, user in enumerate(("person-one", "person-two", None)):
        snap = agy_snap(user, i)
        snap.timestamp = 1000 + 300 * i
        tracker.record("Antigravity", snap)
        assert (
            tracker.window_forecast("Antigravity", snap.windows[0], now=snap.timestamp).status
            == "insufficient"
        )
    assert not tracker.windows


def test_per_platform_staleness(pet):
    c = pet.controller
    c.refresh_policy = REFRESH_PRESETS["saver"]
    now = time.time()
    c.data = {
        "Codex": Snapshot([WindowBucket("Codex", "5 小时", 10)], timestamp=now - 750),
        "Antigravity": Snapshot([WindowBucket("Gemini", "5 小时", 80)], timestamp=now),
    }
    assert c.connection_state("Codex") == "stale"
    assert "codex_low" not in {h.kind for h in c.synergy_hints(now=now)}
    recs = recommend_models(
        "coding",
        "quality",
        snapshots=c.data,
        now=now,
        stale_after={n: c.stale_after_for(n) for n in c.data},
    )
    assert not next(r for r in recs if r.platform == "Codex").available


def test_missing_live_task_stops_counting(tmp_path):
    h = TaskHistoryStore(Store(tmp_path))
    h.record_codex_tasks([Task("lost", "demo", "", "working", "c", 1000)])
    r = h.merged_view([])[0]
    assert not r.is_active and r.duration_text(2000) == r.duration_text(3000)
    assert not h.merged_view([], status="active")


def test_search_beyond_first_page(tmp_path):
    h = TaskHistoryStore(Store(tmp_path))
    h.record_codex_tasks(
        [Task(str(i), "needle" if i == 120 else "demo", "", "done", "t", 1000 - i) for i in range(121)]
    )
    assert [r.title for r in h.merged_view([], search="Needle", limit=120)] == ["needle"]


def test_anomaly_not_recharge_or_grant(tmp_path):
    u = UsageIndex(Store(tmp_path), tmp_path)
    u.account = "test"
    for i, (val, paid, gift) in enumerate([(100, 100, 0), (90, 120, 20), (90, 90, 0), (87, 87, 0)]):
        u.balances(time.time() + i, [BalanceItem("CNY", str(val), str(paid), str(gift))])
    r = u.deepseek_spend(date.today(), date.today() + timedelta(days=1), "CNY")
    assert r.anomaly == 10 and r.paid_topup == r.gift_grant == r.gift_other == 0 and r.total_spend == 3


def test_sparse_weekly_report(tmp_path):
    u = UsageIndex(Store(tmp_path), tmp_path)
    today = date.today()
    with closing(u.store.connect()) as db, db:
        db.execute(
            "INSERT INTO usage_event VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("file", "s", 1, time.time(), str(today), "demo", "model", 1000, 0, 0, 100, 0, "Codex"),
        )
    r = build_work_report(u, today - timedelta(days=6), today, kind="weekly", platform="Codex").report
    assert _trend(r) == ("每日用量趋势", [0] * 6 + [1100])
    assert len(r.hours) == 1


@pytest.mark.parametrize("close", [False, True])
def test_online_fx_nonblocking_and_dialog_lifetime(pet, qtbot, monkeypatch, close):
    gate = threading.Event()
    calls = []

    def fetch():
        calls.append(threading.get_ident())
        gate.wait(3)
        return 6.75, "https://example.invalid/"

    monkeypatch.setattr(usage, "fetch_online_usd_cny", fetch)
    dlg = usage.PricingDialog(pet.panel.dashboard)
    dlg.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    dlg.show()
    dlg.fetch_online_fx()
    dlg.fetch_online_fx()
    if close:
        dlg.reject()
    gate.set()
    qtbot.waitUntil(lambda: "exchange_rate" not in pet.controller.busy)
    assert len(calls) == 1 and calls[0] != threading.get_ident()
    assert [e.source for e in pet.controller.pricing.list_exchange_rates()] == (
        [] if close else ["online"]
    )
    dlg.close()

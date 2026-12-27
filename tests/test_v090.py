"""Comprehensive v0.9.0 AI Work Assistant acceptance tests."""

from __future__ import annotations

import csv
import json
import sqlite3
import time
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage

from tripet import __version__
from tripet.core.assistant import ADVISORY_NOTICE, evaluate_synergy, recommend_models
from tripet.core.burn import BurnTracker
from tripet.core.companion import CST, deepseek_discount
from tripet.core.controller import Controller
from tripet.core.focus import LiveTask
from tripet.core.models import BalanceItem, Snapshot, Task, WindowBucket
from tripet.core.pricing import PriceBook, fetch_online_usd_cny
from tripet.core.reports import (
    build_work_report,
    export_markdown,
    render_report_png,
    sanitize_text,
)
from tripet.core.tasks import TaskHistoryStore
from tripet.providers.activity.external import Activity
from tripet.storage import SCHEMA_VERSION, Store
from tripet.storage.usage import UsageIndex, export_csv
from tripet.system import desktop
from tripet.ui.window import PetWindow


def _codex_token_line(iso_ts: str, total_in: int, cached: int, writes: int, out: int, reasoning: int):
    return (
        json.dumps(
            {
                "timestamp": iso_ts,
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "total_token_usage": {
                            "input_tokens": total_in,
                            "cached_input_tokens": cached,
                            "cache_write_input_tokens": writes,
                            "output_tokens": out,
                            "reasoning_output_tokens": reasoning,
                            "total_tokens": total_in + out,
                        },
                        "last_token_usage": {
                            "input_tokens": total_in,
                            "cached_input_tokens": cached,
                            "cache_write_input_tokens": writes,
                            "output_tokens": out,
                            "reasoning_output_tokens": reasoning,
                            "total_tokens": total_in + out,
                        },
                    },
                },
            }
        )
        + "\n"
    )


def test_version_and_schema_v6_migration(tmp_path):
    assert __version__ == "0.10.0b2"
    db_path = tmp_path / "tripet.sqlite3"
    with sqlite3.connect(db_path) as db:
        db.executescript("""
            CREATE TABLE kv(k TEXT PRIMARY KEY, v TEXT);
            CREATE TABLE tasks(sid TEXT PRIMARY KEY, record TEXT, stamp REAL, seen TEXT, viewed REAL);
            CREATE TABLE pet_relations(
                pair_key TEXT PRIMARY KEY, role_a TEXT NOT NULL, role_b TEXT NOT NULL,
                affinity INTEGER NOT NULL DEFAULT 20, coop_count INTEGER NOT NULL DEFAULT 0,
                chat_count INTEGER NOT NULL DEFAULT 0, last_event TEXT NOT NULL DEFAULT '',
                updated REAL NOT NULL DEFAULT 0
            );
            INSERT INTO kv VALUES('pet', '"GPT"');
            PRAGMA user_version = 5;
        """)
    store = Store(tmp_path)
    assert store.schema_version == SCHEMA_VERSION == 7
    assert store.get("pet") == "GPT"
    with store.connect() as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"task_history", "price_history", "exchange_history"} <= tables


def test_task_history_multiplatform_dedup_duration_and_actions(tmp_path, monkeypatch):
    store = Store(tmp_path)
    hist = TaskHistoryStore(store)
    proj_a = tmp_path / "alpha_proj"
    proj_a.mkdir()
    sid_codex = str(uuid4())
    t0 = time.time() - 125

    # Active Codex task then completed -> duration recorded, unread set
    active = Task(sid_codex, "Fix auth", str(proj_a), "working", "turn-1", t0, unread=False)
    hist.record_codex_tasks([active], active_started={sid_codex: t0})
    done = Task(sid_codex, "Fix auth", str(proj_a), "done", "turn-1", t0 + 95, unread=True)
    hist.record_codex_tasks([done], active_started={sid_codex: t0})
    # Duplicate completion event must not create duplicate rows
    hist.record_codex_tasks([done], active_started={sid_codex: t0})

    # Antigravity session completion + DeepSeek platform-only summary (no sid/project)
    hist.record_external_finished(
        "Antigravity",
        errored=False,
        sid="agy-conv-12345678",
        turn="t2",
        project=str(proj_a),
        started=t0,
        stamp=t0 + 42,
        source="transcript",
    )
    hist.record_external_finished(
        "DeepSeek",
        errored=True,
        sid="",
        turn="",
        started=0.0,
        stamp=t0 + 60,
        source="platform",
    )

    all_rows = hist.history()
    assert len(all_rows) == 3
    by_plat = {r.platform: r for r in all_rows}
    assert by_plat["Codex"].duration_s == pytest.approx(95.0)
    assert by_plat["Codex"].project_name == "alpha_proj"
    assert by_plat["Antigravity"].duration_s == pytest.approx(42.0)
    assert by_plat["DeepSeek"].summary_only is True
    assert by_plat["DeepSeek"].project_name == "未知"
    assert "平台级" in by_plat["DeepSeek"].display_title
    assert by_plat["DeepSeek"].state == "error"

    # Project filtering returns both Codex and Antigravity tasks for alpha_proj
    proj_rows = hist.history(project=str(proj_a))
    assert {r.platform for r in proj_rows} == {"Codex", "Antigravity"}

    # Platform capabilities & safe action fallbacks
    codex_acts = desktop.available_task_actions(by_plat["Codex"])
    assert codex_acts == {
        "open_client": True,
        "copy_resume": True,
        "copy_sid": True,
        "open_project": True,
        "has_project": True,
    }
    agy_acts = desktop.available_task_actions(by_plat["Antigravity"])
    assert agy_acts["open_client"] is False
    assert agy_acts["open_project"] is True
    assert agy_acts["copy_sid"] is True
    ds_acts = desktop.available_task_actions(by_plat["DeepSeek"])
    assert ds_acts["open_client"] is False
    assert ds_acts["open_project"] is False
    assert ds_acts["copy_sid"] is False

    # Mark read works per item
    assert hist.unread_count() == 3
    assert hist.mark_read(by_plat["Antigravity"].task_key) is True
    assert hist.unread_count() == 2


def test_data_center_historical_pricing_cross_day_unknown_and_exports(tmp_path, qapp):
    store = Store(tmp_path / "data")
    pricing = PriceBook(store)
    # Historical price change for gpt-6.2-sol on 2026-11-02 (doubles input/output rate)
    pricing.set_price("gpt-6.2-sol", "2026-11-02", 4.0, 0.2, 5.0, 20.0)
    # Historical USD->CNY exchange rate change on 2026-11-02
    pricing.set_exchange_rate("2026-11-01", 7.0, source="manual")
    pricing.set_exchange_rate("2026-11-02", 7.5, source="manual")

    codex_home = tmp_path / "codex"
    sess_dir = codex_home / "sessions"
    sess_dir.mkdir(parents=True)

    proj_a = "D:/secret_workspace/proj_alpha"
    proj_b = "C:/Users/Example/Desktop/proj_beta"
    sid1, sid2 = str(uuid4()), str(uuid4())

    # Session 1: cross-day with price & exchange rate change + duplicate event
    ev_day1 = _codex_token_line("2026-11-01T10:15:00+08:00", 1_000_000, 500_000, 0, 100_000, 20_000)
    ev_day2 = _codex_token_line("2026-11-02T14:30:00+08:00", 2_000_000, 1_000_000, 0, 200_000, 40_000)
    f1 = sess_dir / "s1.jsonl"
    f1.write_text(
        json.dumps({"type": "session_meta", "payload": {"id": sid1, "cwd": proj_a}})
        + "\n"
        + json.dumps({"type": "turn_context", "payload": {"model": "gpt-6.2-sol"}})
        + "\n"
        + ev_day1
        + ev_day1  # duplicate event should be deduplicated
        + ev_day2,
        encoding="utf8",
    )

    # Session 2: parallel session with an unknown model on Day 2
    ev_unk = _codex_token_line("2026-11-02T15:00:00+08:00", 200_000, 0, 0, 50_000, 0)
    f2 = sess_dir / "s2.jsonl"
    f2.write_text(
        json.dumps({"type": "session_meta", "payload": {"id": sid2, "cwd": proj_b}})
        + "\n"
        + json.dumps({"type": "turn_context", "payload": {"model": "mystery-model-x"}})
        + "\n"
        + ev_unk,
        encoding="utf8",
    )

    index = UsageIndex(store, codex_home, pricing=pricing)
    assert index.scan() == (2, 0)

    rep = index.report("2026-11-01", "2026-11-02", "all", exchange=7.5)
    # Day 1 delta: fresh_in=500k, cached=500k, out=100k @ (2.0, 0.1, 2.5, 10.0)
    #   usd1 = (0.5*2 + 0.5*0.1 + 0.1*10) = 1.0 + 0.05 + 1.0 = 2.05; cny1 = 2.05 * 7.0 = 14.35
    # Day 2 delta: fresh_in=500k, cached=500k, out=100k @ (4.0, 0.2, 5.0, 20.0)
    #   usd2 = (0.5*4 + 0.5*0.2 + 0.1*20) = 2.0 + 0.10 + 2.0 = 4.10; cny2 = 4.10 * 7.5 = 30.75
    # Unknown model on Day 2: 250,000 tokens unpriced
    assert rep.total.total == 2_450_000
    assert rep.total.unknown == 250_000
    assert rep.total.incomplete_cost is True
    assert rep.total.usd == pytest.approx(6.15)
    assert rep.total.cny == pytest.approx(45.10)
    assert rep.total.cost(7.5) == "¥45.10*"
    assert rep.total.cache_hit_rate == pytest.approx(1_000_000 / 2_200_000)

    # Reconciliation: hourly, daily, weekly, monthly, project, and model buckets all equal total
    assert sum(t.total for t in rep.hours.values()) == rep.total.total
    assert sum(t.total for t in rep.days.values()) == rep.total.total
    assert sum(t.total for t in rep.weeks.values()) == rep.total.total
    assert sum(t.total for t in rep.months.values()) == rep.total.total
    assert sum(t.total for t in rep.projects.values()) == rep.total.total
    assert sum(t.total for t in rep.models.values()) == rep.total.total
    assert sum(t.usd for t in rep.days.values()) == pytest.approx(rep.total.usd)
    assert sum(t.cny for t in rep.days.values()) == pytest.approx(rep.total.cny)

    # Dual-currency DeepSeek balance samples with topup, gift expiry, and anomaly
    index.account = "acct-ds-1"
    ts_base = datetime(2026, 11, 1, 9, 0).timestamp()
    # CNY: 100 paid + 10 gift -> spend 5 paid, gift expires 10 -> topup +50 paid -> anomaly (total != paid+gift)
    index.balances(ts_base, [BalanceItem("CNY", "110.00", "100.00", "10.00")])
    index.balances(ts_base + 3600, [BalanceItem("CNY", "95.00", "95.00", "0.00")])
    index.balances(ts_base + 7200, [BalanceItem("CNY", "145.00", "145.00", "0.00")])
    index.balances(ts_base + 10800, [BalanceItem("CNY", "140.00", "145.00", "0.00")])  # anomaly!
    # USD: separate currency must stay strictly isolated
    index.balances(ts_base, [BalanceItem("USD", "20.00", "20.00", "0.00")])
    index.balances(ts_base + 3600, [BalanceItem("USD", "18.50", "18.50", "0.00")])

    assert set(index.deepseek_currencies()) == {"CNY", "USD"}
    sp_cny = index.deepseek_spend("2026-11-01", "2026-11-02", "CNY")
    assert sp_cny.total_spend == Decimal("5.00")
    assert sp_cny.paid_topup == Decimal("50.00")
    assert sp_cny.gift_other == Decimal("10.00")
    assert sp_cny.anomaly == Decimal("5.00")
    assert sp_cny.anomaly_count == 1
    sp_usd = index.deepseek_spend("2026-11-01", "2026-11-02", "USD")
    assert sp_usd.total_spend == Decimal("1.50")

    # Build weekly work report and export CSV, Markdown, PNG — verify totals & strict sanitization
    wr = build_work_report(
        index, "2026-11-01", "2026-11-02", kind="weekly", platform="all", exchange=7.5
    )
    md_path = export_markdown(wr, tmp_path / "weekly.md")
    md_text = md_path.read_text(encoding="utf-8")
    assert "proj_alpha" in md_text and "proj_beta" in md_text
    assert "¥45.10*" in md_text and "2,450,000" in md_text
    assert "CNY" in md_text and "USD" in md_text
    assert "D:/secret_workspace" not in md_text and "C:/Users/Example" not in md_text

    csv_path = tmp_path / "weekly.csv"
    export_csv(rep, csv_path, exchange=7.5)
    csv_text = csv_path.read_text(encoding="utf-8-sig")
    assert "D:" not in csv_text and "C:" not in csv_text
    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    proj_csv_sum = sum(int(r["总 Token"]) for r in rows if r["维度"] == "项目")
    assert proj_csv_sum == rep.total.total

    png_path = render_report_png(wr, tmp_path / "weekly.png")
    img = QImage(str(png_path))
    assert not img.isNull() and img.width() >= 1000 and img.height() >= 600

    # Sanitizer strips API keys and absolute paths
    redacted = sanitize_text("key sk-secret1234567890 path C:\\Users\\Example\\code\\secret_app")
    assert "sk-secret" not in redacted and "C:\\Users\\Example" not in redacted
    assert "[REDACTED]" in redacted and "secret_app" in redacted


def test_online_exchange_rate_opt_in_and_offline_fallback():
    def ok_handler(request):
        return httpx.Response(200, json={"rates": {"CNY": 7.2345}})

    rate, src = fetch_online_usd_cny(transport=httpx.MockTransport(ok_handler))
    assert rate == pytest.approx(7.2345)
    assert "open.er-api.com" in src

    def fail_handler(request):
        raise httpx.ConnectError("offline")

    with pytest.raises(RuntimeError, match="获取在线汇率失败"):
        fetch_online_usd_cny(transport=httpx.MockTransport(fail_handler))


def test_quota_forecast_isolation_reset_zero_burn_and_stale_suppression():
    burn = BurnTracker()
    t0 = 1_800_000_000.0
    reset_at = t0 + 9000.0  # 2h30m from t0 -> 2h from t0+1800

    # Account A: 50% -> 32% over 30 min (rate = 36%/h, 32% left -> ~53m left vs 2h to reset)
    w1 = WindowBucket("Codex", "5 小时", percent=50.0, reset=reset_at)
    w2 = WindowBucket("Codex", "5 小时", percent=32.0, reset=reset_at)
    burn.record("Codex", Snapshot(windows=[w1], timestamp=t0, account="acct-A"))
    # Single sample -> insufficient
    fc1 = burn.window_forecast("Codex", w1, account="acct-A", now=t0 + 10)
    assert fc1.status == "insufficient" and "数据不足" in fc1.summary

    burn.record("Codex", Snapshot(windows=[w2], timestamp=t0 + 1800, account="acct-A"))
    fc2 = burn.window_forecast("Codex", w2, account="acct-A", now=t0 + 1800)
    assert fc2.status == "depleting"
    assert "Codex 剩余 32%" in fc2.summary
    assert "预计还可使用" in fc2.summary and "距离重置还有" in fc2.summary
    assert "2 次同周期采样" in fc2.detail

    # Account B must NOT inherit Account A's samples
    w_b = WindowBucket("Codex", "5 小时", percent=90.0, reset=reset_at)
    burn.record("Codex", Snapshot(windows=[w_b], timestamp=t0 + 1810, account="acct-B"))
    fc_b = burn.window_forecast("Codex", w_b, account="acct-B", now=t0 + 1810)
    assert fc_b.status == "insufficient" and "数据不足" in fc_b.summary

    # Quota reset (new reset timestamp or percent jump) clears old cycle
    w_reset = WindowBucket("Codex", "5 小时", percent=100.0, reset=reset_at + 18000)
    burn.record("Codex", Snapshot(windows=[w_reset], timestamp=t0 + 1900, account="acct-A"))
    fc_reset = burn.window_forecast("Codex", w_reset, account="acct-A", now=t0 + 1900)
    assert fc_reset.status == "insufficient"

    # Zero consumption -> "数据不足", no fabricated ETA
    burn.record("Codex", Snapshot(windows=[w_reset], timestamp=t0 + 2500, account="acct-A"))
    fc_zero = burn.window_forecast("Codex", w_reset, account="acct-A", now=t0 + 2500)
    assert fc_zero.status == "zero" and "数据不足" in fc_zero.summary
    assert burn.window_eta("Codex", w_reset, account="acct-A", now=t0 + 2500) == ""

    # Offline / stale suppression: stop displaying old forecast
    w3 = WindowBucket("Codex", "5 小时", percent=80.0, reset=reset_at + 18000)
    burn.record("Codex", Snapshot(windows=[w3], timestamp=t0 + 3100, account="acct-A"))
    assert burn.window_forecast("Codex", w3, account="acct-A", now=t0 + 3100).status in (
        "depleting",
        "sufficient",
    )
    fc_stale_time = burn.window_forecast("Codex", w3, account="acct-A", now=t0 + 5000, stale_after=600)
    assert fc_stale_time.status == "stale" and fc_stale_time.summary == ""
    fc_offline = burn.window_forecast("Codex", w3, account="acct-A", stale=True, now=t0 + 3105)
    assert fc_offline.status == "stale" and fc_offline.summary == ""
    assert burn.window_eta("Codex", w3, account="acct-A", stale=True, now=t0 + 3105) == ""


def test_synergy_hints_and_non_forwarding_model_advisor():
    burn = BurnTracker()
    now = 1_800_000_000.0
    codex_snap = Snapshot(
        windows=[WindowBucket("Codex", "5 小时", percent=15.0, reset=now + 7200)],
        timestamp=now,
        account="acct-c",
    )
    agy_snap = Snapshot(
        windows=[WindowBucket("Gemini Models", "5 小时", percent=85.0, reset=now + 14400)],
        timestamp=now,
        account="acct-g",
    )
    ds_snap = Snapshot(
        balances=[BalanceItem("CNY", "50.00", "50.00", "0.00")],
        timestamp=now,
        account="acct-d",
    )
    snaps = {"Codex": codex_snap, "Antigravity": agy_snap, "DeepSeek": ds_snap}
    off_peak_disc = deepseek_discount(datetime(2026, 11, 2, 20, 0, tzinfo=CST))
    assert off_peak_disc.off_peak is True

    hints = evaluate_synergy(snaps, burn, {}, discount=off_peak_disc, now=now)
    kinds = {h.kind for h in hints}
    assert kinds == {"codex_low", "deepseek_offpeak"}
    codex_hint = next(h for h in hints if h.kind == "codex_low")
    assert "Antigravity" in codex_hint.message and "85%" in codex_hint.message
    assert "不会自动切换" in ADVISORY_NOTICE

    # Budget=low + batch during off-peak should recommend DeepSeek first
    recs_low = recommend_models("batch", "low", snapshots=snaps, discount=off_peak_disc, now=now)
    assert recs_low[0].platform == "DeepSeek" and recs_low[0].available is True

    # If Codex is errored, coding recommendation should demote Codex and flag caution
    recs_err = recommend_models(
        "coding",
        "quality",
        snapshots=snaps,
        errors={"Codex": "连接超时"},
        discount=off_peak_disc,
        now=now,
    )
    assert recs_err[0].platform == "Antigravity"
    codex_rec = next(r for r in recs_err if r.platform == "Codex")
    assert codex_rec.available is False and "连接异常" in codex_rec.caution


@pytest.fixture
def window(qtbot, tmp_path):
    c = Controller(Store(tmp_path))
    win = PetWindow(c)
    win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    win.panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    win.bubble.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    qtbot.addWidget(win)
    win.show()
    yield win
    c.chat.stop()
    c.pool.waitForDone()
    win.closing = True
    if win._task_center is not None:
        win._task_center.hide()
    win.panel.hide()
    win.bubble.hide()
    win.hide()


def test_task_center_window_and_ui_pages(window, qtbot, tmp_path):
    c = window.controller
    # 5 main tabs must remain unchanged
    assert [b.text() for b in window.panel.tabs] == ["额度", "用量", "聊天", "换宠", "设置"]

    proj = tmp_path / "demo_repo"
    proj.mkdir()
    now = time.time()
    sid = str(uuid4())
    # Feed live Codex + external Antigravity tasks
    c.receive("tasks", [Task(sid, "Build v0.9.0", str(proj), "working", "t1", now, unread=False)])
    c.receive(
        "external",
        Activity(
            active={"Antigravity"},
            states={"Antigravity": "searching"},
            rows=[
                LiveTask(
                    "Antigravity", "agy-1", "t2", "searching", now, source="transcript", started=now - 20
                )
            ],
            observed=now,
        ),
    )

    # Open independent Task Center window & test current-project filter
    window.task_center.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    window.open_task_center()
    tc = window.task_center
    assert tc.isVisible()
    assert len(c.task_records()) >= 2
    tc.toggle_current_project()
    assert Path(tc.project_filter) == proj
    filtered = c.task_records(project=tc.project_filter)
    assert all(Path(r.project) == proj for r in filtered)
    tc.set_platform("Codex")
    assert tc.platform_filter == "Codex"
    tc.hide()

    # Expanded LiveBubble exposes "center" hit target opening TaskCenterWindow
    b = window.bubble
    b.live.expanded = True
    b.set_content("Codex · 正在执行", kind="task", unread=0)
    b.grab()
    assert "center" in b.live.hits and "list" in b.live.hits and "auto" in b.live.hits
    b.live.click(b.live.hits["center"].center())
    assert tc.isVisible()
    tc.hide()

    # Quota page renders forecasts + synergy + advisor cleanly in light & dark with no horizontal overflow
    c.publish(
        "Codex",
        Snapshot(
            windows=[WindowBucket("Codex", "5 小时", percent=18.0, reset=now + 7200)],
            timestamp=now,
            account="acct-1",
        ),
    )
    c.publish(
        "Antigravity",
        Snapshot(
            windows=[WindowBucket("Gemini Models", "5 小时", percent=90.0, reset=now + 10800)],
            timestamp=now,
            account="acct-2",
        ),
    )
    for scheme in ("light", "dark"):
        window.behavior.change_scheme(scheme)
        window.show_panel(0)
        window.panel.grab()
        assert window.panel.scroll.horizontalScrollBar().maximum() == 0
        window.show_panel(1)
        for gran in ("hour", "day", "week", "month"):
            window.panel.dashboard.set_granularity(gran)
            window.panel.grab()
            assert window.panel.scroll.horizontalScrollBar().maximum() == 0
        window.panel.dashboard.select_platform("DeepSeek")
        window.panel.grab()
        assert window.panel.scroll.horizontalScrollBar().maximum() == 0
        window.panel.dashboard.select_platform("all")

    # Confirm synergy/advisor never switched active pet or focus automatically
    assert c.focus.pinned is None

"""Regression tests for TriPet v0.6.2 (performance, stability, monitoring, maintenance)."""

import json
import os
import sqlite3
import sys
import time
import tomllib
from contextlib import closing
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import psutil
import pytest
from PySide6.QtCore import QSize
from PySide6.QtWidgets import QLabel

from tripet import __version__
from tripet.core.controller import REFRESH_PRESETS, Controller
from tripet.core.models import Snapshot, WindowBucket
from tripet.pet.character import ASSETS
from tripet.pet.frame_cache import FrameCache
from tripet.pet.local_packs import Clip, Pack
from tripet.pet.player import Player
from tripet.providers.activity import CodexActivityProvider, quiet_limit_for
from tripet.providers.activity.external import ExternalActivity
from tripet.providers.quota import Antigravity
from tripet.storage import SCHEMA_VERSION, Store
from tripet.system import credentials, process_runner
from tripet.system.diagnostics import redact
from tripet.system.watcher import LogWatcher
from tripet.ui.accounts import AccountsDialog
from tripet.ui.window import PetWindow

ROOT = Path(__file__).resolve().parents[1]


def test_version_single_source():
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["version"] == __version__
    for rel in (
        "src/tripet/providers/quota/codex.py",
        "src/tripet/ui/panel.py",
        "scripts/bundle.py",
        "scripts/report.py",
    ):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "__version__" in text
        assert "0.6.1" not in text


def test_store_migration_and_backup_rollback(tmp_path):
    db_path = tmp_path / "tripet.sqlite3"
    with closing(sqlite3.connect(db_path)) as db, db:
        db.executescript("""
            CREATE TABLE kv(k TEXT PRIMARY KEY, v TEXT);
            CREATE TABLE tasks(sid TEXT PRIMARY KEY, record TEXT, stamp REAL, seen TEXT, viewed REAL);
            CREATE TABLE dialogue(id TEXT PRIMARY KEY, role TEXT, stamp REAL, body BLOB);
        """)
        db.execute("INSERT INTO kv VALUES('pet', '\"星猫娘\"')")
        db.execute("INSERT INTO kv VALUES('personality/白龙娘', '\"傲娇\"')")
        db.execute("INSERT INTO dialogue VALUES('t1', '鲸鱼女仆', 1.0, x'0102')")

    store = Store(tmp_path)
    assert store.schema_version == SCHEMA_VERSION
    assert not store.recovered
    assert (tmp_path / "tripet.sqlite3.v0.bak").is_file()
    assert store.get("pet") == "Gemini"
    assert store.get("personality/GPT") == "傲娇"
    with closing(store.connect()) as db:
        assert db.execute("SELECT role FROM dialogue WHERE id='t1'").fetchone() == ("DeepSeek",)

    # Failed future migration must roll back and restore pre-migration data cleanly.
    def broken_future(db):
        db.execute("INSERT OR REPLACE INTO kv VALUES('pet', '\"CORRUPTED\"')")
        raise RuntimeError("boom")

    future_ver = SCHEMA_VERSION + 1
    with pytest.raises(RuntimeError, match="boom"):
        Store(
            tmp_path,
            migrations=[
                *[(v, lambda d: None) for v in range(1, future_ver)],
                (future_ver, broken_future),
            ],
        )

    reopened = Store(tmp_path)
    assert reopened.schema_version == SCHEMA_VERSION
    assert reopened.get("pet") == "Gemini"


def test_store_corrupt_db_quarantine_and_recovery(tmp_path):
    db_path = tmp_path / "tripet.sqlite3"
    db_path.write_bytes(b"not a valid sqlite database header" * 64)
    store = Store(tmp_path)
    assert store.recovered is True
    assert store.recovery_backup is not None and store.recovery_backup.is_file()
    assert store.schema_version == SCHEMA_VERSION
    store.set("ok", True)
    assert store.get("ok") is True


def test_diagnostics_redaction_and_export(tmp_path, qapp):
    raw = (
        f"Bearer sk-secret{1234567890}abcdef at {Path.home() / 'secret.txt'} "
        "user@example.com https://api.example.com/v1?api_key=AIzaSyDummyKey123456789"
    )
    cleaned = redact(raw)
    assert "sk-secret" not in cleaned
    assert "AIzaSyDummy" not in cleaned
    assert "user@example.com" not in cleaned
    assert Path.home().name not in cleaned

    store = Store(tmp_path)
    store.set("local_packs", False)
    c = Controller(store)
    c.diagnostics.log_exception("test", ValueError(raw))
    c.diagnostics.record_provider("Codex", True, 120.5)
    c.diagnostics.record_pause(True, "fullscreen")
    c.diagnostics.record_pause(False, "")

    dest = tmp_path / "diag.json"
    c.diagnostics.export(dest, c)
    text = dest.read_text(encoding="utf-8")
    assert "sk-secret" not in text
    assert "user@example.com" not in text
    payload = json.loads(text)
    assert payload["app_version"] == __version__
    assert payload["storage"]["schema_version"] == SCHEMA_VERSION
    assert payload["providers"]["Codex"]["stats"]["ok"] == 1
    assert any(
        ev["event"] == "pause" and ev["reason"] == "fullscreen" for ev in payload["pause_history"]
    )
    assert any(
        ev["event"] == "resume" and ev["reason"] == "fullscreen" for ev in payload["pause_history"]
    )
    c.diagnostics.close()


def test_animation_pause_reasons_and_watchdog(qtbot, tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.set("local_packs", False)
    c = Controller(store)
    monkeypatch.setattr(c, "poll", lambda force=False: None)
    win = PetWindow(c)
    qtbot.addWidget(win)
    win.show()

    win.pause(True, "locked")
    assert win.active_pause_reason() == "locked"
    win.pause(True, "suspended")
    assert win.active_pause_reason() == "suspended"
    win.pause(False, "")
    assert win.active_pause_reason() == ""

    win.behavior.change_mode("capsule")
    assert win.active_pause_reason() == "capsule"
    win.behavior.change_mode("full")
    assert win.active_pause_reason() == ""

    # Simulate an unexpected animation timer stop and verify watchdog auto-recovers.
    win.sprite.timer.stop()
    win.behavior.flags["fullscreen"] = False
    win.behavior.check()
    assert win.sprite.timer.isActive()
    events = list(c.diagnostics.pause_events)
    assert any(e["reason"] == "locked" for e in events)
    assert any(e["reason"] == "suspended" for e in events)
    assert any(e["reason"] == "capsule" for e in events)
    assert any(e["event"] == "unexpected_stop" and e["recovered"] for e in events)
    c.diagnostics.close()


def test_frame_cache_and_player_release_and_tick_dirty(qapp):
    clip = Clip("待机", ASSETS / "sample.webp", "基础")
    pack = Pack("test", {"idle": clip}, {"idle": ("idle",)}, "bundled")
    player = Player(pack, QSize(128, 128))
    # Immediately after start, due is in the future so tick() should report no frame change.
    assert player.tick("idle") is False
    # Force due to elapse -> tick() advances frame and reports True.
    player.due = time.perf_counter() - 1.0
    assert player.tick("idle") is True
    player.close()
    assert player.cache is None
    assert player.prev_frame is None

    fc = FrameCache(ASSETS / "sample.webp", display_size=QSize(128, 128))
    fc.close()
    assert fc.reader is None
    assert fc.loop is None


def test_panel_quota_dedup_and_status_badges(qtbot, tmp_path):
    store = Store(tmp_path)
    store.set("local_packs", False)
    c = Controller(store)
    now = time.time()
    c.publish("Codex", Snapshot([WindowBucket("Codex", "5 小时", 80, reset=now + 3600)], timestamp=now))
    c.errors["Antigravity"] = "检查 agy ≥ 1.5.22 和 Google 登录"
    c.fail["Antigravity"] = 1
    c.due["Antigravity"] = time.monotonic() + 30

    win = PetWindow(c)
    qtbot.addWidget(win)
    win.show_panel(0)
    first_widget = win.panel.scroll.widget()
    texts = [lbl.text() for lbl in first_widget.findChildren(QLabel)]
    assert any(t.startswith("正常 ·") for t in texts)
    assert any("连接异常" in t or t.startswith("异常 ·") for t in texts)
    assert "检查 agy ≥ 1.5.22 和 Google 登录" in texts

    # Unchanged refresh must NOT rebuild the scroll content widget.
    win.panel.refresh_data()
    assert win.panel.scroll.widget() is first_widget

    # Changing quota data DOES rebuild with new values.
    c.publish(
        "Codex", Snapshot([WindowBucket("Codex", "5 小时", 65, reset=now + 3600)], timestamp=now + 5)
    )
    win.panel.refresh_data()
    assert win.panel.scroll.widget() is not first_widget
    c.diagnostics.close()


def test_refresh_presets_and_per_platform_intervals(tmp_path, qapp):
    store = Store(tmp_path)
    c = Controller(store)
    assert c.refresh_policy["preset"] == "balanced"
    assert c.idle_interval("Codex") == 300

    c.apply_refresh_preset("saver")
    assert c.idle_interval("Codex") == REFRESH_PRESETS["saver"]["idle"]["Codex"]
    assert c.idle_interval("Antigravity") == 900

    c.set_platform_interval("DeepSeek", 120)
    assert c.refresh_policy["preset"] == "custom"
    assert c.idle_interval("DeepSeek") == 120

    # Reload from store preserves custom policy.
    c2 = Controller(store)
    assert c2.refresh_policy["preset"] == "custom"
    assert c2.idle_interval("DeepSeek") == 120
    assert c2.idle_interval("Antigravity") == 900
    c.diagnostics.close()
    c2.diagnostics.close()


def test_quota_recovery_notification_deduplicated(tmp_path, qapp):
    store = Store(tmp_path)
    c = Controller(store)
    alerts = []
    c.alert.connect(lambda mode, msg: alerts.append((mode, msg)))
    now = time.time()
    cycle1_reset = now + 7200
    cycle2_reset = now + 25200

    # Drop low -> warning
    c.publish(
        "Codex", Snapshot([WindowBucket("Codex", "5 小时", 10, reset=cycle1_reset)], timestamp=now)
    )
    assert ("warning", "Codex 剩余额度偏低") in alerts
    alerts.clear()

    # Recover in cycle1 -> happy recovery alert ONCE
    c.publish(
        "Codex", Snapshot([WindowBucket("Codex", "5 小时", 100, reset=cycle1_reset)], timestamp=now + 60)
    )
    assert alerts == [("happy", "Codex 额度已恢复")]
    alerts.clear()

    # Simulate restart / replay within the SAME cycle1 reset window -> must NOT fire duplicate recovery
    c2 = Controller(store)
    alerts2 = []
    c2.alert.connect(lambda mode, msg: alerts2.append((mode, msg)))
    c2.warnings["Codex"] = 1
    c2.publish(
        "Codex",
        Snapshot([WindowBucket("Codex", "5 小时", 100, reset=cycle1_reset)], timestamp=now + 120),
    )
    assert alerts2 == []

    # Drop low again and recover in a NEW cycle2 -> notifies once for cycle2
    c2.publish(
        "Codex", Snapshot([WindowBucket("Codex", "5 小时", 5, reset=cycle2_reset)], timestamp=now + 180)
    )
    alerts2.clear()
    c2.publish(
        "Codex",
        Snapshot([WindowBucket("Codex", "5 小时", 100, reset=cycle2_reset)], timestamp=now + 240),
    )
    assert alerts2 == [("happy", "Codex 额度已恢复")]
    c.diagnostics.close()
    c2.diagnostics.close()


def test_codex_parallel_turns_and_long_reasoning_heartbeat(tmp_path):
    store = Store(tmp_path)
    home = tmp_path / ".codex"
    sess_dir = home / "sessions"
    sess_dir.mkdir(parents=True)
    sid = str(uuid4())
    log = sess_dir / "session.jsonl"
    now = time.time()

    def ts(offset):
        return datetime.fromtimestamp(now + offset).astimezone().isoformat()

    lines = [
        {"type": "session_meta", "payload": {"id": sid, "cwd": "D:/projA"}},
        {
            "type": "event_msg",
            "timestamp": ts(-20),
            "payload": {"type": "turn_started", "turn_id": "t1"},
        },
        {
            "type": "event_msg",
            "timestamp": ts(-15),
            "payload": {"type": "turn_started", "turn_id": "t2"},
        },
        # Completing t1 must NOT terminate still-running parallel turn t2
        {
            "type": "event_msg",
            "timestamp": ts(-10),
            "payload": {"type": "turn_complete", "turn_id": "t1"},
        },
        # Heartbeat token_count keeps long-reasoning t2 fresh
        {"type": "event_msg", "timestamp": ts(-2), "payload": {"type": "token_count", "turn_id": "t2"}},
    ]
    log.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")

    prov = CodexActivityProvider(store, home=home)
    tasks = prov.scan()
    assert len(tasks) == 1
    assert tasks[0].state == "thinking"
    assert tasks[0].turn == "t2"
    assert quiet_limit_for("thinking") == 1800

    # Now complete t2 -> transitions cleanly to done
    with log.open("a", encoding="utf-8") as f:
        f.write(
            json.dumps(
                {
                    "type": "event_msg",
                    "timestamp": ts(0),
                    "payload": {"type": "turn_complete", "turn_id": "t2"},
                }
            )
            + "\n"
        )
    tasks = prov.scan()
    assert tasks[0].state == "done"


def test_external_agy_error_and_checkpoint_events(tmp_path):
    brain = tmp_path / "agy" / "brain" / "conv-1" / ".system_generated" / "logs"
    brain.mkdir(parents=True)
    transcript = brain / "transcript.jsonl"
    now = time.time()

    def iso(offset):
        return datetime.fromtimestamp(now + offset).astimezone().isoformat()

    def emit(obj):
        with transcript.open("a", encoding="utf-8") as f:
            f.write(json.dumps(obj) + "\n")

    ext = ExternalActivity([tmp_path / "agy"], tmp_path / "bridge", tmp_path / "dsh")
    emit({"type": "USER_INPUT", "status": "DONE", "created_at": iso(-5)})
    act = ext.scan()
    assert act.active == {"Antigravity"}
    assert act.states["Antigravity"] == "thinking"

    emit({"type": "CHECKPOINT", "status": "DONE", "created_at": iso(-3)})
    assert ext.scan().active == {"Antigravity"}

    emit({"type": "ERROR_MESSAGE", "status": "DONE", "created_at": iso(-1)})
    act = ext.scan()
    assert not act.active
    assert act.finished == {"Antigravity"}
    assert act.errored == {"Antigravity"}


def test_agy_skips_version_subprocess_on_success(monkeypatch, tmp_path):
    fake_exe = tmp_path / "agy.exe"
    fake_exe.write_bytes(b"exe")
    calls = []

    def fake_run(argv, *args, **kwargs):
        calls.append(argv)
        if "--version" in argv:
            return b"1.5.30\n"
        return json.dumps(
            {
                "command": {
                    "data": {
                        "groups": [
                            {
                                "name": "Gemini",
                                "buckets": [{"id": "g5", "window": "5h", "remaining_fraction": 0.9}],
                            }
                        ]
                    }
                }
            }
        ).encode()

    monkeypatch.setattr("tripet.providers.quota.resolve", lambda tool: [str(fake_exe)])
    monkeypatch.setattr("tripet.providers.quota.run", fake_run)
    agy = Antigravity()
    snap = agy.fetch()
    assert snap.windows[0].percent == 90.0
    assert [cmd[1:] for cmd in calls] == [["login", "--status"], ["usage", "--json"]]
    assert all("--version" not in cmd for cmd in calls)


def test_process_runner_timeout_reaps_grandchild(tmp_path):
    pid_file = tmp_path / "grandchild.pid"
    script = (
        "import subprocess, sys, time\n"
        "from pathlib import Path\n"
        f"p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        f"Path({str(pid_file)!r}).write_text(str(p.pid))\n"
        "time.sleep(30)\n"
    )
    with pytest.raises(TimeoutError):
        process_runner.run([sys.executable, "-c", script], timeout=0.8)

    assert pid_file.is_file()
    grandchild_pid = int(pid_file.read_text().strip())
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and psutil.pid_exists(grandchild_pid):
        time.sleep(0.05)
    assert not psutil.pid_exists(grandchild_pid)


def test_multi_deepseek_key_profiles_and_isolation(tmp_path, monkeypatch, qtbot):
    vault: dict[str, str] = {}
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.setattr(credentials, "_read_target", lambda t: vault.get(t, ""))
    monkeypatch.setattr(
        credentials,
        "_write_target",
        lambda t, k: vault.pop(t, None) if not k else vault.__setitem__(t, k),
    )

    store = Store(tmp_path)
    store.set("local_packs", False)
    c = Controller(store)

    p1 = credentials.add_deepseek_profile(store, "个人", "sk-personal-1111")
    p2 = credentials.add_deepseek_profile(store, "公司", "sk-company-2222", activate=False)
    assert credentials.api_key(store) == "sk-personal-1111"
    # Raw key must never appear in SQLite kv metadata.
    raw_profiles = json.dumps(store.get("deepseek_profiles"))
    assert "sk-personal-1111" not in raw_profiles
    assert "sk-company-2222" not in raw_profiles

    scope2 = credentials.select_deepseek_profile(store, p2["id"])
    assert scope2 == p2["scope"]
    assert credentials.api_key(store) == "sk-company-2222"

    # AccountsDialog builds cleanly with multi-profile combo.
    win = PetWindow(c)
    qtbot.addWidget(win)
    dlg = AccountsDialog(win.panel)
    qtbot.addWidget(dlg)
    assert dlg.ds_combo is not None
    assert dlg.ds_combo.count() == 2

    # Deleting active profile falls back to remaining profile cleanly.
    fallback_scope = credentials.delete_deepseek_profile(store, p2["id"])
    assert fallback_scope == p1["scope"]
    assert credentials.api_key(store) == "sk-personal-1111"
    c.diagnostics.close()


def test_log_watcher_dirty_triggers_scan(tmp_path, qtbot):
    codex = tmp_path / ".codex"
    (codex / "sessions").mkdir(parents=True)
    bridge = tmp_path / "bridge"
    bridge.mkdir()
    watcher = LogWatcher(codex, [], bridge, tmp_path / "dsh")
    seen = []
    watcher.dirty.connect(seen.append)
    watcher.start()
    try:
        (bridge / "dsh-1.jsonl").write_text('{"ts": 1, "event": "turn/start"}\n', encoding="utf-8")
        qtbot.waitUntil(lambda: "external" in seen, timeout=2500)
        assert "external" in seen
    finally:
        watcher.stop()
        # Clean up os env side effects if any
        os.environ.pop("TRIPET_TEST_DUMMY", None)

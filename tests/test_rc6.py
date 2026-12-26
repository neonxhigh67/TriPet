import json
import os
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from tripet.core.controller import Controller
from tripet.providers.activity import CodexActivityProvider
from tripet.providers.activity.external import ExternalActivity
from tripet.storage import Store
from tripet.system.watcher import LogWatcher


def test_native_deepseek_wakes_even_without_directory_notifications(tmp_path, monkeypatch):
    home = tmp_path / "dsh"
    folder = home / "user" / "project"
    folder.mkdir(parents=True)
    archive = folder / "session-first.jsonl.zstd"
    archive.touch()
    now = time.time()
    os.utime(archive, (now - 7200, now - 7200))
    scanner = ExternalActivity([], tmp_path / "bridge", home)
    assert not scanner.scan().active
    assert str(archive) in scanner.watch_files
    archive.write_bytes(b"updated")
    monkeypatch.setattr(time, "time", lambda: now + 10)
    assert scanner.scan().active == {"DeepSeek"}
    monkeypatch.setattr(time, "time", lambda: now + 21)
    assert not scanner.scan().active
    new = folder / "session-second.jsonl.zstd"
    new.touch()
    os.utime(new, (now + 20, now + 20))
    assert scanner.scan().active == {"DeepSeek"}


def test_old_codex_append_with_other_hot_session(tmp_path):
    home = tmp_path / "codex"
    root = home / "sessions"
    folder = root / (datetime.now() - timedelta(days=4)).strftime("%Y/%m/%d")
    folder.mkdir(parents=True)
    resumed = folder / "old.jsonl"
    sid = str(uuid4())
    now = datetime.now(UTC)

    def event(kind, when):
        return (
            json.dumps({"type": "event_msg", "timestamp": when.isoformat(), "payload": {"type": kind}})
            + "\n"
        )

    def meta(key):
        return json.dumps({"type": "session_meta", "payload": {"id": key}}) + "\n"

    old = now - timedelta(days=4)
    resumed.write_text(meta(sid) + event("task_complete", old))
    os.utime(resumed, (old.timestamp(), old.timestamp()))
    (root / "new.jsonl").write_text(meta(str(uuid4())) + event("task_complete", now))
    provider = CodexActivityProvider(Store(tmp_path / "data"), home)
    assert not provider.scan_live()[2]
    assert str(resumed) in provider.watch_files
    assert not provider._discover_paths(root, provider.next_search + 1)
    with resumed.open("a") as f:
        f.write(event("task_started", now))
    assert [t.sid for t in provider.scan_live()[2]] == [sid]


def test_nested_archive_watch_and_release(tmp_path, qtbot):
    dsh = tmp_path / "dsh"
    file = dsh / "user" / "project" / "session-old.jsonl.zstd"
    file.parent.mkdir(parents=True)
    file.touch()
    old = time.time() - 5
    os.utime(file, (old, old))
    watcher = LogWatcher(tmp_path / "codex", [], tmp_path / "bridge", dsh)
    watcher.start()
    try:
        watcher.set_session_files("external", frozenset([str(file)]))
        with qtbot.waitSignal(watcher.dirty, timeout=3000) as signal:
            file.write_bytes(b"updated")
        assert signal.args == ["external"]
        watcher.set_session_files("external", frozenset())
        assert str(file) not in watcher._watched
    finally:
        watcher.stop()


def test_busy_scan_gets_one_followup_and_fast_fallback(tmp_path, qapp, monkeypatch):
    c = Controller(Store(tmp_path))
    jobs = []
    monkeypatch.setattr(c, "submit", lambda key, fn: jobs.append(key))
    try:
        c.busy.add("external")
        c.on_fs_dirty("external")
        c.on_fs_dirty("external")
        assert not jobs
        c.receive("external", OSError())
        assert jobs == ["external"]
        assert c.due["external"] - time.monotonic() <= 10
    finally:
        c.diagnostics.close()

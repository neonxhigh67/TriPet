"""Root-level CLI writes should not trigger a full cross-provider usage scan."""

from tripet.core.controller import Controller
from tripet.storage import Store
from tripet.system.watcher import LogWatcher


def test_root_hint_is_coalesced_with_real_log_change(qapp, tmp_path, monkeypatch):
    home = tmp_path / "codex"
    sessions = home / "sessions"
    sessions.mkdir(parents=True)
    index = home / "session_index.jsonl"
    index.touch()
    watcher = LogWatcher(home, [], tmp_path / "bridge", tmp_path / "dsh")
    seen = []
    watcher.dirty.connect(seen.append)
    watcher.start()
    try:
        refreshes = []
        monkeypatch.setattr(watcher, "refresh_paths", lambda: refreshes.append(True))
        watcher._on_change(str(home))
        watcher._flush()
        assert seen == ["tasks_hint"]
        assert not refreshes
        watcher._on_change(str(home))
        watcher._on_change(str(sessions))
        watcher._flush()
        assert seen == ["tasks_hint", "tasks"]
        assert refreshes == [True]
    finally:
        watcher.stop()


def test_hints_detect_resumed_sessions_without_poll_or_index_storm(qapp, tmp_path, monkeypatch):
    c = Controller(Store(tmp_path))
    jobs = []
    monkeypatch.setattr(c, "submit", lambda name, fn: jobs.append(name))
    c._usage_dirty = False
    c.due["usage"] = float("inf")
    try:
        c.on_fs_dirty("tasks_hint")
        assert jobs == ["tasks"]
        c.sources["Codex"].add("logs")
        c.on_fs_dirty("tasks_hint")
        assert jobs == ["tasks"]
        assert not c._usage_dirty and c.due["usage"] == float("inf")
        c.on_fs_dirty("tasks")
        assert jobs == ["tasks", "tasks"]
        assert c._usage_dirty and c.due["usage"] < float("inf")
    finally:
        c.diagnostics.close()

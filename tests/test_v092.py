import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest

from tripet.storage import SCHEMA_VERSION, StorageError, Store, safety


def test_fail_closed(tmp_path, monkeypatch):
    s = Store(tmp_path)
    with closing(s.connect()) as db:
        db.execute(f"PRAGMA user_version={SCHEMA_VERSION + 1}")
    with pytest.raises(StorageError):
        Store(tmp_path)
    with closing(s.connect()) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION + 1
        db.execute("PRAGMA user_version=5")
    monkeypatch.setattr(safety.shutil, "disk_usage", lambda _: SimpleNamespace(free=0))
    with pytest.raises(StorageError):
        Store(tmp_path)
    monkeypatch.setattr(Store, "_backup_before_migration", lambda *_: None)
    with pytest.raises(StorageError):
        Store(tmp_path)
    with closing(s.connect()) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 5


def test_snapshot_wal_and_restore(tmp_path):
    s = Store(tmp_path)
    with s.settings_session():
        s.set("size", 125)
        snap = safety.backup(s)
        s.set("size", 150)
        with pytest.raises(StorageError):
            safety.restore_offline(s, snap)
    with closing(sqlite3.connect(snap)) as db:
        assert db.execute("SELECT v FROM kv WHERE k='size'").fetchone()[0] == "125"
    bad = tmp_path / "broken.bak"
    bad.write_bytes(b"not a database")
    with pytest.raises(sqlite3.DatabaseError):
        safety.restore_offline(s, bad)
    assert s.get("size") == 150
    safety.restore_offline(s, snap)
    assert Store(tmp_path).get("size") == 125


def test_preferences_whitelist(tmp_path):
    s = Store(tmp_path)
    s.set_many(
        {
            "size": 125,
            "scheme": "dark",
            "theme": "private",
            "deepseek_active": "private",
            "accounts/known": "private",
            "pack/GPT": "private",
            "token": "private",
        }
    )
    data = safety.preferences(s)
    assert "private" not in data and safety.parse_preferences(data)["size"] == 125
    for invalid in (
        '{"format":"tripet.preferences.v1","values":{"size":true}}',
        '{"format":"tripet.preferences.v1","values":{"token":"abc"}}',
    ):
        with pytest.raises(ValueError):
            safety.parse_preferences(invalid)


def test_multi_profile_local_data_and_erase(tmp_path, qapp):
    from tripet.core.controller import Controller
    from tripet.storage.privacy import remove_partition

    s = Store(tmp_path)
    c = Controller(s, migrate_keys=False)
    c.reset_balance("one")
    first = c.memory.add("account one", scope="shared")
    c.journal.record_turn("GPT", "one-turn")
    c.chat.select("GPT", "")
    c.chat.tid = "first"
    c.chat.history = [{"role": "user", "content": "one"}]
    c.chat.save()
    c.reset_balance("two")
    assert not c.memory.list_items() and not c.memory.select_for_prompt("GPT")
    assert c.memory.get(first.id) is None and not c.memory.delete(first.id)
    assert not c.journal.daily_rows() and not c.chat.threads()
    assert c.journal.record_turn("Gemini", "one-turn")
    second = c.memory.add("account two", scope="role", role="GPT")
    c.reset_balance("one")
    assert c.memory.list_items() == [first] and c.journal.daily_rows()[0].role == "GPT"
    assert c.chat.threads()[0][0] == "first"
    c.reset_balance("two")
    remove_partition(s, "one")
    assert c.memory.get(second.id) and c.journal.daily_rows()[0].role == "Gemini"
    c.reset_balance("one")
    assert not c.chat.threads() and not c.memory.list_items() and not c.journal.daily_rows()


def test_log_and_chat_opt_out(tmp_path, qapp, monkeypatch):
    from tripet.core.controller import Controller

    s = Store(tmp_path)
    s.set_many({"privacy/logs": False, "privacy/chat": False, "privacy/network": False})
    c = Controller(s, migrate_keys=False)
    requested = []
    monkeypatch.setattr(c, "submit", lambda k, f: requested.append(k))
    c.poll(force=True)
    c.on_fs_dirty("tasks")
    c.on_fs_dirty("external")
    assert not {"usage", "external", "tasks"}.intersection(requested)
    c.chat.select("GPT", "")
    c.chat.tid = "private"
    c.chat.save()
    with closing(s.connect()) as db:
        assert not db.execute("SELECT 1 FROM dialogue").fetchone()
    c.set_log_access(True)
    assert {"usage", "external", "tasks"} <= set(requested)
    c.pause(True)


def test_retention_replay_and_clear(tmp_path):
    import time

    from tripet.storage.privacy import clear_offline, prune
    from tripet.storage.usage import UsageIndex

    s = Store(tmp_path)
    idx = UsageIndex(s, tmp_path)
    now = time.time()
    old = now - 86400 * 8
    s.retention_days = 7
    with closing(s.connect()) as db, db:
        db.executemany("INSERT INTO account_balance VALUES('x','USD',?,'1','1','0')", [(old,), (now,)])
        db.execute(
            "INSERT INTO task_history(task_key,platform,state,updated) VALUES('a','Codex','done',?)",
            (old,),
        )
    assert prune(s, now=now) == 2
    assert list(idx._allowed([(0, 0, 0, old)])) == []
    with closing(s.connect()) as db:
        assert db.execute("SELECT stamp FROM account_balance").fetchall() == [(now,)]
    clear_offline(s, "usage")
    idx = UsageIndex(Store(tmp_path), tmp_path)
    assert not list(idx._allowed([(0, 0, 0, now - 1)]))


def test_v6_migration_preserves_offline_data(tmp_path):
    from tripet.core.journal import CompanionJournal
    from tripet.core.memory import MemoryStore
    from tripet.storage import MIGRATIONS

    s = Store(tmp_path, migrations=MIGRATIONS[:-1])
    with closing(s.connect()) as db, db:
        db.execute(
            "INSERT INTO memories(id,scope,content,created,updated) VALUES('x','shared','old',1,1)"
        )
        db.execute("INSERT INTO companion_daily(day,role,turns) VALUES('2026-01-01','GPT',3)")
    s = Store(tmp_path)
    assert (s.folder / "tripet.sqlite3.v6.bak").is_file()
    mem = MemoryStore(s)
    journal = CompanionJournal(s)
    assert mem.get("x") and journal.daily_rows("2026-01-01")[0].turns == 3
    mem.change_account("b")
    journal.change_account("b")
    assert not mem.get("x") and not journal.daily_rows("2026-01-01")


def test_restore_refuses_incomplete_snapshot(tmp_path):
    store = Store(tmp_path)
    store.set("size", 150)
    snapshot = safety.backup(store)
    with closing(sqlite3.connect(snapshot)) as db, db:
        db.execute("DROP TABLE memories")
    with pytest.raises(StorageError):
        safety.restore_offline(store, snapshot)
    assert store.get("size") == 150


def test_release_privacy_gate(tmp_path):
    from zipfile import ZipFile

    from scripts.audit_release import audit_zip, check_entry

    for name in [
        "../a",
        "b/.env.local",
        "a/AGENTS.md",
        "TriPet/keys.key",
        "a/db.sqlite3",
        "c/test.jsonl",
    ]:
        with pytest.raises(ValueError):
            check_entry(name, b"ok")
    with pytest.raises(ValueError):
        check_entry("TriPet/_internal/certifi/cacert.pem", b"fake")
    archive = tmp_path / "sample.zip"
    with ZipFile(archive, "w") as z:
        z.writestr("TriPet/README.md", b"sk-" + b"0" * 30)
    with pytest.raises(ValueError):
        audit_zip(archive)


def test_multi_profile_drafts_follow_visible_panel(tmp_path, qapp, qtbot):
    from tripet.core.controller import Controller
    from tripet.ui.window import PetWindow

    s = Store(tmp_path)
    s.set_many({"local_packs": False, "fullscreen": False, "music_link": False})
    c = Controller(s, migrate_keys=False)
    win = PetWindow(c)
    qtbot.addWidget(win)
    page = win.panel.chat
    c.reset_balance("one")
    c.chat.select("GPT", "")
    c.chat.set_draft("one")
    assert page.drafts is c.chat.drafts
    c.reset_balance("two")
    assert page.drafts is c.chat.drafts and not page.drafts
    c.reset_balance("one")
    assert page.drafts[("GPT", "")] == "one"
    win.closing = True
    win.sprite.release()
    c.diagnostics.close()


def test_restore_rejects_quarantined_staging(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.set("size", 150)
    snapshot = safety.backup(store)
    orig_init = Store._initialize

    def fake_init(self):
        orig_init(self)
        if self.folder != tmp_path:
            self.recovered = True

    monkeypatch.setattr(Store, "_initialize", fake_init)
    with pytest.raises(StorageError):
        safety.restore_offline(store, snapshot)
    assert store.get("size") == 150


def test_v6_migration_prefixes_legacy_journal_events(tmp_path):
    from tripet.core.journal import CompanionJournal
    from tripet.storage import MIGRATIONS

    s = Store(tmp_path, migrations=MIGRATIONS[:-1])
    with closing(s.connect()) as db, db:
        db.execute("INSERT INTO companion_daily(day,role,turns) VALUES('2026-01-01','GPT',1)")
        db.execute(
            "INSERT INTO companion_events(event_id,day,category,stamp) VALUES('journal:turn:e1','2026-01-01','journal_turn',1)"
        )
    s = Store(tmp_path)
    journal = CompanionJournal(s)
    assert not journal.record_turn("GPT", "e1")
    journal.clear()
    with closing(s.connect()) as db:
        assert not db.execute("SELECT 1 FROM companion_events WHERE category='journal_turn'").fetchone()


def test_remove_partition_on_fresh_store(tmp_path):
    from tripet.core.memory import MemoryStore
    from tripet.storage.privacy import remove_partition

    s = Store(tmp_path)
    mem = MemoryStore(s)
    mem.change_account("acct1")
    mem.add("secret note", scope="shared")
    remove_partition(s, "acct1")
    assert not mem.list_items()


def test_disable_log_access_clears_focus_and_skips_external_db(tmp_path, qapp, monkeypatch):
    import time

    from tripet.core.controller import Controller
    from tripet.core.focus import LiveTask

    s = Store(tmp_path)
    c = Controller(s, migrate_keys=False)
    c.ext_rows = (LiveTask(platform="Antigravity", sid="s1", turn="t1", state="working", stamp=time.time()),)
    c.refresh_focus()
    assert c.focus.primary is not None
    called = []
    monkeypatch.setattr(c.usage, "agy_projects", lambda base: called.append(base) or {"s1": "C:/proj"})
    c.set_log_access(False)
    assert c.focus.primary is None and not c.focus.rows
    assert c.project_for_live("Antigravity", "s1") == ""
    assert not called
    c.pause(True)
    c.diagnostics.close()


def test_shutdown_keeps_diagnostics_open_for_on_exit(tmp_path, qapp, qtbot, monkeypatch):
    from PySide6.QtWidgets import QApplication

    from tripet.core.controller import Controller
    from tripet.ui.window import PetWindow

    s = Store(tmp_path)
    s.set_many({"local_packs": False, "fullscreen": False, "music_link": False})
    c = Controller(s, migrate_keys=False)
    win = PetWindow(c)
    qtbot.addWidget(win)
    monkeypatch.setattr(QApplication, "quit", lambda: None)
    s.on_exit = lambda: None
    win.shutdown()
    assert c.diagnostics._logger is not None
    c.diagnostics.close()

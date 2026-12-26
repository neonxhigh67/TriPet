import json
import shutil
import sqlite3
import threading
import time
from contextlib import closing, contextmanager, nullcontext, suppress
from dataclasses import asdict
from pathlib import Path

from tripet.core.models import Task

from .safety import StorageError, checked_copy, replace_closed_database

SCHEMA_VERSION = 7
LEGACY_PET_NAMES = {
    "白龙娘": "GPT",
    "星猫娘": "Gemini",
    "鲸鱼女仆": "DeepSeek",
}


def _migrate_v1(db: sqlite3.Connection):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
        CREATE TABLE IF NOT EXISTS tasks(sid TEXT PRIMARY KEY, record TEXT, stamp REAL, seen TEXT, viewed REAL);
    """)


def _migrate_v2(db: sqlite3.Connection):
    # Normalize legacy character names in kv settings and encrypted dialogue table if present.
    row = db.execute("SELECT v FROM kv WHERE k='pet'").fetchone()
    if row:
        with suppress(ValueError):
            val = json.loads(row[0])
            if isinstance(val, str) and val in LEGACY_PET_NAMES:
                db.execute(
                    "INSERT OR REPLACE INTO kv VALUES('pet', ?)",
                    (json.dumps(LEGACY_PET_NAMES[val], ensure_ascii=False),),
                )
    for old, new in LEGACY_PET_NAMES.items():
        for prefix in ("personality/", "pack/"):
            db.execute(
                "INSERT OR IGNORE INTO kv(k,v) SELECT ?,v FROM kv WHERE k=?",
                (prefix + new, prefix + old),
            )
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "dialogue" in tables:
        for old, new in LEGACY_PET_NAMES.items():
            db.execute("UPDATE dialogue SET role=? WHERE role=?", (new, old))


def _migrate_v3(db: sqlite3.Connection):
    # Ensure indexes and platform column on usage_event if already created by earlier versions.
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    db.execute("CREATE INDEX IF NOT EXISTS tasks_stamp ON tasks(stamp DESC)")
    if "usage_event" in tables:
        cols = {row[1] for row in db.execute("PRAGMA table_info(usage_event)")}
        if "platform" not in cols:
            db.execute("ALTER TABLE usage_event ADD COLUMN platform TEXT NOT NULL DEFAULT 'Codex'")
        db.execute("CREATE INDEX IF NOT EXISTS daily_usage_platform ON usage_event(platform, day)")


def _migrate_v4(db: sqlite3.Connection):
    # v0.8.0: local controllable memory, companion daily journal, dedup events, and nurture state.
    db.executescript("""
        CREATE TABLE IF NOT EXISTS memories(
            id TEXT PRIMARY KEY,
            scope TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT '',
            project TEXT NOT NULL DEFAULT '',
            kind TEXT NOT NULL DEFAULT 'preference',
            content TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT 'manual',
            approved INTEGER NOT NULL DEFAULT 1,
            created REAL NOT NULL,
            updated REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS memories_lookup ON memories(approved, scope, role, project);

        CREATE TABLE IF NOT EXISTS companion_daily(
            day TEXT NOT NULL,
            role TEXT NOT NULL,
            active_seconds REAL NOT NULL DEFAULT 0,
            turns INTEGER NOT NULL DEFAULT 0,
            interactions INTEGER NOT NULL DEFAULT 0,
            chat_turns INTEGER NOT NULL DEFAULT 0,
            updated REAL NOT NULL DEFAULT 0,
            PRIMARY KEY(day, role)
        );

        CREATE TABLE IF NOT EXISTS companion_events(
            event_id TEXT PRIMARY KEY,
            day TEXT NOT NULL,
            category TEXT NOT NULL,
            stamp REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS companion_events_day ON companion_events(day, category);

        CREATE TABLE IF NOT EXISTS companion_state(
            role TEXT PRIMARY KEY,
            affection INTEGER NOT NULL DEFAULT 20,
            mood INTEGER NOT NULL DEFAULT 75,
            vitality INTEGER NOT NULL DEFAULT 80,
            days INTEGER NOT NULL DEFAULT 0,
            last_day TEXT NOT NULL DEFAULT '',
            unlocked TEXT NOT NULL DEFAULT '[]',
            updated REAL NOT NULL DEFAULT 0
        );
    """)


def _migrate_v5(db: sqlite3.Connection):
    # v0.8.1: pet-to-pet relationship affinity and collaboration stats (separate from user affection).
    db.executescript("""
        CREATE TABLE IF NOT EXISTS pet_relations(
            pair_key TEXT PRIMARY KEY,
            role_a TEXT NOT NULL,
            role_b TEXT NOT NULL,
            affinity INTEGER NOT NULL DEFAULT 20,
            coop_count INTEGER NOT NULL DEFAULT 0,
            chat_count INTEGER NOT NULL DEFAULT 0,
            last_event TEXT NOT NULL DEFAULT '',
            updated REAL NOT NULL DEFAULT 0
        );
    """)


def _migrate_v6(db: sqlite3.Connection):
    # v0.9.0: multi-platform task history, historical price table, and historical exchange rates.
    db.executescript("""
        CREATE TABLE IF NOT EXISTS task_history(
            task_key TEXT PRIMARY KEY,
            platform TEXT NOT NULL,
            sid TEXT NOT NULL DEFAULT '',
            turn TEXT NOT NULL DEFAULT '',
            title TEXT NOT NULL DEFAULT '',
            project TEXT NOT NULL DEFAULT '',
            state TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT '',
            started REAL NOT NULL DEFAULT 0,
            updated REAL NOT NULL DEFAULT 0,
            finished REAL NOT NULL DEFAULT 0,
            duration_s REAL NOT NULL DEFAULT 0,
            unread INTEGER NOT NULL DEFAULT 0,
            summary_only INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS task_history_updated ON task_history(updated DESC);
        CREATE INDEX IF NOT EXISTS task_history_platform_project ON task_history(platform, project);

        CREATE TABLE IF NOT EXISTS price_history(
            model TEXT NOT NULL,
            effective_from TEXT NOT NULL,
            input_usd REAL NOT NULL,
            cache_read_usd REAL NOT NULL,
            cache_write_usd REAL NOT NULL,
            output_usd REAL NOT NULL,
            source TEXT NOT NULL DEFAULT 'user',
            PRIMARY KEY(model, effective_from, source)
        );
        CREATE INDEX IF NOT EXISTS price_history_lookup ON price_history(model, effective_from);

        CREATE TABLE IF NOT EXISTS exchange_history(
            effective_from TEXT NOT NULL,
            rate REAL NOT NULL,
            source TEXT NOT NULL DEFAULT 'manual',
            updated REAL NOT NULL DEFAULT 0,
            PRIMARY KEY(effective_from, source)
        );
    """)


def _migrate_v7(db):
    # Never infer an owner for pre-upgrade memories. They remain in the offline partition.
    _migrate_v4(db)
    if "account" not in {row[1] for row in db.execute("PRAGMA table_info(memories)")}:
        db.execute("ALTER TABLE memories ADD COLUMN account TEXT NOT NULL DEFAULT ''")
    db.execute("CREATE INDEX IF NOT EXISTS memory_owner ON memories(account,approved,role)")
    if "account" not in {row[1] for row in db.execute("PRAGMA table_info(companion_daily)")}:
        db.execute("BEGIN IMMEDIATE")
        db.execute("ALTER TABLE companion_daily RENAME TO old_companion_daily")
        db.execute("""CREATE TABLE companion_daily(
            day TEXT NOT NULL, role TEXT NOT NULL, active_seconds REAL NOT NULL DEFAULT 0,
            turns INTEGER NOT NULL DEFAULT 0, interactions INTEGER NOT NULL DEFAULT 0,
            chat_turns INTEGER NOT NULL DEFAULT 0, updated REAL NOT NULL DEFAULT 0,
            account TEXT NOT NULL DEFAULT '', PRIMARY KEY(day,role,account))""")
        db.execute("""INSERT INTO companion_daily(
            day, role, active_seconds, turns, interactions, chat_turns, updated, account
        ) SELECT day, role, active_seconds, turns, interactions, chat_turns, updated, ''
          FROM old_companion_daily""")
        db.execute("DROP TABLE old_companion_daily")
    # Prefix legacy v6 journal dedup events so the offline '' partition matches and clears them.
    db.execute("""UPDATE OR IGNORE companion_events
                  SET event_id='/' || event_id
                  WHERE category LIKE 'journal_%' AND instr(event_id,'/')=0""")
    db.execute("""DELETE FROM companion_events
                  WHERE category LIKE 'journal_%' AND instr(event_id,'/')=0""")


MIGRATIONS = (
    (1, _migrate_v1),
    (2, _migrate_v2),
    (3, _migrate_v3),
    (4, _migrate_v4),
    (5, _migrate_v5),
    (6, _migrate_v6),
    (7, _migrate_v7),
)


class IntegrityFailure(sqlite3.DatabaseError):
    pass


class Store:
    def __init__(self, folder, *, migrations=None):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.path = self.folder / "tripet.sqlite3"
        self.first_run = not self.path.exists()
        self.on_exit = None
        self.recovered = False
        self.recovery_backup: Path | None = None
        self.schema_version = 0
        self._settings = threading.local()
        self._position_tokens = {}
        self._tasks_lock = threading.Lock()
        self._tasks_rev = 0
        self._migrations = tuple(migrations) if migrations is not None else MIGRATIONS
        self._initialize()
        self.retention_days = self.get("privacy/retention", 0)
        self.tasks_after = self.get("privacy/tasks_after", 0)
        self.usage_after = self.get("privacy/usage_after", 0)

    def connect(self):
        db = sqlite3.connect(self.path, timeout=3)
        try:
            db.execute("PRAGMA synchronous=NORMAL")
        except sqlite3.DatabaseError:
            db.close()
            raise
        return db

    def _quarantine_corrupt(self):
        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup = self.folder / f"tripet.sqlite3.corrupt-{stamp}"
        counter = 1
        while backup.exists():
            backup = self.folder / f"tripet.sqlite3.corrupt-{stamp}-{counter}"
            counter += 1
        for suffix in ("", "-wal", "-shm"):
            src = Path(str(self.path) + suffix)
            if src.exists():
                dst = Path(str(backup) + suffix)
                shutil.move(str(src), str(dst))
        self.recovered = True
        self.recovery_backup = backup

    def _backup_before_migration(self, old_version: int) -> Path | None:
        if not self.path.is_file() or self.path.stat().st_size == 0:
            return None
        backup = self.folder / f"tripet.sqlite3.v{old_version}.bak"
        return checked_copy(self.path, backup)

    def _restore_backup(self, backup):
        if backup is None or not backup.is_file():
            raise StorageError("未找到可恢复的迁移备份。请保留原始文件。")
        replace_closed_database(backup, self.path)

    def _check_integrity(self, db: sqlite3.Connection):
        row = db.execute("PRAGMA quick_check").fetchone()
        if not row or row[0] != "ok":
            raise IntegrityFailure("数据库完整性检查失败")

    def _initialize(self):
        target = self._migrations[-1][0] if self._migrations else SCHEMA_VERSION
        existed = self.path.is_file() and self.path.stat().st_size > 0
        try:
            with closing(self.connect()) as db:
                if existed:
                    self._check_integrity(db)
                current = int(db.execute("PRAGMA user_version").fetchone()[0])
                if current > target:
                    raise StorageError("数据库版本高于当前程序，请使用新版程序打开，或恢复兼容备份。")
                db.execute("PRAGMA journal_mode=WAL")
        except sqlite3.DatabaseError as exc:
            if not isinstance(exc, IntegrityFailure) and getattr(
                exc, "sqlite_errorcode", 0
            ) & 255 not in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
                raise
            self._quarantine_corrupt()
            existed = False
            with closing(self.connect()) as db:
                db.execute("PRAGMA journal_mode=WAL")
                current = int(db.execute("PRAGMA user_version").fetchone()[0])
        if current == target:
            with closing(self.connect()) as db:
                _migrate_v1(db)
            self.schema_version = current
            return
        backup = self._backup_before_migration(current) if existed else None
        if existed and (backup is None or not backup.is_file()):
            raise StorageError("创建迁移备份失败，已停止升级。请检查空间和写入权限。")
        try:
            with closing(self.connect()) as db:
                db.execute("PRAGMA journal_mode=WAL")
                for ver, fn in self._migrations:
                    if ver <= current:
                        continue
                    with db:
                        fn(db)
                        db.execute(f"PRAGMA user_version={int(ver)}")
                    current = ver
            self.schema_version = current
        except Exception:
            if existed:
                self._restore_backup(backup)
            raise

    @contextmanager
    def settings_session(self):
        # Keep WAL open for the lifetime of the UI. Closing the last connection
        # otherwise checkpoints and removes WAL files on every quota update.
        with closing(self.connect()) as db:
            self._settings.db = db
            try:
                yield
            finally:
                del self._settings.db

    def session_db(self):
        """Borrow the UI connection or privately open and close a worker connection."""
        db = getattr(self._settings, "db", None)
        return nullcontext(db) if db is not None else closing(self.connect())

    def get(self, key, default=None):
        with self.session_db() as db:
            row = db.execute("SELECT v FROM kv WHERE k=?", (key,)).fetchone()
            try:
                return json.loads(row[0]) if row else default
            except ValueError:
                return default

    def set(self, key, value):
        if key.startswith("multipet/pos/"):
            self._position_tokens.pop(key, None)
        self.set_many({key: value})

    def position_batch(self, positions):
        """Snapshot on the GUI thread. Recheck after acquiring SQLite's writer lock.

        A subsequent drag or screen change supersedes queued screen corrections.
        Once the transaction has started any later drag will commit after it.
        """
        token = object()
        snapshot = {key: json.dumps(value) for key, value in positions.items()}
        for key in snapshot:
            self._position_tokens[key] = token

        def persist():
            with closing(self.connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                db.executemany(
                    "INSERT OR REPLACE INTO kv VALUES(?,?)",
                    [(k, v) for k, v in snapshot.items() if self._position_tokens.get(k) is token],
                )

        return persist

    def set_many(self, settings):
        """Commit related settings in one transaction."""
        with self.session_db() as db, db:
            db.executemany(
                "INSERT OR REPLACE INTO kv VALUES(?,?)",
                [(key, json.dumps(value, ensure_ascii=False)) for key, value in settings.items()],
            )

    def update(self, items):
        from .privacy import task_cutoff

        cutoff = task_cutoff(self)
        with closing(self.connect()) as db, db:
            for t in items:
                if t.stamp < cutoff:
                    continue
                db.execute(
                    """INSERT INTO tasks VALUES (?,?,?, ?,0)
                  ON CONFLICT(sid) DO UPDATE SET record=excluded.record,stamp=excluded.stamp
                  WHERE excluded.stamp>=tasks.stamp""",
                    (
                        t.sid,
                        json.dumps(asdict(t)),
                        t.stamp,
                        None if t.unread or t.state not in ("done", "error") else t.turn,
                    ),
                )
        with self._tasks_lock:
            self._tasks_rev += 1

    def tasks_revision(self) -> int:
        with self._tasks_lock:
            return self._tasks_rev

    def recent(self):
        with closing(self.connect()) as db:
            tasks = []
            for rec, seen in db.execute("SELECT record,seen FROM tasks ORDER BY stamp DESC LIMIT 80"):
                t = Task(**json.loads(rec))
                t.unread = t.unread and t.turn != seen
                tasks.append(t)
            return tasks

    def read(self, t):
        with closing(self.connect()) as db, db:
            db.execute("UPDATE tasks SET seen=?,viewed=? WHERE sid=?", (t.turn, time.time(), t.sid))
        t.unread = False
        with self._tasks_lock:
            self._tasks_rev += 1

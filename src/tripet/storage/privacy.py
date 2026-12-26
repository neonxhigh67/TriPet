"""Data retention, selective account erasure and offline local maintenance."""

import json
import time
from contextlib import closing

from .safety import check_space

RETENTION = (0, 7, 30, 90, 180, 365)
HISTORY = {
    "tasks": "stamp",
    "task_history": "updated",
    "usage_event": "stamp",
    "balance_sample": "stamp",
    "account_balance": "stamp",
}


def task_cutoff(store):
    age = store.retention_days
    return max(store.tasks_after, time.time() - age * 86400 if age else 0)


def prune(store, *, now=None):
    days = store.retention_days
    if days not in RETENTION or not days:
        return 0
    now = time.time() if now is None else now
    cutoff = now - days * 86400
    with closing(store.connect()) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        with db:
            for table, field in HISTORY.items():
                if table in tables:
                    db.execute(f"DELETE FROM {table} WHERE {field}<?", (cutoff,))
            db.execute("INSERT OR REPLACE INTO kv VALUES('privacy/pruned',?)", (json.dumps(now),))
        removed = db.total_changes - 1
        if removed:
            with store._tasks_lock:
                store._tasks_rev += 1
    return removed


def compact(store, *, force=False):
    # VACUUM only runs while offline, never on the animation or polling path.
    with closing(store.connect()) as db:
        pages = db.execute("PRAGMA page_count").fetchone()[0]
        free = db.execute("PRAGMA freelist_count").fetchone()[0]
        if free and (force or (free >= 1024 and free * 4 >= pages)):
            check_space(store.folder, store.path.stat().st_size)
            db.execute("VACUUM")


def remove_partition(store, account):
    if not account:
        raise ValueError("缺少账号标识")
    with closing(store.connect()) as db, db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        db.execute("PRAGMA secure_delete=ON")
        if "account_balance" in tables:
            db.execute("DELETE FROM account_balance WHERE account=?", (account,))
        if "dialogue" in tables:
            db.execute(
                "DELETE FROM dialogue WHERE substr(role,instr(role,'/')+1)=? AND instr(role,'/')>0",
                (account,),
            )
        if "memories" in tables:
            db.execute("DELETE FROM memories WHERE account=?", (account,))
        if "companion_daily" in tables:
            db.execute("DELETE FROM companion_daily WHERE account=?", (account,))
        if "companion_events" in tables:
            db.execute("DELETE FROM companion_events WHERE instr(event_id,?)=1", (account + "/",))


def clear_offline(store, kind):
    # Never touch external logs, imported assets, backups, credentials or other user files.
    if kind not in {"cache", "tasks", "chat", "usage", "all"}:
        raise ValueError(kind)
    with closing(store.connect()) as db, db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        db.execute("PRAGMA secure_delete=ON")
        targets = {
            "tasks": {"tasks", "task_history"},
            "chat": {"dialogue"},
            "usage": {"usage_event", "usage_cursor", "account_balance", "balance_sample"},
            "cache": set(),
        }
        if kind == "all":
            selected = set.union(
                *targets.values(),
                {
                    "memories",
                    "companion_daily",
                    "companion_events",
                    "companion_state",
                    "pet_relations",
                    "price_history",
                    "exchange_history",
                },
            )
            # Preserve references to credentials so resetting preferences never
            # silently selects a different billing key or orphans a saved key.
            db.execute("""DELETE FROM kv WHERE k NOT IN
                   ('deepseek_profiles','deepseek_active','chat_models','accounts/codex_home',
                    'accounts/codex_homes','accounts/pins') AND k NOT LIKE 'privacy/%'""")
        else:
            selected = targets[kind]
        for table in selected & tables:
            db.execute(f"DELETE FROM {table}")
        if kind in {"cache", "all"}:
            db.execute("DELETE FROM kv WHERE k LIKE 'quota/%' OR k IN ('low_since','recovery_seen')")
        for key in ("tasks", "usage"):
            if kind in {key, "all"}:
                db.execute(
                    "INSERT OR REPLACE INTO kv VALUES(?,?)",
                    ("privacy/" + key + "_after", json.dumps(time.time())),
                )
    if kind in {"cache", "all"}:
        updates_dir = store.folder / "updates"
        if updates_dir.is_dir() and not updates_dir.is_symlink() and not updates_dir.is_junction():
            for item in updates_dir.iterdir():
                if item.is_file() and not item.is_symlink() and item.suffix.lower() in {".exe", ".part"}:
                    try:
                        item.unlink()
                    except OSError:
                        pass
    compact(store, force=True)


def sizes(store):
    folder = store.folder

    def total(paths):
        result = 0
        for file in paths:
            try:
                if file.is_file() and not file.is_symlink():
                    result += file.stat().st_size
            except OSError:
                continue
        return result

    result = {
        "数据库": total([store.path, folder / "tripet.sqlite3-wal", folder / "tripet.sqlite3-shm"]),
        "备份": total(folder.glob("*.bak")) + total(folder.glob("backups/*.bak")),
        "日志": total(folder.glob("tripet.log*")),
        "素材": sum(total((folder / key).rglob("*")) for key in ("packs", "characters", "pets")),
    }
    updates = total((folder / "updates").rglob("*"))
    if updates:
        result["更新包"] = updates
    return result

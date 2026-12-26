"""Local data maintenance. Restore only with the application lock and workers stopped."""

import json
import os
import shutil
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from uuid import uuid4


class StorageError(RuntimeError):
    """Messages are safe to show, unlike raw OS or SQLite exceptions."""


def check_space(folder, size):
    if shutil.disk_usage(folder).free < 2 * size + 8 * 1024**2:
        raise StorageError("磁盘空间不足。请释放空间后重新备份或升级。")


def checked_copy(source, target, *, max_version=None):
    """Copy committed WAL pages, validate the snapshot, then publish atomically."""
    if Path(target).is_symlink() or Path(target).is_junction():
        raise StorageError("备份目标不能是链接。")
    source, target = Path(source).resolve(), Path(target).resolve()
    if source == target or not source.is_file():
        raise StorageError("请选择不同的有效备份文件。")
    if any(Path(str(target) + s).exists() for s in ("-wal", "-shm", "-journal")):
        raise StorageError("目标文件仍在使用。请关闭其他实例后重试。")
    tmp = target.with_name("." + uuid4().hex + ".tmp")
    try:
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=3)) as src:
            src.execute("PRAGMA trusted_schema=OFF")
            page_bytes = (
                src.execute("PRAGMA page_size").fetchone()[0]
                * src.execute("PRAGMA page_count").fetchone()[0]
            )
            wal = Path(str(source) + "-wal")
            disk_bytes = source.stat().st_size + (wal.stat().st_size if wal.is_file() else 0)
            check_space(target.parent, max(page_bytes, disk_bytes))
            deadline = time.monotonic() + 60

            def progress(status, left, total):
                if time.monotonic() > deadline:
                    raise StorageError("数据库正在使用或备份超时，请稍后重试。")

            with closing(sqlite3.connect(tmp)) as dst:
                src.backup(dst, pages=256, progress=progress, sleep=0.05)
                dst.execute("PRAGMA trusted_schema=OFF")
                dst.execute("PRAGMA journal_mode=DELETE")
                if dst.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                    raise StorageError("备份完整性校验失败。原文件已保留。")
                if max_version is not None:
                    version = dst.execute("PRAGMA user_version").fetchone()[0]
                    if not 0 <= version <= max_version:
                        raise StorageError("备份来自更高版本，请先升级程序。")
                    for table, cols in (("kv", "k v"), ("tasks", "sid record stamp seen viewed")):
                        actual = [r[1] for r in dst.execute(f"PRAGMA table_info({table})")]
                        if actual != cols.split():
                            raise StorageError("该文件缺少 TriPet 设置或任务数据，无法恢复。")
                    if dst.execute(
                        "SELECT 1 FROM sqlite_master WHERE type IN ('trigger','view')"
                    ).fetchone():
                        raise StorageError("备份含有不支持的数据库对象。")
        os.replace(tmp, target)
    finally:
        for suffix in ("", "-shm", "-wal", "-journal"):
            Path(str(tmp) + suffix).unlink(missing_ok=True)
    return target


def replace_closed_database(source, target, *, max_version=None):
    # Read-only WAL snapshots may leave empty sidecars. Ask SQLite to checkpoint
    # and switch the owned destination to rollback mode, never unlink WAL by hand.
    if target.exists():
        with closing(sqlite3.connect(target, timeout=2)) as db:
            if db.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
                raise StorageError("请先关闭其他数据库连接。")
    return checked_copy(source, target, max_version=max_version)


def backup(store):
    folder = store.folder / "backups"
    folder.mkdir(exist_ok=True)
    return checked_copy(
        store.path, folder / (time.strftime("TriPet-%Y%m%d-%H%M%S-") + uuid4().hex[:6] + ".bak")
    )


def restore_offline(store, path):
    from . import SCHEMA_VERSION, Store

    if getattr(store._settings, "db", None) is not None:
        raise StorageError("请先关闭各个窗口。")
    staging = store.folder / ("restore-" + uuid4().hex)
    staging.mkdir()
    try:
        candidate = checked_copy(path, staging / store.path.name, max_version=SCHEMA_VERSION)
        # Run migrations on the disposable copy, never on a user's only backup.
        test = Store(staging)
        if test.recovered:
            raise StorageError("备份已损坏，无法恢复。请保留原库并选择其他备份。")
        with closing(test.connect()) as db:
            test._check_integrity(db)
            for table, columns in {
                "memories": {"id", "account", "scope", "content", "role", "approved"},
                "companion_daily": {"day", "account", "role", "turns"},
                "task_history": {"task_key", "state", "updated", "platform"},
                "pet_relations": {"updated"},
                "price_history": {"model"},
            }.items():
                if not columns.issubset({r[1] for r in db.execute(f"PRAGMA table_info({table})")}):
                    raise StorageError("备份表结构不完整。请保留原库并选择其他备份。")
        backup(store)
        replace_closed_database(candidate, store.path, max_version=SCHEMA_VERSION)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def preference_values():
    from tripet.ui.behavior import MODES, OPACITIES, OPTIONS, SIZES
    from tripet.ui.capsule import MODES as LAYOUTS
    from tripet.ui.style import SCHEMES, THEMES

    return {
        "theme": tuple(THEMES),
        "scheme": tuple(SCHEMES),
        "size": SIZES,
        "opacity": OPACITIES,
        "display_mode": tuple(MODES),
        "capsule_mode": tuple(LAYOUTS),
        **{key: (True, False) for key in OPTIONS if key != "passthrough"},
    }


def preferences(store):
    values = {}
    for key, allowed in preference_values().items():
        v = store.get(key)
        if type(v) is type(allowed[0]) and v in allowed:
            values[key] = v
    return json.dumps(
        {"format": "tripet.preferences.v1", "values": values}, ensure_ascii=False, indent=2
    )


def parse_preferences(data):
    payload = json.loads(data)
    if (
        not isinstance(payload, dict)
        or set(payload) != {"format", "values"}
        or payload["format"] != "tripet.preferences.v1"
    ):
        raise ValueError
    allowed = preference_values()
    values = payload["values"]
    if type(values) is not dict:
        raise ValueError("Invalid preferences")
    for k, v in values.items():
        if k not in allowed or type(v) is not type(allowed[k][0]) or v not in allowed[k]:
            raise ValueError
    return values

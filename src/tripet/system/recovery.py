"""Preflight a disposable copy, keeping the user's original profile untouched."""

import json
import os
import tempfile
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from tripet import __version__
from tripet.storage import SCHEMA_VERSION, Store
from tripet.storage.safety import StorageError, checked_copy

MARKER = "pending-upgrade.json"
LAUNCH_LOCK = "first-launch.lock"


def _real(folder):
    if folder.is_symlink() or folder.is_junction():
        raise StorageError("升级目录不能是链接。")
    folder.mkdir(exist_ok=True)
    return folder


def prepare(folder):
    from tripet.core.checks import check_codecs
    from tripet.pet.character import BUILTINS
    from tripet.pet.frame_cache import FrameCache

    folder = _real(Path(folder))
    source = folder / "tripet.sqlite3"
    marker = folder / MARKER
    launch_lock = folder / LAUNCH_LOCK
    if source.is_symlink() or source.is_junction() or marker.is_symlink() or launch_lock.is_symlink():
        raise StorageError("请检查数据目录中的链接。")
    snapshot = None
    if source.exists():
        dest = _real(folder / "backups") / f"before-{__version__}-{uuid4().hex[:10]}.bak"
        snapshot = checked_copy(source, dest, max_version=SCHEMA_VERSION)
    with tempfile.TemporaryDirectory(dir=folder, prefix="health-") as tmp:
        if snapshot:
            checked_copy(snapshot, Path(tmp) / source.name)
        test = Store(tmp)
        if test.recovered or not all(check_codecs().values()):
            raise StorageError("数据库或图像插件检查失败。")
        with closing(test.connect()) as db:
            test._check_integrity(db)
        for path in BUILTINS.values():
            cache = FrameCache(path)
            cache.close()
    temp = folder / (uuid4().hex + ".tmp")
    try:
        temp.write_text(
            json.dumps(
                {
                    "version": __version__,
                    "backup": snapshot.name if snapshot else "",
                    "upgraded": snapshot is not None,
                }
            ),
            encoding="utf8",
        )
        os.replace(temp, marker)
        # Clear any stale crash lock from an earlier failed version so the new build gets a fresh first launch.
        launch_lock.unlink(missing_ok=True)
    finally:
        temp.unlink(missing_ok=True)
    return snapshot


def pending(folder):
    marker = folder / MARKER
    if not marker.is_file() or marker.is_symlink() or marker.stat().st_size > 2048:
        return False
    try:
        data = json.loads(marker.read_text("utf8"))
        return isinstance(data, dict) and data.get("version") == __version__
    except (ValueError, RecursionError):
        return False


def healthy(folder):
    if pending(folder):
        (folder / MARKER).unlink(missing_ok=True)
    lock = folder / LAUNCH_LOCK
    if lock.is_file() and not lock.is_symlink():
        lock.unlink(missing_ok=True)

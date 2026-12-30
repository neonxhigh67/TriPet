"""Native filesystem watcher for local AI log directories with debounced dirty signaling."""

from __future__ import annotations

import os
from contextlib import suppress
from datetime import date, timedelta
from pathlib import Path

from PySide6.QtCore import QFileSystemWatcher, QObject, QTimer, Signal, Slot
from shiboken6 import isValid


class LogWatcher(QObject):
    """Watch Codex, Antigravity, and DeepSeek log folders using OS change notifications."""

    dirty = Signal(str)  # "tasks" | "tasks_hint" | "external"

    def __init__(self, codex_home: Path, agy_homes, bridge: Path, dsh_sessions: Path, parent=None):
        super().__init__(parent)
        self.codex_home = Path(codex_home)
        self.agy_homes = [Path(p) for p in agy_homes]
        self.bridge = Path(bridge)
        self.dsh_sessions = Path(dsh_sessions)
        self._watcher = QFileSystemWatcher(self)
        self._watcher.directoryChanged.connect(self._on_change)
        self._watcher.fileChanged.connect(self._on_change)
        self._watched: set[str] = set()
        self._files = {"tasks": frozenset(), "external": frozenset()}
        self._pending: set[str] = set()
        self._active = False
        # A delayed resume must not outlive the native watcher, including when
        # the controller is collected while Qt still has queued events.
        self.resume_timer = QTimer(self._watcher, singleShot=True, interval=350)
        self.resume_timer.timeout.connect(self.start)

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(250)
        self._debounce.timeout.connect(self._flush)

        self._resync = QTimer(self)
        self._resync.setInterval(60000)
        self._resync.timeout.connect(self.refresh_paths)

    @Slot()
    def start(self):
        if self._active or not isValid(self._watcher):
            return
        self._active = True
        self.refresh_paths()
        if isValid(self._resync):
            self._resync.start()

    def stop(self):
        self.resume_timer.stop()
        self._active = False
        self._resync.stop()
        self._debounce.stop()
        self._pending.clear()
        dirs = self._watcher.directories()
        if dirs:
            self._watcher.removePaths(dirs)
        files = self._watcher.files()
        if files:
            self._watcher.removePaths(files)
        self._watched.clear()

    @property
    def active(self):
        return self._active

    def set_session_files(self, kind, paths):
        # Directory notifications on Windows need not fire for append-only writes.
        # The worker supplies a bounded immutable snapshot. Keep Qt on its thread.
        if self._files[kind] != paths:
            self._files[kind] = paths
            self.refresh_paths()

    def _candidate_paths(self) -> set[str]:
        targets: set[str] = set()

        def add_dir(path: Path):
            with suppress(OSError):
                if path.is_dir():
                    targets.add(str(path))

        def add_file(path: Path):
            with suppress(OSError):
                if path.is_file():
                    targets.add(str(path))

        # Root activity can signal resumed older sessions, but also includes CLI housekeeping.
        add_dir(self.codex_home)
        index = self.codex_home / "session_index.jsonl"
        add_file(index)
        sessions = self.codex_home / "sessions"
        add_dir(sessions)
        today = date.today()
        for delta in (0, 1):
            d = today - timedelta(days=delta)
            add_dir(sessions / f"{d.year:04d}")
            add_dir(sessions / f"{d.year:04d}" / f"{d.month:02d}")
            add_dir(sessions / f"{d.year:04d}" / f"{d.month:02d}" / f"{d.day:02d}")

        # Antigravity: brain roots + most recent 8 active transcript log dirs
        for home in self.agy_homes:
            brain = home / "brain"
            add_dir(brain)
            with suppress(OSError):
                with os.scandir(brain) as entries:
                    subdirs = sorted(
                        (e for e in entries if e.is_dir(follow_symlinks=False)),
                        key=lambda e: e.stat(follow_symlinks=False).st_mtime_ns,
                        reverse=True,
                    )[:8]
                for entry in subdirs:
                    targets.add(entry.path)
                    add_dir(Path(entry.path) / ".system_generated" / "logs")

        # DeepSeek bridge & native sessions
        add_dir(self.bridge)
        add_dir(self.dsh_sessions)
        for paths in self._files.values():
            targets.update(paths)
        return targets

    def refresh_paths(self):
        if not self._active:
            return
        desired = self._candidate_paths()
        if not self._active or not isValid(self._watcher):
            return
        # Qt silently drops watches on files replaced by a rename.
        self._watched = set(self._watcher.directories()) | set(self._watcher.files())
        stale = self._watched - desired
        if stale:
            self._watcher.removePaths(list(stale))
        fresh = desired - self._watched
        if fresh:
            self._watcher.addPaths(list(fresh))
        self._watched = set(self._watcher.directories()) | set(self._watcher.files())

    def _classify(self, changed_path: str) -> str:
        low = changed_path.lower()
        codex_root = str(self.codex_home).lower()
        if low == codex_root:
            return "tasks_hint"
        if low.startswith(codex_root):
            return "tasks"
        return "external"

    def _on_change(self, path: str):
        if not self._active:
            return
        kind = self._classify(path)
        self._pending.add(kind)
        if not self._debounce.isActive():
            self._debounce.start()

    def _flush(self):
        # Coalesce directory notifications before walking the AI clients' log trees.
        if self._active and (
            self._pending != {"tasks_hint"}
            or str(self.codex_home / "sessions") not in self._watched
            or str(self.codex_home / "session_index.jsonl") not in self._watched
        ):
            self.refresh_paths()
        pending = self._pending.copy()
        if "tasks" in pending:
            pending.discard("tasks_hint")
        self._pending.clear()
        for kind in pending:
            self.dirty.emit(kind)

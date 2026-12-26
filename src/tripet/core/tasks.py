"""Multi-platform task history and filtering for the v0.9.0 independent Task Center."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, replace
from pathlib import Path

from tripet.providers.activity import ACTIVE, LABELS

TERMINAL_STATES = frozenset({"done", "error", "stopped"})
STATUS_FILTERS = (
    ("all", "全部状态"),
    ("active", "进行中"),
    ("waiting", "等待审批"),
    ("done", "已完成"),
    ("error", "异常/中断"),
)
PLATFORM_FILTERS = (
    ("all", "全部平台"),
    ("Codex", "Codex"),
    ("Antigravity", "Antigravity"),
    ("DeepSeek", "DeepSeek"),
)


def norm_project(path: str) -> str:
    clean = str(path or "").strip()
    if not clean or clean in {"未归类", "未知"}:
        return ""
    return os.path.normpath(clean)


def format_duration_s(seconds: float | None) -> str:
    if seconds is None or seconds < 0:
        return "未知"
    total = int(seconds)
    if total < 60:
        return f"{total} 秒"
    mins, secs = divmod(total, 60)
    if mins < 60:
        return f"{mins} 分 {secs:02d} 秒"
    hours, mins = divmod(mins, 60)
    return f"{hours} 小时 {mins} 分"


@dataclass(frozen=True)
class TaskRecord:
    task_key: str
    platform: str
    sid: str
    turn: str
    title: str
    project: str
    state: str
    source: str
    started: float
    updated: float
    finished: float
    duration_s: float
    unread: bool = False
    summary_only: bool = False

    @property
    def cwd(self) -> str:
        return self.project

    @property
    def is_active(self) -> bool:
        return self.state in ACTIVE

    @property
    def project_name(self) -> str:
        if not self.project:
            return "未知"
        return Path(self.project).name or self.project

    @property
    def display_title(self) -> str:
        if self.title:
            return self.title
        if self.summary_only or not self.sid:
            return f"{self.platform} 平台级活动摘要"
        return f"会话 {self.sid[:10]}"

    @property
    def state_label(self) -> str:
        return "已失联" if self.state == "lost" else LABELS.get(self.state, "未知")

    def duration_text(self, now: float | None = None) -> str:
        if self.is_active:
            if self.started > 0:
                ref = time.time() if now is None else float(now)
                return format_duration_s(max(0.0, ref - self.started))
            return "未知"
        if self.duration_s > 0:
            return format_duration_s(self.duration_s)
        if self.started > 0 and self.finished >= self.started:
            return format_duration_s(self.finished - self.started)
        return "未知"


def make_task_key(platform: str, sid: str, turn: str, *, stamp: float = 0.0) -> str:
    if sid:
        return f"{platform}:{sid}:{turn}" if turn else f"{platform}:{sid}"
    bucket = int(stamp // 60) if stamp > 0 else 0
    return f"{platform}:platform:{bucket}"


class TaskHistoryStore:
    """Persist multi-platform task history metadata (never prompts, replies, or secrets)."""

    def __init__(self, store):
        self.store = store
        self.revision = 0
        self._ensure_schema()

    def _ensure_schema(self):
        with self.store.session_db() as db, db:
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
            """)

    def record_codex_tasks(
        self, tasks, *, active_started: dict[str | tuple[str, str], float] | None = None
    ):
        if not tasks:
            return
        from tripet.storage.privacy import task_cutoff

        cutoff = task_cutoff(self.store)
        started_map = active_started or {}
        with self.store.session_db() as db, db:
            for t in tasks:
                if t.stamp < cutoff:
                    continue
                key = make_task_key("Codex", t.sid, t.turn or "")
                proj = norm_project(t.cwd)
                existing = db.execute(
                    "SELECT started, updated, finished, duration_s, state, unread FROM task_history WHERE task_key=?",
                    (key,),
                ).fetchone()
                prev_started = float(existing[0]) if existing else 0.0
                prev_updated = float(existing[1]) if existing else 0.0
                prev_finished = float(existing[2]) if existing else 0.0
                prev_duration = float(existing[3]) if existing else 0.0
                if existing and prev_updated > t.stamp:
                    continue
                started = (
                    prev_started
                    or started_map.get((t.sid, t.turn))
                    or started_map.get(t.sid, 0.0)
                    or (t.stamp if t.state in ACTIVE else 0.0)
                )
                finished = prev_finished
                duration = prev_duration
                if t.state in TERMINAL_STATES:
                    finished = max(finished, t.stamp)
                    if started > 0 and finished >= started:
                        duration = max(duration, finished - started)
                db.execute(
                    """INSERT INTO task_history(
                           task_key, platform, sid, turn, title, project, state, source,
                           started, updated, finished, duration_s, unread, summary_only
                       ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,0)
                       ON CONFLICT(task_key) DO UPDATE SET
                           title=CASE WHEN excluded.title != '' THEN excluded.title ELSE task_history.title END,
                           project=CASE WHEN excluded.project != '' THEN excluded.project ELSE task_history.project END,
                           state=excluded.state,
                           source=excluded.source,
                           started=CASE WHEN task_history.started > 0 THEN task_history.started ELSE excluded.started END,
                           updated=MAX(task_history.updated, excluded.updated),
                           finished=MAX(task_history.finished, excluded.finished),
                           duration_s=MAX(task_history.duration_s, excluded.duration_s),
                           unread=excluded.unread""",
                    (
                        key,
                        "Codex",
                        t.sid,
                        t.turn or "",
                        (t.title or "")[:140],
                        proj,
                        t.state,
                        "session",
                        started,
                        t.stamp,
                        finished,
                        duration,
                        1 if t.unread else 0,
                    ),
                )

        self.revision += 1

    def record_external_finished(
        self,
        platform: str,
        *,
        errored: bool = False,
        sid: str = "",
        turn: str = "",
        title: str = "",
        project: str = "",
        started: float = 0.0,
        stamp: float = 0.0,
        source: str = "",
    ) -> str:
        from tripet.storage.privacy import task_cutoff

        ts = stamp or time.time()
        if ts < task_cutoff(self.store):
            return ""
        if platform == "Antigravity" and sid and not turn:
            turn = f"start-{started or ts:.6f}"
        key = make_task_key(platform, sid, turn, stamp=ts)
        proj = norm_project(project)
        state = "error" if errored else "done"
        summary_only = 1 if not sid else 0
        start_val = started if started > 0 else 0.0
        duration = max(0.0, ts - start_val) if start_val > 0 and ts >= start_val else 0.0
        with self.store.session_db() as db, db:
            db.execute(
                """INSERT INTO task_history(
                       task_key, platform, sid, turn, title, project, state, source,
                       started, updated, finished, duration_s, unread, summary_only
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,1,?)
                   ON CONFLICT(task_key) DO UPDATE SET
                       title=CASE WHEN excluded.title != '' THEN excluded.title ELSE task_history.title END,
                       project=CASE WHEN excluded.project != '' THEN excluded.project ELSE task_history.project END,
                       state=excluded.state,
                       source=CASE WHEN excluded.source != '' THEN excluded.source ELSE task_history.source END,
                       started=CASE WHEN task_history.started > 0 THEN task_history.started ELSE excluded.started END,
                       updated=MAX(task_history.updated, excluded.updated),
                       finished=MAX(task_history.finished, excluded.finished),
                       duration_s=MAX(task_history.duration_s, excluded.duration_s),
                       unread=CASE WHEN excluded.updated > task_history.updated THEN 1 ELSE task_history.unread END,
                       summary_only=MIN(task_history.summary_only, excluded.summary_only)""",
                (
                    key,
                    platform,
                    sid,
                    turn,
                    (title or "")[:140],
                    proj,
                    state,
                    source or ("transcript" if platform == "Antigravity" else "platform"),
                    start_val,
                    ts,
                    ts,
                    duration,
                    summary_only,
                ),
            )
        self.revision += 1
        return key

    def mark_read(self, task_key: str) -> bool:
        with self.store.session_db() as db, db:
            cur = db.execute(
                "UPDATE task_history SET unread=0 WHERE task_key=? AND unread=1", (task_key,)
            )
            self.revision += int(cur.rowcount > 0)
            return cur.rowcount > 0

    def mark_codex_read(self, sid: str, turn: str = ""):
        with self.store.session_db() as db, db:
            db.execute(
                "UPDATE task_history SET unread=0 WHERE platform='Codex' AND sid=? AND turn=?",
                (sid, turn or ""),
            )

        self.revision += 1

    def mark_all_read(self, platform: str | None = None) -> bool:
        with self.store.session_db() as db, db:
            if platform and platform != "all":
                cur = db.execute(
                    "UPDATE task_history SET unread=0 WHERE platform=? AND unread=1", (platform,)
                )
            else:
                cur = db.execute("UPDATE task_history SET unread=0 WHERE unread=1")
            self.revision += int(cur.rowcount > 0)
            return cur.rowcount > 0

    def unread_count(self, platform: str | None = None) -> int:
        with self.store.session_db() as db:
            if platform and platform != "all":
                row = db.execute(
                    "SELECT COUNT(*) FROM task_history WHERE platform=? AND unread=1", (platform,)
                ).fetchone()
            else:
                row = db.execute("SELECT COUNT(*) FROM task_history WHERE unread=1").fetchone()
            return int(row[0]) if row else 0

    def projects(self, platform: str = "all") -> list[str]:
        with self.store.session_db() as db:
            if platform and platform != "all":
                rows = db.execute(
                    "SELECT DISTINCT project FROM task_history WHERE platform=? AND project != '' ORDER BY project",
                    (platform,),
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT DISTINCT project FROM task_history WHERE project != '' ORDER BY project"
                ).fetchall()
        return [r[0] for r in rows]

    def history(
        self,
        *,
        platform: str = "all",
        status: str = "all",
        project: str = "",
        search: str = "",
        limit: int = 120,
    ) -> list[TaskRecord]:
        clauses = []
        params: list[object] = []
        if platform and platform != "all":
            clauses.append("platform=?")
            params.append(platform)
        if project:
            clauses.append("project=?")
            params.append(norm_project(project))
        if status == "active":
            placeholders = ",".join("?" for _ in ACTIVE)
            clauses.append(f"state IN ({placeholders})")
            params.extend(sorted(ACTIVE))
        elif status == "waiting":
            clauses.append("state='waiting'")
        elif status == "done":
            clauses.append("state='done'")
        elif status == "error":
            clauses.append("state IN ('error','stopped')")
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = (
            "SELECT task_key, platform, sid, turn, title, project, state, source, "
            "started, updated, finished, duration_s, unread, summary_only "
            f"FROM task_history{where} ORDER BY unread DESC, updated DESC LIMIT ?"
        )
        cap = max(1, min(500, int(limit)))
        needle = search.strip().lower()
        # Stream ordered candidates when searching. Apply the display cap only after matching.
        params.append(-1 if needle else cap)
        items: list[TaskRecord] = []
        with self.store.session_db() as db:
            for r in db.execute(sql, params):
                rec = TaskRecord(
                    task_key=r[0],
                    platform=r[1],
                    sid=r[2],
                    turn=r[3],
                    title=r[4],
                    project=r[5],
                    state=r[6],
                    source=r[7],
                    started=float(r[8]),
                    updated=float(r[9]),
                    finished=float(r[10]),
                    duration_s=float(r[11]),
                    unread=bool(r[12]),
                    summary_only=bool(r[13]),
                )
                if needle:
                    hay = f"{rec.platform} {rec.display_title} {rec.project_name} {rec.sid}".lower()
                    if needle not in hay:
                        continue
                items.append(rec)
                if len(items) >= cap:
                    break
        return items

    def merged_view(
        self,
        live_rows,
        *,
        project_resolver=None,
        platform: str = "all",
        status: str = "all",
        project: str = "",
        search: str = "",
        limit: int = 120,
    ) -> list[TaskRecord]:
        """Combine live focus rows with persisted history without duplicates."""
        proj_filter = norm_project(project) if project else ""
        needle = search.strip().lower()
        live_records: list[TaskRecord] = []
        seen_keys: set[str] = set()
        seen_sids: set[tuple[str, str]] = set()
        for row in live_rows:
            proj = norm_project(getattr(row, "project", ""))
            if not proj and project_resolver and row.sid:
                proj = norm_project(project_resolver(row.platform, row.sid))
            tkey = make_task_key(row.platform, row.sid, row.turn, stamp=row.stamp)
            rec = TaskRecord(
                task_key=tkey,
                platform=row.platform,
                sid=row.sid,
                turn=row.turn,
                title=row.title,
                project=proj,
                state=row.state,
                source=row.source,
                started=float(row.started or row.stamp),
                updated=float(row.stamp),
                finished=0.0,
                duration_s=0.0,
                unread=False,
                summary_only=not bool(row.sid),
            )
            seen_keys.add(tkey)
            if row.sid:
                seen_sids.add((row.platform, row.sid))
            if platform != "all" and rec.platform != platform:
                continue
            if proj_filter and rec.project != proj_filter:
                continue
            if status == "waiting" and rec.state != "waiting":
                continue
            if status == "active" and rec.state not in ACTIVE:
                continue
            if status in ("done", "error"):
                continue
            if needle:
                hay = f"{rec.platform} {rec.display_title} {rec.project_name} {rec.sid}".lower()
                if needle not in hay:
                    continue
            live_records.append(rec)

        hist = self.history(
            platform=platform,
            status=status,
            project=project,
            search=search,
            limit=limit,
        )
        out = list(live_records)
        for rec in hist:
            if rec.task_key in seen_keys:
                continue
            if rec.is_active and (rec.platform, rec.sid) in seen_sids:
                continue
            # Stale 'active' rows in SQLite that are no longer in live_rows should not masquerade as live.
            if rec.is_active:
                if status in ("active", "waiting"):
                    continue
                rec = replace(
                    rec,
                    state="lost",
                    duration_s=max(0.0, rec.updated - rec.started) if rec.started else 0,
                )
            out.append(rec)
        return out[:limit]

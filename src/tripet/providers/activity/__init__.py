"""Read only the event envelope and tool type. Never persist prompts or outputs."""

import json
import os
import sqlite3
import time
from contextlib import closing
from dataclasses import replace
from datetime import date, datetime, timedelta
from itertools import islice
from pathlib import Path
from uuid import UUID

from tripet.core.models import Task
from tripet.providers.quota import Codex

ACTIVE = {"thinking", "working", "editing", "waiting", "replying"}
DETAILS = {
    "reading": "读取文件",
    "searching": "正在搜索",
    "compacting": "压缩上下文",
    "delegating": "派发子任务",
}
ACTIVE.update(DETAILS)
LONG_ACTIVE = {"thinking", "working", *DETAILS}
QUIET_LIMIT = 900
LONG_QUIET_LIMIT = 1800
STATE_PRIORITY = {"thinking": 1, "replying": 2, "working": 3, "editing": 4, "waiting": 5}
STATE_PRIORITY.update(dict.fromkeys(DETAILS, 3))
LABELS = {
    **DETAILS,
    "thinking": "正在思考",
    "working": "正在执行",
    "editing": "正在编辑",
    "waiting": "等待确认",
    "replying": "正在回复",
    "done": "任务完成",
    "error": "任务异常",
    "stopped": "已中断",
    "idle": "空闲",
}


def tool_state(name):
    """Use tool identifiers only. Do not inspect commands, arguments or output."""
    name = str(name).lower().split("__")[-1]
    if any(x in name for x in ("request_user", "ask_question", "approval")):
        return "waiting"
    if any(x in name for x in ("apply_patch", "edit_file", "write_file", "replace_file")):
        return "editing"
    if name in {
        "read",
        "read_file",
        "read_files",
        "view_file",
        "view_image",
        "list_dir",
        "list_files",
        "multi_read",
    }:
        return "reading"
    if name in {
        "search",
        "web_search",
        "search_web",
        "search_files",
        "grep_search",
        "find_by_name",
        "grep",
        "web_search_call",
    }:
        return "searching"
    if name in {"compact", "compact_context", "context_compaction"}:
        return "compacting"
    if name in {"spawn_agent", "delegate_task", "dispatch_agent"}:
        return "delegating"
    return "working"


def status(event):
    p = event.get("payload")
    if not isinstance(p, dict):
        return
    typ = p.get("type")
    if not isinstance(typ, str):
        return
    if event.get("type") == "event_msg":
        return {
            "task_started": "thinking",
            "turn_started": "thinking",
            "task_complete": "done",
            "turn_complete": "done",
            "turn_aborted": "stopped",
            "error": "error",
            "task_failed": "error",
            "exec_command_begin": "working",
            "web_search_begin": "searching",
            "web_search_end": "thinking",
            "context_compaction_started": "compacting",
            "context_compacted": "thinking",
            "collab_agent_spawn_begin": "delegating",
            "collab_agent_spawn_end": "thinking",
            "patch_apply_begin": "editing",
            "exec_approval_request": "waiting",
            "apply_patch_approval_request": "waiting",
            "request_user_input": "waiting",
            "agent_message": "replying",
            "agent_reasoning": "thinking",
            "agent_reasoning_delta": "thinking",
        }.get(typ)
    if event.get("type") != "response_item":
        return
    if typ in ("function_call", "custom_tool_call", "local_shell_call"):
        return tool_state(p.get("name", ""))
    if typ in ("web_search_call", "context_compaction"):
        return tool_state(typ)
    if typ in ("reasoning", "function_call_output", "custom_tool_call_output"):
        return "thinking"
    if typ == "message" and p.get("role") == "assistant":
        return "replying"


def is_heartbeat(event):
    """Events that confirm a long-running reasoning or tool turn is still alive."""
    p = event.get("payload")
    if not isinstance(p, dict):
        return False
    typ = p.get("type")
    return event.get("type") == "event_msg" and typ in (
        "token_count",
        "agent_reasoning_raw_content",
        "agent_reasoning_section_break",
        "exec_command_output_delta",
    )


def quiet_limit_for(state: str) -> int:
    return LONG_QUIET_LIMIT if state in LONG_ACTIVE else QUIET_LIMIT


def parse(line):
    try:
        obj = json.loads(line)
        if isinstance(obj, dict):
            return obj
    except (ValueError, RecursionError):
        pass
    return {}


def stream_events(f):
    while True:
        start = f.tell()
        line = f.readline(4 * 1024 * 1024)
        if not line:
            break
        if not line.endswith(b"\n"):
            if len(line) < 4 * 1024 * 1024:
                f.seek(start)
                break
            while line and not line.endswith(b"\n"):
                line = f.readline(65536)
            continue
        yield parse(line)


class CodexActivityProvider:
    def __init__(self, store, home=None):
        self.home = Path(home or os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        self.store = store
        self.started = time.time()
        self.files = {}
        self.titles = {}
        self.index_stat = None
        self.current = {t.sid: t for t in store.recent()}
        self.active_turns: dict[str, dict[str, tuple[str, float]]] = {}
        self.next_search = 0.0
        self.next_full_search = 0.0
        self.latest_limits = None
        self.paths: set[Path] = set()
        self._hot_paths: set[Path] = set()
        self.watch_files = frozenset()
        self._cold_probe_at = 0.0
        self._cold_sweep_at = 0.0
        self._dir_mtimes: tuple[int, int] | None = None
        self._recent_cache: tuple[int, list[Task]] | None = None

    def mark_dirty(self):
        self.next_search = 0.0
        self._cold_sweep_at = 0.0
        self._dir_mtimes = None

    def titles_from_index(self):
        index = self.home / "session_index.jsonl"
        try:
            key = index.stat().st_mtime_ns
            if self.index_stat == key:
                return
            with index.open("rb") as f:
                for row in stream_events(f):
                    if row.get("thread_name"):
                        self.titles[str(row.get("id"))] = str(row["thread_name"])[:120]
            self.index_stat = key
        except OSError:
            pass

    def title(self, sid, cwd):
        if sid not in self.titles:
            try:
                path = max(self.home.glob("state_*.sqlite"), key=lambda p: p.stat().st_mtime)
                with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.1)) as db:
                    row = db.execute("SELECT title FROM threads WHERE id=?", (sid,)).fetchone()
                    if row and row[0]:
                        self.titles[sid] = str(row[0])[:120]
            except (sqlite3.Error, ValueError, OSError):
                pass
        return self.titles.get(sid) or Path(cwd).name or sid[:8]

    def scan_with_limits(self):
        self.latest_limits = None
        return self.scan(), self.latest_limits

    def scan_live(self):
        """Pass a snapshot out of the worker. History stays one record per session."""
        tasks, quota = self.scan_with_limits()
        live = []
        for task in tasks:
            if task.state not in ACTIVE:
                continue
            turns = self.active_turns.get(task.sid)
            if not turns:
                live.append(task)
                continue
            for key, (state, stamp) in turns.items():
                turn = task.turn if key == "_default" else key
                live.append(replace(task, turn=turn, state=state, stamp=stamp))
        return tasks, quota, tuple(live)

    def read_limits(self, event):
        payload = event.get("payload")
        if not isinstance(payload, dict) or payload.get("type") != "token_count":
            return
        try:
            stamp = datetime.fromisoformat(event["timestamp"]).timestamp()
            if not time.time() - 30 <= stamp <= time.time() + 2:
                return
            if self.latest_limits and stamp <= self.latest_limits.timestamp:
                return
            self.latest_limits = Codex.from_log(payload.get("rate_limits"), stamp)
        except (KeyError, ValueError, TypeError, OverflowError, OSError):
            pass

    def _dir_signature(self, root: Path) -> tuple[int, int]:
        try:
            root_mt = root.stat().st_mtime_ns
        except OSError:
            raise FileNotFoundError("Codex sessions") from None
        today = date.today()
        today_dir = root / f"{today.year:04d}" / f"{today.month:02d}" / f"{today.day:02d}"
        try:
            today_mt = today_dir.stat().st_mtime_ns
        except OSError:
            today_mt = 0
        return root_mt, today_mt

    @staticmethod
    def _scan_dir_jsonl(folder: Path) -> list[Path]:
        found = []
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if entry.name.endswith(".jsonl") and entry.is_file(follow_symlinks=False):
                        found.append(Path(entry.path))
        except OSError:
            pass
        return found

    def _discover_paths(self, root: Path, now_mono: float) -> bool:
        sig = self._dir_signature(root)
        dir_changed = sig != self._dir_mtimes
        if not dir_changed and now_mono < self.next_search and self.paths:
            return False
        self._dir_mtimes = sig
        if now_mono >= self.next_full_search or not self.paths:
            self.paths = set(root.rglob("*.jsonl"))
            self.next_full_search = now_mono + 300.0
            self.next_search = now_mono + 20.0
            return True
        # Fast incremental discovery: scan top-level + recent 3 days' folders using scandir.
        found = set(self.paths)
        found.update(self._scan_dir_jsonl(root))
        today = date.today()
        for delta in range(3):
            d = today - timedelta(days=delta)
            folder = root / f"{d.year:04d}" / f"{d.month:02d}" / f"{d.day:02d}"
            found.update(self._scan_dir_jsonl(folder))
        added = found != self.paths
        self.paths = found
        self.next_search = now_mono + 20.0
        return dir_changed or added

    def _resumed_paths(self, now):
        # Probe metadata only. Don't reopen old sessions or re-read titles on
        # every tick. Bound repeated probes during busy bursts on large trees.
        if len(self.paths) > 16 and now < self._cold_probe_at:
            return
        self._cold_probe_at = now + 20
        for path in self.paths - self._hot_paths:
            try:
                st = path.stat()
            except OSError:
                continue
            old = self.files.get(path)
            if old is None:
                if st.st_mtime >= self.started - 86400 * 7:
                    yield path
            elif old[0] != (st.st_mtime_ns, st.st_size):
                yield path

    def scan(self):
        root = self.home / "sessions"
        now_mono = time.monotonic()
        discovered = self._discover_paths(root, now_mono)
        cold_sweep = discovered or now_mono >= self._cold_sweep_at
        if cold_sweep:
            self.titles_from_index()
            candidates = list(self.paths)
        else:
            candidates = list(self._hot_paths & self.paths)
            candidates.extend(self._resumed_paths(now_mono))
        changed = []
        missing = []
        now_wall = time.time()
        next_hot: set[Path] = set() if cold_sweep else set(self._hot_paths)
        for path in candidates:
            try:
                task = self.read_file(path)
                if task:
                    changed.append(task)
                rec = self.files.get(path)
                if rec is not None:
                    mtime_s = rec[0][0] / 1e9
                    sid = rec[3]
                    active = bool(
                        sid
                        and (
                            self.active_turns.get(sid)
                            or (self.current.get(sid) and self.current[sid].state in ACTIVE)
                        )
                    )
                    if active or mtime_s >= now_wall - 3600:
                        next_hot.add(path)
                elif task is not None:
                    next_hot.add(path)
            except FileNotFoundError:
                missing.append(path)
            except (OSError, ValueError, TypeError, KeyError, OverflowError):
                continue
        for path in missing:
            self.paths.discard(path)
            self.files.pop(path, None)
            next_hot.discard(path)
        self._hot_paths = next_hot
        if cold_sweep:
            self._cold_sweep_at = now_mono + 60.0
            self.watch_files = frozenset(map(str, islice(self.paths - next_hot, 128)))
        if changed:
            if not cold_sweep:
                self.titles_from_index()
            # Keep stored states readable by the previous portable version.
            self.store.update(
                [replace(t, state="working") if t.state in DETAILS else t for t in changed]
            )
            self._recent_cache = None
        rev = self.store.tasks_revision()
        if self._recent_cache is not None and self._recent_cache[0] == rev:
            return [replace(t) for t in self._recent_cache[1]]
        result = self.store.recent()
        for task in result:
            current = self.current.get(task.sid)
            if (
                current
                and current.stamp == task.stamp
                and current.turn == task.turn
                and current.state in DETAILS
            ):
                task.state = current.state
        self._recent_cache = (rev, [replace(t) for t in result])
        return result

    def read_file(self, path):
        st = path.stat()
        old = self.files.get(path)
        key = st.st_mtime_ns, st.st_size
        if old and old[0] == key:
            return
        if not old and st.st_mtime < self.started - 86400 * 7:
            return
        fresh = not old or st.st_size <= old[0][1] or st.st_ino != old[1]
        with path.open("rb") as f:
            if fresh:
                meta = parse(f.readline(4 * 1024 * 1024)).get("payload") or {}
                if not isinstance(meta, dict):
                    return
                sid = str(UUID(str(meta.get("id") or meta.get("session_id") or "")))
                if "subagent" in str(meta.get("source", "")).lower() or meta.get("agent_path"):
                    self.files[path] = (key, st.st_ino, st.st_size, None, None)
                    return
                cwd = str(meta.get("cwd") or "")
                if st.st_size - f.tell() > 2 * 1024 * 1024:
                    f.seek(-2 * 1024 * 1024, 2)
                    f.readline()
                self.active_turns.pop(sid, None)
            else:
                _, _, offset, sid, cwd = old
                if sid is None:
                    return
                f.seek(offset)
            prev = self.current.get(sid)
            state, turn, stamp = ("idle", "", 0) if not prev else (prev.state, prev.turn, prev.stamp)
            turns = self.active_turns.setdefault(sid, {})
            if prev and prev.state in ACTIVE and not turns:
                turns[prev.turn or "_default"] = (prev.state, prev.stamp)
            now_wall = time.time()
            for event in stream_events(f):
                if event.get("type") == "event_msg":
                    self.read_limits(event)
                new = status(event)
                hb = not new and is_heartbeat(event)
                if not new and not hb:
                    continue
                try:
                    ts = datetime.fromisoformat(event["timestamp"]).timestamp()
                except (ValueError, KeyError, TypeError, OSError):
                    # A previous event without a timestamp must not jump ahead
                    # of a later, dated completion when replaying the file.
                    if fresh and prev:
                        continue
                    ts = stamp or st.st_mtime
                if hb:
                    # Keep active long-reasoning or long-tool turns fresh when token/output deltas arrive.
                    if turns and ts >= stamp:
                        tid = str((event.get("payload") or {}).get("turn_id") or "")
                        if tid and tid in turns:
                            turns[tid] = (turns[tid][0], ts)
                        elif len(turns) == 1:
                            only = next(iter(turns))
                            turns[only] = (turns[only][0], ts)
                        stamp = max(stamp, ts)
                    continue
                payload = event["payload"]
                raw_tid = str(payload.get("turn_id") or "")
                if ts > now_wall + 5:
                    continue
                if ts < stamp:
                    # A delayed terminal event may close its own older sibling only.
                    if (
                        raw_tid in turns
                        and len(turns) > 1
                        and new not in ACTIVE
                        and ts >= turns[raw_tid][1]
                    ):
                        turns.pop(raw_tid)
                    continue
                if (
                    ts == stamp
                    and state in ("done", "error", "stopped")
                    and raw_tid
                    and raw_tid == turn
                    and new in ACTIVE
                ):
                    continue
                if new in ACTIVE:
                    tid = raw_tid or (turn if turn in turns else "_default")
                    if raw_tid:
                        turns.pop("_default", None)
                        turn = raw_tid
                    elif not turn:
                        turn = str(ts)
                    turns[tid] = (new, ts)
                    stamp, state = ts, new
                else:
                    # Completion / error / abort: drop only the matching turn if parallel turns exist.
                    if raw_tid:
                        turns.pop(raw_tid, None)
                        turns.pop("_default", None)
                        turn = raw_tid
                    else:
                        turns.clear()
                        if new == "done" or not turn:
                            turn = str(ts)
                    # Prune any stale parallel turns before checking if others are still running.
                    for tid, (tstate, tstamp) in list(turns.items()):
                        if now_wall - tstamp > quiet_limit_for(tstate):
                            turns.pop(tid, None)
                    if turns:
                        best_tid, (best_state, best_ts) = max(
                            turns.items(),
                            key=lambda kv: (STATE_PRIORITY.get(kv[1][0], 0), kv[1][1]),
                        )
                        state = best_state
                        turn = best_tid if best_tid != "_default" else turn
                        stamp = max(ts, best_ts)
                    else:
                        stamp, state = ts, new
            # A later tool event from a sibling turn must not hide an outstanding approval.
            if turns and state in ACTIVE:
                valid = [
                    (tid, pair)
                    for tid, pair in turns.items()
                    if now_wall - pair[1] <= quiet_limit_for(pair[0])
                ]
                if valid:
                    tid, (state, _) = max(
                        valid, key=lambda item: (STATE_PRIORITY[item[1][0]], item[1][1])
                    )
                    if tid != "_default":
                        turn = tid
            self.files[path] = (key, st.st_ino, f.tell(), sid, cwd)
        if not stamp:
            return
        if state in ACTIVE and stamp < self.started - 3600:
            state = "idle"
            self.active_turns.pop(sid, None)
        unread = state in ("done", "error") and (
            stamp >= self.started
            or bool(
                prev
                and ((prev.unread and prev.turn == turn) or (prev.state in ACTIVE and prev.turn == turn))
            )
        )
        task = Task(sid, self.title(sid, cwd), cwd, state, turn, stamp, unread)
        self.current[sid] = task
        return task

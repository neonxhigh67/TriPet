"""Observe local task activity only. No conversation text leaves the scanner."""

import math
import os
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from tripet.core.focus import LiveTask

from . import LONG_QUIET_LIMIT, QUIET_LIMIT, STATE_PRIORITY, quiet_limit_for, stream_events, tool_state

EDIT_HINTS = ("edit", "write", "patch", "replace")
WAIT_HINTS = ("ask_question", "approval", "request_user")


@dataclass
class Activity:
    active: set[str] = field(default_factory=set)
    finished: set[str] = field(default_factory=set)
    states: dict[str, str] = field(default_factory=dict, compare=False)
    errored: set[str] = field(default_factory=set, compare=False)
    rows: list[LiveTask] = field(default_factory=list, compare=False)
    finished_rows: list[LiveTask] = field(default_factory=list, compare=False)
    observed: float = field(default=0, compare=False)


def _tool_names(calls):
    names = []
    if isinstance(calls, list):
        for item in calls:
            if isinstance(item, dict):
                fn = item.get("function")
                n = item.get("name") or (fn.get("name") if isinstance(fn, dict) else "")
                if n:
                    names.append(str(n).lower())
    return names


def agy_state(event):
    kind, status = event.get("type"), event.get("status")
    if kind == "ERROR_MESSAGE":
        return False
    if kind == "PLANNER_RESPONSE":
        if status in ("ERROR", "CANCELLED", "CANCELED", "ABORTED"):
            return False
        return status != "DONE" or bool(event.get("tool_calls"))
    if kind in ("USER_INPUT", "GENERIC", "CHECKPOINT"):
        return True
    return None


def agy_pet_state(event):
    kind, status = event.get("type"), event.get("status")
    if kind == "PLANNER_RESPONSE":
        names = _tool_names(event.get("tool_calls"))
        if any(any(h in n for h in WAIT_HINTS) for n in names):
            return "waiting"
        if any(any(h in n for h in EDIT_HINTS) for n in names):
            return "editing"
        if names:
            return max((tool_state(name) for name in names), key=STATE_PRIORITY.get)
        if event.get("tool_calls"):
            return "working"
        if status != "DONE":
            return "replying" if event.get("response") else "thinking"
    if kind in ("USER_INPUT", "CHECKPOINT"):
        return "thinking"
    if kind == "GENERIC":
        return "working" if status == "RUNNING" else "thinking"
    return "working"


def agy_errored(event):
    return event.get("type") == "ERROR_MESSAGE" or (
        event.get("type") == "PLANNER_RESPONSE" and event.get("status") == "ERROR"
    )


def dsh_state(event):
    kind = event.get("event")
    if kind == "AgentStatus":
        if event.get("state") == "working":
            return True
        if event.get("state") in ("idle", "error", "stopped"):
            return False
    if kind in (
        "turn/start",
        "step/start",
        "tool/call",
        "tool/result",
        "assistant/message",
        "reasoning/delta",
    ):
        return True
    if kind in ("turn/end", "turn/error", "turn/cancel"):
        return False
    return None


def dsh_pet_state(event):
    kind = event.get("event")
    if kind == "tool/call":
        tool = str(event.get("tool") or event.get("name") or "").lower()
        if any(h in tool for h in WAIT_HINTS):
            return "waiting"
        if any(h in tool for h in EDIT_HINTS):
            return "editing"
        return tool_state(tool)
    if kind == "tool/result" or event.get("state") == "working":
        return "working"
    if kind == "assistant/message":
        return "replying"
    return "thinking"


def dsh_errored(event):
    return event.get("event") == "turn/error" or (
        event.get("event") == "AgentStatus" and event.get("state") == "error"
    )


DIR_CACHE_TTL = 120.0
HOT_WINDOW = 3600.0
COLD_SWEEP_INTERVAL = 120.0


class ExternalActivity:
    def __init__(self, agy_homes, bridge=None, sessions=None):
        self.agy_homes = agy_homes
        self.bridge = bridge or Path(os.environ.get("APPDATA") or Path.home()) / "dsh-pet-bridge"
        self.sessions = sessions or Path.home() / ".dsh" / "sessions"
        self.directories = {}
        self.cursors = {}
        self.live = {}
        self.latest = {}
        self.began = {}
        self.turns = {}
        self.live_states = {}
        self.live_projects = {}
        self.bridge_seen = 0
        self.native_until = 0
        self._hot_agy: set[Path] = set()
        self._cold_sweep_at = 0.0
        self._sessions_missing_until = 0.0
        self._last_observed = 0.0
        self.watch_files = frozenset()

    def mark_dirty(self):
        self.directories.clear()
        self._cold_sweep_at = 0.0
        self._sessions_missing_until = 0.0

    def _list_paths(self, root: Path, pattern: str):
        if pattern == "*/.system_generated/logs/transcript.jsonl":
            found = []
            with os.scandir(root) as entries:
                for entry in entries:
                    try:
                        if not entry.is_dir(follow_symlinks=False):
                            continue
                        candidate = Path(entry.path) / ".system_generated" / "logs" / "transcript.jsonl"
                        if candidate.is_file():
                            found.append(candidate)
                    except OSError:
                        continue
            return found
        if pattern == "dsh-*.jsonl":
            found = []
            with os.scandir(root) as entries:
                for entry in entries:
                    name = entry.name
                    if name.startswith("dsh-") and name.endswith(".jsonl"):
                        found.append(Path(entry.path))
            return found
        return list(root.glob(pattern))

    def paths(self, root, pattern, now):
        # Cache the expensive nested enumeration; LogWatcher invalidates immediately on change.
        changed = root.stat().st_mtime_ns
        old = self.directories.get(root)
        if not old or changed != old[0] or now >= old[1]:
            found = self._list_paths(root, pattern)
            self.directories[root] = changed, now + DIR_CACHE_TTL, found
            if pattern == "*/.system_generated/logs/transcript.jsonl":
                self._cold_sweep_at = 0.0
            return found
        return old[2]

    def events(self, path, now):
        stat = path.stat()
        old = self.cursors.get(path)
        key = stat.st_ino, stat.st_mtime_ns, stat.st_size
        if old and old[:3] == key:
            return
        lookback = LONG_QUIET_LIMIT if old else 120
        if stat.st_mtime < now - lookback:
            self.cursors[path] = (*key, stat.st_size)
            return
        offset = old[3] if old and old[0] == stat.st_ino and stat.st_size > old[2] else 0
        with path.open("rb") as f:
            if stat.st_size - offset > 512 * 1024:
                f.seek(-512 * 1024, 2)
                f.readline()
            else:
                f.seek(offset)
            for event in stream_events(f):
                try:
                    stamp = (
                        datetime.fromisoformat(event["created_at"]).timestamp()
                        if "created_at" in event
                        else float(event["ts"])
                    )
                    if now - lookback <= stamp <= now + 5:
                        yield event, stamp
                except (ValueError, TypeError, KeyError, OSError, OverflowError):
                    continue
            self.cursors[path] = (*key, f.tell())

    def drop(self, key):
        self.live.pop(key, None)
        self.live_states.pop(key, None)
        self.began.pop(key, None)
        self.turns.pop(key, None)
        self.live_projects.pop(key, None)

    def task_key(self, provider, path, event):
        if provider == "Antigravity":
            return provider, path, "", ""
        sid = str(event.get("sessionId") or "")
        turn = str(event.get("turnId") or event.get("sourceTurn") or "")
        # Process-wide working/idle messages must not end another session's turn.
        generic = (provider, path, "", "")
        if not sid and not turn:
            if any(k[:2] == generic[:2] and k != generic for k in self.live):
                return None
            return generic
        self.drop(generic)
        base = provider, path, sid
        known = [k for k in self.live if k[:3] == base and k[3]]
        if turn:
            self.drop((*base, ""))
        elif known:
            if event.get("event") == "AgentStatus" or len(known) > 1:
                return None
            return known[0]
        return *base, turn

    def scan(self):
        now = time.time()
        observed = now if now > self._last_observed else math.nextafter(self._last_observed, math.inf)
        self._last_observed = observed
        result = Activity(observed=observed)
        self.latest = {k: v for k, v in self.latest.items() if now - v[0] <= LONG_QUIET_LIMIT}
        readable = set()
        sources = [
            (
                home / "brain",
                "*/.system_generated/logs/transcript.jsonl",
                "Antigravity",
                agy_state,
                agy_pet_state,
                agy_errored,
            )
            for home in self.agy_homes
        ]
        sources.append((self.bridge, "dsh-*.jsonl", "DeepSeek", dsh_state, dsh_pet_state, dsh_errored))
        full_agy_sweep = now >= self._cold_sweep_at
        if full_agy_sweep:
            self._hot_agy.clear()
        live_agy_paths = {k[1] for k in self.live if k[0] == "Antigravity"}
        for root, pattern, provider, state, pet_state, is_err in sources:
            try:
                paths = self.paths(root, pattern, now)
            except OSError:
                continue
            if provider == "Antigravity" and not full_agy_sweep:
                # Re-check recently modified or live transcripts; cold ones wait for dirty/sweep.
                check_paths = [p for p in paths if p in self._hot_agy or p in live_agy_paths]
            else:
                check_paths = paths
            for path in check_paths:
                try:
                    for event, stamp in self.events(path, now):
                        running = state(event)
                        if running is None:
                            continue
                        if provider == "DeepSeek":
                            self.bridge_seen = max(stamp, self.bridge_seen)
                        key = self.task_key(provider, path, event)
                        if key is None:
                            continue
                        previous = self.latest.get(key)
                        if previous and (
                            stamp < previous[0]
                            or (stamp == previous[0] and not previous[1] and key[3])
                        ):
                            continue
                        self.latest[key] = (stamp, running)
                        if running:
                            self.began.setdefault(key, stamp)
                            # The transcript path identifies a conversation, not an individual turn.
                            if provider == "Antigravity" and key not in self.turns:
                                self.turns[key] = str(
                                    event.get("turn_id") or event.get("turnId") or f"start-{stamp:.6f}"
                                )
                            self.live[key] = stamp
                            self.live_states[key] = pet_state(event)
                            raw_proj = event.get("cwd") or event.get("project")
                            if isinstance(raw_proj, str) and raw_proj.strip():
                                self.live_projects[key] = os.path.normpath(raw_proj.strip())[:1024]
                        else:
                            known = key in self.live
                            started_at = self.began.get(key, stamp)
                            turn = self.turns.get(key, key[3])
                            proj = self.live_projects.get(key, "")
                            self.drop(key)
                            if known and stamp >= now - 10:
                                result.finished.add(provider)
                                failed = is_err(event)
                                if failed:
                                    result.errored.add(provider)
                                f_sid = key[1].parents[2].name if provider == "Antigravity" else key[2]
                                result.finished_rows.append(
                                    LiveTask(
                                        provider,
                                        f_sid,
                                        turn,
                                        "error" if failed else "done",
                                        stamp,
                                        source="transcript" if provider == "Antigravity" else "bridge",
                                        started=started_at,
                                        project=proj,
                                    )
                                )
                    readable.add(path)
                    if provider == "Antigravity" and full_agy_sweep:
                        cur = self.cursors.get(path)
                        if (cur and cur[1] / 1e9 >= now - HOT_WINDOW) or path in live_agy_paths:
                            self._hot_agy.add(path)
                except OSError:
                    continue
        if full_agy_sweep:
            self._cold_sweep_at = now + COLD_SWEEP_INTERVAL
        for key, stamp in list(self.live.items()):
            st = self.live_states.get(key, "working")
            limit = quiet_limit_for(st)
            if key[1] in readable and now - stamp <= limit:
                provider = key[0]
                result.active.add(provider)
                sid = key[1].parents[2].name if provider == "Antigravity" else key[2]
                if sid:
                    result.rows.append(
                        LiveTask(
                            provider,
                            sid,
                            self.turns.get(key, key[3]),
                            st,
                            stamp,
                            source="transcript" if provider == "Antigravity" else "bridge",
                            started=self.began[key],
                            project=self.live_projects.get(key, ""),
                        )
                    )
                cur = result.states.get(provider)
                if cur is None or STATE_PRIORITY.get(st, 0) > STATE_PRIORITY.get(cur, 0):
                    result.states[provider] = st
            else:
                self.drop(key)
        # Native session activity expires after 18 s. A root mtime or a cached
        # list cannot detect writes to archives inside existing project folders.
        if now - self.bridge_seen > 30 and "DeepSeek" not in result.active:
            watched = set()
            if now >= self._sessions_missing_until:
                if not self.sessions.is_dir():
                    self._sessions_missing_until = now + 60.0
                else:
                    for folder in self.sessions.glob("*/*"):
                        try:
                            with os.scandir(folder) as entries:
                                for entry in entries:
                                    if not (
                                        entry.name.startswith("session")
                                        and entry.name.endswith(".jsonl.zstd")
                                    ):
                                        continue
                                    try:
                                        if not entry.is_file(follow_symlinks=False):
                                            continue
                                        stamp = entry.stat(follow_symlinks=False).st_mtime
                                    except OSError:
                                        continue
                                    if len(watched) < 128:
                                        watched.add(entry.path)
                                    if self.bridge_seen < stamp <= now + 5:
                                        self.native_until = max(self.native_until, stamp + 18)
                        except OSError:
                            continue
            self.watch_files = frozenset(watched)
            if now < self.native_until:
                result.active.add("DeepSeek")
                result.states["DeepSeek"] = "working"
                result.rows.append(
                    LiveTask("DeepSeek", "", "", "working", self.native_until - 18, source="mtime")
                )
        return result


__all__ = ["LONG_QUIET_LIMIT", "QUIET_LIMIT", "Activity", "ExternalActivity"]

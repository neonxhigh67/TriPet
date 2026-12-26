"""Resolve one on-screen task independently of quota polling and unread history."""

import time
from dataclasses import dataclass, replace

from tripet.providers.activity import ACTIVE, quiet_limit_for


@dataclass(frozen=True)
class LiveTask:
    platform: str
    sid: str
    turn: str
    state: str
    stamp: float
    title: str = ""
    source: str = "logs"
    started: float = 0
    project: str = ""

    @property
    def key(self):
        return self.platform, self.sid, self.turn

    @property
    def rank(self):
        if self.state == "waiting":
            return 0
        return 2 if self.state in {"thinking", "replying"} else 1

    def elapsed(self):
        seconds = max(0, int(time.time() - self.started))
        minutes, seconds = divmod(seconds, 60)
        return f"{minutes:02d}:{seconds:02d}"


class TaskFocus:
    """Manual focus is scoped to a turn. A pinned character is a separate UI preference."""

    def __init__(self):
        self.rows = ()
        self.primary = None
        self.pinned = None

    def select(self, key):
        if key is not None and not any(t.key == key for t in self.rows):
            return False
        self.pinned = key
        return True

    def refresh(self, tasks, external, states, now=None):
        now = time.time() if now is None else now
        previous = {row.key: row for row in self.rows}
        candidates = [
            LiveTask("Codex", t.sid, t.turn, t.state, t.stamp, t.title, "session", project=t.cwd)
            for t in tasks
            if t.state in ACTIVE
        ]
        candidates.extend(external)
        for provider, state in states.items():
            if not any(row.platform == provider for row in external):
                key = (provider, "", "")
                stamp = previous[key].stamp if key in previous else now
                candidates.append(LiveTask(provider, "", "", state, stamp, source="platform"))

        current = {}
        for row in candidates:
            if row.state not in ACTIVE or row.stamp > now + 5:
                continue
            old = current.get(row.key) or previous.get(row.key)
            if old and old.stamp > row.stamp:
                row = old
            if now - row.stamp > quiet_limit_for(row.state):
                continue
            start = old.started if old else (row.started or row.stamp)
            current[row.key] = replace(row, started=start)
        if self.pinned not in current:
            self.pinned = None
        held = self.primary.key if self.primary else None
        # Keep list positions stable while rows change state under the cursor.
        self.rows = tuple(sorted(current.values(), key=lambda t: (t.started, t.key)))
        self.primary = current.get(self.pinned) or min(
            self.rows, key=lambda t: (t.rank, t.key != held, t.started, t.key), default=None
        )
        return self.primary

    def pick_for_platform(self, platform: str) -> LiveTask | None:
        """Pick the highest-priority active task for one platform using the same rule as primary."""
        held = self.primary.key if self.primary else None
        if self.pinned and self.pinned[0] == platform:
            for row in self.rows:
                if row.key == self.pinned:
                    return row
        candidates = [row for row in self.rows if row.platform == platform]
        return min(
            candidates,
            key=lambda t: (t.rank, t.key != held, t.started, t.key),
            default=None,
        )

    def pick_excluding(self, platforms: set[str]) -> LiveTask | None:
        """Pick the highest-priority active task outside delegated secondary platforms."""
        held = self.primary.key if self.primary else None
        if self.pinned and self.pinned[0] not in platforms:
            for row in self.rows:
                if row.key == self.pinned:
                    return row
        candidates = [row for row in self.rows if row.platform not in platforms]
        return min(
            candidates,
            key=lambda t: (t.rank, t.key != held, t.started, t.key),
            default=None,
        )

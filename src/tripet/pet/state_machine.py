"""Task-to-pet animation state machine with coarse (static) and fine (pack) action modes."""

import time

# Coarse mapping for static / 4-pose fallback rendering.
COARSE_TASK_MAP = {
    "waiting": "warning",
    "error": "warning",
    "thinking": "thinking",
    "replying": "thinking",
    "working": "working",
    "editing": "working",
    "reading": "thinking",
    "searching": "working",
    "delegating": "working",
    "compacting": "thinking",
}

# Fine-grained mapping for animated local/bundled packs.
PACK_TASK_MAP = {
    "waiting": "waiting",
    "error": "error",
    "thinking": "thinking",
    "replying": "replying",
    "working": "working",
    "editing": "editing",
    "reading": "reading",
    "searching": "searching",
    "delegating": "delegating",
    "compacting": "compacting",
}


class State:
    def __init__(self):
        self.last = time.monotonic()
        self.drag = False
        self.special = "idle"
        self.until = 0
        self.task = "idle"
        self.music = False

    def flash(self, action, duration=2.2):
        self.last = time.monotonic()
        self.until = self.last + duration
        self.special = action

    def action(self):
        """Coarse 8+1 state for static / 4-pose fallback sprites."""
        if self.drag:
            return "drag"
        now = time.monotonic()
        if now < self.until:
            if self.special in ("error", "waiting"):
                return "warning"
            if self.special == "replying":
                return "thinking"
            if self.special == "started":
                return "happy"
            return self.special
        if mapped := COARSE_TASK_MAP.get(self.task):
            return mapped
        if self.music:
            return "music"
        return "sleep" if now - self.last > 300 else "idle"

    def pack_mode(self):
        """Fine-grained action mode for animated character packs."""
        if self.drag:
            return "drag"
        now = time.monotonic()
        if now < self.until:
            return self.special
        if mapped := PACK_TASK_MAP.get(self.task):
            return mapped
        if self.music:
            return "music"
        return "sleep" if now - self.last > 300 else "idle"

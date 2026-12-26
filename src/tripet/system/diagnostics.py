"""Local redacted error logging, animation pause tracing, and diagnostic export."""

from __future__ import annotations

import ctypes
import json
import logging
import os
import platform
import re
import sys
import threading
import time
import traceback
from collections import deque
from contextlib import suppress
from ctypes import wintypes
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

from tripet import __version__

PAUSE_LABELS = {
    "locked": "系统锁屏",
    "suspended": "系统休眠",
    "fullscreen": "全屏让位",
    "stashed": "隐藏到托盘",
    "capsule": "仅胶囊模式",
    "edge": "边缘收纳",
    "unexpected": "异常停播",
}

_SECRET_PATTERNS = (
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-+/=]{8,}"),
    re.compile(r"\b(?:sk|pk|rk|api|key|tok|ghp|gho|xox[abp]|AIza)[-_]?[A-Za-z0-9._\-]{10,}\b"),
    re.compile(r"(?i)([?&](?:api_?key|key|token|secret|auth|password)=)[^&\s\"']+"),
    re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
)
_USER_PATH_RE = re.compile(r"(?i)[A-Z]:\\Users\\[^\\/:*?\"<>|\r\n]+")


def redact(text: str) -> str:
    """Strip API keys, bearer tokens, emails, and user-identifying local paths."""
    if not text:
        return ""
    out = str(text)
    for env_name, tag in (
        ("LOCALAPPDATA", "<LOCALAPPDATA>"),
        ("APPDATA", "<APPDATA>"),
        ("USERPROFILE", "<USER>"),
    ):
        val = os.environ.get(env_name)
        if val:
            out = re.sub(re.escape(val), tag, out, flags=re.IGNORECASE)
            out = re.sub(re.escape(val.replace("\\", "/")), tag, out, flags=re.IGNORECASE)
    out = _USER_PATH_RE.sub("<USER>", out)
    out = _SECRET_PATTERNS[0].sub(r"\1<REDACTED>", out)
    out = _SECRET_PATTERNS[1].sub("<REDACTED>", out)
    out = _SECRET_PATTERNS[2].sub(r"\1<REDACTED>", out)
    out = _SECRET_PATTERNS[3].sub("<EMAIL>", out)
    return out


class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def working_set_mib() -> tuple[float, float]:
    """Return current and peak Windows working set in MiB without psutil."""
    try:
        kernel32 = ctypes.windll.kernel32
        psapi = ctypes.windll.psapi
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
        psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
        counters = _PROCESS_MEMORY_COUNTERS()
        counters.cb = ctypes.sizeof(counters)
        handle = kernel32.GetCurrentProcess()
        if psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
            return (
                round(counters.WorkingSetSize / 1048576, 2),
                round(counters.PeakWorkingSetSize / 1048576, 2),
            )
    except (OSError, AttributeError):
        pass
    return 0.0, 0.0


class Diagnostics:
    """Thread-safe local diagnostics store with rotating redacted file logging."""

    def __init__(self, folder: Path | None = None):
        self.folder = Path(folder) if folder else None
        self.log_path = self.folder / "tripet.log" if self.folder else None
        self.started_at = time.time()
        self.started_mono = time.monotonic()
        self._lock = threading.Lock()
        self.pause_events: deque[dict] = deque(maxlen=200)
        self.error_events: deque[dict] = deque(maxlen=100)
        self.provider_stats: dict[str, dict] = {}
        self.provider_events = deque(maxlen=80)
        self._outages = {}
        self.jobs = {}
        self._pause_state: dict | None = None
        self._sink = None
        self._logger = None
        self._handler = None
        self._prev_excepthook = None
        self._prev_threadhook = None
        if self.log_path:
            self._init_logger()

    def _init_logger(self):
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            logger = logging.getLogger(f"tripet.diag.{id(self)}")
            logger.setLevel(logging.INFO)
            logger.propagate = False
            handler = RotatingFileHandler(
                self.log_path,
                maxBytes=512 * 1024,
                backupCount=2,
                encoding="utf-8",
            )
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            logger.addHandler(handler)
            self._logger = logger
            self._handler = handler
        except OSError:
            self._logger = None
            self._handler = None

    def close(self):
        self.uninstall_hooks()
        if self._logger and self._handler:
            with suppress(OSError, ValueError):
                self._logger.removeHandler(self._handler)
                self._handler.close()
            self._handler = None
            self._logger = None

    def set_sink(self, sink):
        """Attach an optional live event callback (used by --soak/--check)."""
        with self._lock:
            self._sink = sink

    def _emit_sink(self, payload: dict):
        sink = self._sink
        if sink:
            with suppress(Exception):
                sink(payload)

    def install_hooks(self):
        if self._prev_excepthook is not None:
            return
        self._prev_excepthook = sys.excepthook
        self._prev_threadhook = threading.excepthook

        def on_exc(exc_type, exc_value, exc_tb):
            self.log_exception("main", exc_value, exc_tb)
            if self._prev_excepthook:
                self._prev_excepthook(exc_type, exc_value, exc_tb)

        def on_thread_exc(args):
            self.log_exception(
                f"thread:{getattr(args.thread, 'name', '?')}", args.exc_value, args.exc_traceback
            )
            if self._prev_threadhook:
                self._prev_threadhook(args)

        sys.excepthook = on_exc
        threading.excepthook = on_thread_exc

    def uninstall_hooks(self):
        if self._prev_excepthook is not None:
            sys.excepthook = self._prev_excepthook
            self._prev_excepthook = None
        if self._prev_threadhook is not None:
            threading.excepthook = self._prev_threadhook
            self._prev_threadhook = None

    def log_event(self, kind: str, message: str, **fields):
        clean_msg = redact(message)
        clean_fields = {k: redact(str(v)) if isinstance(v, str) else v for k, v in fields.items()}
        if self._logger:
            extra = " " + json.dumps(clean_fields, ensure_ascii=False) if clean_fields else ""
            with suppress(OSError):
                self._logger.info("[%s] %s%s", kind, clean_msg, extra)

    def log_exception(self, context: str, exc: BaseException | None, tb=None):
        if exc is None:
            return
        summary = redact(f"{type(exc).__name__}: {exc}")
        frames = "".join(traceback.format_exception(type(exc), exc, tb or exc.__traceback__, limit=8))
        clean_tb = redact(frames)
        entry = {
            "at": round(time.time(), 3),
            "elapsed": round(time.monotonic() - self.started_mono, 2),
            "context": redact(context),
            "error": summary,
        }
        with self._lock:
            self.error_events.append(entry)
        if self._logger:
            with suppress(OSError):
                self._logger.error("[%s] %s\n%s", redact(context), summary, clean_tb.strip())
        self._emit_sink({"error_log": entry})

    def record_pause(self, active: bool, reason: str):
        """Record an animation pause/resume transition with exact reason and duration."""
        now_wall = round(time.time(), 3)
        now_mono = time.monotonic()
        elapsed = round(now_mono - self.started_mono, 2)
        event = None
        with self._lock:
            if active:
                if self._pause_state and self._pause_state["reason"] == reason:
                    return None
                if self._pause_state:
                    # Reason shifted while already paused (e.g., fullscreen -> locked).
                    prev = self._pause_state
                    self.pause_events.append(
                        {
                            "event": "reason_change",
                            "from": prev["reason"],
                            "reason": reason,
                            "at": now_wall,
                            "elapsed": elapsed,
                            "duration_s": round(now_mono - prev["mono"], 2),
                        }
                    )
                self._pause_state = {"reason": reason, "at": now_wall, "mono": now_mono}
                event = {
                    "event": "pause",
                    "reason": reason,
                    "label": PAUSE_LABELS.get(reason, reason),
                    "at": now_wall,
                    "elapsed": elapsed,
                }
                self.pause_events.append(event)
            elif self._pause_state is not None:
                prev = self._pause_state
                self._pause_state = None
                duration = round(max(0.0, now_mono - prev["mono"]), 2)
                event = {
                    "event": "resume",
                    "reason": prev["reason"],
                    "label": PAUSE_LABELS.get(prev["reason"], prev["reason"]),
                    "at": now_wall,
                    "elapsed": elapsed,
                    "duration_s": duration,
                }
                self.pause_events.append(event)
        if event:
            self.log_event(
                "animation",
                f"{event['event']}:{event['reason']}",
                **{k: v for k, v in event.items() if k in ("duration_s", "elapsed")},
            )
            self._emit_sink({"animation_event": event})
        return event

    def record_unexpected_stop(self, recovered: bool = True):
        now_wall = round(time.time(), 3)
        elapsed = round(time.monotonic() - self.started_mono, 2)
        event = {
            "event": "unexpected_stop",
            "reason": "unexpected",
            "label": PAUSE_LABELS["unexpected"],
            "recovered": recovered,
            "at": now_wall,
            "elapsed": elapsed,
        }
        with self._lock:
            self.pause_events.append(event)
        self.log_event("animation", "unexpected_stop", recovered=recovered, elapsed=elapsed)
        self._emit_sink({"animation_event": event})
        return event

    def current_pause_reason(self) -> str:
        with self._lock:
            return self._pause_state["reason"] if self._pause_state else ""

    def record_ui_work(self, operation, started, ok=True):
        if self._sink:
            self._emit_sink(
                {
                    "ui_work": operation,
                    "ok": ok,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 2),
                }
            )

    def record_job(self, name, latency_ms):
        with self._lock:
            job = self.jobs.setdefault(name, {"count": 0, "total_ms": 0, "maximum_ms": 0})
            job["count"] += 1
            job["total_ms"] = round(job["total_ms"] + latency_ms, 1)
            job["maximum_ms"] = max(job["maximum_ms"], round(latency_ms, 1))

    def record_provider(
        self,
        name: str,
        ok: bool,
        latency_ms: float | None = None,
        error: str = "",
        code: str = "unknown",
        *,
        phase: str = "",
    ):
        now_wall = round(time.time(), 3)
        now = time.monotonic()
        data = {
            "provider": name,
            "ok": ok,
            "latency_ms": round(latency_ms, 1) if latency_ms is not None else None,
        }
        if phase:
            data["phase"] = phase
        with self._lock:
            stat = self.provider_stats.setdefault(
                name,
                {
                    "ok": 0,
                    "fail": 0,
                    "last_ok_at": None,
                    "last_fail_at": None,
                    "last_error": "",
                    "last_latency_ms": None,
                },
            )
            if ok:
                stat["ok"] += 1
                if name in self._outages:
                    data["recovery_s"] = round(now - self._outages.pop(name), 2)
                    stat["last_recovery_s"] = data["recovery_s"]
                stat["last_ok_at"] = now_wall
                stat["last_error"] = ""
            else:
                self._outages.setdefault(name, now)
                data["category"] = code
                stat["last_failure_category"] = code
                stat["fail"] += 1
                stat["last_fail_at"] = now_wall
                stat["last_error"] = redact(error)[:160]
            if latency_ms is not None:
                stat["last_latency_ms"] = round(latency_ms, 1)
            if not ok or "recovery_s" in data:
                self.provider_events.append({"at": now_wall, **data})
        self._emit_sink(data)
        if "recovery_s" in data:
            self.log_event("provider", f"{name} recovered", duration_s=data["recovery_s"])
        if not ok and error:
            self.log_event("provider", f"{name} failed: {error}", category=code)

    def tail_log(self, max_lines: int = 80) -> list[str]:
        if not self.log_path or not self.log_path.is_file():
            return []
        try:
            lines = self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            return [redact(line) for line in lines[-max_lines:]]
        except OSError:
            return []

    def build_report(self, controller=None, window=None) -> dict:
        """Assemble a privacy-safe diagnostic snapshot excluding keys, prompts, and local paths."""
        from PySide6 import __version__ as pyside_version

        cur_mib, peak_mib = working_set_mib()
        with self._lock:
            pauses = list(self.pause_events)
            errors = list(self.error_events)
            stats = {k: dict(v) for k, v in self.provider_stats.items()}
            incidents = list(self.provider_events)
            jobs = {k: dict(v) for k, v in self.jobs.items()}
            active_pause = self._pause_state["reason"] if self._pause_state else ""
        providers_summary = {}
        if controller is not None:
            for name in ("Codex", "Antigravity", "DeepSeek"):
                snap = controller.data.get(name)
                providers_summary[name] = {
                    "state": controller.connection_state(name)
                    if hasattr(controller, "connection_state")
                    else ("error" if name in controller.errors else ("ok" if snap else "idle")),
                    "has_data": snap is not None,
                    "last_ok_at": controller.last_ok.get(name)
                    if hasattr(controller, "last_ok")
                    else (snap.timestamp if snap else None),
                    "fail_count": controller.fail.get(name, 0),
                    "error": redact(controller.errors.get(name, "")),
                    "stats": stats.get(name, {}),
                }
        animation_info = {}
        if window is not None:
            animation_info = {
                "character": window.name if window.name in ("GPT", "Gemini", "DeepSeek") else "custom",
                "mode": window.behavior.mode,
                "size_pct": window.behavior.size,
                "timer_active": window.sprite.timer.isActive(),
                "loop_cache_kib": window.sprite.cache_bytes() // 1024,
                "sprite_paints": window.sprite.paint_count,
                "capsule_draws": window.capsule.draw_count,
                "current_pause_reason": active_pause,
                "using_pack": bool(window.sprite.player),
                "clip_count": len(window.sprite.player.pack.clips) if window.sprite.player else 0,
                "bad_clips": len(window.sprite.player.bad) if window.sprite.player else 0,
            }
        refresh_info = {}
        if controller is not None and hasattr(controller, "refresh_policy"):
            refresh_info = dict(controller.refresh_policy)
        store_info = {}
        if controller is not None:
            store = controller.store
            store_info = {
                "schema_version": getattr(store, "schema_version", 0),
                "recovered": bool(getattr(store, "recovered", False)),
            }
        return {
            "health_check": getattr(self, "health_snapshot", {}),
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "app_version": __version__,
            "uptime_s": round(time.monotonic() - self.started_mono, 1),
            "environment": {
                "os": platform.platform(),
                "python": platform.python_version(),
                "pyside6": pyside_version,
            },
            "memory_mib": {"working_set": cur_mib, "peak_working_set": peak_mib},
            "storage": store_info,
            "refresh_policy": refresh_info,
            "providers": providers_summary,
            "provider_incidents": incidents,
            "background_jobs": jobs,
            "animation": animation_info,
            "pause_history": pauses,
            "recent_errors": errors,
            "log_tail": self.tail_log(80),
        }

    def export(self, dest: Path, controller=None, window=None) -> Path:
        dest = Path(dest)
        payload = self.build_report(controller, window)
        dest.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return dest

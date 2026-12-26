import time
from contextlib import suppress
from datetime import date, datetime

import pywintypes
from PySide6.QtCore import QObject, QRunnable, QThreadPool, QTimer, Signal, Slot

from tripet.providers.activity import ACTIVE, CodexActivityProvider, quiet_limit_for
from tripet.providers.activity.external import ExternalActivity
from tripet.providers.quota import PROVIDERS, AuthIssue, Codex, diagnostic, error_code, retry_delay
from tripet.providers.quota.secondary import SecondaryBalances
from tripet.storage.usage import UsageIndex, default_agy_homes
from tripet.system import credentials
from tripet.system.diagnostics import Diagnostics
from tripet.system.media import NowPlaying, current_media
from tripet.system.process_runner import CliRequest
from tripet.system.watcher import LogWatcher

from .accounts import AccountBook
from .assistant import evaluate_synergy
from .burn import BurnTracker
from .chat import Conversations
from .companion import DailyEnergy
from .focus import TaskFocus
from .journal import CompanionJournal, NurtureSystem
from .memory import MemoryStore
from .models import Snapshot
from .pricing import PriceBook
from .proactive import ProactiveEngine, ProactiveMessage
from .relations import RelationSystem
from .tasks import TaskHistoryStore

ACTIVE_INTERVAL = {"Codex": 16, "Antigravity": 30, "DeepSeek": 6}
DEFAULT_LIMITS = {"CNY": [10, 2], "USD": [2, 0.5]}
REFRESH_PRESETS = {
    "realtime": {
        "label": "实时",
        "idle": {"Codex": 120, "Antigravity": 180, "DeepSeek": 120},
        "active": {"Codex": 12, "Antigravity": 20, "DeepSeek": 4},
    },
    "balanced": {
        "label": "均衡",
        "idle": {"Codex": 300, "Antigravity": 300, "DeepSeek": 300},
        "active": {"Codex": 16, "Antigravity": 30, "DeepSeek": 6},
    },
    "saver": {
        "label": "省电",
        "idle": {"Codex": 600, "Antigravity": 900, "DeepSeek": 600},
        "active": {"Codex": 30, "Antigravity": 60, "DeepSeek": 15},
    },
}
IDLE_FALLBACK_SCAN = 10  # Below the native DeepSeek 18-second activity window.
USAGE_DIRTY_DEBOUNCE = 15  # Coalesce log writes before re-indexing usage.
USAGE_IDLE_FALLBACK = 600  # Periodic fallback usage scan when completely idle.
MEDIA_ACTIVE_INTERVAL = 4
MEDIA_IDLE_INTERVAL = 15
CLI_PEERS = {"Codex": "Antigravity", "Antigravity": "Codex"}
CLI_STAGGER_SECONDS = 15
FULLSCREEN_SETTLE_SECONDS = 8
RESUME_RETRY_SECONDS = 8


def normalize_refresh_policy(raw) -> dict:
    preset = raw.get("preset", "balanced") if isinstance(raw, dict) else "balanced"
    if preset not in (*REFRESH_PRESETS, "custom"):
        preset = "balanced"
    base = REFRESH_PRESETS.get(preset, REFRESH_PRESETS["balanced"])
    idle_raw = raw.get("idle", {}) if isinstance(raw, dict) else {}
    idle = {}
    for name in PROVIDERS:
        val = (
            idle_raw.get(name, base["idle"][name]) if isinstance(idle_raw, dict) else base["idle"][name]
        )
        try:
            sec = int(val)
        except (TypeError, ValueError):
            sec = base["idle"][name]
        idle[name] = max(60, min(3600, sec))
    return {"preset": preset, "idle": idle}


class Worker(QRunnable):
    def __init__(self, key, fn, signal):
        super().__init__()
        self.key, self.fn, self.signal = key, fn, signal

    def run(self):
        try:
            result = self.fn()
        except Exception as e:  # noqa: BLE001 - isolate provider failures at the thread boundary
            result = e.with_traceback(None)
        with suppress(RuntimeError):
            self.signal.emit(self.key, result)


class Controller(QObject):
    result = Signal(str, object)
    changed = Signal()
    alert = Signal(str, str)
    imported = Signal(object)
    indexed = Signal()
    proactive_ready = Signal(str, str)

    def __init__(self, store, diagnostics=None, *, migrate_keys=True):
        super().__init__()
        self.store = store
        self.diagnostics = diagnostics or Diagnostics(store.folder)
        credentials.bind_store(store, migrate=migrate_keys)
        self.accounts = AccountBook(store)
        disabled = store.get("quota_disabled", [])
        self.disabled_platforms = {name for name in PROVIDERS if isinstance(disabled, list) and name in disabled}
        self.read_logs = bool(store.get("privacy/logs", True))
        self.optional_network = bool(store.get("privacy/network", True))
        self._prune_due = store.get("privacy/pruned", 0) + 86400
        self._polish_owners = {}
        self.codex_quota = Codex(self.accounts.home)
        self.auth_errors = {}
        self.limits = store.get("limits", DEFAULT_LIMITS)
        self.refresh_policy = normalize_refresh_policy(store.get("refresh_policy"))
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(5)
        self.busy = set()
        self._waiting_cli = None
        self._cli_requests = {}
        self._fullscreen_pause = False
        self.cli_resume_at = 0.0
        self._resume_retry = set()
        self._clock = time.time(), time.monotonic()
        self._invalidated = set()
        self._discard_results = set()
        self.due = {}
        self.fail = {}
        self.sources = {name: set() for name in PROVIDERS}
        self.requested = {}
        self.query_started = {}
        self.pending = set()
        self.settle = {}
        self.local_codex_at = float("-inf")
        self.codex_started = 0
        self.errors = {}
        self.warnings = {}
        self.low_since = {
            k: int(v) for k, v in (store.get("low_since") or {}).items() if isinstance(v, (int, float))
        }
        self.recovery_seen = {
            k: list(v)[-30:]
            for k, v in (store.get("recovery_seen") or {}).items()
            if isinstance(v, list)
        }
        self.data = {}
        self.last_ok = {}
        self.burn = BurnTracker()
        self.ext_states = {}
        self.focus = TaskFocus()
        self.ext_rows = ()
        self.live_codex = None if self.read_logs else ()
        self.external_stamp = 0.0
        self.last_task_event: dict[str, str] = {}
        self.media = NowPlaying()
        self.media_reader = current_media
        self.music_enabled = bool(store.get("music_link", True))
        self.energy = DailyEnergy()
        self.today_totals = {"Codex": 0, "Antigravity": 0}
        self.today_ds_spend = None
        try:
            scope = credentials.balance_scope(credentials.api_key(store))
        except (pywintypes.error, OSError, ValueError):
            scope = ""
        self._cached_accounts = {}
        for name in PROVIDERS:
            try:
                raw = store.get("quota/" + name)
                if raw:
                    snap = Snapshot.load(raw)
                    self._cached_accounts[name] = snap.account
                    if name in CLI_PEERS:
                        # Login may have changed while TriPet was closed. Wait for a live identity.
                        continue
                    if name == "DeepSeek" and (not scope or snap.account != scope):
                        continue
                    self.data[name] = snap
                    self.last_ok[name] = snap.timestamp
                    self.warnings[name] = snap.alert(self.limits)
                    self.burn.record(name, snap)
            except (KeyError, ValueError, TypeError):
                pass
        self.pricing = PriceBook(store)
        self.activity = CodexActivityProvider(store)
        self.usage = UsageIndex(store, self.activity.home, default_agy_homes(), pricing=self.pricing)
        self.usage.account = scope
        self._balance_request = None
        self._refresh_cached_today()
        self.external = ExternalActivity(self.usage.agy_homes)
        self.task_history = TaskHistoryStore(store)
        self._codex_started: dict[tuple[str, str], float] = {}
        self.watcher = LogWatcher(
            self.activity.home,
            self.usage.agy_homes,
            self.external.bridge,
            self.external.sessions,
            self,
        )
        self.watcher.dirty.connect(self.on_fs_dirty)
        # On resume let windows paint before rebuilding the watched directory
        # tree. Immediate local scans and quota refreshes remain independent.
        self._restart_watch = QTimer(self, singleShot=True, interval=350)
        self._restart_watch.timeout.connect(self.watcher.start)
        self._rescan = set()
        self.memory = MemoryStore(store)
        self.journal = CompanionJournal(store)
        self.memory.change_account(scope)
        self.journal.change_account(scope)
        self.nurture = NurtureSystem(store)
        self.proactive = ProactiveEngine(store)
        self.relations = RelationSystem(store)
        self.chat = Conversations(self)
        self.chat.activity.connect(self.chat_activity)
        self.scan_result = None
        self._usage_dirty = True
        self.tasks = store.recent()
        if self.tasks:
            self.task_history.record_codex_tasks(self.tasks)
        self.changed.connect(self.refresh_focus)
        self.refresh_focus()
        self.paused = False
        self.secondary = SecondaryBalances(self)
        self.result.connect(self.receive)
        self.timer = QTimer(self)
        self.timer.setInterval(2000)
        self.timer.timeout.connect(self.poll)

    def _refresh_cached_today(self):
        today = date.today()
        self._local_day = today
        self._utc_offset = datetime.now().astimezone().utcoffset()
        try:
            self.energy = self.usage.today_focus()
        except OSError:
            self.energy = DailyEnergy()
        try:
            totals = self.usage.daily_tokens(today)
        except OSError:
            totals = {}
        for plat in ("Codex", "Antigravity"):
            self.today_totals[plat] = totals.get(plat, 0)
        ds = self.data.get("DeepSeek")
        ds_cur = ds.balances[0].currency if ds and ds.balances else None
        try:
            self.today_ds_spend = self.usage.deepseek_spend(today, today, ds_cur)
        except OSError:
            self.today_ds_spend = None

    def idle_interval(self, name: str) -> int:
        return int(self.refresh_policy["idle"].get(name, 300))

    def active_interval(self, name: str) -> int:
        preset = self.refresh_policy.get("preset", "balanced")
        table = REFRESH_PRESETS.get(preset, REFRESH_PRESETS["balanced"])["active"]
        return int(table.get(name, ACTIVE_INTERVAL.get(name, 16)))

    def apply_refresh_preset(self, preset: str):
        if preset not in REFRESH_PRESETS:
            return
        self.refresh_policy = {
            "preset": preset,
            "idle": dict(REFRESH_PRESETS[preset]["idle"]),
        }
        self.store.set("refresh_policy", self.refresh_policy)
        now = time.monotonic()
        for name in PROVIDERS:
            if name in self.requested and not self.fail.get(name):
                self.due[name] = self.requested[name] + self.idle_interval(name)
            elif name in self.due and self.due[name] > now + self.idle_interval(name):
                self.due[name] = now + self.idle_interval(name)
        self.changed.emit()

    def set_platform_interval(self, name: str, seconds: int):
        if name not in PROVIDERS:
            return
        sec = max(60, min(3600, int(seconds)))
        idle = dict(self.refresh_policy["idle"])
        idle[name] = sec
        matched = next(
            (k for k, cfg in REFRESH_PRESETS.items() if cfg["idle"] == idle),
            "custom",
        )
        self.refresh_policy = {"preset": matched, "idle": idle}
        self.store.set("refresh_policy", self.refresh_policy)
        if name in self.requested and not self.fail.get(name):
            self.due[name] = self.requested[name] + sec
        self.changed.emit()

    def refresh_summary(self) -> str:
        preset = self.refresh_policy.get("preset", "balanced")
        if preset in REFRESH_PRESETS:
            label = REFRESH_PRESETS[preset]["label"]
            idle = self.refresh_policy["idle"]
            mins = sorted({v // 60 for v in idle.values()})
            span = f"{mins[0]} 分钟" if len(mins) == 1 else f"{mins[0]}–{mins[-1]} 分钟"
            return f"{label}模式 · 任务时加速 · 空闲每 {span}"
        return "自定义刷新频率 · 任务时自动加速"

    def connection_state(self, name: str) -> str:
        if name in self.busy:
            return "syncing"
        if name in self.errors:
            return "error"
        snap = self.data.get(name)
        if not snap:
            return "idle"
        stale_after = max(360, self.idle_interval(name) + 60)
        age = time.time() - snap.timestamp
        if name in self._invalidated or age < -30 or age > stale_after:
            return "stale"
        return "ok"

    def retry_eta(self, name: str) -> int:
        if not self.fail.get(name):
            return 0
        left = self.due.get(name, 0) - time.monotonic()
        return max(0, int(left))

    def set_log_access(self, enabled):
        self.store.set("privacy/logs", enabled)
        self.read_logs = enabled
        if not enabled:
            self._restart_watch.stop()
            self.watcher.stop()
            self._rescan.clear()
            self.live_codex = ()
            self.ext_rows = ()
            self.ext_states.clear()
            for name in self.sources:
                self.sources[name].discard("logs")
            self.refresh_focus()
            self.changed.emit()
        elif not self.paused:
            self.watcher.start()
            self.poll(force=True)

    def start(self):
        if self.read_logs:
            self.watcher.start()
        self.timer.start()
        self.poll(force=True)

    def submit(self, key, fn):
        if key in self.busy:
            return
        self.busy.add(key)
        # Background profiles start only when this lane is idle. Both foreground
        # providers can then queue while that profile is in flight.
        if key in CLI_PEERS and (
            CLI_PEERS[key] in self.busy or "self_check" in self.busy
            or any(k.startswith("balance/cx-") for k in self.busy)
        ):
            self._waiting_cli = (self._waiting_cli or []) + [(key, fn)]
            return
        self._dispatch(key, fn)

    def _dispatch(self, key, fn):
        self.query_started[key] = time.monotonic()
        if key in CLI_PEERS or key == "self_check" or key.startswith("balance/cx-"):
            fn = self._cli_requests[key] = CliRequest(fn)
        self.pool.start(Worker(key, fn, self.result))

    def _resume_cli(self):
        if not self._waiting_cli:
            return
        key, fn = self._waiting_cli.pop(0)
        if not self._waiting_cli:
            self._waiting_cli = None
        if self.paused:
            self.busy.discard(key)
            return
        now = time.monotonic()
        # Time both the active interval and the post-completion confirmation
        # from dispatch, even if the peer used its full 20-second timeout.
        self.requested[key] = now
        self.pending.discard(key)
        if key in self.settle:
            self.settle[key] = now + 8
        if key == "Codex":
            self.codex_started = time.time()
        self._dispatch(key, fn)

    @Slot(str)
    def on_fs_dirty(self, kind: str):
        if self.paused or not self.read_logs:
            return
        now = time.monotonic()
        if kind == "tasks_hint":
            # Keep detecting resumed sessions without re-indexing usage on every CLI write.
            # Active sessions have a separate bounded fallback.
            if not self.sources["Codex"]:
                self.submit("tasks", self.activity.scan_live)
            return
        if kind in self.busy:
            # Never mutate a provider's directory caches from the UI during a scan.
            self._rescan.add(kind)
            return
        self._usage_dirty = True
        self.due["usage"] = min(self.due.get("usage", float("inf")), now + USAGE_DIRTY_DEBOUNCE)
        if kind == "tasks":
            self.activity.mark_dirty()
            self.due["tasks"] = now + (5 if self.sources["Codex"] else IDLE_FALLBACK_SCAN)
            self.submit("tasks", self.activity.scan_live)
        elif kind == "external":
            self.external.mark_dirty()
            ext_active = bool(self.sources["Antigravity"] or self.sources["DeepSeek"])
            self.due["external"] = now + (5 if ext_active else IDLE_FALLBACK_SCAN)
            self.submit("external", self.external.scan)

    def _check_clock(self, wall, mono):
        """Expire estimates across suspend, local midnight and clock corrections."""
        last_wall, last_mono = self._clock
        self._clock = wall, mono
        jump = abs((wall - last_wall) - (mono - last_mono)) > 30
        gap = jump or mono - last_mono >= 600
        rollover = date.today() != self._local_day or datetime.now().astimezone().utcoffset() != self._utc_offset
        if rollover or jump:
            self._refresh_cached_today()
            self.due["usage"] = 0
            self._prune_due = min(self._prune_due, wall + 86400)
        if gap:
            self._discard_results.update(self.query_started.keys() & PROVIDERS.keys())
            self.external_stamp = 0
            self.local_codex_at = float("-inf")
            self.codex_started = 0
        expired_any = False
        for name, snap in self.data.items():
            expired = any(w.reset and snap.timestamp < w.reset <= wall for w in snap.windows)
            if gap or (expired and name not in self._invalidated):
                self.burn.clear_platform(name)
                self._invalidated.add(name)
                expired_any = True
                if not self.fail.get(name):
                    self.due[name] = 0
        if gap or rollover or expired_any:
            self.changed.emit()

    def poll(self, force=False):
        if self.paused:
            return
        now = time.monotonic()
        self._check_clock(time.time(), now)
        codex_active = bool(self.sources["Codex"])
        ext_active = bool(self.sources["Antigravity"] or self.sources["DeepSeek"])
        active_iv = 5 if self.watcher.active else 2
        if codex_active and self.due.get("tasks", 0) > now + active_iv:
            self.due["tasks"] = now + active_iv
        if ext_active and self.due.get("external", 0) > now + active_iv:
            self.due["external"] = now + active_iv
        if self.read_logs and (force or now >= self.due.get("tasks", 0)):
            self.due["tasks"] = now + (active_iv if codex_active else IDLE_FALLBACK_SCAN)
            self.submit("tasks", self.activity.scan_live)
        if self.read_logs and (force or now >= self.due.get("external", 0)):
            self.due["external"] = now + (active_iv if ext_active else IDLE_FALLBACK_SCAN)
            self.submit("external", self.external.scan)
        if self.music_enabled and (force or now >= self.due.get("media", 0)):
            media_iv = MEDIA_ACTIVE_INTERVAL if self.media.playing else MEDIA_IDLE_INTERVAL
            self.due["media"] = now + media_iv
            self.submit("media", self.media_reader)
        if self.store.retention_days and time.time() >= self._prune_due and "prune" not in self.busy:
            from tripet.storage.privacy import prune

            self._prune_due = time.time() + 86400
            self.submit("prune", lambda: prune(self.store))
        if self.read_logs and (force or now >= self.due.get("usage", 0)):
            self.scan_usage(force=force)
        self.refresh_quotas(force=force)
        self.secondary.refresh(force)

    def set_music(self, enabled):
        self.music_enabled = bool(enabled)
        if not self.music_enabled and self.media.playing:
            self.media = NowPlaying()
            self.changed.emit()
        elif self.music_enabled and not self.paused and self.timer.isActive():
            self.due["media"] = 0
            self.submit("media", self.media_reader)

    def chat_activity(self, action):
        if self.chat.active_provider == "deepseek":
            self.track("DeepSeek", "chat", action in ("thinking", "replying"))

    def refresh_focus(self):
        tasks = self.tasks if self.live_codex is None else self.live_codex
        if "tasks" in self.errors:
            tasks = ()
        self.focus.refresh(tasks, self.ext_rows, self.ext_states)

    @property
    def active_harness(self):
        if self.focus.primary:
            return self.focus.primary.platform
        return next((name for name, sources in self.sources.items() if "logs" in sources), None)

    def follow(self, key=None):
        if self.focus.select(key):
            self.changed.emit()

    def track(self, name, source, running, finished=False, *, notify=True):
        sources = self.sources[name]
        changed = running != (source in sources)
        if not changed and not finished:
            return
        if running:
            sources.add(source)
        else:
            sources.discard(source)
        if finished or not running:
            # Arm a second check only once the completion query actually starts.
            self.settle[name] = None
        if self.timer.isActive():
            if not running or finished or name not in self.busy:
                self.pending.add(name)
            self.refresh_quotas(only=name)
        if notify:
            self.changed.emit()

    def open_quota(self):
        if self.timer.isActive():
            self.refresh_quotas(opening=True)

    def set_platform_enabled(self, name, enabled):
        if name not in PROVIDERS:
            return
        if enabled:
            self.disabled_platforms.discard(name)
        else:
            self.disabled_platforms.add(name)
        self.store.set("quota_disabled", sorted(self.disabled_platforms))
        self.changed.emit()

    def refresh_quotas(self, *, force=False, opening=False, only=None):
        if self.paused:
            return
        now = time.monotonic()
        before = len(self.busy)
        ready, idle_cli = [], set()
        for name in PROVIDERS:
            if name in self.disabled_platforms and only != name:
                continue
            if name in self.busy or (only and only != name):
                continue
            if name in CLI_PEERS and not force and now < self.cli_resume_at:
                continue
            due = self.due.get(name, 0)
            elapsed = now - self.requested.get(name, float("-inf"))
            active_iv = self.active_interval(name)
            if not force:
                if self.fail.get(name) and now < due:
                    continue
                # Coalesce panel opens, task edges and simultaneous harnesses.
                if elapsed < 3:
                    continue
                active = self.sources[name] and elapsed >= active_iv
                if name == "Codex" and now - self.local_codex_at < active_iv:
                    active = False
                follow = self.settle.get(name)
                follow_due = follow is not None and now >= follow
                urgent = active or name in self.pending or follow_due or (opening and elapsed >= 5)
                if now < due and not urgent:
                    continue
                if (
                    name in CLI_PEERS
                    and not opening
                    and not self.fail.get(name)
                    and not self.sources[name]
                    and not urgent
                ):
                    idle_cli.add(name)
            ready.append(name)

        for name in ready:
            if name in idle_cli:
                peer = CLI_PEERS[name]
                # An active peer polls frequently. Yield only while it starts or runs.
                # Never slide our original deadline forward on repeated polls.
                starting = peer in ready and peer not in idle_cli
                recent = now - self.requested.get(peer, float("-inf")) < CLI_STAGGER_SECONDS
                collision = starting or (recent and (peer in self.busy or not self.sources[peer]))
                if collision and now - self.due.get(name, now) < CLI_STAGGER_SECONDS:
                    continue
            self.pending.discard(name)
            if name in self.settle:
                if self.settle[name] is None:
                    self.settle[name] = now + 8
                elif now >= self.settle[name]:
                    del self.settle[name]
            self.requested[name] = now
            if name == "Codex":
                self.codex_started = time.time()
            provider = self.codex_quota if name == "Codex" else PROVIDERS[name]
            if name == "DeepSeek":
                self._balance_request = self.usage.account
                self.submit(
                    name,
                    lambda expected=self._balance_request, ds=provider: ds.fetch_key(
                        credentials.key_for_scope(self.store, expected)
                    ),
                )
            else:
                self.submit(name, provider.fetch)
        if before != len(self.busy):
            self.changed.emit()

    def scan_usage(self, force=False):
        if self.paused or not self.read_logs or "usage" in self.busy:
            return
        now = time.monotonic()
        if not force and not self._usage_dirty and now < self.due.get("usage", 0):
            return
        self._usage_dirty = False
        self.due["usage"] = now + USAGE_IDLE_FALLBACK
        self.submit("usage", self.usage.scan)

    def pause(self, flag, *, fullscreen=False):
        if flag and fullscreen:
            self._fullscreen_pause = True
        if self.paused == flag:
            return
        self.paused = flag
        if flag:
            self.timer.stop()
            self._restart_watch.stop()
            self.watcher.stop()
            for request in self._cli_requests.values():
                request.cancel()
            if self._waiting_cli:
                for key, _fn in self._waiting_cli:
                    self.busy.discard(key)
                self._waiting_cli = None
        else:
            after_fullscreen = self._fullscreen_pause
            self._fullscreen_pause = False
            if after_fullscreen:
                now = time.monotonic()
                self.cli_resume_at = now + FULLSCREEN_SETTLE_SECONDS
                # Keep failure backoff and fresh snapshots during rapid focus changes.
                # Local readers and HTTP can resume immediately without spawning a CLI.
                for name in CLI_PEERS:
                    if not self.fail.get(name):
                        self._resume_retry.add(name)
                        if name not in self.data or now - self.requested.get(name, float("-inf")) >= 30:
                            self.pending.add(name)
                for key in ("tasks", "external", "media", "DeepSeek"):
                    if not self.fail.get(key):
                        self.due[key] = now
            else:
                self.cli_resume_at = 0
            if self.read_logs:
                self._restart_watch.start()
            self.timer.start()
            self.poll(not after_fullscreen)

    def read(self, t):
        if t.unread:
            self.store.read(t)
            self.task_history.mark_codex_read(t.sid, t.turn)
            self.changed.emit()

    def read_all(self):
        changed = False
        for t in self.tasks:
            if t.unread:
                self.store.read(t)
                changed = True
        if self.task_history.mark_all_read():
            changed = True
        if changed:
            self.changed.emit()
        return changed

    def mark_history_read(self, record):
        changed = self.task_history.mark_read(record.task_key)
        if record.platform == "Codex" and record.sid and record.turn:
            match = next(
                (t for t in self.tasks if t.sid == record.sid and t.turn == record.turn and t.unread),
                None,
            )
            if match is not None:
                self.store.read(match)
                changed = True
        if changed:
            self.changed.emit()
        return changed

    def project_for_live(self, platform: str, sid: str) -> str:
        if not sid:
            return ""
        if platform == "Codex":
            match = next((t for t in self.tasks if t.sid == sid and t.cwd), None)
            if match:
                return match.cwd
        return self.usage.project_for_session(platform, sid, read_external=self.read_logs)

    def current_task_project(self, *, resolve=None) -> str:
        main = self.focus.primary
        if main:
            proj = getattr(main, "project", "") or (resolve or self.project_for_live)(main.platform, main.sid)
            if proj:
                return proj
        unread = next((t for t in self.tasks if t.unread and t.cwd), None)
        return unread.cwd if unread else ""

    def task_records(self, *, platform="all", status="all", project="", search="", limit=150, resolve=None):
        return self.task_history.merged_view(
            self.focus.rows,
            project_resolver=resolve or self.project_for_live,
            platform=platform,
            status=status,
            project=project,
            search=search,
            limit=limit,
        )

    def stale_after_for(self, name: str) -> float:
        return float(max(360, self.idle_interval(name) + 60))

    def is_quota_stale(self, name: str) -> bool:
        return name in self.errors or self.connection_state(name) == "stale"

    def window_forecast(self, name: str, window, *, now: float | None = None):
        snap = self.data.get(name)
        account = snap.account if snap else ""
        return self.burn.window_forecast(
            name,
            window,
            account=account,
            stale=self.is_quota_stale(name),
            stale_after=self.stale_after_for(name),
            now=now,
        )

    def synergy_hints(self, *, now: float | None = None):
        stale = {n: self.stale_after_for(n) for n in PROVIDERS}
        return evaluate_synergy(
            self.data,
            self.burn,
            self.errors,
            now=now,
            stale_after=stale,
        )

    @Slot(str, object)
    def receive(self, name, value):
        self.busy.discard(name)
        started = self.query_started.pop(name, None)
        latency_ms = (time.monotonic() - started) * 1000 if started is not None else None
        request = self._cli_requests.pop(name, None)
        if name in CLI_PEERS or name == "self_check" or name.startswith("balance/cx-"):
            self._resume_cli()
        if name == "self_check":
            return
        if name in self._discard_results:
            self._discard_results.discard(name)
            if name == "DeepSeek":
                self._balance_request = None
            self.pending.add(name)
            self.changed.emit()
            return
        if request and request.cancelled:
            # Intentional cancellation is neither a network failure nor a fresh result.
            if name in CLI_PEERS:
                self.pending.add(name)
            else:
                pid = name[8:]
                self.secondary.cancelled.discard(pid)
                self.secondary.due.pop(pid, None)
            self.changed.emit()
            return
        if name in ("usage", "tasks", "external", "media") and latency_ms is not None:
            self.diagnostics.record_job(name, latency_ms)
        bad = isinstance(value, Exception)
        if name in ("backup", "privacy_sizes", "pack_sizes"):
            return
        if name == "prune":
            if bad:
                self._prune_due = time.time() + 3600
                self.diagnostics.log_exception("privacy.prune", value)
            elif value:
                self.tasks = self.store.recent()
                self.task_history.revision += 1
                self._refresh_cached_today()
                self.indexed.emit()
                self.changed.emit()
            return
        if name in ("tasks", "external", "usage") and not self.read_logs:
            return
        if name in ("tasks", "external"):
            if not bad:
                provider = self.activity if name == "tasks" else self.external
                self.watcher.set_session_files(name, provider.watch_files)
            if name in self._rescan:
                self._rescan.discard(name)
                self.on_fs_dirty(name)
        if name == "DeepSeek" and self._balance_request is not None:
            expected, self._balance_request = self._balance_request, None
            if expected != self.usage.account or (
                not bad and value.account and value.account != expected
            ):
                self.due[name] = 0
                self.changed.emit()
                return
        if name.startswith("balance/"):
            self.secondary.receive(name[8:], value)
            return
        if name.startswith("chat/"):
            self.chat.finish(name[5:], value)
            return
        if name.startswith("proactive/"):
            if self._polish_owners.pop(name, None) != self.usage.account or not self.optional_network:
                return
            if not bad and isinstance(value, str) and value.strip():
                self.proactive_ready.emit(name[10:], value.strip()[:90])
            return
        if name == "external":
            if not bad and value.observed:
                if value.observed <= self.external_stamp:
                    return
                self.external_stamp = value.observed
            previous = self.ext_states, self.ext_rows
            self.ext_states = (
                {}
                if bad
                else {
                    p: value.states.get(p, "working")
                    for p in ("Antigravity", "DeepSeek")
                    if p in value.active
                }
            )
            self.ext_rows = () if bad else tuple(value.rows)
            finished = set() if bad else value.finished
            for provider in ("Antigravity", "DeepSeek"):
                self.track(
                    provider, "logs", provider in self.ext_states, provider in finished, notify=False
                )
            finished_rows = () if bad else tuple(getattr(value, "finished_rows", ()))
            recorded_ext_plats = set()
            for frow in finished_rows:
                proj = frow.project or self.project_for_live(frow.platform, frow.sid)
                self.task_history.record_external_finished(
                    frow.platform,
                    errored=frow.state == "error",
                    sid=frow.sid,
                    turn=frow.turn,
                    title=frow.title,
                    project=proj,
                    started=frow.started,
                    stamp=frow.stamp,
                    source=frow.source,
                )
                recorded_ext_plats.add(frow.platform)
            for provider in finished:
                if provider not in recorded_ext_plats:
                    self.task_history.record_external_finished(
                        provider,
                        errored=provider in value.errored,
                        stamp=value.observed or time.time(),
                        source="platform",
                    )
                self._usage_dirty = True
                self.due["usage"] = min(self.due.get("usage", float("inf")), time.monotonic() + 5)
                if provider in value.errored:
                    self.alert.emit("error", f"{provider} 任务异常")
                else:
                    role_map = {"Antigravity": "Gemini", "DeepSeek": "DeepSeek"}
                    ev_id = f"ext:{provider}:{int(value.observed)}"
                    self.last_task_event[provider] = ev_id
                    self.journal.record_turn(role_map.get(provider, provider), ev_id)
                    self.nurture.on_task_done(role_map.get(provider, provider), ev_id)
                    self.alert.emit("happy", f"{provider} 任务完成")
            if previous != (self.ext_states, self.ext_rows) or finished or finished_rows:
                self.changed.emit()
            return
        if name == "media":
            if self.music_enabled and not bad and isinstance(value, NowPlaying) and value != self.media:
                self.media = value
                self.changed.emit()
            return
        if name == "usage":
            self.scan_result = False if bad else value
            if not bad:
                self._refresh_cached_today()
            else:
                self.diagnostics.log_exception("usage.scan", value)
            self.indexed.emit()
            self.changed.emit()
            return
        if name == "exchange_rate":
            # PricingDialog consumes this result only while the requesting dialog is open.
            return
        if name == "import":
            self.imported.emit(value)
            return
        if name == "tasks":
            if bad:
                self.track("Codex", "logs", False, notify=False)
                if name in self.errors:
                    return
                self.errors[name] = "未能读取本地 Codex 会话"
                self.changed.emit()
                return
            else:
                local = None
                live = None
                if isinstance(value, tuple):
                    value, local, *extra = value
                    live = extra[0] if extra else None
                if local:
                    self.codex_quota.bind_log(local)
                if local and self.accept_local(local):
                    self.local_codex_at = time.monotonic()
                    self.publish("Codex", local)
                    self.changed.emit()
                now = time.time()
                # Reject delayed snapshots without losing a newer turn or resurrecting a finished one.
                recent = {t.sid: t for t in self.tasks}
                merged = {}
                stale = set()
                for row in value:
                    old = merged.get(row.sid) or recent.get(row.sid)
                    if old and (
                        old.stamp > row.stamp
                        or (
                            old.stamp == row.stamp
                            and old.turn == row.turn
                            and old.state not in ACTIVE
                            and row.state in ACTIVE
                        )
                    ):
                        row = old
                        stale.add(row.sid)
                    merged[row.sid] = row
                value = list(merged.values())
                if live is not None and stale:
                    prior_live = self.tasks if self.live_codex is None else self.live_codex
                    live = tuple(t for t in live if t.sid not in stale) + tuple(
                        t for t in prior_live if t.sid in stale and t.state in ACTIVE
                    )
                same_live = self.live_codex == live
                self.live_codex = live
                running = any(
                    t.state in ACTIVE
                    and t.state != "waiting"
                    and t.stamp >= now - quiet_limit_for(t.state)
                    for t in (live if live is not None else value)
                )
                previous = {t.sid: (t.state, t.turn) for t in self.tasks}
                ended = any(
                    t.state in ("done", "error", "stopped")
                    and t.stamp >= now - 10
                    and previous.get(t.sid) != (t.state, t.turn)
                    for t in value
                )
                self.track("Codex", "logs", running, ended, notify=False)
                if ended or local or self.tasks != value:
                    self._usage_dirty = True
                    delay = 5 if ended else USAGE_DIRTY_DEBOUNCE
                    self.due["usage"] = min(
                        self.due.get("usage", float("inf")), time.monotonic() + delay
                    )
                if same_live and self.tasks == value and name not in self.errors:
                    old_rows = self.focus.rows
                    self.refresh_focus()
                    if old_rows != self.focus.rows:
                        self.changed.emit()
                    return
                self.errors.pop(name, None)
                updated = [t for t in value if recent.get(t.sid) != t]
                self.tasks = value
                active_keys = {(t.sid, t.turn) for t in value if t.state in ACTIVE}
                self._codex_started = {
                    key: stamp for key, stamp in self._codex_started.items() if key in active_keys
                }
                for t in updated:
                    if t.state in ACTIVE:
                        self._codex_started.setdefault((t.sid, t.turn), t.stamp)
                self.task_history.record_codex_tasks(updated, active_started=self._codex_started)
                self.changed.emit()
                for t in value:
                    if previous.get(t.sid) == (t.state, t.turn):
                        continue
                    if t.unread:
                        if t.state == "done":
                            ev_id = f"codex:{t.sid}:{t.turn}"
                            self.last_task_event["Codex"] = ev_id
                            self.journal.record_turn("GPT", ev_id)
                            self.nurture.on_task_done("GPT", ev_id)
                        self.alert.emit(
                            "happy" if t.state == "done" else "error",
                            "Codex 任务完成" if t.state == "done" else "Codex 任务异常",
                        )
                    elif t.state == "waiting":
                        self.alert.emit("waiting", "Codex 正等待确认")
                return
        if not bad and name in CLI_PEERS:
            issue = self.accounts.conflict(name, value)
            if issue:
                value, bad = issue, True
        if bad:
            msg = diagnostic(name, value)
            current = self.data.get(name)
            changed = current and getattr(value, "verified_scope", current.account) != current.account
            rejected = error_code(value) in ("http_401", "http_403", "cli_missing")
            if changed or isinstance(value, AuthIssue) or rejected:
                self.clear_quota(name)
                self.auth_errors[name] = error_code(value)
                self.accounts.methods[name] = getattr(value, "method", "")
            self.errors[name] = msg
            self.fail[name] = min(self.fail.get(name, 0) + 1, 6)
            self.due[name] = time.monotonic() + retry_delay(value, self.fail[name])
            if name in self._resume_retry and self.fail[name] == 1 and isinstance(value, TimeoutError):
                self.due[name] = time.monotonic() + RESUME_RETRY_SECONDS
            phase = request.phase if request and isinstance(value, TimeoutError) else ""
            self.diagnostics.record_provider(
                name, False, latency_ms, msg, error_code(value), phase=phase
            )
        else:
            self.auth_errors.pop(name, None)
            self.errors.pop(name, None)
            self.fail[name] = 0
            self.due[name] = time.monotonic() + self.idle_interval(name)
            self.diagnostics.record_provider(name, True, latency_ms)
            # A log record received during a short CLI query can be newer.
            current = self.data.get(name)
            if (
                name != "Codex"
                or not current
                or (value.account and value.account != current.account)
                or name in self._invalidated
                or current.timestamp <= self.codex_started
                or not self.codex_started
            ):
                self.publish(name, value)
        self._resume_retry.discard(name)
        self.changed.emit()

    def accept_local(self, snapshot):
        if (
            self.accounts.home
            or "Codex" in self.auth_errors
            or self.accounts.conflict("Codex", snapshot)
        ):
            return False
        if snapshot.timestamp > time.time() + 30 or "Codex" in self._invalidated:
            return False
        # Never replace a newer snapshot, drop a window or mix unrelated active cycles.
        current = self.data.get("Codex")
        if current is None:
            return "Codex" not in self._cached_accounts
        if current.account and current.account != "unverified" and snapshot.account != current.account:
            # Do not use unbound log records to suppress the next authenticated CLI refresh.
            return False
        if snapshot.timestamp <= current.timestamp:
            return False
        updates = {w.period: w for w in snapshot.windows}
        for old in current.windows:
            new = updates.get(old.period)
            if not new or (old.reset and old.reset > snapshot.timestamp and old.reset != new.reset):
                return False
        return True

    def clear_quota(self, name):
        self._invalidated.discard(name)
        self.data.pop(name, None)
        self._cached_accounts.pop(name, None)
        self.last_ok.pop(name, None)
        self.burn.clear_platform(name)
        self.warnings.pop(name, None)
        self.low_since.pop(name, None)
        self.recovery_seen.pop(name, None)
        self.store.set_many(
            {"low_since": self.low_since, "recovery_seen": self.recovery_seen, "quota/" + name: None}
        )
        if name == "Codex":
            self.local_codex_at = float("-inf")

    def select_login(self, name, *, home=None, pin=None):
        if name in self.busy:
            raise ValueError("正在查询，请稍后切换")
        if home is not None and name == "Codex":
            self.accounts.select_home(home)
            self.codex_quota = Codex(self.accounts.home)
            self.secondary.changed_main("Codex")
        if pin is not None:
            self.accounts.pin(name, pin)
        self.clear_quota(name)
        self.accounts.methods.pop(name, None)
        self.auth_errors[name] = "checking"
        self.errors.pop(name, None)
        self.fail.pop(name, None)
        self.refresh_quotas(force=True, only=name)
        self.changed.emit()

    def reset_balance(self, scope):
        self.usage.account = scope
        self.memory.change_account(scope)
        self.journal.change_account(scope)
        self.chat.change_scope(scope)
        self.clear_quota("DeepSeek")
        self.secondary.changed_main("DeepSeek")
        self.errors.pop("DeepSeek", None)
        self.auth_errors.pop("DeepSeek", None)
        self._refresh_cached_today()
        self.changed.emit()

    def _recovery_token(self, name: str, value: Snapshot) -> str:
        if value.windows:
            parts = sorted(f"{w.group}:{w.period}:{int(w.reset or 0)}" for w in value.windows)
            return "|".join(parts)
        if value.balances:
            low_ts = self.low_since.get(name, 0)
            curs = ",".join(sorted(b.currency for b in value.balances))
            return f"{value.account}|{curs}|{low_ts}"
        return ""

    def publish(self, name, value):
        if name == "DeepSeek" and value.account and value.account != self.usage.account:
            self.reset_balance(value.account)
        prior = self.data.get(name)
        old_account = prior.account if prior else self._cached_accounts.pop(name, value.account)
        if old_account != value.account:
            self.clear_quota(name)
        payload = {"quota/" + name: value.dump()}
        if self.accounts.remember(name, value, persist=False):
            payload["accounts/known"] = self.accounts.people
        prev_snap = self.data.get(name)
        prev_level = self.warnings.get(name, prev_snap.alert(self.limits) if prev_snap else 0)
        self._invalidated.discard(name)
        self.data[name] = value
        self.last_ok[name] = value.timestamp
        self.burn.record(name, value)
        self.store.set_many(payload)
        if value.balances:
            self.usage.balances(value.timestamp, value.balances)
            today = date.today()
            try:
                self.today_ds_spend = self.usage.deepseek_spend(today, today, value.balances[0].currency)
            except OSError:
                pass
        level = value.alert(self.limits)
        if level > 0 and name not in self.low_since:
            self.low_since[name] = int(value.timestamp)
            self.store.set("low_since", self.low_since)
        if level > prev_level:
            self.alert.emit("warning", name + (" 余额偏低" if name == "DeepSeek" else " 剩余额度偏低"))
        elif prev_level > 0 and level == 0:
            token = self._recovery_token(name, value)
            seen = self.recovery_seen.setdefault(name, [])
            if token and token not in seen:
                seen.append(token)
                self.recovery_seen[name] = seen[-30:]
                self.store.set("recovery_seen", self.recovery_seen)
                self.alert.emit("happy", name + (" 余额已恢复" if name == "DeepSeek" else " 额度已恢复"))
            if name in self.low_since:
                self.low_since.pop(name, None)
                self.store.set("low_since", self.low_since)
        self.warnings[name] = level

    def quota_brief(self, name: str) -> tuple[str, str]:
        """Return (remaining_text, reset_text) for proactive quota alerts."""
        snap = self.data.get(name)
        if not snap:
            return "", ""
        if not snap.available:
            return "当前不可用", ""
        if snap.windows:
            # The capsule shows 5h, but any window (including count buckets) can trigger an alert.
            pick = max(
                snap.windows,
                key=lambda w: (
                    Snapshot(windows=[w]).alert(self.limits),
                    -(w.percent if w.percent is not None else 0 if w.count == 0 else 101),
                    w.period == "5 小时",
                ),
            )
            label = " ".join(dict.fromkeys(filter(None, (pick.group, pick.period, pick.value))))
            return label, pick.countdown()
        if snap.balances:
            b = max(snap.balances, key=lambda item: Snapshot(balances=[item]).alert(self.limits))
            return b.money(b.total), ""
        return "", ""

    def polish_proactive(self, msg: ProactiveMessage) -> bool:
        """Optionally rewrite a proactive line with the configured chat model when explicitly enabled."""
        if (
            not self.optional_network
            or not self.proactive.config.get("ai_lines_enabled")
            or not msg.ai_prompt
        ):
            return False
        from tripet.providers.chat import (
            DeepSeekChat,
            OpenAICompatibleChat,
            request_messages,
            resolve_model,
        )

        model_id = self.store.get("chat_model", "Flash")
        spec = resolve_model(self.store, model_id)
        if spec is None or spec.provider == "local":
            return False
        # The opt-in covers rewriting this notice, not sending unrelated private memories.
        messages = request_messages(msg.role, [], msg.ai_prompt, "")

        expected = self.usage.account

        def work():
            if not self.optional_network or not self.proactive.config.get("ai_lines_enabled"):
                return ""
            if self.chat.provider is DeepSeekChat:
                client = (
                    DeepSeekChat(
                        spec.id, key_getter=lambda: credentials.key_for_scope(self.store, expected)
                    )
                    if spec.provider == "deepseek"
                    else OpenAICompatibleChat(spec)
                )
            else:
                client = self.chat.provider(spec.id)
            return "".join(client.stream(messages)).strip()

        job = "proactive/" + msg.event_id
        if job in self.busy:
            return False
        self._polish_owners[job] = expected
        self.submit(job, work)
        return True

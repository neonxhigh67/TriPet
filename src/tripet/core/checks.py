"""Opt-in portable diagnostics. Report only aggregate counts, never account data."""

import json
import os
import sys
import threading
import time
from collections import deque

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtGui import QImageReader

from tripet import __version__
from tripet.core.focus import LiveTask, TaskFocus
from tripet.pet.arrangement import Arrangement
from tripet.pet.character import ASSETS, BUILTINS, STARCAT
from tripet.system.diagnostics import working_set_mib


def check_codecs():
    formats = {bytes(f).decode() for f in QImageReader.supportedImageFormats()}
    result = {}
    for name in ("sample.gif", "sample.webp", "static.webp", "sample.png"):
        reader = QImageReader(str(ASSETS / name))
        frame = reader.read()
        good = not frame.isNull() and frame.hasAlphaChannel() and frame.pixelColor(25, 25).alpha() == 0
        if name in ("sample.gif", "sample.webp"):
            good = (
                good
                and reader.nextImageDelay() == 100
                and reader.read().pixelColor(4, 4).blue() > 200
                and reader.nextImageDelay() == 200
            )
        result[name] = good and name.split(".")[1] in formats
    return result


class WorkFocus(TaskFocus):
    """Replay one display task without changing session history or real provider scans."""

    def refresh(self, tasks, external, states, now=None):
        now = time.time() if now is None else now
        row = LiveTask("Codex", "soak-replay", "1", "working", now, "持续工作复测", "replay")
        self.pinned = row.key
        return super().refresh(tasks, (*external, row), states, now)


class IdleFocus(TaskFocus):
    """Isolate the idle animation from external tasks without stopping live quota monitoring."""

    def refresh(self, tasks, external, states, now=None):
        pass


class RotationProbe:
    def __init__(self, win, keys, write):
        self.win = win
        self.keys = keys
        self.write = write
        self.started = None
        self.current = None
        self.frames = 0
        self.expected = 0
        self.completed = 0
        self.errors = 0
        self.last_frame = None
        self.longest = 0.0

    def start(self):
        c = self.win.controller
        c.focus = IdleFocus()
        c.alert.disconnect(self.win.notify)
        self.win.behavior.flags.update(auto_pet=False, break_remind=False, music_link=False)
        self.win.sprite.state.task = "idle"
        self.win.sprite.state.music = False
        Arrangement(True, self.keys).save(c.store, "builtin/" + STARCAT)
        self.win.choose(STARCAT, force=True)
        player = self.win.sprite.player
        if (
            not player
            or list(player.rotation) != self.keys
            or not set(self.keys) <= player.pack.clips.keys()
        ):
            self.write({"rotation_invalid": True})
            self.win.shutdown()
            return
        self.win.sprite.frame_changed.connect(self.frame)
        self.started = time.monotonic()
        self.write({"rotation_start": True, "clips_available": len(player.pack.clips)})
        self.win.sprite.tick()

    def frame(self):
        player = self.win.sprite.player
        if not player or player.mode != "idle" or player.manual or player.bad:
            self.errors += 1
            return
        if player.transition:
            return
        if self.current != player.key:
            if self.current is not None:
                if self.frames != self.expected:
                    self.errors += 1
                self.completed += 1
            if player.key != self.keys[self.completed % len(self.keys)]:
                self.errors += 1
            self.write(
                {"rotation_key": player.key, "completed": self.completed, "previous_frames": self.frames}
            )
            self.current = player.key
            self.expected = player.cache.count
            self.frames = 0
        if player.cache.index != self.frames:
            if player.cache.index != self.frames + 1 or player.frame.isNull():
                self.errors += 1
            self.frames = player.cache.index
            now = time.monotonic()
            self.longest = max(self.longest, now - (self.last_frame or self.started))
            self.last_frame = now

    def metrics(self, elapsed):
        player = self.win.sprite.player
        cache = player.rotation_cache if player else None
        return {
            "rotation_elapsed": round(elapsed, 2),
            "rotation_completed": self.completed,
            "rotation_errors": self.errors,
            "rotation_max_gap_s": round(
                max(self.longest, time.monotonic() - (self.last_frame or self.started)), 3
            ),
            "rotation_cache_bytes": cache.size if cache else 0,
            "rotation_cache_hits": cache.hits if cache else 0,
        }


class StallProbe:
    """Sample long UI pauses in isolated multipet checks. Never retain frames or paths."""

    def __init__(self, start):
        self.start = start
        self.wall_offset = time.time() - time.perf_counter()
        self.tid = threading.get_ident()
        self.stop = threading.Event()
        self.samples = []
        self.mid_samples = []
        self.last = None
        self.last_cpu = None
        self.delays = deque(maxlen=128)

    def pulse(self):
        now = time.perf_counter()
        cpu = time.thread_time()
        if self.last_cpu is not None and now - self.last >= 0.15:
            self.delays.append({
                "end_s": round(now - self.start, 3),
                "interval_ms": round(1000 * (now - self.last)),
                "ui_cpu_ms": round(1000 * (cpu - self.last_cpu), 2),
            })
        self.last = now
        self.last_cpu = cpu

    def sample(self, now):
        last = self.last
        if last is None:
            return
        age = now - last
        if age < 0.15:
            return
        target = self.samples if age >= 0.3 else self.mid_samples
        if len(target) >= 64:
            del target[16]  # Keep the first 16 and most recent 48 samples.
        frame = sys._current_frames().get(self.tid)
        stack = []
        while frame and len(stack) < 6:
            module = frame.f_globals.get("__name__", "")
            if module.startswith("tripet."):
                stack.append(f"{module}.{frame.f_code.co_name}")
            frame = frame.f_back
        target.append({
            "at_s": round(now - self.start, 3),
            "pulse_age_ms": round(age * 1000),
            "wall_shift_ms": round((time.time() - time.perf_counter() - self.wall_offset) * 1000),
            "stack": stack,
        })

    def watch(self):
        previous = None
        while not self.stop.wait(0.08):
            now = time.perf_counter()
            last = self.last
            if last is None or now - last < 0.15:
                continue
            # One sample per severity per missed pulse, even during a multi-second stall.
            marker = (last, now - last >= 0.3)
            if marker != previous:
                self.sample(now)
                previous = marker


class PaintGaps(QObject):
    """Bounded paint-interval histogram for isolated animation checks only."""

    def __init__(self, sprite, start, context, *, autonomous=False):
        super().__init__(sprite)
        self.start = start
        self.context = context
        self.slow = []
        self.dropped = 0
        self.previous = None
        self.bins = [0] * 501
        self.longest = 0
        self.bad_scale = self.bad_work = 0
        self.check_scale = self.check_work = False
        self.autonomous = autonomous
        self.pending = False
        self.frame_id = None
        self.mode_seconds = {}
        self.mode_since = time.perf_counter() if autonomous else None
        self.mode = self._mode(sprite) if autonomous else None
        if autonomous:
            sprite.frame_changed.connect(self.frame_ready)
        sprite.installEventFilter(self)

    @staticmethod
    def _mode(sprite):
        mode = sprite.player.mode if sprite.player else None
        return mode if mode in ("idle", "sleep") else "other"

    def frame_ready(self):
        self.pending = True

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Paint:
            if self.autonomous:
                if not self.pending or not obj.player:
                    return False
                self.pending = False
                cache = obj.player.transition or obj.player.cache
                token = (id(cache), cache.index)
                if self.frame_id == token:
                    return False
                self.frame_id = token
            now = time.perf_counter()
            if self.autonomous:
                mode = self._mode(obj)
                if mode != self.mode:
                    self.mode_seconds[self.mode] = self.mode_seconds.get(self.mode, 0) + now - self.mode_since
                    self.mode, self.mode_since = mode, now
            if self.check_scale and obj.devicePixelRatioF() != 1.5:
                self.bad_scale += 1
            if self.check_work and (not obj.player or obj.player.mode != "working"):
                self.bad_work += 1
            if self.previous is not None:
                gap = round((now - self.previous) * 1000)
                self.bins[min(500, gap)] += 1
                self.longest = max(self.longest, gap)
                if gap >= 250:
                    # Bound diagnostics even if a clip intentionally holds every frame.
                    if len(self.slow) == 128:
                        del self.slow[32]
                        self.dropped += 1
                    self.slow.append(
                        {"end_s": round(now - self.start, 3), "gap_ms": gap, **self.context()}
                    )
            self.previous = now
        return False

    def summary(self):
        count = sum(self.bins)
        result = {"intervals": count, "max_ms": self.longest, "over_499_ms": self.bins[-1]}
        result["slow"] = self.slow
        result["omitted"] = self.dropped
        if self.autonomous:
            times = self.mode_seconds.copy()
            times[self.mode] = times.get(self.mode, 0) + time.perf_counter() - self.mode_since
            result["mode_seconds"] = {k: round(v, 3) for k, v in times.items()}
        if self.check_scale:
            result.update(bad_scale=self.bad_scale, bad_work=self.bad_work)
        total = 0
        for gap, n in enumerate(self.bins):
            total += n
            for p in (50, 95, 99):
                if total * 100 >= p * count:
                    result.setdefault(f"p{p}_ms", gap)
        return result


def soak(win, duration, run_id, *, power=None):
    c = win.controller
    path = c.store.folder / "diagnostics.jsonl"
    win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    win.panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    win.bubble.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    win.behavior.flags["sound"] = False
    if os.environ.get("TRIPET_CHECK_NO_FULLSCREEN") == "1":
        win.behavior.flags["fullscreen"] = False
    start = time.monotonic()
    paint_start = time.perf_counter()
    if power is not None:
        power.trace(paint_start)

    def write(d):
        with path.open("a", encoding="utf8") as f:
            f.write(json.dumps(dict(elapsed=round(time.monotonic() - start, 2), **d)) + "\n")

    keys = json.loads(os.environ.get("TRIPET_IDLE_ROTATION", "[]"))
    multipet_mode = os.environ.get("TRIPET_MULTIPET_MODE", "single").strip().lower()
    if multipet_mode not in ("single", "dual", "triple"):
        multipet_mode = "single"
    probe = RotationProbe(win, keys, write) if keys else None
    working = os.environ.get("TRIPET_CHECK_WORKING_150") == "1"
    bundled = os.environ.get("TRIPET_CHECK_BUNDLED") == "1"
    work_start = None
    center_probe = os.environ.get("TRIPET_CHECK_CENTER") == "1"
    center = None
    center_step = 0
    paint_gaps = {}
    stall = StallProbe(paint_start)
    pulse = QTimer(win)
    pulse.timeout.connect(stall.pulse)
    win.destroyed.connect(stall.stop.set)

    def context():
        return {
            "cli": sorted(k for k in ("Codex", "Antigravity") if k in c.busy),
            "pause": win.active_pause_reason(),
            "center": bool(center and center.isVisible()),
            "pending_cards": bool(center and center._card_timer.isActive()),
            "trim_attempted": win.panel._released_cold_pages,
        }

    def exercise_center(elapsed):
        # Only called from the isolated test profile. Do not inject synthetic live tasks.
        nonlocal center, center_step
        stage = min(3, int(elapsed * 4 / duration))
        if center is None and stage in (1, 2):
            from tripet.core.models import Task

            opened = time.perf_counter()
            c.task_history.record_codex_tasks(
                [
                    Task(f"probe-{i}", f"Demo {i}", "", "done", "test", time.time() - 86400 - i)
                    for i in range(120)
                ]
            )
            center = win.task_center
            center.rebuild()
            center.show()
            center._sync_live_timer()
            c.diagnostics.record_ui_work("center_open", opened)
            checkpoint("task-center-open")
        if stage == 3 and center and center.isVisible():
            center.hide()
            checkpoint("task-center-closed")
        if stage == 2 and center:
            center_step += 1
            bar = center.scroll.verticalScrollBar()
            bar.setValue((center_step * 397) % max(1, bar.maximum()))
        return {
            "center_stage": stage,
            "center_cards": len(center._cards) if center else 0,
            "center_rows": len(center._records) if center else 0,
            "center_steps": center_step,
            "center_timer": bool(center and center.live_timer.isActive()),
        }

    write(
        {
            "version": __version__,
            "rotation": keys,
            "multipet": multipet_mode,
            "fullscreen_yield": win.behavior.flags["fullscreen"],
            "target_duration": duration,
            "working_150": working,
            "bundled_packs": bundled,
            "codecs": check_codecs(),
            "run_id": run_id,
            "pid": os.getpid(),
            "ui_tid": threading.get_native_id(),
        }
    )
    c.diagnostics.set_sink(write)

    def _apply_multipet():
        if multipet_mode == "single":
            return
        win.choose("GPT")
        win.multipet.set_mode(multipet_mode)
        win.multipet.summon("Gemini")
        if multipet_mode == "triple":
            win.multipet.summon("DeepSeek")
        win.multipet.sync_visibility()
        for comp in win.multipet.companions.values():
            comp.grab()

    def checkpoint(phase):
        rss, peak = working_set_mib()
        write({"phase": phase, "rss_mib": rss, "peak_mib": peak})

    def start_exercise():
        """Run startup verification in small event-loop-yielding steps so heartbeats stay on schedule."""
        from tripet.ui.capsule import MODES
        from tripet.ui.settings import SECTIONS

        counts = {}
        phase_ms = {}
        steps = []

        def timed(phase, fn):
            def run():
                t0 = time.perf_counter()
                fn()
                phase_ms[phase] = round(phase_ms.get(phase, 0.0) + (time.perf_counter() - t0) * 1000, 1)

            return run

        def check_builtin(name):
            win.choose(name)
            win.grab()
            checkpoint(name)
            counts[name] = (
                len(win.sprite.player.pack.clips) if win.sprite.player else len(win.sprite.poses)
            )
            for mode in win.sprite.poses:
                win.sprite.play(mode)
                win.grab()

        for name in BUILTINS:
            steps.append(timed("characters", lambda n=name: check_builtin(n)))

        starcat_keys = []

        def prepare_starcat():
            win.choose(STARCAT)
            if win.sprite.player:
                starcat_keys.extend(win.sprite.player.pack.clips.keys())

        steps.append(timed("starcat", prepare_starcat))

        def run_starcat_batch():
            if not win.sprite.player:
                checkpoint("actions")
                return
            batch = starcat_keys[:4]
            del starcat_keys[:4]
            for key in batch:
                win.perform(key)
                win.grab()
            if starcat_keys:
                steps.insert(0, timed("starcat", run_starcat_batch))
            else:
                write({"starcat_failed": sorted(win.sprite.player.bad)})
                checkpoint("actions")

        steps.append(timed("starcat", run_starcat_batch))

        for sz in (125, 75, 100):
            steps.append(timed("resize", lambda s=sz: (win.behavior.resize(s), win.grab())))

        # Restore multipet BEFORE panel/settings traversal so the 10s heartbeat already sees all pets.
        steps.append(timed("multipet_restore", _apply_multipet))

        for i in range(7):
            steps.append(timed("pages", lambda idx=i: (win.show_panel(idx), win.panel.grab())))
        steps.append(lambda: checkpoint("pages"))

        steps.append(timed("settings", lambda: win.show_panel(3)))
        for section in SECTIONS:
            steps.append(
                timed("settings", lambda sec=section: (win.panel.settings.open(sec), win.panel.grab()))
            )

        def theme_sweep():
            win.behavior.change_scheme("dark")
            win.panel.select(0)
            win.panel.grab()
            win.behavior.change_scheme("system")

        steps.append(timed("theme", theme_sweep))

        for layout in MODES:
            steps.append(
                timed("capsule", lambda m=layout: (win.capsule.configure(mode=m), win.grab()))
            )

        def finish_exercise():
            nonlocal work_start
            t0 = time.perf_counter()
            win.capsule.configure(mode="standard")
            win.panel.hide()
            _apply_multipet()
            if working:
                c.focus = WorkFocus()
                win.bubble.live.focus = c.focus
                c.sources["Codex"].add("replay")
                c.changed.emit()
                sprite = win.sprite
                sprite.state.until = 0
                player = sprite.player
                player.manual = False
                player.mode = "working"
                player.start(player.select("working"))
                sprite._force_paint = True
                sprite.tick()
                work_start = time.monotonic()
            phase_ms["finalize"] = round((time.perf_counter() - t0) * 1000, 1)
            if multipet_mode == "single":
                paint_gaps["primary"] = PaintGaps(win.sprite, paint_start, context, autonomous=True)
            else:
                checkpoint(f"multipet-{multipet_mode}")
                pulse.start(100)
                threading.Thread(target=stall.watch, daemon=True, name="soak-stalls").start()
                paint_gaps["primary"] = PaintGaps(win.sprite, paint_start, context)
                for role, comp in win.multipet.companions.items():
                    paint_gaps[role] = PaintGaps(comp.sprite, paint_start, context)
                if working:
                    for name, gaps in paint_gaps.items():
                        gaps.check_scale = True
                        gaps.check_work = name == "primary"
            rss_now, rss_peak = working_set_mib()
            write(
                {
                    "pages": 7,
                    "settings_sections": len(SECTIONS),
                    "capsule_modes": len(MODES),
                    "characters": 3,
                    "local_clips": counts,
                    "index_ok": bool(c.scan_result),
                    "post_exercise_mib": rss_now,
                    "post_exercise_peak_mib": rss_peak,
                    "exercise_phases_ms": phase_ms,
                }
            )
            if probe:
                probe.start()

        steps.append(finish_exercise)

        def run_next():
            if win.closing or not steps:
                return
            step = steps.pop(0)
            step()
            if steps and not win.closing:
                QTimer.singleShot(0, run_next)

        run_next()

    QTimer.singleShot(1000, start_exercise)

    awake_s = 0.0
    last_beat = start

    def beat():
        nonlocal awake_s, last_beat
        now = time.monotonic()
        delta = now - last_beat
        last_beat = now
        awake_s += delta if delta <= 30.0 else 10.0
        rotation = {}
        active_work = {}
        if working and work_start is not None:
            sprites = [win.sprite, *(w.sprite for w in win.multipet.companions.values())]
            active_work = {
                "working_s": round(now - work_start, 3),
                "replay_working": win.sprite.state.task == "working"
                and bool(win.sprite.player and win.sprite.player.mode == "working"),
                "dprs": [s.devicePixelRatioF() for s in sprites],
                "targets_match": all(s.player and s.player.display_size == s.target() for s in sprites),
                "clip_counts": [len(s.player.pack.clips) if s.player else 0 for s in sprites],
                "paint_counts": [s.paint_count for s in sprites],
                "live_sources": [k for k, values in c.sources.items() if values - {"replay"}],
            }
            if bundled:
                # Inspect the players actually on screen, not the preference or manifest alone.
                active_work["packs"] = {
                    role: [s.player.pack.name, s.player.pack.origin, s.player.pack.version,
                           len(s.player.pack.clips), len(s.player.bad)]
                    for role, s in zip([win.name, *win.multipet.companions], sprites, strict=True)
                    if s.player
                }
        center_metrics = exercise_center(awake_s) if center_probe else {}
        if probe and probe.started is not None:
            # Model an awake, idle desktop instead of automatically dozing after five minutes.
            win.sprite.state.last = now
            rotation = probe.metrics(awake_s - (probe.started - start))
        # A synthetic grab can make a stalled single sprite look as if it repainted.
        if multipet_mode != "single":
            win.grab()
        for comp in win.multipet.companions.values():
            if comp.isVisible():
                comp.grab()
        rss_now, peak = working_set_mib()
        pause_reason = win.active_pause_reason()
        timer_ok = win.sprite.timer.isActive()
        if not timer_ok and not pause_reason and win.isVisible() and win.sprite.isVisible():
            win.sprite.tick()
            timer_ok = win.sprite.timer.isActive()
            c.diagnostics.record_unexpected_stop(recovered=timer_ok)
        mp = win.multipet.metrics()
        expected_sec = {"single": (), "dual": ("Gemini",), "triple": ("Gemini", "DeepSeek")}[
            multipet_mode
        ]
        visible_roles = [
            role
            for role, comp in win.multipet.companions.items()
            if comp.isVisible() and comp.sprite.isVisible()
        ]
        if multipet_mode != "single" and not pause_reason:
            sec_ok = (
                set(visible_roles) == set(expected_sec)
                and len(visible_roles) == len(expected_sec)
                and all(win.multipet.companions[role].sprite.timer.isActive() for role in expected_sec)
            )
            timer_ok = timer_ok and sec_ok
        write(
            {
                "heartbeat": True,
                "fullscreen_yield": win.behavior.flags["fullscreen"],
                "connected": len(c.data),
                "errors": list(c.errors),
                "animation": timer_ok,
                "pause_reason": pause_reason,
                "rss_mib": rss_now,
                "peak_mib": peak,
                "active": [k for k, sources in c.sources.items() if sources],
                "paint": win.sprite.paint_count,
                "autonomous_frames": (
                    sum(paint_gaps["primary"].bins) if multipet_mode == "single" and paint_gaps else None
                ),
                "capsule_draws": win.capsule.draw_count,
                "cache_kib": win.sprite.cache_bytes() // 1024,
                "pet_count": mp["pet_count"],
                "secondary_roles": mp["secondary_roles"],
                "secondary_visible": len(visible_roles),
                "secondary_timers": mp["secondary_active_timers"],
                "secondary_cache_kib": mp["secondary_cache_bytes"] // 1024,
                "temp_frame_bytes": mp["temp_frame_bytes"],
                "frame_index_bytes": mp["frame_index_bytes"],
                "temp_frame_hits": mp["temp_frame_hits"],
                "secondary_paint": mp["secondary_paint_count"],
                "jobs": c.diagnostics.jobs,
                **center_metrics,
                **active_work,
                **rotation,
            }
        )
        if working and (work_start is None or now - work_start < duration):
            return
        if awake_s >= duration and (not probe or rotation.get("rotation_elapsed", 0) >= duration):
            pulse.stop()
            stall.stop.set()
            write(
                {
                    "finished": True,
                    "ui_stalls": list(stall.samples),
                    "ui_stalls_150ms": list(stall.mid_samples),
                    "ui_pulse_delays": list(stall.delays),
                    "native_events": list(power.events) if power is not None else [],
                    "paint_gaps": {k: v.summary() for k, v in paint_gaps.items()},
                    "run_id": run_id,
                    "awake_elapsed": round(awake_s, 2),
                    "pause_events": len(c.diagnostics.pause_events),
                    "error_events": len(c.diagnostics.error_events),
                    **rotation,
                }
            )
            win.shutdown()

    win.heartbeat = QTimer(win)
    win.heartbeat.timeout.connect(beat)
    win.heartbeat.start(10000)
    win.show()
    _apply_multipet()
    c.start()

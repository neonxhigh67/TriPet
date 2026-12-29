"""Replay a single HD workload per process, with no platform polling or account access."""

import argparse
import ctypes
import json
import os
import random
import sys
import tempfile
import time
from itertools import pairwise
from pathlib import Path
from statistics import mean

import psutil
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPixmapCache
from PySide6.QtWidgets import QApplication


def _ui_cycles():
    """Windows thread cycles complement the coarse CPU-time samples on short runs."""
    if sys.platform != "win32":
        return None
    count = ctypes.c_uint64()
    kernel = ctypes.windll.kernel32
    kernel.GetCurrentThread.restype = ctypes.c_void_p
    handle = ctypes.c_void_p(kernel.GetCurrentThread())
    if kernel.QueryThreadCycleTime(handle, ctypes.byref(count)):
        return count.value
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["single", "triple"])
    parser.add_argument("workload", choices=["idle", "working"])
    parser.add_argument("--seconds", type=int, default=120)
    parser.add_argument("--warmup", type=int, default=20)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1] / "src")
    packs = parser.add_mutually_exclusive_group()
    packs.add_argument("--starcat-pack", type=Path)
    packs.add_argument("--bundled-packs", action="store_true", help="Verify the shipped v2.0.0 animations")
    parser.add_argument("--dpi", choices=["100", "150", "switch"], help="Use two offscreen Qt screens")
    parser.add_argument("--switch-seconds", type=int, default=5)
    parser.add_argument("--timing", action="store_true", help="Measure paint intervals on the Qt thread")
    parser.add_argument(
        "--rested", action="store_true", help="Replay companions after 5 minutes of inactivity"
    )
    parser.add_argument(
        "--fixed", action="store_true", help="Disable incidental idle clips and companion reminders"
    )
    parser.add_argument(
        "--gemini-working", action="store_true", help="Replay a second working task in triple mode"
    )
    args = parser.parse_args()
    if args.gemini_working and (args.mode != "triple" or args.workload != "working"):
        parser.error("--gemini-working requires triple working")
    if not 1 <= args.warmup < args.seconds - 1:
        parser.error("Warm-up must leave at least two seconds to measure")
    if args.dpi:
        if args.switch_seconds < 1:
            parser.error("Switch interval must be positive")
        # The platform option separator is a colon, including on Windows.
        config = os.path.relpath(Path(__file__).with_name("dpi-screens.json"))
        os.environ["QT_QPA_PLATFORM"] = "offscreen:configfile=" + Path(config).as_posix()
        os.environ["QT_SCREEN_SCALE_FACTORS"] = "normal=1;high=1.5"
        os.environ["QT_SCALE_FACTOR"] = "1"
    sys.path.insert(0, str(args.source.resolve()))
    from tripet.core.controller import Controller
    from tripet.core.models import Task
    from tripet.pet.engine import Sprite
    from tripet.storage import Store
    from tripet.ui.style import STYLE
    from tripet.ui.window import PetWindow

    os.environ.setdefault("QT_QPA_PLATFORM", "windows:fontengine=gdi")
    random.seed(8103)
    app = QApplication([])
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    app.setQuitOnLastWindowClosed(False)
    QPixmapCache.setCacheLimit(2048)
    proc = psutil.Process()
    cores = psutil.cpu_count()
    rows = []
    stamps = {}
    if args.timing:
        original = Sprite.paintEvent

        def timed_paint(sprite, event):
            now = time.perf_counter()
            original(sprite, event)
            if id(sprite) in stamps:
                stamps[id(sprite)].append(now)

        Sprite.paintEvent = timed_paint
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(Path(tmp))
        store.set("pet", "GPT")
        store.set("local_packs", True)
        for key in ("sound", "auto_pet", "fullscreen", "music_link", "talk", "roam"):
            store.set(key, False)
        if args.bundled_packs:
            store.set_many({f"pack/{k}": ":bundled:" for k in ("GPT", "Gemini", "DeepSeek")})
        else:
            pack = args.starcat_pack or Path(os.environ["LOCALAPPDATA"]) / "TriPet/packs/starcat"
            store.set("pack/Gemini", str(pack.resolve()))
        c = Controller(store, migrate_keys=False)
        # Leave the scheduler stopped. Directly replay only the activity signal.
        c.submit = lambda *_: None
        c.relations.config["enabled"] = False
        if args.fixed:
            c.proactive.check_periodic = lambda *a, **kw: None
        win = PetWindow(c)
        for view in (win, win.panel, win.bubble):
            view.setAttribute(Qt.WA_DontShowOnScreen)
        try:
            win.show()
            expected = {"GPT": 25}
            if args.mode == "triple":
                for role in ("Gemini", "DeepSeek"):
                    win.multipet.summon(role)
                expected.update(Gemini=48, DeepSeek=106)
            sprites = {"GPT": win.sprite, **{k: w.sprite for k, w in win.multipet.companions.items()}}
            if args.fixed:
                for sprite in sprites.values():
                    sprite.player.next_random = float("inf")
            if args.gemini_working:
                c.ext_states["Antigravity"] = "working"
                c.sources["Antigravity"].add("bench")
            if args.rested:
                for sprite in sprites.values():
                    sprite.state.last -= 301
            clips = {k: len(s.player.pack.clips) if s.player else 0 for k, s in sprites.items()}
            if args.bundled_packs:
                expected = dict.fromkeys(expected, 24)
            if clips != expected:
                raise RuntimeError(f"Unexpected HD clips: {clips}, expected {expected}")
            switches = []
            if args.dpi:
                screens = sorted(app.screens(), key=lambda screen: screen.devicePixelRatio())
                if [s.devicePixelRatio() for s in screens] != [1.0, 1.5]:
                    raise RuntimeError("Expected 100% and 150% screens")

                def move_to(index):
                    screen = screens[index]
                    for sprite in sprites.values():
                        view = sprite.window()
                        view.windowHandle().setScreen(screen)
                        view.move(screen.geometry().center() - view.rect().center())

                current = int(args.dpi == "150")
                move_to(current)
                app.processEvents()
            dpr = win.devicePixelRatioF()
            start = time.perf_counter()
            stamps = {id(sprite): [] for sprite in sprites.values()}
            errors = []

            def fail(kind, exc, tb):
                errors.append(kind.__name__)
                sys.__excepthook__(kind, exc, tb)
                app.quit()

            sys.excepthook = fail

            def sample():
                nonlocal current
                elapsed = time.perf_counter() - start
                if args.dpi:
                    for sprite in sprites.values():
                        if (
                            sprite.devicePixelRatioF() != screens[current].devicePixelRatio()
                            or sprite.player.display_size != sprite.target()
                        ):
                            raise RuntimeError("DPI change did not reach all players")
                    if (
                        args.dpi == "switch"
                        and len(rows)
                        and len(rows) % args.switch_seconds == 0
                        and elapsed < args.seconds - 0.5
                    ):
                        current = 1 - current
                        switches.append(elapsed)
                        move_to(current)
                if args.workload == "working" and len(rows) % 2 == 0:
                    c.tasks = [Task("bench", "bench", "", "working", "1", time.time())]
                    c.changed.emit()
                if args.gemini_working and sprites["Gemini"].state.task != "working":
                    raise RuntimeError("Second work signal missing")
                cpu = proc.cpu_times()
                mem = proc.memory_info()
                if win.sprite.state.task != args.workload or (c.focus.primary is None and c.tasks):
                    raise RuntimeError("Unexpected task state")
                if any(
                    not s.isVisible() or not s.timer.isActive() or not s.player or s.player.bad
                    for s in sprites.values()
                ):
                    raise RuntimeError("Animation missing or stalled")
                if args.bundled_packs:
                    for role, sprite in sprites.items():
                        pack = sprite.player.pack
                        if (pack.name, pack.origin, pack.version, len(pack.clips)) != (
                            role, "bundled", "2.0.0", 24
                        ):
                            raise RuntimeError(f"Unexpected animation source for {role}")
                rows.append(
                    {
                        "elapsed": elapsed,
                        "dpr": win.devicePixelRatioF(),
                        "hits": sum(s.player.loop_store.hits for s in sprites.values()),
                        "cpu": cpu.user + cpu.system,
                        "ui_time": time.thread_time(),
                        "ui_cycles": _ui_cycles(),
                        "rss": mem.rss / 2**20,
                        "private": mem.private / 2**20,
                        "handles": proc.num_handles() if sys.platform == "win32" else None,
                        "peak": mem.peak_wset / 2**20,
                        "cache": sum(s.cache_bytes() for s in sprites.values()) / 2**20,
                        "temp": sum(
                            getattr(getattr(s.player, "loop_store", None), "size", 0)
                            for s in sprites.values()
                        )
                        / 2**20,
                        "paint": {k: s.paint_count for k, s in sprites.items()},
                        "actions": {k: s.player.key for k, s in sprites.items()},
                    }
                )
                if elapsed >= args.seconds:
                    app.quit()

            sample()
            timer = QTimer()
            timer.setTimerType(Qt.PreciseTimer)
            timer.timeout.connect(sample)
            timer.start(1000)
            app.exec()
            timer.stop()
            if errors or rows[-1]["elapsed"] < args.seconds:
                raise RuntimeError(f"Incomplete run: {errors}")
        finally:
            sys.excepthook = sys.__excepthook__
            win.shutdown()
    steady = [r for r in rows if r["elapsed"] >= args.warmup]
    a, b = steady[0], steady[-1]
    duration = b["elapsed"] - a["elapsed"]
    summary = {
        "mode": args.mode,
        "bundled_packs": args.bundled_packs,
        "workload": args.workload,
        "rested": args.rested,
        "clips": clips,
        "dpr": dpr,
        "dpi": args.dpi,
        "switches": len(switches),
        "cores": cores,
        "warmup": args.warmup,
        "elapsed": b["elapsed"],
        "measured": duration,
        "cpu_pct": 100 * (b["cpu"] - a["cpu"]) / duration / cores,
        "fixed": args.fixed,
        "gemini_working": args.gemini_working,
        "ui_cpu_pct": 100 * (b["ui_time"] - a["ui_time"]) / duration / cores,
        "ui_mcycles_s": (
            (b["ui_cycles"] - a["ui_cycles"]) / duration / 1e6
            if a["ui_cycles"] is not None and b["ui_cycles"] is not None else None
        ),
        "rss": mean(r["rss"] for r in steady),
        "private": mean(r["private"] for r in steady),
        "rss_max": max(r["rss"] for r in rows),
        "peak": b["peak"],
        "cache_max": max(r["cache"] for r in rows),
        "temp_max": max(r["temp"] for r in rows),
        "fps": {k: (b["paint"][k] - a["paint"][k]) / duration for k in clips},
    }
    if args.timing:
        summary["paint_p95_ms"] = {}
        summary["paint_max_ms"] = {}
        summary["over_80ms"] = {}
        for role, sprite in sprites.items():
            ticks = [x for x in stamps[id(sprite)] if x >= start + a["elapsed"]]
            delays = sorted(1000 * (y - x) for x, y in pairwise(ticks))
            if not delays:
                raise RuntimeError(f"Not enough paints for {role}")
            summary["paint_p95_ms"][role] = round(delays[int(0.95 * len(delays))], 2)
            summary["paint_max_ms"][role] = round(max(delays), 2)
            summary["over_80ms"][role] = sum(delay > 80 for delay in delays)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps({"summary": summary, "samples": rows}, indent=2), encoding="utf8")
    print(json.dumps(summary), flush=True)


if __name__ == "__main__":
    main()

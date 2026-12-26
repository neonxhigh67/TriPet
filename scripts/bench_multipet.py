"""Compare 1, 2, and 3 pets under identical build, action, scale, and task sequence."""

from __future__ import annotations

import gc
import json
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "windows:fontengine=gdi")

import psutil
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "src"))

from tripet.core.controller import Controller
from tripet.core.models import Snapshot, Task, WindowBucket
from tripet.providers.activity.external import Activity
from tripet.storage import Store
from tripet.ui.window import PetWindow


def run_case(mode: str, *, duration_s: float = 12.0, local_packs: bool = False) -> dict:
    proc = psutil.Process()
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(Path(tmp))
        store.set("local_packs", local_packs)
        store.set("sound", False)
        c = Controller(store)
        query_count = 0
        alert_count = 0

        orig_submit = c.submit

        def spy_submit(key, fn):
            nonlocal query_count
            if key in ("Codex", "Antigravity", "DeepSeek"):
                query_count += 1
                return
            return orig_submit(key, fn)

        c.submit = spy_submit
        c.alert.connect(lambda *_: None)

        def on_alert(*_):
            nonlocal alert_count
            alert_count += 1

        c.alert.connect(on_alert)

        win = PetWindow(c)
        win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        win.panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        win.bubble.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        win.choose("GPT")
        win.show()
        if mode == "dual":
            win.multipet.summon("Gemini")
        elif mode == "triple":
            win.multipet.summon("Gemini")
            win.multipet.summon("DeepSeek")

        app = QApplication.instance()
        for _ in range(5):
            app.processEvents()
            time.sleep(0.05)

        # Reset paint counters & sample baseline.
        win.sprite.paint_count = 0
        for comp in win.multipet.companions.values():
            comp.sprite.paint_count = 0

        # Run identical task sequence during first 4 seconds, then idle for the remainder.
        t0 = time.monotonic()
        cpu0 = proc.cpu_times()
        rss_samples = []
        priv_samples = []
        now = time.time()

        c.receive(
            "tasks",
            ([Task(sid="b1", title="bench", cwd="", state="working", turn="1", stamp=now)], None, ()),
        )
        c.receive(
            "external",
            Activity(
                active={"Antigravity"},
                states={"Antigravity": "working"},
                finished=set(),
                errored=set(),
                observed=now,
            ),
        )
        stage_done = False

        while time.monotonic() - t0 < duration_s:
            elapsed = time.monotonic() - t0
            if not stage_done and elapsed >= 4.0:
                stage_done = True
                c.receive(
                    "tasks",
                    (
                        [Task(sid="b1", title="bench", cwd="", state="done", turn="1", stamp=now + 4, unread=True)],
                        None,
                        (),
                    ),
                )
                c.receive(
                    "external",
                    Activity(
                        active=set(),
                        states={},
                        finished={"Antigravity"},
                        errored=set(),
                        observed=now + 4,
                    ),
                )
                c.publish("Codex", Snapshot([WindowBucket("Codex", "5 小时", 15)]))
            app.processEvents()
            win.grab()
            for comp in win.multipet.companions.values():
                comp.grab()
            mi = proc.memory_info()
            rss_samples.append(mi.rss / 1048576)
            priv_samples.append(getattr(mi, "private", mi.rss) / 1048576)
            time.sleep(0.1)

        elapsed = max(0.1, time.monotonic() - t0)
        cpu1 = proc.cpu_times()
        cpu_s = (cpu1.user - cpu0.user) + (cpu1.system - cpu0.system)
        ncpu = os.cpu_count() or 1
        m = win.multipet.metrics()

        # Verify 10-round recall/dismiss leak check in triple case.
        recall_after = None
        if mode == "triple":
            for _ in range(10):
                win.multipet.summon("Gemini")
                win.multipet.summon("DeepSeek")
                app.processEvents()
                win.multipet.return_to_single()
                app.processEvents()
            gc.collect()
            recall_after = win.multipet.metrics()

        win.multipet.close_all()
        win.panel.hide()
        win.bubble.hide()
        win.hide()
        c.pause(True)
        c.diagnostics.close()
        win.deleteLater()
        app.processEvents()
        gc.collect()

        return {
            "mode": mode,
            "pet_count": m["pet_count"],
            "elapsed_s": round(elapsed, 2),
            "cpu_seconds": round(cpu_s, 3),
            "cpu_pct_total": round(100.0 * cpu_s / (elapsed * ncpu), 4),
            "rss_mean_mib": round(sum(rss_samples) / len(rss_samples), 2),
            "rss_peak_mib": round(max(rss_samples), 2),
            "private_mean_mib": round(sum(priv_samples) / len(priv_samples), 2),
            "total_cache_kib": round(m["total_cache_bytes"] / 1024, 1),
            "total_paints": m["total_paint_count"],
            "primary_paints": m["primary_paint_count"],
            "secondary_paints": m["secondary_paint_count"],
            "active_timers": m["active_sprite_timers"],
            "platform_queries": query_count,
            "alerts": alert_count,
            "after_10_recalls": recall_after,
        }


def main():
    app = QApplication([])
    _ = app
    local = "--local-packs" in sys.argv
    results = [
        run_case(mode, duration_s=10.0, local_packs=local) for mode in ("single", "dual", "triple")
    ]
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

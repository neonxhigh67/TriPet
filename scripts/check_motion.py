"""Measure frame presentation requests using the actual off-screen Qt widget."""

import sys
import time
from pathlib import Path
from statistics import mean, quantiles

import psutil
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import itertools

from tripet.pet.engine import Sprite
from tripet.pet.local_packs import BUNDLED_STARCAT, STARCAT, find_pack

app = QApplication([])
widget = Sprite(None)
widget.setAttribute(Qt.WA_DontShowOnScreen)
widget.resize(344, 183)
widget.load(find_pack(STARCAT, BUNDLED_STARCAT))
widget.show()
proc = psutil.Process()
samples = {}
last = -1


def sample():
    global last
    player = widget.player
    if player.transition or player.cache.index == last:
        return
    last = player.cache.index
    widget.grab()
    samples.setdefault(player.key, []).append(time.perf_counter())


widget.frame_changed.connect(sample)
QTimer.singleShot(10400, lambda: widget.state.flash("working", 9))
QTimer.singleShot(18800, app.quit)
app.exec()
for key, timestamps in samples.items():
    gaps = [(b - a) * 1000 for a, b in itertools.pairwise(timestamps)]
    print(
        key,
        len(timestamps),
        "fps",
        round(1000 / mean(gaps), 2),
        "p95_ms",
        round(quantiles(gaps, n=20)[-1], 2),
        "max_ms",
        round(max(gaps), 2),
    )
print("Qt sprite host MiB", round(proc.memory_info().rss / 2**20, 1))

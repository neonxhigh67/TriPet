"""Repeat the same animation switches without network requests, sleeps or desktop rendering."""

import argparse
import statistics
import sys
import time
from pathlib import Path

from PySide6.QtCore import QSize
from PySide6.QtWidgets import QApplication

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from tripet import __version__
from tripet.pet.local_packs import BUNDLED_STARCAT, STARCAT, find_pack
from tripet.pet.player import Player


def measure(folder=BUNDLED_STARCAT):
    player = Player(find_pack(STARCAT, folder), QSize(344, 175))
    try:
        start = time.process_time()
        for key in ("working", "thinking") * 5:
            player.start(key)
            while player.transition:
                player.due = 0
                player.tick("idle")
            for _ in range(player.cache.count - 1):
                player.cache.advance()
        return time.process_time() - start
    finally:
        player.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--starcat-pack", type=Path, default=BUNDLED_STARCAT)
    args = parser.parse_args()
    app = QApplication([])
    runs = [measure(args.starcat_pack) for _ in range(3)]
    print(f"TriPet v{__version__} CPU seconds: {runs} median={statistics.median(runs):.3f}")

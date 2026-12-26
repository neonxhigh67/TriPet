"""Check HD action pixels and timing across in-loop DPR changes, without a live account."""

import argparse
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

from PySide6.QtCore import QSize
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication


def replay(role, pack, dpi):
    from tripet.pet.player import Player

    sizes = {
        100: QSize(344 if role == "GPT" else 220, 175),
        150: QSize(516 if role == "GPT" else 330, 262),
    }
    scale = 100 if dpi == "100" else 150
    player = Player(pack, sizes[scale], secondary=role != "GPT")
    try:
        for mode in ("working", "idle", "sleep", "random"):
            choices = pack.choices(mode)
            if mode == "random":
                choices = choices[:2]
            for j, key in enumerate(choices):
                for run in range(2):
                    player.mode = "idle" if mode == "random" else mode
                    player.start(key)
                    cache = player.cache
                    for i in range(cache.count):
                        if i:
                            cache.advance()
                        if dpi == "switch" and i % 7 == 2:
                            scale = 250 - scale
                            deadline = player.due
                            player.change_dpi(sizes[scale])
                            if player.due != deadline or cache.index != i + 1:
                                raise RuntimeError("Playback phase changed")
                        image = cache.frame.convertToFormat(QImage.Format_ARGB32_Premultiplied)
                        digest = hashlib.sha256(image.constBits()).hexdigest()
                        row = [image.width(), image.height(), cache.delay, digest]
                        yield f"{role}-{mode}-{j}-{run}", i, scale, row
    finally:
        player.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dpi", choices=["100", "150", "switch"])
    parser.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1] / "src")
    parser.add_argument("--starcat-pack", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--references", type=Path, nargs=2, metavar=("NORMAL", "HIGH"))
    args = parser.parse_args()
    if args.dpi == "switch" and not args.references:
        parser.error("Provide both fixed-DPI reference files")
    sys.path.insert(0, str(args.source.resolve()))
    from tripet.pet.character import characters
    from tripet.storage import Store

    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    references = {}
    if args.references:
        for scale, path in zip((100, 150), args.references, strict=True):
            references[scale] = json.loads(path.read_text(encoding="utf8"))
    result = {}
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(Path(tmp))
        pack = args.starcat_pack or Path(os.environ["LOCALAPPDATA"]) / "TriPet/packs/starcat"
        store.set("pack/Gemini", str(pack.resolve()))
        store.set("local_packs", True)
        packs = characters(store)
        for role, count in (("GPT", 25), ("Gemini", 48), ("DeepSeek", 106)):
            if len(packs[role].clips) != count:
                raise RuntimeError(f"Unexpected HD pack for {role}")
            for key, index, scale, row in replay(role, packs[role], args.dpi):
                if references and references[scale][key][index] != row:
                    raise RuntimeError(f"Frame mismatch: {key} frame {index} at {scale}%")
                result.setdefault(key, []).append(row)
    for expected in references.values():
        if {k: len(v) for k, v in expected.items()} != {k: len(v) for k, v in result.items()}:
            raise RuntimeError("Clip or frame count mismatch")
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result), encoding="utf8")
    print(args.dpi, "clips x runs", len(result), "frames", sum(map(len, result.values())))


if __name__ == "__main__":
    main()

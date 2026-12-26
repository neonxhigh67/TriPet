import threading
from pathlib import Path

from PySide6.QtCore import QSize
from PySide6.QtGui import QImage

from tripet.core.checks import StallProbe
from tripet.pet import player, prefetch
from tripet.pet.character import ASSETS
from tripet.pet.frame_cache import RotationCache
from tripet.pet.local_packs import BUNDLED_STARCAT, STARCAT, Clip, find_pack
from tripet.pet.player import Sequence
from tripet.pet.webp_stream import WebPStream
from tripet.system import desktop


def numbered(tmp_path):
    clip = Clip("test", tmp_path, "idle", 3, 24)
    for i in range(3):
        clip.file(i).write_bytes((ASSETS / "static.webp").read_bytes())
    return clip


def test_prefetch_once_reuse_then_skip_cached(qapp, monkeypatch, tmp_path):
    store = RotationCache()
    seq = Sequence(numbered(tmp_path), QSize(80, 80), storage=store)
    calls = []
    original = player.still

    def load(path, size):
        calls.append(threading.get_ident())
        return original(path, size)

    monkeypatch.setattr(player, "still", load)
    seq.prefetch()
    seq.prefetch()
    prefetch.finish_decoding()
    assert seq.pending.result and seq.index == 1
    seq.advance()
    assert len(calls) == 1 and calls[0] != threading.get_ident()
    seq.advance()
    seq.advance()
    seq.prefetch()
    assert seq.pending is None
    seq.advance()
    assert store.hits == 2 and len(calls) == 2
    seq.close()
    assert not seq._paths
    store.close()


def test_prefetched_sequence_invalidates_on_change_or_dpi(qapp, tmp_path, monkeypatch):
    store = RotationCache()
    clip = numbered(tmp_path)
    seq = Sequence(clip, QSize(72, 72), storage=store)
    seq.prefetch()
    prefetch.finish_decoding()
    clip.file(1).write_bytes(b"replacement")
    calls = []

    def load(path, size):
        calls.append(size.width())
        return QImage(size, QImage.Format_ARGB32_Premultiplied)

    monkeypatch.setattr(player, "still", load)
    seq.advance()
    seq.prefetch()
    prefetch.finish_decoding()
    seq.retarget(QSize(96, 96), store)
    assert seq.pending is None and seq.index == 2
    seq.advance()
    assert calls == [72, 72, 96, 96] and seq.frame.width() == 96
    seq.close()
    store.close()


def test_busy_pool_does_not_queue_or_skip(qapp, tmp_path, monkeypatch):
    class Busy:
        def tryStart(self, fn):
            return False

    monkeypatch.setattr(prefetch, "_pool", Busy())
    seq = Sequence(numbered(tmp_path), QSize(80, 80))
    seq.prefetch()
    seq.advance()
    assert seq.index == 2 and seq.delay == 1 / 24 and not seq.frame.isNull()
    seq.close()


def test_independent_stream_canvas_and_index_reuse(qapp, monkeypatch):
    path = find_pack(STARCAT, BUNDLED_STARCAT).clips["working"].path
    store = RotationCache()
    first = store.open_stream(path, path.stat())
    monkeypatch.setattr(WebPStream, "open", lambda _: None)
    second = store.open_stream(path, path.stat())
    assert second is not None and second.canvas is not first.canvas
    for i in range(4):
        second.prefetch(i)
        prefetch.finish_decoding()
        assert first.read(i) == second.read(i)
    second.prefetch(4)
    second.close()
    prefetch.finish_decoding()
    assert second.pending is None
    first.close()
    store.close()
    assert not store._indexes


def test_scratch_does_not_alias_images_or_hide_corruption(qapp):
    store = RotationCache()
    image = QImage(str(ASSETS / "sample.png")).convertToFormat(QImage.Format_ARGB32_Premultiplied)
    store.append("a", 0, image, 0.1)
    original = store.read("a", 0)[0]
    scratch = store._scratch
    assert 0 < len(scratch) <= 256 * 1024
    store.read("a", 0)
    assert store._scratch is scratch
    store.file.seek(0)
    store.file.write(b"invalid")
    assert store.read("a", 0) is None
    assert not store._scratch and original == image


def test_no_disk_probe_in_task_cards(monkeypatch):
    calls = []
    monkeypatch.setattr(Path, "is_dir", lambda p: calls.append(p) or False)
    assert desktop.available_task_actions("folder", check_folder=False)["open_project"]
    assert not calls
    assert not desktop.open_project("folder") and len(calls) == 1


def test_probe_bounded_and_excludes_application_data(monkeypatch):
    from types import SimpleNamespace

    from tripet.core import checks

    clocks = SimpleNamespace(time=lambda: 123.0, perf_counter=lambda: 22.0)
    monkeypatch.setattr(checks, "time", clocks)
    probe = StallProbe(1)
    clocks.time = lambda: 124.412
    probe.last = 2
    probe.sample(2.1)
    assert not probe.samples
    for _ in range(80):
        probe.sample(2.4)
    assert len(probe.samples) == 64
    assert probe.samples[0] == {
        "at_s": 1.4,
        "pulse_age_ms": 400,
        "wall_shift_ms": 1412,
        "stack": ["tripet.core.checks.sample"],
    }


def test_concurrent_qt_readers_finish_without_plugin_lock_inversion():
    # A deadlocked codec can hold the GIL. Isolate the timeout in the parent.
    import subprocess
    import sys

    code = """
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from PySide6.QtWidgets import QApplication
from tripet.pet.character import ASSETS
from tripet.pet.local_packs import BUNDLED_STARCAT, STARCAT, find_pack
from tripet.pet.player import still
from tripet.pet.webp_stream import WebPStream
app = QApplication([])
path = find_pack(STARCAT, BUNDLED_STARCAT).clips["working"].path
stream = WebPStream.open(path)
frame = stream.frames[0]
block = stream._block(frame)
gate = Barrier(3, timeout=10)
def read(numbered):
    for _ in range(50):
        gate.wait()
        image = still(ASSETS / "static.webp") if numbered else stream._decode(block, frame)
        assert not image.isNull()
with ThreadPoolExecutor(2) as pool:
    a = pool.submit(read, True)
    b = pool.submit(read, False)
    read(True)
    a.result()
    b.result()
stream.close()
"""
    subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(__file__).resolve().parents[1] / "src",
        timeout=30,
        check=True,
    )

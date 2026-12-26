import json
import runpy
import shutil
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtCore import QSize
from PySide6.QtGui import QImage

from tripet.pet import frame_cache
from tripet.pet.arrangement import Arrangement
from tripet.pet.character import ASSETS
from tripet.pet.frame_cache import FrameCache, RotationCache
from tripet.pet.local_packs import BUNDLED_STARCAT, STARCAT, Clip, find_pack, tripet_pack
from tripet.pet.player import Player, Sequence


def read_loop(cache):
    frames = []
    for i in range(cache.count):
        if i:
            cache.advance()
        frames.append((cache.frame.convertToFormat(QImage.Format_ARGB32_Premultiplied), cache.delay))
    return frames


def test_rotation_cache_reads_only_complete_loops_and_releases(qapp):
    storage = RotationCache()
    path = ASSETS / "sample.webp"

    def open_clip():
        return FrameCache(path, display_size=QSize(120, 120), rotation_cache=storage)

    initial = open_clip()
    initial.close()
    assert storage.size > 0 and storage.hits == 0
    frames = read_loop(open_clip())
    assert storage.hits == 0
    length = storage.size
    assert read_loop(open_clip()) == frames
    assert storage.hits == len(frames) and storage.size == length
    file = storage.file
    storage.close()
    assert file.closed and storage.size == 0
    assert read_loop(open_clip()) == frames


def test_cached_frames_keep_their_buffer_after_cache_release(qapp):
    import gc

    store = RotationCache()
    original = QImage(str(ASSETS / "sample.png")).convertToFormat(QImage.Format_ARGB32_Premultiplied)
    store.append("clip", 0, original, 0.047)
    frame, delay = store.read("clip", 0)
    retained = QImage(frame)
    del frame
    store.close()
    gc.collect()
    retained.setDevicePixelRatio(1.5)
    assert bytes(retained.constBits()) == bytes(original.constBits())
    assert delay == 0.047


def test_ambient_limit_reserves_work_capacity(qapp, monkeypatch):
    monkeypatch.setattr(frame_cache, "AMBIENT_LIMIT", 1)
    store = RotationCache()
    image = QImage(str(ASSETS / "sample.png"))
    store.ambient = True
    store.append("random", 0, image, 0.04)
    assert not store.full and not store.size
    store.ambient = False
    store.append("work", 0, image, 0.04)
    assert store.ready("work", 1)
    store.close()


@pytest.mark.parametrize("mode", ["idle", "sleep"])
def test_named_rest_clips_reuse_identical_frames_without_retiming(qapp, mode):
    pack = find_pack(STARCAT, BUNDLED_STARCAT)
    pack = replace(
        pack,
        clips={**pack.clips, "rest": replace(pack.idle, path=ASSETS / "sample.webp")},
        actions={"random" if mode == "idle" else "sleep": ("rest",)},
    )
    player = Player(pack, QSize(330, 262), secondary=True)
    player.mode = mode
    player.start("rest")
    first = read_loop(player.cache)
    player.start("idle")
    hits = player.loop_store.hits
    player.start("rest")
    assert read_loop(player.cache) == first
    assert player.loop_store.hits - hits == len(first)
    player.close()


def test_large_ambient_pool_uses_two_hit_admission(qapp):
    pack = find_pack(STARCAT, BUNDLED_STARCAT)
    extra = {f"rand{i}": replace(pack.idle, path=ASSETS / "sample.webp") for i in range(6)}
    pack = replace(
        pack,
        clips={**pack.clips, **extra},
        actions={"random": tuple(extra)},
    )
    player = Player(pack, QSize(330, 262), secondary=True)
    player.mode = "idle"
    # 1st play of a large random pool clip skips cold temp writes.
    player.start("rand0")
    first = read_loop(player.cache)
    size_after_first = player.loop_store.size
    # 2nd play admits the recurring clip to ambient cache.
    player.start("idle")
    player.start("rand0")
    second = read_loop(player.cache)
    assert second == first
    assert player.loop_store.size > size_after_first
    # 3rd play serves directly from cache hits.
    player.start("idle")
    hits = player.loop_store.hits
    player.start("rand0")
    third = read_loop(player.cache)
    assert third == first
    assert player.loop_store.hits - hits == len(first)
    player.close()


def test_hd_loop_releases_decoder_and_recovers_from_cache_loss(qapp, monkeypatch):
    monkeypatch.setattr(frame_cache, "UNCOMPRESSED_LOOP_BUDGET", 1)
    path = ASSETS / "sample.webp"
    store = RotationCache()
    cache = FrameCache(path, local_animation=True, display_size=QSize(120, 120), large_loop_cache=store)
    expected = read_loop(cache)
    assert cache.reader is None and cache.stream is None and cache.packed is None
    cache.advance()
    assert read_loop(cache) == expected
    assert store.hits == cache.count
    store.close()
    cache.advance()
    assert read_loop(cache) == expected
    cache.close()


def test_numbered_frame_rejects_mislabeled_png(qapp, tmp_path):
    from tripet.pet.player import still

    fake = tmp_path / "f_0001.webp"
    shutil.copyfile(ASSETS / "sample.png", fake)
    with pytest.raises(ValueError):
        still(fake)


def test_numbered_frames_reuse_partial_cache_and_invalidate(qapp, monkeypatch, tmp_path):
    from tripet.pet import player

    clip = Clip("seq", tmp_path, "idle", 3, 24)
    for i in range(3):
        clip.file(i).write_bytes(b"frame")
    reads = []

    def load(path, size):
        reads.append(path)
        return QImage(str(ASSETS / "sample.png"))

    monkeypatch.setattr(player, "still", load)
    store = RotationCache()
    size = QSize(175, 175)
    first = Sequence(clip, size, storage=store)
    first.advance()
    first.close()
    second = Sequence(clip, size, storage=store)
    second.advance()
    second.advance()
    assert len(reads) == 3 and store.hits == 2
    clip.file(0).write_bytes(b"changed")
    second.advance()
    assert len(reads) == 4
    assert store.entries == 3 and len(store.offsets) == 1
    assert len(next(iter(store.offsets.values()))) == frame_cache.FRAME_RECORD.size * 3
    assert not second.packed.bytes
    store.close()
    second.advance()
    assert len(reads) == 5


def test_cache_metadata_caps_do_not_disable_existing_frames(monkeypatch, qapp):
    monkeypatch.setattr(frame_cache, "MAX_CACHE_FRAMES", 2)
    monkeypatch.setattr(frame_cache, "MAX_CACHE_CLIPS", 1)
    store = RotationCache()
    image = QImage(str(ASSETS / "sample.png"))
    store.append("a", 0, image, 0.04)
    store.append("b", 0, image, 0.04)
    store.append("a", 1, image, 0.04)
    store.append("a", 2, image, 0.04)
    assert store.entries == 2 and store.ready("a", 2)
    assert store.read("a", 1, 2) is not None
    assert store.read("b", 0) is None
    store.close()
    assert not store.entries and not store.offsets


def test_secondary_native_duration_full_speed_work_and_release(qapp):
    player = Player(find_pack(STARCAT, BUNDLED_STARCAT), QSize(330, 262), secondary=True)
    cache = player.cache
    assert cache.stride == 4
    full = FrameCache(cache.path, local_animation=True, display_size=player.display_size)
    expected = read_loop(full)
    reduced = read_loop(cache)
    assert [f for f, _ in reduced] == [f for f, _ in expected[::4]]
    assert sum(d for _, d in reduced) == pytest.approx(sum(d for _, d in expected))
    previous = player.loop_store.file
    player.tick("working")
    assert player.cache.stride == 1
    player.display_size = QSize(220, 175)
    player.start("idle")
    assert previous.closed
    current = player.loop_store.file
    player.close()
    assert current.closed


def test_automatic_random_uses_idle_rate_but_manual_play_is_full_speed(qapp):
    pack = find_pack(STARCAT, BUNDLED_STARCAT)
    # Use the same clip in both modes to rule out source timing differences.
    pack = replace(
        pack, clips={**pack.clips, "extra": pack.idle}, actions={**pack.actions, "random": ("extra",)}
    )
    player = Player(pack, QSize(330, 262))
    player.start("extra")
    assert player.cache.stride == 2
    assert player.play("extra")
    assert player.cache.stride == 1
    player.close()


@pytest.mark.parametrize("failure", ["limit", "io", "corrupt"])
def test_rotation_storage_failure_falls_back_to_source(qapp, monkeypatch, failure):
    storage = RotationCache()
    path = ASSETS / "sample.webp"
    expected = read_loop(FrameCache(path))
    if failure == "limit":
        monkeypatch.setattr(frame_cache, "ROTATION_FILE_LIMIT", 1)
    elif failure == "io":

        def fail(*, buffering=-1):
            raise OSError("unavailable")

        monkeypatch.setattr(frame_cache.tempfile, "TemporaryFile", fail)
    else:
        read_loop(FrameCache(path, rotation_cache=storage))
        storage.file.seek(0)
        storage.file.write(b"invalid")
    assert read_loop(FrameCache(path, rotation_cache=storage)) == expected
    assert storage.full and storage.size == 0
    storage.close()


def test_rotation_storage_lifecycle(tmp_path, qapp):
    clips = []
    for key in ("idle", "a", "b", "working"):
        file = tmp_path / (key + ".webp")
        shutil.copyfile(ASSETS / "sample.webp", file)
        clips.append({"id": key, "file": file.name})
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"schema": "tripet.pack.v1", "clips": clips}))
    player = Player(tripet_pack(manifest), QSize(344, 175))
    player.configure(Arrangement(True, ["a", "b"]))
    assert player.rotation_cache is None
    player.tick("idle")
    first = player.rotation_cache
    assert first.file
    player.tick("working")
    assert player.cache.rotation_cache is None
    player.tick("idle")
    assert player.key == "b"
    player.display_size = QSize(300, 150)
    player.switch("b")
    assert first.file is None
    second = player.rotation_cache
    player.configure(Arrangement(False, ["b"]))
    assert second.file is None and player.rotation_cache is None
    player.close()


def test_rotation_validation_requires_actual_duration_and_order():
    validate = runpy.run_path(str(Path(__file__).parents[1] / "scripts/report.py"))["validate_rotation"]
    events = [{"rotation_start": True}]
    for index, key in enumerate(["a", "b", "a"]):
        events.append({"rotation_key": key, "completed": index, "previous_frames": index})
    events.append({"rotation_elapsed": 7200, "rotation_completed": 2, "rotation_errors": 0})
    validate(events, ["a", "b"], 7200)
    for i, bad in [
        (1, {"rotation_key": "b"}),
        (2, {"previous_frames": 0}),
        (-1, {"rotation_elapsed": 7199}),
        (-1, {"rotation_errors": 1}),
    ]:
        changed = events.copy()
        changed[i] = events[i] | bad
        with pytest.raises(ValueError):
            validate(changed, ["a", "b"], 7200)

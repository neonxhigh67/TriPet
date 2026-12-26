import pytest
from PySide6.QtCore import QBuffer, QEvent, QIODevice, QRect, QSize, Qt
from PySide6.QtGui import QImage

from tripet.pet.engine import Sprite
from tripet.pet.frame_cache import RotationCache
from tripet.pet.local_packs import BUNDLED_STARCAT, STARCAT, find_pack
from tripet.pet.player import Player
from tripet.pet.webp_stream import Frame, WebPStream, _check_patch


def test_webp_resume_preserves_partial_disposals(tmp_path, qapp):
    frames = []
    data = bytearray()
    for rect, color, dispose in (
        (QRect(0, 0, 16, 16), Qt.red, False),
        (QRect(0, 0, 8, 8), Qt.green, True),
        (QRect(6, 6, 8, 8), Qt.blue, False),
        (QRect(4, 4, 8, 8), Qt.black, False),
        (QRect(0, 10, 6, 6), Qt.yellow, True),
        (QRect(8, 8, 8, 8), Qt.magenta, False),
    ):
        image = QImage(rect.size(), QImage.Format_RGB32)
        image.fill(color)
        for y in range(image.height()):
            image.setPixelColor(y, y, Qt.white)
        buf = QBuffer()
        buf.open(QIODevice.WriteOnly)
        assert image.save(buf, "WEBP", 100)
        block = bytes(buf.data())[12:]
        frames.append(Frame(len(data), len(block), rect, 42, dispose, False))
        data.extend(block)
    path = tmp_path / "patches"
    path.write_bytes(data)
    reference = WebPStream(path, QSize(16, 16), frames)
    jumping = WebPStream(path, QSize(16, 16), frames)
    try:
        for i in range(len(frames)):
            expected, _ = reference.read(i)
            jumping.restore_before(i)
            assert jumping.read(i)[0] == expected
    finally:
        reference.close()
        jumping.close()


def test_sparse_cache_cannot_claim_complete_loop(qapp):
    storage = RotationCache()
    frame = QImage(12, 12, QImage.Format_ARGB32_Premultiplied)
    frame.fill(Qt.blue)
    storage.append("a", 2, frame, 0.04)
    assert storage.entries == 3 and not storage.ready("a", 3)
    assert storage.read("a", 1) is None
    assert storage.read("a", 2, 3) is None
    assert storage.read("a", 2)[0] == frame
    storage.append("a", 0, frame, 0.04)
    storage.append("a", 1, frame, 0.04)
    assert storage.ready("a", 3)
    storage.close()
    assert storage.entries == 0 and not storage.ready("a", 3)


def test_dpi_uses_original_pixels_and_deadline_across_switches(qapp):
    pack = find_pack(STARCAT, BUNDLED_STARCAT)
    sizes = [QSize(220, 175), QSize(330, 262)]
    refs = [Player(pack, size, secondary=True) for size in sizes]
    player = Player(pack, sizes[0], secondary=True)
    store = player.loop_store
    due = player.due
    try:
        for i in range(player.cache.count * 3):
            for ref, size in zip(refs, sizes, strict=True):
                player.change_dpi(size)
                assert player.loop_store is store and player.due == due
                assert player.cache.index == ref.cache.index
                assert player.cache.delay == ref.cache.delay
                assert player.frame.convertToFormat(QImage.Format_ARGB32_Premultiplied) == (
                    ref.frame.convertToFormat(QImage.Format_ARGB32_Premultiplied)
                )
            for p in [*refs, player]:
                p.cache.advance()
        assert store.hits > 0
        player.change_dpi(QSize(440, 350))
        assert store.file is None and store.entries == 0
    finally:
        for p in [*refs, player]:
            p.close()


def test_coalesced_events_and_release(qapp, monkeypatch):
    sprite = Sprite(None)
    sprite.resize(220, 183)
    sprite.load(find_pack(STARCAT, BUNDLED_STARCAT))
    seen = []
    change = sprite.player.change_dpi

    def record(size):
        seen.append(size)
        change(size)

    monkeypatch.setattr(sprite.player, "change_dpi", record)
    # At 150% the real target is already 330x262. Always exercise a genuine
    # change and then a same-size notification, regardless of the host monitor.
    initial = sprite.player.display_size
    final = initial + QSize(30, 62)
    for delta in [10, 20, 62]:
        monkeypatch.setattr(sprite, "target", lambda h=delta: initial + QSize(30, h))
        sprite.event(QEvent(QEvent.DevicePixelRatioChange))
    qapp.processEvents()
    assert seen == [final]
    sprite.event(QEvent(QEvent.DevicePixelRatioChange))
    qapp.processEvents()
    assert seen == [final] and sprite.player.display_size == final
    sprite.event(QEvent(QEvent.DevicePixelRatioChange))
    sprite.release()
    assert not sprite._resize.isActive()


@pytest.mark.parametrize("kind", ["VP8 ", "VP8L", "ALPH"])
def test_webp_patch_dimensions_checked_before_decode(kind):
    def chunk(tag, data):
        return tag + len(data).to_bytes(4, "little") + data + bytes(len(data) % 2)

    if kind == "VP8L":
        block = chunk(b"VP8L", b"\x2f" + (15 | (31 << 14)).to_bytes(4, "little"))
    else:
        block = chunk(b"VP8 ", bytes(3) + b"\x9d\x01\x2a\x10\0\x20\0")
        if kind == "ALPH":
            block = chunk(b"ALPH", bytes(3)) + block
    frame = Frame(0, len(block), QRect(0, 0, 16, 32), 42, False, kind == "ALPH")
    _check_patch(block, frame)
    with pytest.raises(ValueError):
        _check_patch(block[:-1], frame)
    with pytest.raises(ValueError):
        _check_patch(block + block, frame)
    frame.rect.setWidth(15)
    with pytest.raises(ValueError):
        _check_patch(block, frame)

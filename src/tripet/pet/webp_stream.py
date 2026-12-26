"""Read large, independent WebP rectangles one at a time with Qt's still decoder.

Only the no-blend, transparent-background subset used by local packs is handled.
Other animations (including ICC profiles) retain the native Qt path.
"""

from contextlib import suppress
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtGui import QImage, QPainter, QRegion

from .prefetch import Pending


@dataclass(frozen=True, slots=True)
class Frame:
    offset: int
    length: int
    rect: QRect
    delay: int
    dispose: bool
    alpha_chunk: bool


def _num(buf):
    return int.from_bytes(buf, "little")


def _check_patch(block, frame):
    """Check the compressed image's own dimensions before Qt allocates pixels."""
    offset = 0
    if frame.alpha_chunk:
        if block[:4] != b"ALPH":
            raise ValueError("缺少 WebP 透明通道")
        length = _num(block[4:8])
        offset = 8 + length + (length & 1)
    tag = block[offset : offset + 4]
    length = _num(block[offset + 4 : offset + 8])
    data = offset + 8
    if data + length + (length & 1) != len(block):
        raise ValueError("WebP 图像块长度无效")
    if tag == b"VP8L" and not frame.alpha_chunk and length >= 5 and block[data] == 0x2F:
        bits = _num(block[data + 1 : data + 5])
        width, height = (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    elif tag == b"VP8 " and length >= 10 and block[data + 3 : data + 6] == b"\x9d\x01\x2a":
        width = _num(block[data + 6 : data + 8]) & 0x3FFF
        height = _num(block[data + 8 : data + 10]) & 0x3FFF
    else:
        raise ValueError("无效的 WebP 帧头")
    if width != frame.rect.width() or height != frame.rect.height():
        raise ValueError("WebP 帧尺寸与动画矩形不符")


def _index(file, length):
    header = file.read(30)
    if (
        len(header) != 30
        or header[:4] != b"RIFF"
        or header[8:16] != b"WEBPVP8X"
        or _num(header[4:8]) + 8 != length
        or _num(header[16:20]) != 10
        or header[20] != 0x12
    ):
        return None
    size = QSize(_num(header[24:27]) + 1, _num(header[27:30]) + 1)
    if max(size.width(), size.height()) > 2048:
        return None
    anim = file.read(14)
    if len(anim) != 14 or anim[:4] != b"ANIM" or _num(anim[4:8]) != 6 or anim[11]:
        return None
    frames = []
    while file.tell() < length:
        chunk = file.read(24)
        if len(chunk) != 24 or chunk[:4] != b"ANMF" or chunk[23] not in (2, 3):
            return None
        count = _num(chunk[4:8]) - 16
        offset = file.tell()
        if not 8 <= count <= 8 * 1024 * 1024 or offset + count > length:
            return None
        tag = file.read(4)
        if tag not in (b"VP8L", b"ALPH", b"VP8 "):
            return None
        rect = QRect(
            2 * _num(chunk[8:11]), 2 * _num(chunk[11:14]), 1 + _num(chunk[14:17]), 1 + _num(chunk[17:20])
        )
        if rect.right() >= size.width() or rect.bottom() >= size.height():
            return None
        delay = _num(chunk[20:23])
        frames.append(Frame(offset, count, rect, delay, bool(chunk[23] & 1), tag == b"ALPH"))
        if len(frames) > 600 or len(frames) * size.width() * size.height() > 160_000_000:
            raise ValueError("动画解码量过大")
        file.seek(offset + count + (count & 1))
    if len(frames) < 2 or file.tell() != length:
        return None
    return size, frames


class WebPStream:
    @classmethod
    def open(cls, path: Path):
        with path.open("rb") as file:
            index = _index(file, path.stat().st_size)
        return cls(path, *index) if index else None

    def __init__(self, path, size, frames):
        self.path = path
        self.size = size
        self.frames = frames
        self.pending = None
        self._file = None
        self.canvas = QImage(size, QImage.Format_ARGB32)
        if self.canvas.isNull():
            raise ValueError("无法创建动画画布")
        self.canvas.fill(Qt.transparent)

    def close(self):
        self.pending = None
        if self._file is not None:
            with suppress(OSError):
                self._file.close()
            self._file = None

    def __del__(self):
        self.close()

    def restore_before(self, index):
        """Restore only pixels visible through a no-blend frame after a DPI change."""
        # Walk backwards: every later patch either replaces its entire rectangle
        # or clears it on disposal. Skip patches completely covered by that union.
        covered = QRegion(self.frames[index].rect)
        visible = []
        for j in range(index - 1, -1, -1):
            frame = self.frames[j]
            if not frame.dispose and not QRegion(frame.rect).subtracted(covered).isEmpty():
                visible.append(j)
            covered = covered.united(frame.rect)
        self.canvas.fill(Qt.transparent)
        for j, stop in pairwise([*reversed(visible), index]):
            self.read(j)
            # Skipped disposal events still clear earlier pixels. Apply them
            # before painting the next visible patch.
            for k in range(j + 1, stop):
                if self.frames[k].dispose:
                    with QPainter(self.canvas) as painter:
                        painter.setCompositionMode(QPainter.CompositionMode_Source)
                        painter.fillRect(self.frames[k].rect, Qt.transparent)

    def _block(self, frame):
        if self._file is None:
            self._file = self.path.open("rb")
        self._file.seek(frame.offset)
        block = self._file.read(frame.length)
        if len(block) != frame.length:
            raise ValueError("动画帧不完整")
        return block

    def prefetch(self, i):
        frame = self.frames[i]
        if (self.pending is not None or frame.length > 512 * 1024
                or frame.rect.width() * frame.rect.height() > 1024 * 1024):
            return
        # The decoder sees immutable bytes, never the cursor, Qt paint device or
        # disposal state. Composite only in order on the owning thread.
        try:
            self.pending = Pending(i, self._decode, self._block(frame), frame)
        except (OSError, ValueError):
            pass

    @staticmethod
    def _decode(block, frame):
        _check_patch(block, frame)
        if frame.alpha_chunk:
            w = (frame.rect.width() - 1).to_bytes(3, "little")
            h = (frame.rect.height() - 1).to_bytes(3, "little")
            block = b"VP8X" + (10).to_bytes(4, "little") + b"\x10\0\0\0" + w + h + block
        data = b"RIFF" + (len(block) + 4).to_bytes(4, "little") + b"WEBP" + block
        # fromData creates its buffer inside Qt. A Python-backed QIODevice
        # can deadlock concurrent plugin discovery on the GIL and Qt mutex.
        patch = QImage.fromData(data)
        if patch.isNull() or patch.size() != frame.rect.size():
            raise ValueError("无效的动画帧")
        return patch

    def read(self, i):
        frame = self.frames[i]
        pending, self.pending = self.pending, None
        patch = pending.result if pending and pending.key == i else None
        if patch is None:
            patch = self._decode(self._block(frame), frame)
        with QPainter(self.canvas) as painter:
            painter.setCompositionMode(QPainter.CompositionMode_Source)
            if i and self.frames[i - 1].dispose:
                painter.fillRect(self.frames[i - 1].rect, Qt.transparent)
            painter.drawImage(frame.rect.topLeft(), patch)
        return self.canvas, frame.delay

import tempfile
import time
import zlib
from contextlib import suppress
from pathlib import Path
from struct import Struct

import lz4.block
from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QImage, QImageReader, QPainter
from xxhash import xxh3_64_intdigest

from .webp_stream import WebPStream

LOOP_BUDGET = 14 * 1024 * 1024
UNCOMPRESSED_LOOP_BUDGET = 8 * 1024 * 1024
COMPANION_LOOP_BUDGET = 8 * 1024 * 1024
ROTATION_FILE_LIMIT = 192 * 1024 * 1024
AMBIENT_LIMIT = 64 * 1024 * 1024
# Offset, length, frame delay, checksum, dimensions, source mtime and file length.
# One 40-byte record per frame, including numbered sequences. Bound tiny images too.
FRAME_RECORD = Struct("<IIdQHHQI")
MAX_CACHE_FRAMES = 8192
MAX_CACHE_CLIPS = 512


class RotationCache:
    """Bounded, delete-on-close LZ4 store keyed by clip, pixel size and stride."""

    def __init__(self):
        self.file = None
        self._io = None
        self._pos = -1
        self._scratch = bytearray()
        self._indexes = {}
        self.offsets = {}
        self.filled = {}
        self._ready = set()
        self.size = 0
        self.full = False
        self.hits = 0
        self.ambient = False
        self.ambient_bytes = 0
        self.entries = 0

    def close(self):
        if self.file is not None:
            with suppress(OSError):
                self.file.close()
        self.file = None
        self._io = None
        self._pos = -1
        self._scratch = bytearray()
        self._indexes.clear()
        self.offsets.clear()
        self.filled.clear()
        self._ready.clear()
        self.entries = 0
        self.size = 0
        self.ambient_bytes = 0
        self.full = True

    def open_stream(self, path, stat):
        # Only retain validated frame descriptors, never open files or canvases.
        # Stream cursor and composition state must be private to each playback.
        key = path, stat.st_mtime_ns, stat.st_size
        cached = self._indexes.pop(key, None)
        if cached is not None:
            self._indexes[key] = cached
            return WebPStream(path, *cached)
        stream = WebPStream.open(path)
        if stream is not None and not self.full:
            if len(self._indexes) >= 4:
                del self._indexes[next(iter(self._indexes))]
            self._indexes[key] = stream.size, tuple(stream.frames)
        return stream

    def append(self, key, index, frame, delay, *, stamp=None):
        positions = self.offsets.get(key, b"")
        pos = index * FRAME_RECORD.size
        # A DPI switch may join a clip halfway through. Reserve the gaps
        # against the metadata budget; a partial loop must never read as ready.
        growth = max(0, index + 1 - len(positions) // FRAME_RECORD.size)
        if self.full or index < 0 or self.entries + growth > MAX_CACHE_FRAMES:
            return
        present = not growth and FRAME_RECORD.unpack_from(positions, pos)[1] != 0
        if present and stamp is None:
            return
        if not positions and len(self.offsets) >= MAX_CACHE_CLIPS:
            return
        if self.ambient and self.ambient_bytes >= AMBIENT_LIMIT:
            return
        image = (
            frame
            if frame.format() == QImage.Format_ARGB32_Premultiplied
            else frame.convertToFormat(QImage.Format_ARGB32_Premultiplied)
        )
        # Fast mode produces fewer short matches, reducing work on every replay.
        # Keep ambient clips dense to avoid exhausting their shared quota.
        pixels = image.constBits()
        if self.ambient:
            data = lz4.block.compress(pixels, store_size=False)
        else:
            data = lz4.block.compress(pixels, mode="fast", acceleration=64, store_size=False)
        if self.ambient and self.ambient_bytes + len(data) > AMBIENT_LIMIT:
            self.ambient_bytes = AMBIENT_LIMIT
            return
        if self.size + len(data) > ROTATION_FILE_LIMIT:
            self.full = True
            return
        try:
            if self.file is None:
                # Unwrap _TemporaryFileWrapper so hot sequential frame reads avoid
                # wrapper overhead and redundant seeks.
                # Buffer adjacent LZ4 records together. BufferedRandom keeps writes
                # and seeks coherent, without retaining another decoded frame.
                self.file = tempfile.TemporaryFile(buffering=512 * 1024)  # noqa: SIM115
                self._io = getattr(self.file, "file", self.file)
                self._pos = 0
            io_file = self._io
            if self._pos != self.size:
                io_file.seek(self.size)
            io_file.write(data)
            record = FRAME_RECORD.pack(
                self.size,
                len(data),
                delay,
                xxh3_64_intdigest(data),
                image.width(),
                image.height(),
                *(stamp or (0, 0)),
            )
            slots = self.offsets.setdefault(key, bytearray())
            if growth:
                self._ready.discard((key, len(slots) // FRAME_RECORD.size))
                slots.extend(bytes(growth * FRAME_RECORD.size))
                self.entries += growth
            if not present:
                self.filled[key] = self.filled.get(key, 0) + 1
            slots[pos : pos + FRAME_RECORD.size] = record
            self.size += len(data)
            self._pos = self.size
            if self.ambient:
                self.ambient_bytes += len(data)
        except OSError:
            self.close()

    def ready(self, key, count):
        if (key, count) in self._ready:
            return True
        ok = (
            self.filled.get(key) == count and len(self.offsets.get(key, ())) == count * FRAME_RECORD.size
        )
        if ok:
            self._ready.add((key, count))
        return ok

    def has_frame(self, key, index):
        positions = self.offsets.get(key)
        pos = index * FRAME_RECORD.size
        return bool(positions and 0 <= pos < len(positions) and FRAME_RECORD.unpack_from(positions, pos)[1])

    def read(self, key, index, count=None, *, stamp=None):
        # Numbered images are independent. Animated WebP must have the entire
        # loop available before bypassing its shared decoder canvas.
        positions = self.offsets.get(key)
        pos = index * FRAME_RECORD.size
        if not positions or pos >= len(positions) or (count is not None and not self.ready(key, count)):
            return None
        offset, length, delay, checksum, w, h, modified, size = FRAME_RECORD.unpack_from(positions, pos)
        if not length or (stamp is not None and stamp != (modified, size)):
            return None
        try:
            io_file = self._io
            if self._pos != offset:
                io_file.seek(offset)
            # Reuse compressed input only. QImage owns a separate decompressed buffer.
            if length <= 256 * 1024:
                if length > len(self._scratch):
                    self._scratch = bytearray((length + 16383) & ~16383)
                block = memoryview(self._scratch)[:length]
                n = io_file.readinto(block)
            else:
                block = io_file.read(length)
                n = len(block)
            self._pos = offset + n
            if n != length or xxh3_64_intdigest(block) != checksum:
                raise ValueError("Corrupt rotation cache")
            data = lz4.block.decompress(block, uncompressed_size=w * h * 4, return_bytearray=True)
            if len(data) != w * h * 4:
                raise ValueError("Invalid frame size")
            self.hits += 1
            # PySide keeps the buffer alive until the last implicitly shared image is released.
            return QImage(data, w, h, w * 4, QImage.Format_ARGB32_Premultiplied), delay
        except (OSError, ValueError, lz4.block.LZ4BlockError):
            self.close()
            return None


class PackedLoop:
    """Lossless, byte-bounded cache for long loops. No filesystem writes."""

    def __init__(self, count, budget=LOOP_BUDGET):
        self.budget = budget
        self.count = count
        self.frames = []
        self.bytes = 0
        self.full = False

    def append(self, frame, delay):
        if self.full:
            return
        image = frame.convertToFormat(QImage.Format_ARGB32_Premultiplied)
        pixels = image.constBits()
        # Short loops replay many times. Use the disk cache's fast codec here
        # too, retaining dense compression for frames over their budget share.
        data = lz4.block.compress(pixels, store_size=False)
        dense = len(data) * self.count > self.budget
        if dense:
            data = zlib.compress(pixels, 1)
        self.bytes += len(data)
        if self.bytes > self.budget:
            self.clear()
            self.full = True
            return
        self.frames.append((data, image.width(), image.height(), delay, dense))

    def clear(self):
        self.frames.clear()
        self.bytes = 0

    @property
    def ready(self):
        return len(self.frames) == self.count

    def read(self, index):
        data, w, h, delay, dense = self.frames[index]
        if dense:
            raw = bytearray(zlib.decompress(data))
        else:
            raw = lz4.block.decompress(data, uncompressed_size=w * h * 4, return_bytearray=True)
        if len(raw) != w * h * 4:
            raise ValueError("Invalid packed frame size")
        return QImage(raw, w, h, w * 4, QImage.Format_ARGB32_Premultiplied), delay


class FrameCache:
    """Stream images; cache bounded display-resolution loops so large WebP readers close early."""

    def __init__(
        self,
        path,
        verify=False,
        *,
        local_animation=False,
        display_size=None,
        work_loop=False,
        cache_loop=True,
        idle_fps=False,
        secondary_idle=False,
        hot_companion=False,
        rotation_cache=None,
        large_loop_cache=None,
    ):
        self.path = Path(path)
        self.reader = None
        self.loop = None
        stat = self.path.stat()
        file_bytes = stat.st_size
        limit = 80 if local_animation else 32
        if file_bytes > limit * 1024 * 1024:
            raise ValueError(f"文件超过 {limit} MB")
        self.packed = None
        self.stream = None
        if local_animation and file_bytes >= 768 * 1024:
            store = rotation_cache or large_loop_cache
            self.stream = store.open_stream(self.path, stat) if store else WebPStream.open(self.path)
        self.reset()
        self.kind = "webp" if self.stream else bytes(self.reader.format()).decode().lower()
        if self.kind not in ("png", "gif", "webp"):
            self.close()
            raise ValueError("请使用 PNG、GIF 或 WebP 文件")
        size = self.stream.size if self.stream else self.reader.size()
        pixels = size.width() * size.height()
        if size.isEmpty() or max(size.width(), size.height()) > 8192 or pixels > 16777216:
            self.close()
            raise ValueError("图片尺寸无效或超过 1600 万像素")
        self.raw_count = len(self.stream.frames) if self.stream else max(1, self.reader.imageCount())
        if self.raw_count > 600 or self.raw_count * pixels > 160_000_000:
            self.close()
            raise ValueError("动画解码量过大，请先降低分辨率或帧数")
        self.stride = 1
        if (idle_fps or secondary_idle) and self.raw_count >= 12:
            probe_delay = self.stream.frames[0].delay if self.stream else self.reader.nextImageDelay()
            if secondary_idle and 0 < probe_delay <= 100:
                self.stride = max(1, round(1000 / (6 * max(33, probe_delay))))
            elif 0 < probe_delay <= 55:
                self.stride = 2
        self.count = (self.raw_count + self.stride - 1) // self.stride
        self.source_size = size
        self.size = size.boundedTo(QSize(512, 512))
        if display_size and not display_size.isEmpty():
            self.size = self.size.boundedTo(display_size)
        self.size = size.scaled(self.size, Qt.AspectRatioMode.KeepAspectRatio)
        self.rotation_key = (self.path, stat.st_mtime_ns, file_bytes, self.size.toTuple(), self.stride)
        frame_bytes = self.count * self.size.width() * self.size.height() * 4
        if rotation_cache is None and frame_bytes > UNCOMPRESSED_LOOP_BUDGET and not work_loop:
            rotation_cache = large_loop_cache
        self.rotation_cache = rotation_cache
        # Retain only a small, recurring built-in companion loop. Populate from
        # the second pass so startup, one-off clips and large imports stay cold.
        self._hot_companion = hot_companion and cache_loop and self.count > 1
        self._promote = bool(self._hot_companion and rotation_cache and frame_bytes <= COMPANION_LOOP_BUDGET)
        self._streamed = self.stream is not None
        if rotation_cache is None and cache_loop and display_size and self.count > 1:
            # Even a small display can have a very long imported clip. Never
            # allocate a full-budget loop alongside the previous work clip.
            if work_loop:
                self.packed = PackedLoop(self.count, LOOP_BUDGET // 2)
            elif frame_bytes <= UNCOMPRESSED_LOOP_BUDGET:
                self.loop = []
            elif local_animation:
                self.packed = PackedLoop(self.count)
            elif frame_bytes <= LOOP_BUDGET:
                self.loop = []
        self.advance()
        if verify:
            for _ in range(self.count - 1):
                self.advance()

    def retarget(self, display_size, storage):
        """Render the *same* frame at a new DPR, without restarting its clock."""
        stat = self.path.stat()
        if (stat.st_mtime_ns, stat.st_size) != self.rotation_key[1:3]:
            raise ValueError("动作文件已变化，请重新加载")
        bounds = display_size.boundedTo(QSize(512, 512)).boundedTo(self.source_size)
        size = self.source_size.scaled(bounds, Qt.KeepAspectRatio)
        if size == self.size and (self.rotation_cache is None or self.rotation_cache is storage):
            return
        index = self.index - 1
        self.close()
        self.size = size
        self.rotation_cache = storage
        self._promote = self._hot_companion and self.count * size.width() * size.height() * 4 <= COMPANION_LOOP_BUDGET
        self.rotation_key = (*self.rotation_key[:3], size.toTuple(), self.stride)
        if storage.ready(self.rotation_key, self.count):
            self.index = index
            self.advance()
            return
        if self._streamed:
            self.stream = storage.open_stream(self.path, stat)
            if not self.stream or len(self.stream.frames) != self.raw_count:
                raise ValueError("动画帧索引已变化")
        self.reset()
        raw = index * self.stride
        if self.stream:
            self.stream.restore_before(raw)
        else:
            # Qt's sequential decoder needs its original canvas for blended frames.
            for _ in range(raw):
                if self.reader.read().isNull():
                    raise ValueError("无法恢复动画帧")
        self._raw_index = raw
        self.index = index
        self.advance()

    def _drop_decoders(self):
        if self.stream is not None:
            close = getattr(self.stream, "close", None)
            if close is not None:
                close()
            self.stream = None
        self.reader = None

    def close(self):
        self._promote = False
        self._drop_decoders()
        if self.packed:
            self.packed.clear()
            self.packed = None
        if self.loop is not None:
            self.loop.clear()
            self.loop = None

    def reset(self):
        if self.stream:
            self.stream.canvas.fill(Qt.transparent)
            self.index = 0
            self._raw_index = 0
            return
        self.reader = QImageReader(str(self.path))
        self.reader.setDecideFormatFromContent(True)
        self.index = 0
        self._raw_index = 0

    def prefetch(self):
        if self.stream and self._raw_index < self.raw_count:
            self.stream.prefetch(self._raw_index)

    def advance(self):
        if self.rotation_cache is not None:
            index = self.index % self.count
            cached = self.rotation_cache.read(self.rotation_key, index, self.count)
            if cached is not None:
                self.frame, self.delay = cached
                if self._promote:
                    if index == 0:
                        self.loop = []
                    if self.loop is not None and index == len(self.loop):
                        self.loop.append(cached)
                        if len(self.loop) == self.count:
                            self.rotation_cache = None
                            self._promote = False
                    else:
                        self.loop = None
                if self.stream is not None or self.reader is not None:
                    self._drop_decoders()
                self.index = index + 1
                self.due = time.perf_counter() + self.delay
                return
            if self._promote:
                self.loop = None
            if self.reader is None and self.stream is None:
                # Recover from a closed or damaged cache without using a stale canvas.
                if self._streamed:
                    self.stream = WebPStream.open(self.path)
                self.reset()
        if self.packed and self.packed.ready:
            self.index %= self.count
            self.frame, self.delay = self.packed.read(self.index)
            self.index += 1
            self.due = time.perf_counter() + self.delay
            return
        if self.loop and len(self.loop) == self.count:
            self.index %= self.count
            self.frame, self.delay = self.loop[self.index]
            self.index += 1
            self.due = time.perf_counter() + self.delay
            return
        if self._raw_index >= self.raw_count:
            self.reset()
        if self.stream:
            img, delay = self.stream.read(self._raw_index)
            # Skipping frames may clear or repaint the stream's shared canvas before scaling.
            if self.stride > 1 or img.size() == self.size:
                img = img.copy()
        else:
            if self.kind != "webp":
                self.reader.setScaledSize(self.size)
            img = self.reader.read()
            delay = self.reader.nextImageDelay()
        if img.isNull():
            self.close()
            raise ValueError("图像数据损坏或解码失败")
        self._raw_index += 1
        total_ms = max(33, delay)
        for _ in range(self.stride - 1):
            if self._raw_index >= self.raw_count:
                break
            if self.stream:
                prev_f = self.stream.frames[self._raw_index - 1]
                cur_f = self.stream.frames[self._raw_index]
                following = self._raw_index + 1
                # WebPStream accepts only no-blend rectangles. A skipped patch
                # fully overwritten by its successor doesn't need decoding.
                if (
                    cur_f.dispose
                    or following == self.raw_count
                    or self.stream.frames[following].rect.contains(cur_f.rect)
                ):
                    if prev_f.dispose:
                        canvas = self.stream.canvas
                        rect = getattr(prev_f, "rect", canvas.rect())
                        if rect == canvas.rect():
                            canvas.fill(Qt.transparent)
                        else:
                            with QPainter(canvas) as painter:
                                painter.setCompositionMode(QPainter.CompositionMode_Source)
                                painter.fillRect(rect, Qt.transparent)
                    skip_delay = cur_f.delay
                else:
                    _, skip_delay = self.stream.read(self._raw_index)
                total_ms += max(33, skip_delay)
            else:
                if self.kind != "webp":
                    self.reader.setScaledSize(self.size)
                _ = self.reader.read()
                total_ms += max(33, self.reader.nextImageDelay())
            self._raw_index += 1
        self.frame = (
            img
            if img.size() == self.size
            else img.scaled(
                self.size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
            )
        )
        self.index += 1
        self.delay = total_ms / 1000
        if self.rotation_cache is not None:
            self.rotation_cache.append(self.rotation_key, self.index - 1, self.frame, self.delay)
            if self.rotation_cache.ready(self.rotation_key, self.count):
                self._drop_decoders()
        if self.packed:
            self.packed.append(self.frame, self.delay)
            if self.packed.ready:
                self._drop_decoders()
        if self.loop is not None:
            self.loop.append((self.frame, self.delay))
            if len(self.loop) == self.count:
                self._drop_decoders()
        self.due = time.perf_counter() + self.delay
        if self.count == 1:
            self._drop_decoders()

    def current(self):
        if self.count > 1 and time.perf_counter() >= self.due:
            try:
                self.advance()
            except (OSError, ValueError):
                self.count = 1
                self.reader = None
        return self.frame

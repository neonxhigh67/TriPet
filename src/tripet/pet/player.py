"""Playback of local, unmodified WebP animations and numbered WebP sequences."""

import random
import time
import weakref

from PySide6.QtCore import QIODevice, QSize, Qt
from PySide6.QtGui import QImageReader

from .frame_cache import FrameCache, PackedLoop, RotationCache
from .local_packs import Pack
from .prefetch import Pending


def still(path, display_size=None):
    # Use Qt's native QFile, not a Python virtual device. An image plugin
    # can hold its factory mutex during reads, including calls back into Python.
    reader = QImageReader(str(path), b"webp")
    source = reader.device()
    if not source.open(QIODevice.ReadOnly):
        raise OSError("无法打开 WebP 帧")
    if source.size() > 80 * 1024 * 1024:
        raise ValueError("WebP 文件过大")
    reader.setAutoDetectImageFormat(False)
    size = reader.size()
    if size.isEmpty() or max(size.width(), size.height()) > 2048:
        raise ValueError("无效的 WebP 帧")
    bounds = QSize(512, 512)
    if display_size and not display_size.isEmpty():
        bounds = bounds.boundedTo(display_size)
    if size.width() > bounds.width() or size.height() > bounds.height():
        reader.setScaledSize(size.scaled(bounds, Qt.KeepAspectRatio))
    img = reader.read()
    if img.isNull():
        raise ValueError("无法读取透明帧")
    return img


def preview(source):
    if not isinstance(source, Pack):
        return FrameCache(source).frame
    if not source.idle.count:
        return FrameCache(source.idle.file(), local_animation=True, display_size=QSize(148, 148)).frame
    img = still(source.idle.file())
    if source.idle.count and img.width() > img.height():
        # Center the square preview only. Animation always uses the entire canvas.
        return img.copy((img.width() - img.height()) // 2, 0, img.height(), img.height())
    return img


def _next_still(path, size):
    stat = path.stat()
    return (stat.st_mtime_ns & 0xFFFFFFFFFFFFFFFF, stat.st_size), still(path, size)


class Sequence:
    def __init__(self, clip, display_size=None, *, stride=1, storage=None, cache_loop=True):
        self.display_size = display_size
        self.clip = clip
        self.stride = max(1, int(stride)) if clip.count >= 12 else 1
        self.count = (clip.count + self.stride - 1) // self.stride
        self.packed = PackedLoop(self.count)
        self._paths = {}
        self.pending = None
        self.storage = storage
        self.storage_key = (
            (clip.path, self.stride, display_size.toTuple()) if storage is not None else None
        )
        self.cache_loop = cache_loop
        self.index = 0
        self.advance()

    def retarget(self, display_size, storage):
        self.pending = None
        self.packed.clear()
        self.storage = storage
        self.display_size = display_size
        self.storage_key = (self.clip.path, self.stride, display_size.toTuple())
        self.index -= 1
        self.advance()

    def close(self):
        self.packed.clear()
        self._paths.clear()
        self.pending = None

    def _path(self, index):
        path = self._paths.get(index)
        if path is None:
            path = self._paths[index] = self.clip.file(index * self.stride)
        return path

    def prefetch(self):
        if self.index >= self.count or self.packed.ready or self.pending is not None:
            return
        if self.storage and self.storage.has_frame(self.storage_key, self.index):
            return
        self.pending = Pending(self.index, _next_still, self._path(self.index), self.display_size)

    def advance(self):
        self.index %= self.count
        pending, self.pending = self.pending, None
        ready = pending.result if pending and self.index == pending.key else None
        remaining = self.clip.count - self.index * self.stride
        self.delay = min(self.stride, remaining) / min(30, self.clip.fps)
        if self.storage is not None:
            path = self._path(self.index)
            stat = path.stat()
            stamp = stat.st_mtime_ns & 0xFFFFFFFFFFFFFFFF, stat.st_size
            cached = self.storage.read(self.storage_key, self.index, stamp=stamp)
            if cached is None:
                self.frame = ready[1] if ready and ready[0] == stamp else still(path, self.display_size)
                self.storage.append(self.storage_key, self.index, self.frame, self.delay, stamp=stamp)
            else:
                self.frame, _ = cached
        elif self.packed.ready:
            self.frame, _ = self.packed.read(self.index)
        else:
            path = self._path(self.index)
            if ready:
                stat = path.stat()
                if (stat.st_mtime_ns & 0xFFFFFFFFFFFFFFFF, stat.st_size) != ready[0]:
                    ready = None
            self.frame = ready[1] if ready else still(path, self.display_size)
            if self.cache_loop:
                self.packed.append(self.frame, self.delay)
        self.index += 1
        self.due = time.perf_counter() + self.delay


BLEND_SECONDS = 0.10
WORK_MODES = frozenset(
    {"thinking", "working", "editing", "replying", "reading", "searching", "delegating", "compacting"}
)
ROTATE_MODES = frozenset(
    {"random", "music", "thinking", "working", "editing", "replying", "touch", "sleep"}
)


class IdleTurns:
    """Stagger optional flourishes when two throttled companions share a desktop."""

    def __init__(self):
        self.players = weakref.WeakSet()
        self.next_start = 0.0
        self.last = None

    def attach(self, player):
        self.players.add(player)
        player.idle_turns = self

    def reserve(self, player, now):
        # Return a retry deadline without stopping the player's normal idle loop.
        if not any(
            peer is not player and peer.secondary and peer.mode == "idle"
            and not peer.manual and not peer.rotation and peer.pack.choices("random")
            for peer in self.players
        ):
            self.next_start = 0.0
            self.last = None
            return None
        # Give the other player first choice even if the previous winner's
        # timer fires first. No queue or extra timers survive a role change.
        earliest = self.next_start + (2.0 if self.last and self.last() is player else 0.0)
        if now < earliest:
            return earliest
        self.last = weakref.ref(player)
        self.next_start = now + random.uniform(32, 40)
        return None


class Player:
    def __init__(self, pack, display_size=None, *, secondary=False):
        self.pack = pack
        self.display_size = display_size
        self.secondary = bool(secondary)
        self.bridges = []
        self.transition = None
        self.cache = None
        self._warm = None
        self._idle_cache = None
        self._target = display_size
        self._dpi_sizes = set()
        self.mode = "idle"
        self.manual = False
        self.key = None
        self.bad = set()
        self.last_random = None
        self.last_by_mode = {}
        self.rotation = ()
        self.rotation_cache = None
        self.loop_store = RotationCache()
        self._ambient_seen = set()
        self.categories = {}
        self.cursor = 0
        self.prev_frame = None
        self.blend_until = 0.0
        self.idle_turns = None
        self.next_random = time.perf_counter() + random.uniform(10, 20)
        self.start("idle")

    def configure(self, arrangement):
        self.categories = dict(arrangement.categories)
        keys = tuple(arrangement.keys) if arrangement.enabled else ()
        if self.rotation != keys:
            self.clear_rotation_cache()
            self.rotation = keys
            self.cursor = 0
            if self.mode == "idle" and not self.manual:
                self.mode = "changed"

    def next_idle(self):
        for _ in self.rotation:
            key = self.rotation[self.cursor]
            self.cursor = (self.cursor + 1) % len(self.rotation)
            if key in self.pack.clips and key not in self.bad and (key == self.key or self.switch(key)):
                return key
        if self.key != "idle":
            self.switch("idle")
        return "idle"

    def change_dpi(self, target):
        """Keep two pixel sizes in one bounded store and preserve playback phase."""
        if not self.display_size or self.display_size == target or target.isEmpty():
            return
        self._dpi_sizes.add(self.display_size.toTuple())
        if target.toTuple() not in self._dpi_sizes and len(self._dpi_sizes) >= 2:
            self.clear_rotation_cache()
        self._dpi_sizes.add(target.toTuple())
        self.display_size = self._target = target
        self.drop_warm()
        self.drop_idle_cache()
        self.cache.retarget(target, self.loop_store)
        if self.transition is not None:
            self.transition.retarget(target, self.loop_store)

    def clear_rotation_cache(self):
        self._dpi_sizes.clear()
        self.loop_store.close()
        self.loop_store = RotationCache()
        self.rotation_cache = None
        self._ambient_seen.clear()

    def close(self):
        if self.idle_turns is not None:
            self.idle_turns.players.discard(self)
            self.idle_turns = None
        self.clear_rotation_cache()
        self.drop_warm()
        self.drop_idle_cache()
        if self.transition is not None:
            self.transition.close()
            self.transition = None
        if self.cache is not None:
            self.cache.close()
            self.cache = None
        self.bridges = []
        self.prev_frame = None
        self.blend_until = 0.0

    def drop_warm(self):
        if self._warm is not None:
            self._warm.close()
            self._warm = None

    def drop_idle_cache(self):
        if self._idle_cache is not None:
            self._idle_cache.close()
            self._idle_cache = None

    @property
    def warm_bytes(self):
        total = self._warm.packed.bytes if self._warm is not None else 0
        if self._idle_cache is not None and self._idle_cache.loop:
            total += sum(image.sizeInBytes() for image, _ in self._idle_cache.loop)
        return total

    def start(self, key):
        old_frame = self.frame if self.cache is not None and self.key and self.key != key else None
        clip = self.pack.clips[key]
        previous = self.pack.clips.get(self.key)
        self.bridges = []
        if self.transition is not None:
            self.transition.close()
            self.transition = None
        if self.key != key:
            if previous and previous.leave and key not in ("drag", "landing"):
                self.bridges.append(previous.leave)
            if clip.enter:
                self.bridges.append(clip.enter)
        # A task often alternates between these two clips. Keep only the
        # other completed loop, bounded to half the budget, at the current DPI.
        rotating = self.mode == "idle" and len(self.rotation) > 1 and key in self.rotation
        pair = ("thinking", "working")
        work = (
            not self.secondary
            and self.pack.schema == "tripet.pack.v1"
            and not rotating
            and key in pair
            and self.display_size
            and not self.display_size.isEmpty()
            and self.display_size.height() <= 200
            and not clip.count
        )
        same_size = self._target == self.display_size
        if not same_size:
            self.clear_rotation_cache()
        self._target = self.display_size
        if not work or not same_size:
            self.drop_warm()
        if work or not same_size:
            self.drop_idle_cache()
        reuse = None
        if self._warm is not None and self._warm.path == clip.path:
            reuse, self._warm = self._warm, None
        elif (
            key == "idle"
            and not rotating
            and self.mode != "manual"
            and same_size
            and self._idle_cache is not None
            and self._idle_cache.path == clip.path
        ):
            reuse, self._idle_cache = self._idle_cache, None
        if self.cache is not None:
            if (
                work
                and same_size
                and self.key in pair
                and self.key != key
                and isinstance(self.cache, FrameCache)
                and self.cache.packed
                and self.cache.packed.ready
            ):
                self.drop_warm()
                self._warm = self.cache
            elif (
                not work
                and not rotating
                and self.mode != "manual"
                and same_size
                and self.key == "idle"
                and not self.secondary
                and key != "idle"
                and isinstance(self.cache, FrameCache)
                and self.cache.loop
                and len(self.cache.loop) == self.cache.count
            ):
                self.drop_idle_cache()
                self._idle_cache = self.cache
            else:
                self.cache.close()
            self.cache = None
        random_choices = self.pack.choices("random")
        ambient = self.mode == "idle" and key in random_choices
        idle_fps = rotating or ((key in ("idle", "sleep") or ambient) and self.mode != "manual")
        # Match the secondary timer's 6 Hz cadence without stretching a
        # 24 fps random action to four times its intended duration.
        slow = (
            self.secondary
            and self.mode in ("idle", "sleep")
            and (idle_fps or key in self.pack.choices("sleep"))
        )
        # Random idle clips recur over a long session. Limit their share of
        # the same temporary file so work clips still have room.
        # A pack can map sleep to several named clips rather than a literal "sleep" key.
        recurring = (
            rotating
            or key in ("idle", "sleep")
            or self.mode in WORK_MODES
            or self.mode in ("music", "sleep")
        )
        # Use 2-hit admission for large random idle pools so cold one-off clips
        # do not pay LZ4 compression + temp writes on their first play.
        ambient_only = ambient and not recurring and not work
        admit_ambient = ambient_only and (len(random_choices) <= 4 or key in self._ambient_seen)
        if ambient_only and len(self._ambient_seen) < 512:
            self._ambient_seen.add(key)
        # On smaller displays "thinking" may also be a random clip. Keep the
        # dedicated in-memory thinking/working pair on its existing path.
        self.loop_store.ambient = admit_ambient
        storage = (
            self.loop_store if (recurring or admit_ambient) and self.display_size else None
        )
        if rotating:
            self.rotation_cache = self.loop_store
        if reuse:
            reuse.index = 0
            reuse.advance()
            self.cache = reuse
        elif clip.count:
            seq_stride = 2 if idle_fps and clip.fps >= 18 else 1
            if slow:
                seq_stride = max(1, round(min(30, clip.fps) / 6))
            self.cache = Sequence(
                clip, self.display_size, stride=seq_stride, storage=storage, cache_loop=recurring
            )
        else:
            self.cache = FrameCache(
                clip.path,
                local_animation=True,
                display_size=self.display_size,
                work_loop=work,
                cache_loop=recurring or work,
                idle_fps=idle_fps,
                secondary_idle=slow,
                hot_companion=(
                    slow and key in ("idle", "sleep") and not rotating and self.pack.origin == "bundled"
                ),
                rotation_cache=storage if rotating or self.secondary or ambient else None,
                large_loop_cache=storage,
            )
        self.key = key
        self.next_bridge()
        if old_frame is not None and not old_frame.isNull():
            self.prev_frame = old_frame
            self.blend_until = time.perf_counter() + BLEND_SECONDS
        else:
            self.prev_frame = None
            self.blend_until = 0.0

    def blend_alpha(self):
        if self.prev_frame is None:
            return 1.0
        left = self.blend_until - time.perf_counter()
        if left <= 0:
            self.prev_frame = None
            return 1.0
        u = 1.0 - left / BLEND_SECONDS
        return u * u * (3.0 - 2.0 * u)

    @property
    def frame(self):
        return (self.transition or self.cache).frame

    def next_bridge(self):
        if self.transition is not None:
            self.transition.close()
            self.transition = None
        while self.bridges:
            try:
                candidate = FrameCache(
                    self.bridges.pop(0),
                    local_animation=True,
                    display_size=self.display_size,
                    cache_loop=False,
                )
                if candidate.count <= 30:
                    self.transition = candidate
                    self.due = candidate.due
                    return
                candidate.close()
            except (ValueError, OSError):
                continue
        self.due = (
            time.perf_counter() + self.cache.delay
            if isinstance(self.cache, FrameCache)
            else self.cache.due
        )

    def switch(self, key):
        try:
            self.start(key)
            return True
        except (ValueError, OSError):
            self.bad.add(key)
            self.manual = False
            if key != "idle":
                self.start("idle")
            else:
                raise
            return False

    def play(self, key):
        if key not in self.pack.clips:
            return False
        self.mode = "manual"
        self.manual = self.switch(key)
        return self.manual

    def select(self, mode):
        choices = [k for k in self.pack.choices(mode) if k not in self.bad]
        if mode in ROTATE_MODES and len(choices) > 1:
            last = self.last_random if mode == "random" else self.last_by_mode.get(mode)
            if last in choices:
                choices = [k for k in choices if k != last]
        picked = random.choice(choices) if choices else "idle"
        if picked != "idle":
            if mode == "random":
                self.last_random = picked
            elif mode in ROTATE_MODES:
                self.last_by_mode[mode] = picked
        return picked

    def tick(self, mode):
        """Advance playback if due. Return True when the displayed frame changed or is blending."""
        now = time.perf_counter()
        blending = self.prev_frame is not None
        interrupt = self.mode == "idle" and self.rotation and mode != "idle"
        if (mode == "drag" and self.mode != "drag") or interrupt:
            self.manual = False
            if self.transition:
                self.transition.close()
                self.transition = None
                self.bridges.clear()
        elif self.transition:
            if now >= self.due:
                if self.transition.index == self.transition.count:
                    self.next_bridge()
                else:
                    try:
                        self.transition.advance()
                        self.due = max(self.due + self.transition.delay, now)
                    except (OSError, ValueError):
                        self.next_bridge()
                return True
            return blending
        if self.mode in WORK_MODES and mode in WORK_MODES and self.cache.index < self.cache.count:
            mode = self.mode
        if not self.manual and self.mode != mode:
            self.mode = mode
            if mode == "idle" and self.rotation:
                self.next_idle()
                return True
            key = self.select(mode)
            if key != self.key:
                self.switch(key)
                return True
            return blending
        if (
            not self.rotation
            and not self.manual
            and mode == "idle"
            and self.key == "idle"
            and now >= self.next_random
        ):
            retry = None
            if self.secondary and self.idle_turns and self.pack.choices("random"):
                retry = self.idle_turns.reserve(self, now)
            if retry is None:
                self.next_random = now + random.uniform(18, 36)
                picked = self.select("random")
                if picked != "idle":
                    self.switch(picked)
                    return True
            else:
                self.next_random = retry
        if now < self.due:
            return blending
        if self.cache.index == self.cache.count:
            self.manual = False
            self.mode = mode
            if mode == "idle" and self.rotation:
                previous = self.cache
                self.next_idle()
                if self.cache is not previous:
                    return True
                key = self.key
            else:
                key = self.select(mode)
            if key != self.key:
                self.switch(key)
                return True
        try:
            self.cache.advance()
            # Do not let file read time stretch a 24 fps clip.
            delay = self.cache.delay
            self.due = max(self.due + delay, now)
        except (OSError, ValueError):
            self.bad.add(self.key)
            self.manual = False
            self.start("idle")
        return True


def balance_clip(snapshot, limits):
    if not snapshot or not snapshot.balances:
        return None
    b = snapshot.balances[0]
    amount = float(b.total)
    low, critical = limits[b.currency]
    if amount <= 0 or not snapshot.available:
        return "余额-分文不剩"
    if amount <= critical:
        return "余额-袋空如洗"
    if amount <= low:
        return "余额-数金皱眉"
    if low and amount >= 10 * low:
        return "余额-钱袋满溢"
    if low and amount >= 3 * low:
        return "余额-金袋叮当"
    return "余额-钱袋如常"

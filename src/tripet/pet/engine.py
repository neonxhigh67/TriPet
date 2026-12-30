import time
from math import ceil, sin

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QFont, QImage, QPainter
from PySide6.QtWidgets import QWidget

from .character import BUILTINS, STARCAT, cat_poses
from .frame_cache import FrameCache
from .local_packs import Pack
from .player import Player
from .state_machine import State

_RESIZE_EVENTS = (QEvent.Type.Resize, QEvent.Type.DevicePixelRatioChange)


class Sprite(QWidget):
    moved = Signal(object)
    dropped = Signal()
    touched = Signal()
    double_clicked = Signal()
    failed = Signal()
    frame_changed = Signal()

    def __init__(self, parent, *, idle_throttle=False):
        super().__init__(parent)
        self.state = State()
        self.idle_throttle = bool(idle_throttle)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self._coarse = False
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self.tick)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setToolTip("轻点摸头 · 双击聊天 · 拖动移动 · 右键换宠")
        self.press = None
        self._double_click_guard = False
        self._cache = None
        self.player = None
        self.poses = {}
        self.paint_count = 0
        self._source = None
        self._force_paint = True
        self._resize = QTimer(self)
        self._resize.setSingleShot(True)
        self._resize.timeout.connect(self._apply_size)
        self._logical_size = self.size()
        self._paint_key = self._paint_area = None
        self._blit_loop = None
        self._blits = {}

    def target(self):
        ratio = self.devicePixelRatioF()
        return QSize(round(self.width() * ratio), round((self.height() - 8) * ratio))

    def release(self):
        """Explicitly release decoded frame caches and WebP readers before switching media."""
        self.timer.stop()
        self._resize.stop()
        if self.player is not None:
            self.player.close()
            self.player = None
        if self._cache is not None:
            self._cache.close()
            self._cache = None
        self.poses = {}
        self._source = None
        self._own_band = False
        self.setAttribute(Qt.WA_OpaquePaintEvent, False)
        self._paint_key = self._paint_area = None
        self._blit_loop = None
        self._blits.clear()

    def event(self, e):
        if e.type() in _RESIZE_EVENTS and self.player is not None:
            self._paint_key = None
            # A monitor move can deliver multiple resize/DPR events in one turn.
            self._resize.start(0)
        return super().event(e)

    def _apply_size(self):
        target = self.target()
        if not self.player or target.isEmpty():
            return
        dpi_only = self._logical_size == self.size()
        self._logical_size = self.size()
        if self.player.display_size == target:
            return
        try:
            if dpi_only:
                self.player.change_dpi(target)
            else:
                self.player.display_size = target
                self.player.switch(self.player.key)
            self._force_paint = True
            self.update()
        except (ValueError, OSError):
            self.failed.emit()

    def load(self, path):
        self._pause_start = None
        # Release previous decoder/loop BEFORE loading the new pack to avoid 2x peak working set.
        self.release()
        self._logical_size = self.size()
        player = (
            Player(path, self.target(), secondary=self.idle_throttle) if isinstance(path, Pack) else None
        )
        cache = player.cache if player else FrameCache(path)
        self.player = player
        # On a transparent pet window the sprite owns a separate band below
        # the capsule. It can replace all RGBA pixels itself without first
        # asking Qt to repaint the parent through every translucent frame.
        parent = self.parentWidget()
        self._own_band = bool(player and parent and parent.testAttribute(Qt.WA_TranslucentBackground))
        self.setAttribute(Qt.WA_OpaquePaintEvent, self._own_band)
        self._cache = None if player else cache
        self._source = path
        self.poses = cat_poses(cache.frame) if path == BUILTINS[STARCAT] else {}
        self.state.flash("idle" if player or self.poses else "happy", 1.3)
        self._force_paint = True
        self.tick()

    @property
    def cache(self):
        return self.player.cache if self.player else self._cache

    def cache_bytes(self):
        """Retained loop frames only, excluding decoder and Qt window backing stores."""
        total = sum(f.sizeInBytes() for f in self._blits.values())
        total += self.player.warm_bytes if self.player else 0
        for cache in (self.cache, self.player.transition if self.player else None):
            if cache is not None:
                if cache.packed:
                    total += cache.packed.bytes
                elif getattr(cache, "loop", None):
                    total += sum(image.sizeInBytes() for image, _ in cache.loop)
        return total

    def play(self, key):
        if key in self.poses:
            self.state.flash(key, 6)
            self._force_paint = True
            self.tick()
            return
        if not self.player:
            return
        try:
            self.player.play(key)
            self._force_paint = True
            self.tick()
        except (OSError, ValueError):
            self.failed.emit()

    @Slot()
    def tick(self):
        if not self.isVisible():
            self.timer.stop()
            return
        if self.player:
            player = self.player
            mode = self.state.pack_mode()
            try:
                changed = player.tick(mode)
            except (ValueError, OSError):
                self.timer.stop()
                self.failed.emit()
                return
            blending = player.prev_frame is not None
            idle_slow = self.idle_throttle and not blending and mode in ("idle", "sleep") and not (
                player.manual or self.state.drag
            )
            max_wait = 33 if blending else 200 if idle_slow else 100
            wait_ms = max(4, min(max_wait, ceil((player.due - time.perf_counter()) * 1000)))
            if idle_slow and (changed or self._force_paint):
                wait_ms = max(166, wait_ms)
            self._arm(wait_ms)
            if changed or self._force_paint:
                if self._force_paint:
                    self._paint_key = None
                self._force_paint = False
                cache = player.transition or player.cache
                cache.prefetch()
                self.frame_changed.emit()
                self._update_frame()
            return
        if self.cache is None:
            self.timer.stop()
            return
        act = self.state.action()
        if self.idle_throttle and act in ("idle", "sleep"):
            ms = 166
        else:
            ms = 83 if act in ("idle", "sleep") and self.cache.count == 1 else 33
        if not self.timer.isActive() or self.timer.interval() != ms:
            self._arm(ms)
        self.update()

    def _arm(self, ms):
        coarse = ms >= 60
        if coarse != self._coarse:
            self.timer.setTimerType(Qt.CoarseTimer if coarse else Qt.PreciseTimer)
            self._coarse = coarse
        self.timer.start(ms)

    @staticmethod
    def _pixel_rect(width, height, fw, fh, ratio, scale):
        if abs(fw - round(fw * scale * ratio)) <= 1 and abs(fh - round(fh * scale * ratio)) <= 1:
            return QRectF(round((width - fw * scale) / 2), height - round(fh * scale), fw / ratio, fh / ratio)
        return None

    def _update_frame(self):
        # The primary widget spans the wide quota card. Invalidating both
        # transparent side margins on every square animation frame is wasteful.
        f = self.player.frame
        if self._blit_loop is not None and self._blit_loop is not getattr(self.player.cache, "loop", None):
            self._blit_loop = None
            self._blits.clear()
        # Size/DPR events invalidate the target, so steady frames need only
        # check the decoded dimensions (clips can change aspect mid-animation).
        key = f.width(), f.height()
        if self.player.prev_frame is not None:
            self._paint_key = None
            self.update()
        elif self._paint_key != key:
            w, h, ratio = self.width(), self.height(), self.devicePixelRatioF()
            fw, fh = key
            scale = min(w / fw, (h - 8) / fh)
            self._pixel_target = self._pixel_rect(w, h, fw, fh, ratio, scale)
            self._ratio = ratio
            self._device_point = self._pixel_target.topLeft() * ratio if self._pixel_target else None
            self._paint_area = QRectF(
                (w - fw * scale) / 2, h - fh * scale, fw * scale, fh * scale
            ).toAlignedRect().adjusted(-2, -2, 2, 2)
            self._paint_key = key
            self.update()  # clear old bounds after a geometry or blend change
        else:
            self.update(self._paint_area)

    def showEvent(self, event):
        if self.cache:
            if self.player and self.player.rotation and self._pause_start is not None:
                self.player.due += time.perf_counter() - self._pause_start
            self._pause_start = None
            self._force_paint = True
            self.tick()

    def hideEvent(self, event):
        self._pause_start = time.perf_counter()
        self.timer.stop()

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.press = e.globalPosition().toPoint()
            self.origin = self.window().pos()

    def mouseMoveEvent(self, e):
        if self.press is None:
            return
        delta = e.globalPosition().toPoint() - self.press
        if delta.manhattanLength() > 4 or self.state.drag:
            self.state.drag = True
            self.moved.emit(self.origin + delta)

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._double_click_guard = True
            self.press = None
            self.state.drag = False
            self.double_clicked.emit()
            e.accept()
            return
        super().mouseDoubleClickEvent(e)

    def mouseReleaseEvent(self, e):
        if self._double_click_guard:
            self._double_click_guard = False
            self.press = None
            self.state.drag = False
            return
        if self.press is not None:
            if not self.state.drag:
                self.state.flash("touch")
                self.touched.emit()
                if self.player:
                    self.play(self.player.select("touch"))
            else:
                self.state.drag = False
                self.state.flash("idle", 0.3)
                if self.player and "landing" in self.player.pack.clips:
                    self.play("landing")
                self.dropped.emit()
            self.press = None
            self.state.drag = False

    def hit_opaque(self, x, y):
        if not self.cache:
            return False
        if self.player:
            f = self.player.frame
            if f.isNull() or f.width() <= 0 or f.height() <= 0:
                return False
            scale = min(self.width() / f.width(), (self.height() - 8) / f.height())
            w, h = f.width() * scale, f.height() * scale
            left, top = (self.width() - w) / 2, self.height() - h
        else:
            f = self.poses.get(self.state.action()) or self.cache.frame
            if f.isNull() or f.width() <= 0 or f.height() <= 0:
                return False
            scale = min((self.width() - 32) / f.width(), (self.height() - 28) / f.height())
            w, h = f.width() * scale, f.height() * scale
            left, top = (self.width() - w) / 2, self.height() - 9 - h
        if scale <= 0 or not (left <= x <= left + w and top <= y <= top + h):
            return False
        ix = int((x - left) / scale)
        iy = int((y - top) / scale)
        fw, fh = f.width(), f.height()
        for dy in (-2, 0, 2):
            for dx in (-2, 0, 2):
                px = max(0, min(fw - 1, ix + dx))
                py = max(0, min(fh - 1, iy + dy))
                if f.pixelColor(px, py).alpha() >= 24:
                    return True
        return False

    def _blit_image(self, frame):
        # Keep the original straight-alpha image for hit testing, previews and
        # transitions. Only the 1:1 backing-store copy is premultiplied.
        cache = self.player.cache
        loop = getattr(cache, "loop", None)
        if (not loop or self.player.transition or self.idle_throttle
                or self.player.pack.origin != "bundled" or self.player.mode not in ("working", "thinking")):
            return frame
        if loop is not self._blit_loop:
            self._blits.clear()
            if (frame.sizeInBytes() * cache.count > 3 * 1024**2
                    or frame.format() == QImage.Format_ARGB32_Premultiplied):
                return frame
            self._blit_loop = loop
        image = self._blits.get(cache.index)
        if image is None:
            image = frame.convertToFormat(QImage.Format_ARGB32_Premultiplied)
            self._blits[cache.index] = image
        return image

    def paintEvent(self, event):
        if not self.cache:
            return
        self.paint_count += 1
        p = QPainter(self)
        if self.player:
            f = self.player.frame
            blend = self.player.blend_alpha() if self.player.prev_frame is not None else 1.0
            fw, fh = f.width(), f.height()
            positioned = self._paint_key == (fw, fh)
            if positioned:
                target_rect = self._pixel_target
            else:
                width, height = self.width(), self.height()
                scale = min(width / fw, (height - 8) / fh)
                target_rect = self._pixel_rect(width, height, fw, fh, self.devicePixelRatioF(), scale)
            if self._own_band:
                p.setCompositionMode(QPainter.CompositionMode_Source)
                p.fillRect(event.rect(), Qt.transparent)
                if blend < 1.0 or target_rect is None:
                    p.setCompositionMode(QPainter.CompositionMode_SourceOver)
            if blend >= 1.0 and target_rect is not None:
                # The decoder already produces backing-store pixels. Cancel the
                # widget's DPR without detaching the shared frame or resampling it.
                # Keep fractional offsets until Qt applies the parent translation.
                cached_target = positioned and self._own_band
                ratio = self._ratio if cached_target else self.devicePixelRatioF()
                if cached_target:
                    f = self._blit_image(f)
                if ratio != 1 and f.devicePixelRatio() == 1:
                    p.scale(1 / ratio, 1 / ratio)
                    p.drawImage(self._device_point if cached_target else target_rect.topLeft() * ratio, f)
                else:
                    p.drawImage(target_rect, f)
                p.end()
                return
            width, height = self.width(), self.height()
            scale = min(width / fw, (height - 8) / fh)
            w, h = fw * scale, fh * scale
            p.setRenderHints(
                QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
            )
            if blend < 1.0 and self.player.prev_frame is not None:
                prev = self.player.prev_frame
                pscale = min(self.width() / prev.width(), (self.height() - 8) / prev.height())
                pw, ph = prev.width() * pscale, prev.height() * pscale
                p.setOpacity(1.0 - blend)
                p.drawImage(QRectF((self.width() - pw) / 2, self.height() - ph, pw, ph), prev)
                p.setOpacity(blend)
            p.drawImage(QRectF((self.width() - w) / 2, self.height() - h, w, h), f)
            p.setOpacity(1.0)
            p.end()
            return
        mode = self.state.action()
        t = time.perf_counter()
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        f = self.poses.get(mode)
        if f is None:
            f = self.cache.current()
        scale = min((self.width() - 32) / f.width(), (self.height() - 28) / f.height())
        w, h = f.width() * scale, f.height() * scale
        dy = 2 * sin(t * 2.6)
        angle = 0
        if mode == "sleep" and mode in self.poses:
            dy = 1.4 * sin(t * 1.7)
        elif mode == "sleep":
            angle = -8
            dy = 2 * sin(t * 1.7)
        if mode in ("happy", "touch"):
            dy = -12 * abs(sin(t * 6))
            angle = 4 * sin(t * 6)
        if mode == "music":
            dy = -5 * abs(sin(t * 5.2))
            angle = 5 * sin(t * 2.6)
        if mode == "working" and mode in self.poses:
            dy = 0.8 * sin(t * 7)
        elif mode == "working":
            dy = 2 * sin(t * 12)
            angle = 2 * sin(t * 8)
        if mode == "drag":
            angle = 9 * sin(t * 5)
        if mode == "thinking":
            angle = -5 + 2 * sin(t * 3)
        if mode == "warning":
            angle = 3 * sin(t * 14)
        p.translate(self.width() / 2, self.height() - 9)
        p.save()
        p.translate(0, -h / 2 + dy)
        p.rotate(angle)
        p.drawImage(QRectF(-w / 2, -h / 2, w, h), f)
        p.restore()
        symbol = {
            "sleep": "Zz",
            "warning": "!",
            "happy": "♫" if mode in self.poses else "✦",
            "music": "♫",
            "thinking": "···",
            "working": None if mode in self.poses else "</>",
            "touch": "♥",
            "drag": "↗",
        }.get(mode)
        if symbol:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(
                QColor(
                    {
                        "warning": "#e77650",
                        "touch": "#ec7396",
                        "happy": "#eca842",
                        "music": "#7c5ce6",
                    }.get(mode, "#655bd7")
                )
            )
            center = QPointF(min(w * 0.45, self.width() / 2 - 19), -h + 10 + sin(t * 5) * 3)
            p.drawEllipse(center, 17, 17)
            p.setPen(QColor("white"))
            p.setFont(QFont("Segoe UI Symbol", 10, QFont.Weight.Bold))
            p.drawText(
                QRectF(center.x() - 17, center.y() - 17, 34, 34), Qt.AlignmentFlag.AlignCenter, symbol
            )
        p.end()

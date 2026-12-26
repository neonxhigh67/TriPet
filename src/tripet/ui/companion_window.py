"""Lightweight secondary pet window sharing the primary controller, tray, panel, and capsule."""

from __future__ import annotations

import time
from ctypes import wintypes

from PySide6.QtCore import QPointF, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QCursor, QFont, QFontMetrics, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QMenu, QWidget

from tripet.pet.character import BUILTINS, CAT_POSES, characters
from tripet.pet.engine import Sprite
from tripet.pet.local_packs import LEGACY_NAMES
from tripet.system.desktop import clamp_window

WM_NCHITTEST = 0x0084
HTTRANSPARENT = -1
NOTE_BAND = 34


class CompanionWindow(QWidget):
    """Independent secondary pet window with its own position, action, edge-fold, and inline note."""

    def __init__(self, primary, manager, role: str):
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.primary = primary
        self.manager = manager
        self.controller = primary.controller
        self.role = LEGACY_NAMES.get(role, role)
        self.edge: str | None = None
        self.press = None
        self.origin = None
        self.disposed = False
        self.note = ""
        self.note_kind = "note"

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        if primary.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen):
            self.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.setWindowTitle(f"TriPet · {self.role}")

        self.sprite = Sprite(self, idle_throttle=bool(manager.config.get("idle_throttle", True)))
        self.sprite.moved.connect(self.move)
        self.sprite.dropped.connect(self.save_position)
        self.sprite.touched.connect(self._on_touched)
        self.sprite.double_clicked.connect(self._on_double_clicked)
        self.sprite.failed.connect(self.fallback)

        self.note_timer = QTimer(self)
        self.note_timer.setSingleShot(True)
        self.note_timer.timeout.connect(self.clear_note)

        self.menu = QMenu(self)
        self.menu.aboutToShow.connect(self.make_menu)

        self.apply_layout()
        self.load_character()
        self.apply_appearance()
        self.restore_position()

    def apply_layout(self):
        size = self.primary.behavior.size
        sprite_h = round(183 * size / 100)
        width = max(196, round(220 * size / 100))
        self.setFixedSize(width, NOTE_BAND + sprite_h)
        self.sprite.setGeometry(0, NOTE_BAND, width, sprite_h)
        if not self.edge:
            self.sprite.show()

    def apply_appearance(self):
        self.setWindowOpacity(self.primary.behavior.opacity / 100.0)
        self.sprite.idle_throttle = bool(self.manager.config.get("idle_throttle", True))
        player = self.sprite.player
        if player and player.secondary != self.sprite.idle_throttle:
            player.secondary = self.sprite.idle_throttle
            if not player.secondary:
                player.next_random = min(player.next_random, time.perf_counter() + 18)
            if player.mode in ("idle", "sleep") and not player.manual:
                player.switch(player.key)
        self.update()

    def load_character(self):
        from tripet.pet.arrangement import Arrangement, identity

        options = characters(self.controller.store)
        source = options.get(self.role) or BUILTINS.get(self.role) or BUILTINS["GPT"]
        try:
            self.sprite.load(source)
            if self.sprite.player:
                self.manager.idle_turns.attach(self.sprite.player)
                arr_id = identity(self.role, source, self.controller.store)
                self.sprite.player.configure(Arrangement.read(self.controller.store, arr_id))
        except (ValueError, OSError, KeyError):
            self.fallback()

    def fallback(self):
        source = BUILTINS.get(self.role, BUILTINS["GPT"])
        self.sprite.load(source)

    def _pos_key(self) -> str:
        return f"multipet/pos/{self.role}"

    def restore_position(self):
        saved = self.controller.store.get(self._pos_key())
        if isinstance(saved, list) and len(saved) == 2 and all(isinstance(v, (int, float)) for v in saved):
            self.move(int(saved[0]), int(saved[1]))
            self.clamp()
            return
        # Default placement beside the primary pet without overlapping.
        self.place_beside_primary(offset_index=len(self.manager.companions) + 1)

    def place_beside_primary(self, offset_index: int = 1, occupied: list[QRect] | None = None):
        p = self.primary
        area = (p.screen() or QGuiApplication.primaryScreen()).availableGeometry()
        w, h = self.width(), self.height()
        gap = 12
        step = w + gap
        occ = (
            list(occupied)
            if occupied is not None
            else [
                p.geometry(),
                *(win.geometry() for win in self.manager.companions.values() if win is not self),
            ]
        )
        base_y = max(area.top(), min(p.geometry().bottom() - h + 1, area.bottom() - h + 1))
        above_y = p.y() - h - gap
        below_y = p.geometry().bottom() + gap + 1
        left = [p.x() - k * step for k in (1, 2, 3)]
        right = [p.geometry().right() + gap + (k - 1) * step for k in (1, 2, 3)]
        if offset_index % 2 == 1:
            xs = [left[0], right[0], left[1], right[1], left[2], right[2]]
        else:
            xs = [right[0], left[0], left[1], right[1], left[2], right[2]]
        candidates = [(cx, base_y) for cx in xs]
        candidates.extend((cx, above_y) for cx in (p.x(), left[0], right[0], left[1], right[1]))
        candidates.extend((cx, below_y) for cx in (p.x(), left[0], right[0]))

        chosen = None
        for cx, cy in candidates:
            cand = QRect(int(cx), int(cy), w, h)
            if area.contains(cand) and not any(cand.intersects(r) for r in occ):
                chosen = (cand.x(), cand.y())
                break
        if chosen is None:
            best_score = None
            for cx, cy in candidates:
                nx = max(area.left(), min(int(cx), area.right() - w + 1))
                ny = max(area.top(), min(int(cy), area.bottom() - h + 1))
                cand = QRect(nx, ny, w, h)
                overlap = sum(
                    max(0, cand.intersected(r).width()) * max(0, cand.intersected(r).height())
                    for r in occ
                )
                if best_score is None or overlap < best_score:
                    best_score = overlap
                    chosen = (nx, ny)
        self.move(chosen[0], chosen[1])
        self.clamp()
        self.save_position(snap=False)

    def clamp(self):
        clamp_window(self)

    def save_position(self, snap: bool = True):
        if self.disposed:
            return
        self.clamp()
        if snap:
            self.fold()
        self.controller.store.set(self._pos_key(), [self.x(), self.y()])

    def fold(self):
        flags = self.primary.behavior.flags
        if not flags.get("snap") or flags.get("passthrough"):
            return
        area = (self.screen() or QGuiApplication.primaryScreen()).availableGeometry()
        if self.x() <= area.left() + 10:
            self.edge = "left"
            self.move(area.left(), self.y())
        elif self.geometry().right() >= area.right() - 10:
            self.edge = "right"
            self.move(area.right() - self.width() + 1, self.y())
        if self.edge:
            self.sprite.hide()
            self.update()

    def expand(self):
        if self.edge:
            self.edge = None
            self.sprite.show()
            self.update()

    def set_task_state(self, task_state: str):
        prev = self.sprite.state.task
        self.sprite.state.task = task_state or "idle"
        if task_state == "waiting" and prev != "waiting" and not self.sprite.state.drag:
            self.sprite.state.until = 0
        if prev != self.sprite.state.task and self.isVisible() and self.sprite.isVisible():
            self.sprite.tick()

    def show_note(self, text: str, *, kind: str = "note", ms: int = 4200):
        clean = (text or "").replace("\n", " ").strip()
        if not clean:
            self.clear_note()
            return
        self.note = clean
        self.note_kind = kind
        self.note_timer.start(ms)
        self.update(0, 0, self.width(), NOTE_BAND)

    def clear_note(self):
        if self.note:
            self.note = ""
            self.note_kind = "note"
            self.update(0, 0, self.width(), NOTE_BAND)

    def perform(self, key: str):
        self.expand()
        self.sprite.play(key)

    def _on_touched(self):
        self.controller.journal.record_interaction(self.role, kind="touch")
        self.controller.nurture.on_interaction(self.role, kind="touch")
        self.manager.on_pet_touched(self.role)

    def _on_double_clicked(self):
        # Share the single chat service: explicitly target this secondary pet and anchor beside it.
        self.primary.open_chat_bubble(role=self.role, anchor=self)

    def showEvent(self, e):
        super().showEvent(e)
        self.manager.apply_passthrough(self)

    def moveEvent(self, e):
        super().moveEvent(e)
        bubble = getattr(self.primary, "_chat_bubble", None)
        if bubble is not None and bubble.isVisible() and bubble._current_anchor() is self:
            bubble.reposition()

    def make_menu(self):
        m = self.menu
        for action in m.actions():
            if action.menu():
                action.menu().deleteLater()
        m.clear()
        m.addAction(f"✦ {self.role}（副宠）").setEnabled(False)
        m.addSeparator()
        m.addAction("切换为主宠", lambda: self.manager.promote(self.role))
        m.addAction("暂时隐藏", lambda: self.manager.hide_pet(self.role))
        m.addAction("解散此副宠", lambda: self.manager.dismiss(self.role))
        m.addSeparator()
        m.addAction("集合到主宠旁", self.manager.gather)
        m.addAction("恢复各自布局", self.manager.restore_layout)
        m.addAction("一键退回单宠", self.manager.return_to_single)
        if self.edge:
            m.addSeparator()
            m.addAction("展开副宠", self.expand)
        if self.sprite.poses:
            animations = m.addMenu("播放动作")
            for key in self.sprite.poses:
                animations.addAction(CAT_POSES[key], lambda checked=False, k=key: self.perform(k))
        elif self.sprite.player:
            animations = m.addMenu("播放动作")
            groups = {}
            for key, clip in self.sprite.player.pack.clips.items():
                category = self.sprite.player.categories.get(key, clip.category)
                if category not in groups:
                    groups[category] = animations.addMenu(category.replace("&", "&&"))
                groups[category].addAction(clip.title, lambda checked=False, k=key: self.perform(k))

    def contextMenuEvent(self, e):
        self.menu.popup(e.globalPos())

    def hit_test(self, pt) -> bool:
        if self.edge:
            x = 0 if self.edge == "left" else self.width() - 30
            y = self.height() // 2 - 34
            return QRectF(x, y, 30, 68).contains(QPointF(pt))
        if self.note and QRectF(6, 2, self.width() - 12, NOTE_BAND - 4).contains(QPointF(pt)):
            return True
        if self.sprite.isVisible():
            sp = self.sprite.mapFromParent(pt)
            if self.sprite.rect().contains(sp) and self.sprite.hit_opaque(sp.x(), sp.y()):
                return True
        return False

    def nativeEvent(self, event_type, message):
        flags = self.primary.behavior.flags
        if (
            event_type == b"windows_generic_MSG"
            and flags.get("pixel_click")
            and not flags.get("passthrough")
            and self.press is None
            and self.sprite.press is None
        ):
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == WM_NCHITTEST:
                pt = self.mapFromGlobal(QCursor.pos())
                if not self.hit_test(pt):
                    return True, HTTRANSPARENT
        return super().nativeEvent(event_type, message)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.press = e.globalPosition().toPoint()
            self.origin = self.pos()

    def mouseMoveEvent(self, e):
        if self.press is not None:
            self.move(self.origin + e.globalPosition().toPoint() - self.press)

    def mouseReleaseEvent(self, e):
        if self.press is None:
            return
        delta = e.globalPosition().toPoint() - self.press
        self.press = None
        if self.edge:
            self.expand()
        elif delta.manhattanLength() > 4:
            self.save_position()
        elif self.note and e.position().y() <= NOTE_BAND:
            self.clear_note()

    def paintEvent(self, event):
        pal = self.primary.behavior.palette
        if self.edge:
            with QPainter(self) as p:
                p.setRenderHint(QPainter.RenderHint.Antialiasing)
                x = 0 if self.edge == "left" else self.width() - 30
                y = self.height() // 2 - 34
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(self.primary.behavior.colors[3]))
                p.drawRoundedRect(QRectF(x, y, 30, 68), 12, 12)
                p.setPen(QColor("white"))
                p.setFont(QFont("Microsoft YaHei UI", 10, QFont.Weight.Bold))
                p.drawText(QRectF(x, y + 6, 30, 28), Qt.AlignmentFlag.AlignCenter, self.role[:1])
                p.drawText(
                    QRectF(x, y + 34, 30, 26),
                    Qt.AlignmentFlag.AlignCenter,
                    "›" if x == 0 else "‹",
                )
            return
        if not self.note or event.rect().top() >= NOTE_BAND:
            return
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            f = QFont("Microsoft YaHei UI")
            f.setPixelSize(11)
            f.setWeight(QFont.Weight.Medium)
            p.setFont(f)
            fm = QFontMetrics(f)
            max_w = self.width() - 16
            elided = fm.elidedText(self.note, Qt.TextElideMode.ElideRight, max_w - 18)
            bw = min(max_w, max(64, fm.horizontalAdvance(elided) + 20))
            bx = (self.width() - bw) / 2
            box = QRectF(bx, 3, bw, 26)
            fill = QColor(pal.colors[1])
            fill.setAlpha(242)
            border = QColor(pal.warning if self.note_kind == "warning" else pal.accent)
            border.setAlpha(125)
            p.setBrush(fill)
            p.setPen(QPen(border, 1.1))
            p.drawRoundedRect(box, 11, 11)
            p.setPen(QColor(pal.ink))
            p.drawText(box.adjusted(9, 0, -9, 0), Qt.AlignmentFlag.AlignCenter, elided)

    def dispose(self):
        if self.disposed:
            return
        self.save_position(snap=False)
        self.disposed = True
        self.note_timer.stop()
        self.sprite.release()
        self.hide()
        self.deleteLater()

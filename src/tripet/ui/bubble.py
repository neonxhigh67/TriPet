"""Floating dialogue speech bubble anchored beside the pet (auto-flips left/right)."""

from PySide6.QtCore import QPoint, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import QWidget

from .live_bubble import LiveBubble

ALIGN = Qt.AlignmentFlag.AlignCenter
TEXT_FLAGS = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWordWrap
TAIL = 9
PAD_X = 12
PAD_Y = 8
SHADOW_PAD = 6
MAX_TEXT_W = 212


def _font(size, weight=600):
    f = QFont("Microsoft YaHei UI")
    f.setPixelSize(size)
    f.setWeight(QFont.Weight(weight))
    return f


class Bubble(QWidget):
    def __init__(self, pet):
        super().__init__(
            pet,
            Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.pet = pet
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.text = ""
        self.kind = "note"  # note | task | warning | music
        self.unread = 0
        self.side = "left"  # bubble sits on left of pet (tail on right) or right (tail on left)
        self.tail_y = 22.0
        self.badge_rect = QRectF()
        self.read_rect = QRectF()
        self.body_rect = QRectF()
        self.live = LiveBubble(self)
        self.pressed = None
        self.dismissed_track = ""
        self._render_sig = None
        self.hide()

    def set_content(self, text, *, kind="note", unread=0):
        self.live.sync()
        clean = (text or "").replace("\n", " ").strip()
        if not clean:
            self._render_sig = None
            self.text = ""
            self.unread = 0
            self.badge_rect = QRectF()
            self.read_rect = QRectF()
            self.hide()
            return
        should_show = self.pet.isVisible() and not self.pet.behavior.edge and not self.pet.closing
        live_sig = (
            tuple((r.platform, r.sid, r.turn, r.state, r.title) for r in self.live.rows),
            len(self.live.focus.rows),
            self.live.focus.primary.key if self.live.focus.primary else None,
            self.live.focus.pinned,
        )
        sig = (
            clean,
            kind,
            unread,
            live_sig,
            self.live.expanded,
            self.pet.note,
            self.pet.behavior.mode,
            self.pet.behavior.opacity,
            self.pet.pos(),
            self.pet.size(),
            should_show,
        )
        if sig == self._render_sig and self.isVisible() == should_show:
            return
        self._render_sig = sig
        self.text = clean
        self.kind = kind
        self.unread = unread
        self._measure()
        self.reposition()
        if should_show:
            self.setWindowOpacity(self.pet.behavior.opacity / 100.0)
            if not self.isVisible():
                self.show()
            self.update()
        else:
            self.hide()

    def _measure(self):
        fm = QFontMetrics(_font(12, 500))
        icon_w = 18
        right_w = 56 if self.unread else 0
        avail = MAX_TEXT_W - (22 if self.unread else 0)
        bounds = fm.boundingRect(0, 0, avail, 60, int(TEXT_FLAGS), self.text)
        line_h = fm.lineSpacing()
        text_h = max(line_h, min(bounds.height(), line_h * 2 + 2))
        text_w = min(avail, max(28, bounds.width() + 4))
        bw = PAD_X * 2 + icon_w + text_w + right_w
        bh = max(34, text_h + PAD_Y * 2)
        if self.live.rows:
            bw, bh = self.live.measure(fm)
        self.body_w = bw
        self.body_h = bh
        w = bw + TAIL + SHADOW_PAD * 2
        h = bh + SHADOW_PAD * 2
        self.setFixedSize(round(w), round(h))

    def reposition(self):
        if not self.text:
            return
        pet = self.pet
        area = (pet.screen() or QGuiApplication.primaryScreen()).availableGeometry()
        mode = pet.behavior.mode
        if mode == "capsule":
            pet_left = pet.x() + 4
            pet_right = pet.x() + pet.width() - 4
            anchor_y = pet.y() + pet.capsule.height // 2
        else:
            sp_top = pet.sprite.y()
            sp_h = pet.sprite.height()
            half_w = min(pet.width() / 2 - 12, max(44, (sp_h - 8) * 0.47))
            cx = pet.x() + pet.width() / 2
            pet_left = round(cx - half_w)
            pet_right = round(cx + half_w)
            anchor_y = pet.y() + sp_top + round(sp_h * 0.27)

        space_left = pet_left - area.left()
        space_right = area.right() - pet_right
        if space_left >= self.width() + 4 or space_left >= space_right:
            self.side = "left"
            x = pet_left - self.width() + SHADOW_PAD - 2
        else:
            self.side = "right"
            x = pet_right - SHADOW_PAD + 2

        x = max(area.left() + 2, min(x, area.right() - self.width() - 2))
        y = anchor_y - self.height() // 2
        y = max(area.top() + 4, min(y, area.bottom() - self.height() - 4))
        self.tail_y = max(14.0, min(self.body_h - 14.0, float(anchor_y - y - SHADOW_PAD)))
        self.move(QPoint(round(x), round(y)))
        self.update()

    def hideEvent(self, event):
        self.live.clock.stop()
        super().hideEvent(event)

    def mouseMoveEvent(self, event):
        key = self.live.hit(event.position())
        if key != self.live.hover:
            self.live.hover = key
            self.update()

    def leaveEvent(self, event):
        self.live.hover = None
        self.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.pressed=(bool(self.live.rows), self.live.hit(e.position()),self.text)

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        pos = e.position()
        pressed,self.pressed=self.pressed,None
        if pressed:
            was_live,hit,text=pressed
            if was_live != bool(self.live.rows) or hit!=self.live.hit(pos) or (not was_live and text!=self.text):
                return
        if self.live.rows:
            self.live.click(pos)
            return
        if self.unread and self.read_rect.contains(pos):
            task = self.pet.focus_task
            if task and task.unread:
                self.pet.controller.read(task)
                self.pet.clear_note()
            return
        if self.unread and self.badge_rect.contains(pos):
            self.pet.show_panel(6)
            return
        if not self.pet.note and self.pet.focus_task and self.kind in ("task", "warning"):
            self.pet.jump(self.pet.focus_task)
            return
        if self.kind == "music":
            self.dismissed_track = self.pet.controller.media.label
            self.hide()
            return
        self.pet.clear_note()

    def _bubble_path(self, bx, by, bw, bh, r=13.0):
        r = min(r, max(6.0, bh / 2 - 4.0))
        ty = by + self.tail_y
        path = QPainterPath()
        if self.side == "left":
            # Tail protrudes from the right edge toward the pet
            path.moveTo(bx + r, by)
            path.lineTo(bx + bw - r, by)
            path.quadTo(bx + bw, by, bx + bw, by + r)
            t1 = max(by + r, ty - 6.0)
            t2 = min(by + bh - r, ty + 6.0)
            path.lineTo(bx + bw, t1)
            path.quadTo(bx + bw + TAIL * 0.55, ty - 1.5, bx + bw + TAIL, ty)
            path.quadTo(bx + bw + TAIL * 0.45, ty + 3.5, bx + bw, t2)
            path.lineTo(bx + bw, by + bh - r)
            path.quadTo(bx + bw, by + bh, bx + bw - r, by + bh)
            path.lineTo(bx + r, by + bh)
            path.quadTo(bx, by + bh, bx, by + bh - r)
            path.lineTo(bx, by + r)
            path.quadTo(bx, by, bx + r, by)
        else:
            # Tail protrudes from the left edge toward the pet
            path.moveTo(bx + r, by)
            path.lineTo(bx + bw - r, by)
            path.quadTo(bx + bw, by, bx + bw, by + r)
            path.lineTo(bx + bw, by + bh - r)
            path.quadTo(bx + bw, by + bh, bx + bw - r, by + bh)
            path.lineTo(bx + r, by + bh)
            path.quadTo(bx, by + bh, bx, by + bh - r)
            t1 = max(by + r, ty - 6.0)
            t2 = min(by + bh - r, ty + 6.0)
            path.lineTo(bx, t2)
            path.quadTo(bx - TAIL * 0.45, ty + 3.5, bx - TAIL, ty)
            path.quadTo(bx - TAIL * 0.55, ty - 1.5, bx, t1)
            path.lineTo(bx, by + r)
            path.quadTo(bx, by, bx + r, by)
        path.closeSubpath()
        return path

    def paintEvent(self, event):
        if not self.text:
            return
        accent, capsule, _, _, _ = self.pet.behavior.colors
        bx = float(SHADOW_PAD if self.side == "left" else SHADOW_PAD + TAIL)
        by = float(SHADOW_PAD)
        bw, bh = float(self.body_w), float(self.body_h)
        self.body_rect = QRectF(bx, by, bw, bh)

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        # Soft layered shadow
        for dy, alpha in ((3, 18), (1.5, 22)):
            p.save()
            p.translate(0, dy)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(28, 24, 62, alpha))
            p.drawPath(self._bubble_path(bx, by, bw, bh))
            p.restore()

        # Frosted themed speech bubble body + tail
        pal = self.pet.behavior.palette
        fill = QColor(capsule)
        fill.setAlpha(246)
        border = QColor(pal.error if self.kind == "warning" else accent)
        border.setAlpha(130 if self.kind == "warning" else 92)
        p.setBrush(fill)
        p.setPen(QPen(border, 1.25))
        p.drawPath(self._bubble_path(bx, by, bw, bh))

        if self.live.rows:
            self.live.paint(p, bx, by, bw)
            p.end()
            return
        # Left icon glyph
        icon, icon_color = {
            "music": ("♪", pal.platforms["Antigravity"]),
            "warning": ("!", pal.warning),
            "task": ("●", accent),
        }.get(self.kind, ("✦", accent))
        p.setPen(QColor(icon_color))
        p.setFont(_font(11 if icon == "●" else 12, 700))
        p.drawText(QRectF(bx + PAD_X - 2, by, 16, bh), ALIGN, icon)

        # Dialogue text
        right_w = 56 if self.unread else 0
        text_rect = QRectF(
            bx + PAD_X + 16, by + PAD_Y - 1, bw - PAD_X * 2 - 16 - right_w, bh - PAD_Y * 2 + 2
        )
        p.setPen(QColor(self.pet.behavior.palette.ink))
        p.setFont(_font(12, 500))
        p.drawText(text_rect, int(TEXT_FLAGS), self.text)

        # Only acknowledge the completion shown on screen.
        if self.unread:
            cy = by + (bh - 22) / 2
            self.badge_rect = QRectF(bx + bw - 54, cy, 22, 22)
            self.read_rect = QRectF(bx + bw - 28, cy, 22, 22)

            badge_bg = QColor(accent)
            badge_bg.setAlpha(28)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(badge_bg)
            p.drawRoundedRect(self.badge_rect, 11, 11)
            p.setPen(QColor(accent))
            p.setFont(_font(11, 700))
            p.drawText(self.badge_rect, ALIGN, str(self.unread))

            p.setBrush(QColor(accent))
            p.drawEllipse(self.read_rect)
            p.setPen(QColor(self.pet.behavior.palette.inverse))
            p.setFont(_font(12, 700))
            p.drawText(self.read_rect, ALIGN, "✓")
        else:
            self.badge_rect = QRectF()
            self.read_rect = QRectF()
        p.end()

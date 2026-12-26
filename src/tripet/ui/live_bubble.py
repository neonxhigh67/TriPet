"""Draw interactive task summaries inside the existing speech bubble."""

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont

from tripet.providers.activity import LABELS


def line(p, x, y, w, h, text, color, size=12, bold=False, align=Qt.AlignLeft):
    p.setPen(QColor(color))
    font = QFont("Microsoft YaHei UI")
    font.setPixelSize(size)
    font.setWeight(QFont.DemiBold if bold else QFont.Medium)
    p.setFont(font)
    text = p.fontMetrics().elidedText(text.replace("\n", " "), Qt.ElideRight, int(w))
    p.drawText(QRectF(x, y, w, h), align | Qt.AlignVCenter, text)


class LiveBubble:
    def __init__(self, bubble):
        self.view = bubble
        self.focus = bubble.pet.controller.focus
        self.expanded = False
        self.rows = ()
        self.hits = {}
        self.hover = None
        self.clock = QTimer(bubble, interval=1000)
        self.clock.timeout.connect(bubble.update)
        bubble.setMouseTracking(True)

    def sync(self):
        self.rows = self.focus.rows[:4]
        main = self.focus.primary
        if main and main not in self.rows:
            self.rows = (*self.rows[:3], main)
        if not self.rows:
            self.expanded = False
        # Keep targets aligned with the last painted frame.
        if not self.rows:
            self.hits.clear()
        if self.expanded and self.view.pet.isVisible() and not self.view.pet.behavior.edge:
            if not self.clock.isActive():
                self.clock.start()
        else:
            self.clock.stop()
        self.view.setToolTip(
            (
                "点击任务锁定关注，再次点击恢复自动。用时从检测到任务起算。"
                if self.expanded
                else "点击展开任务。+N 为其他任务，红色数字为未读。"
            )
            if self.rows
            else ""
        )

    @property
    def footer(self):
        n = sum(r.state == "waiting" and r != self.focus.primary for r in self.focus.rows)
        note = self.view.pet.note
        if n:
            return f"另有 {n} 项等待确认" + (f"  ·  {note}" if note else "")
        return note

    def measure(self, fm):
        if self.expanded:
            return 308, 37 + 50 * len(self.rows) + 36 + (24 if self.footer else 0)
        extra = 36 * (int(self.view.unread > 0) + int(len(self.focus.rows) > 1))
        width = 56 + fm.horizontalAdvance(self.view.text) + extra
        if self.view.pet.note:
            width = max(width, 44 + fm.horizontalAdvance(self.view.pet.note))
        return min(342, max(176, width)), 59 if self.view.pet.note else 36

    def hit(self, pos):
        return next((key for key, rect in self.hits.items() if rect.contains(pos)), None)

    def click(self, pos):
        pet = self.view.pet
        hit = self.hit(pos)
        if hit == "center":
            self.expanded = False
            pet.sync_bubble()
            pet.open_task_center()
        elif hit == "list":
            self.expanded = False
            pet.sync_bubble()
            pet.show_panel(6)
        elif hit == "auto":
            pet.controller.follow()
        elif hit:
            pet.controller.follow(None if self.focus.pinned == hit else hit)
        else:
            self.expanded = not self.expanded
            pet.sync_bubble()

    def paint(self, p, bx, by, bw):
        v = self.view
        pal = v.pet.behavior.palette
        v.read_rect = QRectF()
        v.badge_rect = QRectF()
        self.hits.clear()
        if not self.expanded:
            right = bx + bw - 10
            line(p, right - 14, by - 1, 15, 36, "⌄", pal.muted, 14, True, Qt.AlignCenter)
            right -= 18
            for value, color, badge in [
                (v.unread, pal.error, True),
                (len(self.focus.rows) - 1, pal.accent, False),
            ]:
                if not value:
                    continue
                r = QRectF(right - 32, by + 8, 32, 20)
                if badge:
                    self.hits["list"] = v.badge_rect = r
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(pal.subtle if badge else pal.soft))
                p.drawRoundedRect(r, 8, 8)
                line(
                    p,
                    r.x(),
                    r.y(),
                    32,
                    20,
                    str(value) if badge else f"+{value}",
                    color,
                    11,
                    True,
                    Qt.AlignCenter,
                )
                right -= 36
            p.setPen(Qt.NoPen)
            p.setBrush(
                QColor(
                    pal.warning if v.kind == "warning" else pal.platforms[self.focus.primary.platform]
                )
            )
            p.drawEllipse(QRectF(bx + 12, by + 15, 7, 7))
            line(p, bx + 25, by, right - bx - 26, 36, v.text, pal.ink)
            if v.pet.note:
                line(p, bx + 25, by + 32, bw - 34, 22, v.pet.note, pal.muted, 11)
            return
        line(p, bx + 14, by, 135, 37, f"进行中   {len(self.focus.rows)}", pal.ink, 13, True)
        line(p, bx + 145, by, bw - 161, 37, "收起  ⌃", pal.muted, 12, False, Qt.AlignRight)
        for i, item in enumerate(self.rows):
            rect = QRectF(bx + 7, by + 37 + i * 50, bw - 14, 47)
            self.hits[item.key] = rect
            x, y = rect.x(), rect.y()
            chosen = item == self.focus.primary
            if chosen or self.hover == item.key:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(pal.soft if chosen else pal.subtle))
                p.drawRoundedRect(rect, 9, 9)
            color = pal.platforms[item.platform]
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(color))
            p.drawEllipse(QRectF(x + 10, y + 10, 7, 7))
            line(p, x + 23, y + 2, 93, 22, item.platform, pal.ink, 12, True)
            line(
                p,
                x + 119,
                y + 2,
                106,
                22,
                LABELS[item.state],
                pal.warning if item.state == "waiting" else color,
                12,
                True,
            )
            line(
                p, rect.right() - 66, y + 2, 56, 22, item.elapsed(), pal.muted, 11, False, Qt.AlignRight
            )
            title = item.title or (f"会话 {item.sid[:10]}" if item.sid else "平台活动")
            line(p, x + 23, y + 22, rect.width() - 94, 21, title, pal.muted, 11)
            if chosen:
                line(
                    p,
                    rect.right() - 68,
                    y + 22,
                    58,
                    21,
                    "已锁定" if self.focus.pinned else "主任务",
                    pal.accent,
                    11,
                    True,
                    Qt.AlignRight,
                )
        y = by + 37 + len(self.rows) * 50
        if self.footer:
            line(p, bx + 15, y, bw - 30, 24, self.footer, pal.warning, 11)
            y += 24
        self.hits["auto"] = QRectF(bx + 8, y, 92, 34)
        self.hits["center"] = QRectF(bx + 104, y, 96, 34)
        self.hits["list"] = QRectF(bx + 204, y, bw - 214, 34)
        line(
            p,
            bx + 8,
            y,
            92,
            34,
            "恢复自动" if self.focus.pinned else "自动关注",
            pal.accent if self.focus.pinned else pal.muted,
            12,
            True,
            Qt.AlignCenter,
        )
        line(
            p,
            bx + 104,
            y,
            96,
            34,
            "任务中心 ↗",
            pal.accent,
            12,
            True,
            Qt.AlignCenter,
        )
        suffix = f" · {v.unread}" if v.unread else ""
        line(
            p,
            bx + 204,
            y,
            bw - 214,
            34,
            "列表" + suffix + " ›",
            pal.muted,
            12,
            True,
            Qt.AlignRight,
        )

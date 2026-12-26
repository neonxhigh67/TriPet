"""Small, resolution-independent line icons and neutral service symbols."""

from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap

PLATFORMS = {"Codex", "Antigravity", "DeepSeek"}


def draw(p, name, rect, color, *, dark=None, muted=False):
    p.save()
    if muted:
        p.setOpacity(p.opacity() * 0.50)
    p.setRenderHint(QPainter.Antialiasing)
    p.translate(rect.x(), rect.y())
    p.scale(rect.width() / 24, rect.height() / 24)
    p.setPen(QPen(QColor(color), 1.85, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.setBrush(Qt.NoBrush)

    def line(*points):
        p.drawPolyline([QPointF(*pt) for pt in points])

    def circle(x, y, r):
        p.drawEllipse(QPointF(x, y), r, r)

    def tile(x, y, w, h, r=2):
        p.drawRoundedRect(QRectF(x, y, w, h), r, r)

    def star(x, y, r):
        path = QPainterPath(QPointF(x, y - r))
        for a, b in [(1, 0), (0, 1), (-1, 0), (0, -1)]:
            path.quadTo(x, y, x + a * r, y + b * r)
        p.fillPath(path, QColor(color))

    if name == "brand":
        star(10, 13, 11)
        star(19, 5, 5)
        star(19.5, 19, 3)
    elif name == "Codex":
        line((8, 6), (2, 12), (8, 18))
        line((16, 6), (22, 12), (16, 18))
        line((14, 4), (10, 20))
    elif name == "Antigravity":
        # Rising track and a satellite.
        line((3, 18), (10, 6), (17, 18), (3, 18))
        circle(18.5, 5.5, 2.2)
    elif name == "DeepSeek":
        for y in (8, 14):
            path = QPainterPath(QPointF(2, y + 1))
            path.cubicTo(9, y - 7, 15, y + 9, 22, y + 1)
            p.drawPath(path)
    elif name == "privacy":
        tile(5, 10, 14, 11, 3)
        p.drawArc(QRectF(8, 3, 8, 14), 0, 180 * 16)
        line((12, 14), (12, 17))
    elif name == "额度":
        p.drawArc(QRectF(3, 3, 18, 18), 90 * 16, 270 * 16)
        line((12, 3), (12, 12), (21, 12))
        p.drawArc(QRectF(4, 1, 19, 19), 8 * 16, 74 * 16)
    elif name == "用量":
        line((3, 3), (3, 21), (21, 21))
        for x, y in [(8, 13), (13, 5), (18, 9)]:
            line((x, y), (x, 17))
    elif name in ("聊天", "companion"):
        path = QPainterPath()
        path.moveTo(7, 3)
        path.lineTo(17, 3)
        path.quadTo(22, 3, 22, 8)
        path.lineTo(22, 13)
        path.quadTo(22, 18, 17, 18)
        line((17, 18), (11, 18), (5, 22), (5, 18))
        path.moveTo(5, 18)
        path.quadTo(2, 17, 2, 13)
        path.lineTo(2, 8)
        path.quadTo(2, 3, 7, 3)
        p.drawPath(path)
        line((8, 10), (16, 10))
    elif name == "换宠":
        for x, y in [(4, 10), (9, 5), (15, 5), (20, 10)]:
            circle(x, y, 1.9)
        path = QPainterPath(QPointF(5, 18))
        path.cubicTo(6, 14, 10, 11, 12, 11)
        path.cubicTo(15, 11, 19, 16, 19, 18)
        path.cubicTo(19, 23, 14, 20, 12, 20)
        path.cubicTo(10, 20, 5, 23, 5, 18)
        p.drawPath(path)
    elif name == "设置":
        for y, x in [(6, 8), (12, 16), (18, 10)]:
            line((3, y), (x - 2.3, y))
            circle(x, y, 2.2)
            line((x + 2.3, y), (21, y))
    elif name == "refresh":
        p.drawArc(QRectF(3, 3, 18, 18), 37 * 16, 305 * 16)
        line((15, 7), (20, 7), (20, 2))
    elif name == "close":
        line((6, 6), (18, 18))
        line((18, 6), (6, 18))
    elif name == "appearance":
        circle(12, 12, 9)
        for x, y in [(8, 9), (13, 7), (17, 11)]:
            circle(x, y, 0.8)
        p.drawArc(QRectF(12, 14, 7, 7), 60 * 16, 205 * 16)
    elif name == "desktop":
        tile(2, 4, 20, 13)
        line((12, 17), (12, 21))
        line((7, 21), (17, 21))
    elif name == "account":
        circle(12, 8, 4.3)
        p.drawArc(QRectF(4, 15, 16, 13), 0, 180 * 16)
    elif name == "monitor":
        line((2, 13), (7, 13), (10, 4), (14, 20), (17, 10), (19, 13), (22, 13))
    elif name == "motion":
        tile(3, 3, 18, 18, 5)
        line((10, 8), (16, 12), (10, 16), (10, 8))
    elif name == "system":
        circle(12, 12, 9)
        line((12, 11), (12, 16))
        circle(12, 7, 0.4)
    elif name in ("right", "left", "up", "down"):
        p.translate(12, 12)
        p.rotate({"right": 0, "left": 180, "up": -90, "down": 90}[name])
        line((-2, -5), (3, 0), (-2, 5))
    elif name == "check":
        line((4, 12), (10, 18), (20, 6))
    p.restore()


@lru_cache(maxsize=64)
def pix(name, ink, size=18, bg=None, dark=None):
    result = QPixmap(size * 2, size * 2)
    result.setDevicePixelRatio(2)
    result.fill(Qt.transparent)
    with QPainter(result) as p:
        p.setRenderHint(QPainter.Antialiasing)
        box = QRectF(0, 0, size, size)
        if bg:
            p.setBrush(QColor(bg))
            p.setPen(Qt.NoPen)
            p.drawRoundedRect(box, size * 0.32, size * 0.32)
            pad = 0.16 if name in PLATFORMS else 0.18
            box.adjust(size * pad, size * pad, -size * pad, -size * pad)
        draw(p, name, box, ink, dark=dark)
    return result


def icon(name, ink, size=18):
    return QIcon(pix(name, ink, size))

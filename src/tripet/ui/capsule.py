"""Shared quota display, capsule geometry and short-lived animation clock."""

import math
import time
from html import escape

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QToolTip

from .icons import draw
from .style import COLORS, mix

MODES = {"compact": "极简", "standard": "标准", "detail": "详细", "dynamic": "动态"}
ALIGN = Qt.AlignmentFlag.AlignCenter
LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter


def font(size, weight=600):
    f = QFont("Microsoft YaHei UI")
    f.setPixelSize(size)
    f.setWeight(QFont.Weight(weight))
    return f


def visible_windows(name, windows):
    if name != "Antigravity":
        return windows
    kept = [
        w
        for w in windows
        if "claude" not in w.group.lower()
        and "gpt" not in w.group.lower()
        and "3p" not in w.group.lower()
    ]
    return kept or windows


def summary(name, d):
    if not d:
        return "—", None, ""
    if d.balances:
        b = d.balances[0]
        precise = b.money(b.total, precise=True)
        return precise if len(precise) <= 9 else b.money(b.total), None, b.currency
    window = remaining(name, d)
    group = window.group.removesuffix(" Models")
    return window.value, window.percent, group + " · " + window.period


def remaining(name, d):
    if not d or not d.windows:
        return None
    wins = visible_windows(name, d.windows)
    short = [w for w in wins if w.period == "5 小时"]
    pool = short or wins
    return (
        pool[0]
        if name == "Codex"
        else min(pool, key=lambda w: w.percent if w.percent is not None else 101)
    )


class Capsule(QObject):
    def __init__(self, pet):
        super().__init__(pet)
        self.pet = pet
        self.c = pet.controller
        store = self.c.store
        self.mode = store.get("capsule_mode", "standard")
        if not isinstance(self.mode, str) or self.mode not in MODES:
            self.mode = "standard"
        order = store.get("capsule_order", [])
        names = (
            [n for n in order if isinstance(n, str) and n in COLORS] if isinstance(order, list) else []
        )
        self.order = list(dict.fromkeys(names + list(COLORS)))
        hidden = store.get("capsule_hidden", [])
        self.hidden = {n for n in COLORS if isinstance(hidden, list) and n in hidden}
        if len(self.hidden) == len(COLORS):
            self.hidden.clear()
        self.values = {}
        self.tweens = {}
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.hover = None
        self._layer = None
        self._layer_key = None
        self.draw_count = 0
        self._layout_key = None
        self._items = ()

    @property
    def names(self):
        return [n for n in self.order if n not in self.hidden]

    @property
    def height(self):
        return {"compact": 48, "detail": 106}.get(self.mode, 62)

    @property
    def width(self):
        return 14 + len(self.names) * (88 if self.mode == "compact" else 110)

    def rect(self):
        return QRectF((self.pet.width() - self.width) / 2 + 4, 4, self.width - 8, self.height - 10)

    def items(self):
        names = self.names
        focus = None
        if self.mode == "dynamic":
            focus = self.c.active_harness
            if focus not in names:
                focus = next((n for n in names if self.c.sources[n]), None)
        key = self.pet.width(), self.mode, names, focus
        if key != self._layout_key:
            box = self.rect().adjusted(3, 3, -3, -3)
            x = box.left()
            items = []
            for name in names:
                width = box.width() / len(names)
                if focus and len(names) > 1:
                    width += (len(names) - 1) * 14 if name == focus else -14
                items.append((name, QRectF(x, box.y(), width, box.height())))
                x += width
            self._items = tuple(items)
            self._layout_key = key
        return iter(self._items)

    def configure(self, *, mode=None, move=None, toggle=None):
        if mode in MODES:
            self.mode = mode
        self.hover = None
        if move:
            name, step = move
            i = self.order.index(name)
            if not 0 <= i + step < len(self.order):
                return
            self.order.insert(i + step, self.order.pop(i))
        if toggle in COLORS:
            if toggle not in self.hidden and len(self.names) == 1:
                return
            self.hidden.symmetric_difference_update({toggle})
        for key, value in (("mode", self.mode), ("order", self.order), ("hidden", sorted(self.hidden))):
            self.c.store.set("capsule_" + key, value)
        p = self.pet
        center = p.geometry().center().x()
        bottom = p.geometry().bottom()
        p.behavior.expand()
        p.behavior.layout()
        p.move(
            center - (p.width() - 1) // 2,
            bottom - p.height() + 1 if p.behavior.mode == "full" else p.y(),
        )
        p.save_position(False)
        self.sync()
        p.update()

    def sync(self):
        now = time.monotonic()
        for name in COLORS:
            d = self.c.data.get(name)
            w = remaining(name, d)
            if d and d.balances:
                b = d.balances[0]
                identity = (b.currency, d.account)
                value = float(b.total)
            elif w and w.percent is not None:
                identity = (d.account, w.group, w.period, w.reset)
                value = w.percent
            else:
                self.tweens.pop(name, None)
                self.values.pop(name, None)
                continue
            old = self.values.get(name)
            if name in self.hidden:
                self.tweens.pop(name, None)
                old = None
            if old and old[0] == identity and old[1] != value:
                self.tweens[name] = (now, self.current(name, now), value)
            elif not old or old[0] != identity:
                self.tweens.pop(name, None)
            self.values[name] = (identity, value)
        self.schedule()

    def current(self, name, now):
        if name in self.tweens:
            start, a, b = self.tweens[name]
            t = min(1, max(0, (now - start) / 0.48))
            return a + (b - a) * (1 - (1 - t) ** 3)
        return self.values.get(name, (None, None))[1]

    def schedule(self):
        if (
            self.pet.closing
            or not self.pet.isVisible()
            or self.pet.behavior.mode == "pet"
            or self.pet.active_pause_reason() not in ("", "capsule")
        ):
            self.timer.stop()
            self.tweens.clear()
            self._layer = None
            return
        interval = 34 if self.tweens else 160 if any(self.c.sources[n] for n in self.names) else 0
        if interval:
            want_type = Qt.TimerType.PreciseTimer if interval < 60 else Qt.TimerType.CoarseTimer
            if self.timer.timerType() != want_type:
                self.timer.setTimerType(want_type)
            if not self.timer.isActive() or self.timer.interval() != interval:
                self.timer.start(interval)
        else:
            self.timer.stop()

    def tick(self):
        now = time.monotonic()
        if self.tweens:
            self.tweens = {n: t for n, t in self.tweens.items() if now - t[0] < 0.48}
            self.schedule()
            self.pet.update(self.rect().toAlignedRect())
            return
        # Breathing dots only change a tiny radius around each active indicator.
        dirty = QRectF()
        for name, rect in self.items():
            if not self.c.sources[name]:
                continue
            dy = 8 if self.mode == "compact" else 11
            dot_box = QRectF(rect.right() - 15, rect.top() + dy - 7, 14, 14)
            dirty = dot_box if dirty.isEmpty() else dirty.united(dot_box)
        if not dirty.isEmpty():
            self.pet.update(dirty.toAlignedRect())
        else:
            self.schedule()

    def rate_label(self, name, d):
        stale = self.c.is_quota_stale(name)
        stale_after = self.c.stale_after_for(name)
        if stale:
            return "数据过期"
        if d and d.balances:
            hint = self.c.burn.balance_eta(
                name, d.balances[0], account=d.account, stale=stale, stale_after=stale_after
            )
            return hint.split(" · ")[-1] if hint else "速率待采样"
        w = remaining(name, d)
        if not w:
            return "暂无数据"
        if w.percent is None:
            return "按次数计量"
        rate = self.c.burn.window_rate(
            name, w, account=d.account if d else "", stale=stale, stale_after=stale_after
        )
        return f"消耗 {rate:.1f}%/时" if rate else "速率待采样"

    def tooltip(self, name):
        c = self.c
        d = c.data.get(name)
        lines = [name + ("  ·  任务中" if c.sources[name] else "")]
        if name in c.errors:
            lines.append(c.errors[name])
        elif c.connection_state(name) == "stale":
            lines.append("缓存数据，等待刷新")
        if d:
            for w in visible_windows(name, d.windows):
                lines.append(f"{w.group}  {w.period}    {w.value}    {w.countdown()}")
                if w.reset_tip():
                    lines.append(w.reset_tip())
            for b in d.balances:
                lines.append(f"{b.currency}    {b.money(b.total, precise=True)}")
                lines.append(f"充值 {b.money(b.paid)}    赠金 {b.money(b.gift)}")
            hint = c.burn.platform_hint(
                name, d, stale=c.is_quota_stale(name), stale_after=c.stale_after_for(name)
            )
            if hint:
                lines.append(hint)
            lines.append("上次更新  " + time.strftime("%H:%M:%S", time.localtime(d.timestamp)))
        else:
            lines.append("暂无额度数据")
        return "<br>".join(escape(line) for line in lines)

    def show_tip(self, event):
        if self.pet.behavior.edge or self.pet.behavior.mode == "pet":
            return False
        for name, box in self.items():
            if box.contains(event.pos()):
                QToolTip.showText(event.globalPos(), self.tooltip(name), self.pet, box.toAlignedRect())
                return True
        return False

    def paint(self, p):
        # A heartbeat changes only the dots. Cache the layout and text between data updates.
        if self.tweens:
            self._layer = None
            self._draw(p)
        else:
            ratio = self.pet.devicePixelRatioF()
            key = (
                self.pet._capsule_sig,
                self.mode,
                tuple(self.names),
                self.hover,
                self.pet.width(),
                ratio,
                self.pet.behavior.palette,
                int(time.time() // 60),
            )
            if self._layer is None or key != self._layer_key:
                layer = QPixmap(math.ceil(self.pet.width() * ratio), math.ceil(self.height * ratio))
                layer.setDevicePixelRatio(ratio)
                layer.fill(Qt.transparent)
                with QPainter(layer) as painter:
                    painter.setRenderHint(QPainter.Antialiasing)
                    painter.setPen(Qt.NoPen)
                    self._draw(painter)
                self._layer = layer
                self._layer_key = key
            p.drawPixmap(0, 0, self._layer)
        for name, rect in self.items():
            if not self.c.sources[name]:
                continue
            dot = QPointF(rect.right() - 8, rect.top() + (8 if self.mode == "compact" else 11))
            color = self._color(name, self.c.data.get(name))
            p.setPen(Qt.NoPen)
            glow = QColor(color)
            glow.setAlphaF(0.17 + 0.12 * math.sin(time.monotonic() * 3.6))
            p.setBrush(glow)
            p.drawEllipse(dot, 5, 5)
            p.setBrush(QColor(color))
            p.drawEllipse(dot, 2.4, 2.4)

    def _color(self, name, d):
        pal = self.pet.behavior.palette
        if (
            not d
            or name in self.c.errors
            or time.time() - d.timestamp > max(360, self.c.idle_interval(name) + 60)
        ):
            return pal.muted
        level = d.alert(self.c.limits)
        return pal.error if level == 2 else pal.warning if level else pal.platforms[name]

    def _draw(self, p):
        self.draw_count += 1
        pal = self.pet.behavior.palette
        box = self.rect()
        for dy, a in [(3, 12), (1, 21)]:
            p.setBrush(QColor(24, 21, 52, a))
            p.drawRoundedRect(box.translated(0, dy), 18, 18)
        p.setBrush(QColor(pal.colors[1]))
        p.setPen(QPen(QColor(pal.border), 1))
        p.drawRoundedRect(box, 18, 18)
        now = time.monotonic()
        for i, (name, r) in enumerate(self.items()):
            p.save()
            p.setClipRect(r)
            p.translate(r.topLeft())
            width, h = r.width(), r.height()
            d = self.c.data.get(name)
            v, percent, _ = summary(name, d)
            current = self.current(name, now)
            active = bool(self.c.sources[name])
            level = d.alert(self.c.limits) if d else 0
            color = self._color(name, d)
            focus = active and self.mode == "dynamic"
            if focus or level or self.hover == name:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(mix(pal.surface, color, 0.16 if focus else 0.09)))
                p.drawRoundedRect(QRectF(1, 0, width - 2, h), 14, 14)
            elif i:
                p.setPen(QPen(QColor(pal.border), 1))
                p.drawLine(QPointF(0.5, 8), QPointF(0.5, h - 8))

            def text(s, x, y, w, size, ink, weight=600, align=LEFT):
                p.setPen(QColor(ink))
                p.setFont(font(size, weight))
                while size > 9 and p.fontMetrics().horizontalAdvance(s) > w:
                    size -= 1
                    p.setFont(font(size, weight))
                p.drawText(
                    QRectF(x, y, w, size + 6),
                    align,
                    p.fontMetrics().elidedText(s, Qt.ElideRight, int(w)),
                )

            if name in self.tweens and d:
                if percent is not None:
                    v = f"{current:.0f}%"
                elif d.balances:
                    b = d.balances[0]
                    v = b.money(str(current), precise=True)
            if self.mode == "compact":
                draw(p, name, QRectF(5, 7, 18, 18), color, dark=pal.dark, muted=(color == pal.muted))
                text(v, 26, 6, width - 29, 14, color, 700)
            else:
                mid = 22 if self.mode == "detail" else h / 2
                arc = QRectF(7, mid - 12, 24, 24)
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(QColor(mix(pal.surface, color, 0.18)), 2.5))
                p.drawEllipse(arc)
                if percent is not None:
                    p.setPen(QPen(QColor(color), 2.5, Qt.SolidLine, Qt.RoundCap))
                    p.drawArc(arc, 1440, -round((current if current is not None else percent) * 57.6))
                draw(p, name, arc.adjusted(4, 4, -4, -4), color, dark=pal.dark, muted=(color == pal.muted))
                text(name, 37, mid - 20, width - 41 - (7 if active else 0), 11, pal.muted, 500)
                text(v, 37, mid - 5, width - 40, 17 if focus else 15, color, 700)
            if self.mode == "detail":
                wins = visible_windows(name, d.windows) if d else []
                if wins:
                    for j, w in enumerate(wins[:2]):
                        text(w.period, 7, 42 + 15 * j, width * 0.56, 10, pal.muted, 400)
                        text(
                            w.value,
                            width * 0.54,
                            42 + 15 * j,
                            width * 0.46 - 7,
                            10,
                            pal.ink,
                            600,
                            Qt.AlignRight | Qt.AlignVCenter,
                        )
                elif d and d.balances:
                    b = d.balances[0]
                    text("充值  " + b.money(b.paid), 7, 42, width - 14, 10, pal.muted)
                    text("赠金  " + b.money(b.gift), 7, 57, width - 14, 10, pal.muted)
                text(self.rate_label(name, d), 7, 73, width - 14, 10, color)
            p.restore()

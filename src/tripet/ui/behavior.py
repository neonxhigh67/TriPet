"""Desktop preferences and visibility coordination for a single pet window."""

import random
import time
from datetime import datetime

import pywintypes
from PySide6.QtCore import QObject, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QGuiApplication
from PySide6.QtWidgets import QSystemTrayIcon

from tripet.core.companion import companion_line, deepseek_discount
from tripet.system import desktop

from .style import SCHEMES, THEMES, Palette, theme_style

SIZES = (75, 100, 125, 150)
MODES = {"full": "完整模式", "capsule": "仅胶囊", "pet": "仅角色"}
OPACITIES = (100, 90, 80, 70, 60)
OPTIONS = {
    "auto_pet": "跟随活跃 AI 自动换宠",
    "music_link": "播放音乐时自动唱歌应援",
    "sound": "任务完成/审批轻提示音",
    "break_remind": "久坐与整点喝水提醒",
    "pixel_click": "透明区域点击穿透",
    "fullscreen": "全屏时自动让位",
    "snap": "拖到左右边缘收纳",
    "wander": "空闲时短距离漫游",
    "talk": "摸头时显示台词",
    "passthrough": "鼠标穿透（从托盘关闭）",
}
BREAK_INTERVAL = 3600  # 60 minutes continuous focus before gentle break nudge
LINES = {
    "Gemini": ("今天也要一起闪耀呀！", "猫猫键盘准备好啦。", "这里有一颗星星送给你！"),
    "GPT": ("摸摸龙角，灵感快来。", "让我在这里陪你一会儿。", "小翅膀准备好啦！"),
    "DeepSeek": ("为你泡了一杯海盐奶茶。", "咕噜咕噜，休息一下吧。", "收到，马上出发！"),
}


class Behavior(QObject):
    def __init__(self, pet):
        super().__init__(pet)
        self.pet = pet
        self.store = pet.controller.store
        self.theme = self.store.get("theme", "双子星")
        if self.theme not in THEMES:
            self.theme = "双子星"
        self.size = self.store.get("size", 100)
        if self.size not in SIZES:
            self.size = 100
        self.mode = self.store.get("display_mode", "full")
        if self.mode not in MODES:
            self.mode = "full"
        self.opacity = self.store.get("opacity", 100)
        if self.opacity not in OPACITIES:
            self.opacity = 100
        self.covered = False
        self.edge = None
        self.flags = {
            k: bool(
                self.store.get(
                    k,
                    k in ("music_link", "sound", "pixel_click", "fullscreen", "snap", "talk"),
                )
            )
            for k in OPTIONS
        }
        self.flags["passthrough"] = False
        self.flags["break_remind"] = self.pet.controller.proactive.config["categories"]["break_nudge"]
        self._last_presence = time.monotonic()
        self._journal_reset = self.pet.controller.journal.reset_at
        self._resumed = False
        self._presence_buf = 0.0
        self._presence_role = ""
        self._last_proactive_check = 0.0
        self.last_hour = datetime.now().hour
        self.hour_tokens = self.pet.controller.energy.tokens
        self.pet.controller.set_music(self.flags["music_link"])
        self.scheme = self.store.get("scheme", "system")
        if not isinstance(self.scheme, str) or self.scheme not in SCHEMES:
            self.scheme = "system"
        self.apply_theme()
        QGuiApplication.styleHints().colorSchemeChanged.connect(self.on_system_scheme)
        self.pet.setWindowOpacity(self.opacity / 100.0)
        self.watch = QTimer(self)
        self.watch.timeout.connect(self.check)
        self.watch.start(1200)
        self.walk = QTimer(self)
        self.walk.timeout.connect(self.step)
        self.next_walk = time.monotonic() + random.uniform(45, 90)

    @property
    def colors(self):
        return self.palette.colors

    @property
    def focus_since(self):
        return self.pet.controller.proactive._focus_anchor

    @focus_since.setter
    def focus_since(self, value):
        self.pet.controller.proactive._focus_anchor = float(value)

    def on_system_scheme(self, scheme):
        if self.scheme == "system":
            self.apply_theme()

    def change_scheme(self, scheme):
        if scheme in SCHEMES:
            self.scheme = scheme
            self.store.set("scheme", scheme)
            self.apply_theme()

    def apply_theme(self):
        dark = self.scheme == "dark" or (
            self.scheme == "system" and QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
        )
        self.palette = Palette(self.theme, dark)
        self.pet.setStyleSheet(theme_style(self.palette))
        self.pet.panel.restyle(self.palette)
        self.pet.update()
        self.pet.panel.update()
        if hasattr(self.pet, "bubble"):
            self.pet.bubble.update()
        if getattr(self.pet, "_chat_bubble", None) is not None:
            self.pet._chat_bubble.restyle(self.palette)
        if getattr(self.pet, "_task_center", None) is not None:
            self.pet._task_center.restyle(self.palette)
        if hasattr(self.pet, "multipet"):
            self.pet.multipet.apply_appearance()

    def change_theme(self, name):
        self.theme = name
        self.store.set("theme", name)
        self.apply_theme()

    def change_mode(self, mode):
        if mode not in MODES or mode == self.mode:
            return
        old = self.mode
        bottom = self.pet.geometry().bottom()
        top = self.pet.y()
        self.mode = mode
        self.store.set("display_mode", mode)
        self.expand()
        self.layout()
        self.pet.sync_pause_state()
        if old != "capsule" and mode != "capsule":
            self.pet.move(self.pet.x(), bottom - self.pet.height() + 1)
        else:
            self.pet.move(self.pet.x(), top)
        self.pet.save_position(False)
        self.pet.update()

    def change_opacity(self, value):
        if value not in OPACITIES:
            return
        self.opacity = value
        self.store.set("opacity", value)
        self.pet.setWindowOpacity(value / 100.0)
        if hasattr(self.pet, "bubble"):
            self.pet.bubble.setWindowOpacity(value / 100.0)
        if getattr(self.pet, "_chat_bubble", None) is not None:
            self.pet._chat_bubble.setWindowOpacity(value / 100.0)
        if hasattr(self.pet, "multipet"):
            self.pet.multipet.apply_appearance()

    def resize(self, size):
        self.size = size
        self.store.set("size", size)
        bottom = self.pet.geometry().bottom()
        self.layout()
        if self.mode != "capsule":
            self.pet.move(self.pet.x(), bottom - self.pet.height() + 1)
        self.pet.save_position(False)
        if hasattr(self.pet, "multipet"):
            self.pet.multipet.apply_appearance()

    def layout(self):
        p = self.pet
        height = round(183 * self.size / 100)
        cap = p.capsule.height
        if self.mode == "capsule":
            p.setFixedSize(p.capsule.width, cap)
            p.sprite.hide()
        elif self.mode == "pet":
            p.setFixedSize(344, height)
            p.sprite.setGeometry(0, 0, 344, height)
            if not self.edge:
                p.sprite.show()
        else:
            p.setFixedSize(344, cap + height)
            p.sprite.setGeometry(0, cap, 344, height)
            if not self.edge:
                p.sprite.show()
        if hasattr(p, "behavior"):
            p.capsule.schedule()
        if hasattr(p, "bubble"):
            p.bubble.reposition()

    def option(self, key, value):
        if key == "passthrough":
            if value and not QSystemTrayIcon.isSystemTrayAvailable():
                return
            self.expand()
            try:
                value = desktop.mouse_passthrough(int(self.pet.winId()), value)
            except pywintypes.error:
                return
            if hasattr(self.pet, "multipet"):
                self.pet.multipet.set_passthrough(value)
        else:
            self.store.set(key, value)
        self.flags[key] = value
        if key == "auto_pet":
            self.pet.sync()
        if key == "snap" and not value:
            self.expand()
        if key == "music_link":
            self.pet.controller.set_music(value)
        if key == "break_remind":
            self.pet.controller.proactive.set_category("break_nudge", bool(value))
            self.pet.controller.proactive.reset_focus_timer()
        if key == "fullscreen":
            self.check()

    def menu(self, m):
        from .capsule import MODES as LAYOUTS

        sub = m.addMenu("桌面偏好")
        layouts = sub.addMenu("胶囊布局")
        for key, text in LAYOUTS.items():
            action = layouts.addAction(text)
            action.setCheckable(True)
            action.setChecked(self.pet.capsule.mode == key)
            action.triggered.connect(lambda checked=False, k=key: self.pet.capsule.configure(mode=k))
        scheme_menu = sub.addMenu("外观模式")
        for key, text in SCHEMES.items():
            a = scheme_menu.addAction(text)
            a.setCheckable(True)
            a.setChecked(key == self.scheme)
            a.triggered.connect(lambda checked=False, v=key: self.change_scheme(v))
        mode_menu = sub.addMenu("显示模式")
        for key, text in MODES.items():
            a = mode_menu.addAction(text)
            a.setCheckable(True)
            a.setChecked(key == self.mode)
            a.triggered.connect(lambda checked=False, v=key: self.change_mode(v))
        for title, choices, current, change in (
            ("透明度", OPACITIES, self.opacity, self.change_opacity),
            ("主题", THEMES, self.theme, self.change_theme),
            ("角色大小", SIZES, self.size, self.resize),
        ):
            group = sub.addMenu(title)
            for choice in choices:
                a = group.addAction(choice if isinstance(choice, str) else f"{choice}%")
                a.setCheckable(True)
                a.setChecked(choice == current)
                a.triggered.connect(lambda checked=False, fn=change, v=choice: fn(v))
        sub.addSeparator()
        for key, text in OPTIONS.items():
            action = sub.addAction(text)
            action.setCheckable(True)
            action.setChecked(self.flags[key])
            action.triggered.connect(lambda checked, k=key: self.option(k, checked))

    def expand(self):
        if self.edge:
            self.edge = None
            if self.mode != "capsule":
                self.pet.sprite.show()
            self.pet.sync_pause_state()
            self.pet.sync_bubble()
            self.pet.update()

    def fold(self, area):
        p = self.pet
        if not self.flags["snap"] or self.flags["passthrough"]:
            return
        if p.x() <= area.left() + 10:
            self.edge = "left"
            p.move(area.left(), p.y())
        elif p.geometry().right() >= area.right() - 10:
            self.edge = "right"
            p.move(area.right() - p.width() + 1, p.y())
        if self.edge:
            p.panel.hide()
            p.bubble.hide()
            if getattr(p, "_chat_bubble", None) is not None:
                p._chat_bubble.hide()
            p.sprite.hide()
            p.sync_pause_state()
            p.update()

    def paint_tab(self, painter):
        x = 0 if self.edge == "left" else self.pet.width() - 34
        y = self.pet.height() // 2 - 39
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(self.colors[3]))
        painter.drawRoundedRect(QRectF(x, y, 34, 78), 14, 14)
        painter.setPen(QColor(self.colors[4]))
        painter.setFont(QFont("Segoe UI Symbol", 13))
        painter.drawText(QRectF(x, y + 4, 34, 34), Qt.AlignCenter, "✦")
        painter.setPen(QColor("white"))
        painter.drawText(
            QRectF(x, y + 36, 34, 32),
            Qt.AlignCenter,
            str(self.pet.unread) if self.pet.unread else ("›" if x == 0 else "‹"),
        )

    def check(self):
        p = self.pet
        if p.closing or p.sleeping or p.stashed or not p.testAttribute(Qt.WA_WState_Created):
            return
        covered = self.flags["fullscreen"] and desktop.foreground_covers(int(p.winId()))
        if covered != self.covered:
            self.covered = covered
            p.pause(p.sleeping, p.sleep_reason)
            if covered:
                self.focus_since = time.monotonic()
        if not covered and p.isVisible():
            # Watchdog: detect and recover if animation timer stops unexpectedly while active.
            if (
                not p.active_pause_reason()
                and p.sprite.isVisible()
                and p.sprite.cache is not None
                and not p.sprite.timer.isActive()
            ):
                p.sprite.tick()
                p.controller.diagnostics.record_unexpected_stop(recovered=p.sprite.timer.isActive())
            self.check_companion(force=False)
        if time.monotonic() >= self.next_walk and self.can_walk():
            self.next_walk = time.monotonic() + random.uniform(65, 125)
            area = p.screen().availableGeometry()
            delta = random.choice((-1, 1)) * random.randint(50, 110)
            if not area.contains(p.geometry().translated(delta, 0)):
                delta *= -1
            if area.contains(p.geometry().translated(delta, 0)):
                self.remaining = delta
                self.walk.start(34)

    def can_walk(self):
        p = self.pet
        return (
            self.flags["wander"]
            and not self.edge
            and p.isVisible()
            and not (
                p.panel.isVisible()
                or p.menu.isVisible()
                or p.underMouse()
                or p.press is not None
                or p.sprite.press is not None
            )
            and p.sprite.state.action() == "idle"
            and not (p.sprite.player and p.sprite.player.manual)
        )

    def step(self):
        if not self.remaining or not self.can_walk():
            self.walk.stop()
            return
        dx = 1 if self.remaining > 0 else -1
        self.remaining -= dx
        self.pet.move(self.pet.x() + dx, self.pet.y())

    def _reset_pending_presence(self):
        journal = self.pet.controller.journal
        if self._journal_reset != journal.reset_at:
            self._journal_reset = journal.reset_at
            self._presence_buf = 0.0
            self._last_presence = max(self._last_presence, journal.reset_at)

    def flush_presence(self):
        self._reset_pending_presence()
        if self._presence_buf > 0 and self._presence_role:
            self.pet.controller.journal.record_presence(self._presence_role, self._presence_buf)
        self._presence_buf = 0.0

    def resume_companion(self):
        self._resumed = True
        self._last_presence = time.monotonic()
        self._last_proactive_check = 0.0
        self.last_hour = datetime.now().hour
        self.pet.controller.proactive.reset_focus_timer()

    def check_companion(self, *, force: bool = True):
        p = self.pet
        self._reset_pending_presence()
        now_m = time.monotonic()
        delta = now_m - self._last_presence
        self._last_presence = now_m
        if (
            p.controller.journal.enabled
            and 0 < delta <= 30.0
            and p.isVisible()
            and not self.edge
            and not p.sleeping
        ):
            if self._presence_role and self._presence_role != p.name:
                self.flush_presence()
            self._presence_role = p.name
            self._presence_buf += delta
            if self._presence_buf >= 30.0:
                self.flush_presence()

        if not force and (now_m - self._last_proactive_check) < 15.0:
            return
        self._last_proactive_check = now_m

        suppressed = bool(
            self.covered or p.sleeping or p.stashed or self.edge or self._resumed or delta > 60
        )
        self._resumed = False
        stats = p.controller.energy
        disc = deepseek_discount()
        active_work = bool(p.controller.focus.primary is not None)
        idle_s = max(0.0, now_m - p.sprite.state.last)
        msg = p.controller.proactive.check_periodic(
            p.name,
            active_work=active_work,
            suppressed=suppressed,
            occupied=bool(p.note or (p.sprite.player and p.sprite.player.manual)),
            energy=stats,
            off_peak=disc.off_peak,
            countdown=disc.countdown,
            idle_seconds=idle_s,
        )
        if msg is not None and not p.note:
            p.show_proactive(msg)
            return
        if hasattr(p, "multipet"):
            p.multipet.maybe_banter()

        # Keep gentle hourly token encouragement when talk is enabled and no lifestyle alert fired.
        hour = datetime.now().hour
        if hour != self.last_hour:
            self.last_hour = hour
            if (
                self.flags.get("talk")
                and not suppressed
                and not p.controller.proactive.in_dnd()
                and not p.note
                and stats.tokens > self.hour_tokens
                and p.sprite.state.action() in ("idle", "music")
            ):
                self.hour_tokens = stats.tokens
                if line := companion_line(p.name, stats, kind="touch"):
                    msg = p.controller.proactive.trigger(
                        "idle_care",
                        f"idle_care:{datetime.now():%Y-%m-%d:%H}",
                        p.name,
                        context={"hourly_line": line},
                    )
                    if msg:
                        p.show_proactive(msg)

    def touched(self):
        c = self.pet.controller
        c.journal.record_interaction(self.pet.name, kind="touch")
        unlocked = c.nurture.on_interaction(self.pet.name, kind="touch")
        if self.flags["talk"] and not self.pet.note:
            if unlocked:
                self.pet.note = f"好感提升！已解锁特别互动「{unlocked[0]}」✦"
            else:
                stats = c.energy
                line = None
                if stats.tokens > 0 and random.random() < 0.55:
                    line = companion_line(self.pet.name, stats, kind="touch")
                self.pet.note = line or random.choice(
                    LINES.get(self.pet.name, ("我在这里。", "今天也辛苦啦！"))
                )
            self.pet.note_kind = "note"
            self.pet.note_timer.start(3600)
            self.pet.sync_bubble()
            self.pet.update()

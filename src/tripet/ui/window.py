import time
from ctypes import wintypes

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QCursor, QGuiApplication, QIcon, QPainter
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon, QWidget

from tripet.core.companion import short_tokens
from tripet.pet.character import BUILTINS, CAT_POSES, characters
from tripet.pet.engine import Sprite
from tripet.pet.local_packs import DRAGON, LEGACY_NAMES, STARCAT, WHALE
from tripet.pet.player import balance_clip
from tripet.providers.activity import LABELS
from tripet.system.desktop import clamp_window, copy_resume, open_thread
from tripet.system.sound import play_chime

from .behavior import Behavior
from .bubble import Bubble
from .capsule import Capsule, summary
from .multipet import HARNESS_BY_PET, MULTIPET_MODES, MultiPetManager
from .panel import Panel
from .style import COLORS

HARNESS_PETS = {"Codex": DRAGON, "Antigravity": STARCAT, "DeepSeek": WHALE}
WM_NCHITTEST = 0x0084
HTTRANSPARENT = -1


class PetWindow(QWidget):
    def __init__(self, controller):
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.controller = controller
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFixedSize(344, 245)
        self.setWindowTitle("TriPet")
        self.sprite = Sprite(self)
        self.sprite.setGeometry(0, 62, 344, 183)
        self.sprite.moved.connect(self.move)
        self.sprite.dropped.connect(self.save_position)
        self.sprite.failed.connect(self.fallback)
        self.note = ""
        self.note_kind = "note"
        self.note_timer = QTimer(self)
        self.note_timer.setSingleShot(True)
        self.note_timer.timeout.connect(self.clear_note)
        self.name = ""
        self.sleeping = False
        self.sleep_reason = ""
        self.stashed = False
        self.closing = False
        self.press = None
        self.focus_task = None
        self.unread = 0
        self._primary_key = None
        self._capsule_sig = None
        self.tray = QSystemTrayIcon(self)
        self.tray.setToolTip("TriPet · 左键显示 / 隐藏，右键菜单")
        self.tray.activated.connect(self.tray_action)
        self.tray.messageClicked.connect(self.open_task_center)
        self.menu = QMenu(self)
        self.tray.setContextMenu(self.menu)
        self.menu.aboutToShow.connect(self.make_menu)
        self.capsule = Capsule(self)
        self.setMouseTracking(True)
        self.panel = Panel(self)
        self.bubble = Bubble(self)
        self._chat_bubble = None
        self._task_center = None
        self._proactive_event_id = ""
        self.behavior = Behavior(self)
        self.behavior.layout()
        self.multipet = MultiPetManager(self)
        self.sprite.touched.connect(self.behavior.touched)
        self.sprite.double_clicked.connect(self.toggle_chat_bubble)
        self.choose(controller.store.get("pet", DRAGON))
        controller.changed.connect(self.sync)
        controller.alert.connect(self.notify)
        controller.proactive_ready.connect(self._apply_proactive_polish)
        controller.chat.activity.connect(self.chat_action)
        area = QGuiApplication.primaryScreen().availableGeometry()
        pos = controller.store.get(
            "position", [area.right() - self.width() - 20, area.bottom() - self.height() - 24]
        )
        self.move(*pos)
        self.clamp()
        self.sync()

    def pick_pet(self, name):
        # Explicitly choosing a character locks the appearance, not the task focus.
        if self.behavior.flags.get("auto_pet"):
            self.behavior.option("auto_pet", False)
        self.choose(name)
        self.sync()

    def choose(self, name, *, force=False):
        from tripet.pet.arrangement import Arrangement, identity

        name = LEGACY_NAMES.get(name, name)
        options = characters(self.controller.store)
        target_name = name if name in options else DRAGON
        source = options[target_name]
        if (
            not force
            and target_name == self.name
            and self.sprite._source == source
            and self.sprite.cache
        ):
            return
        self.name = target_name
        try:
            self.sprite.load(source)
            if self.sprite.player:
                self.arrangement_id = identity(self.name, source, self.controller.store)
                self.sprite.player.configure(
                    Arrangement.read(self.controller.store, self.arrangement_id)
                )
        except (ValueError, OSError, KeyError):
            self.fallback()
            return
        self.update_character()

    def fallback(self):
        if self.name not in BUILTINS:
            self.name = DRAGON
        self.sprite.load(BUILTINS[self.name])
        self.update_character()
        self.notify("warning", "本地素材不可用，已切换内置立绘")

    def update_character(self):
        self.behavior.layout()
        self.controller.store.set("pet", self.name)
        from PySide6.QtGui import QPixmap

        img = self.sprite.cache.frame
        if self.sprite.player and img.width() > img.height():
            img = img.copy((img.width() - img.height()) // 2, 0, img.height(), img.height())
        icon = QIcon(QPixmap.fromImage(img))
        self.tray.setIcon(icon)
        self.setWindowIcon(icon)
        if self.sprite.player:
            self.panel.cache_pet_thumb(self.name, self.sprite.player.pack, img)
        self._capsule_sig = None
        self.update()
        if self.panel._chat is not None:
            self.panel._chat.sync_primary_role()
        if self.panel.isVisible() and self.panel.page == 4:
            self.panel.select(4 if self.sprite.player else 2)
        if self.panel.isVisible() and self.panel.page == 5:
            self.panel.chat.changed()
        if self._chat_bubble is not None:
            self._chat_bubble.sync_primary_role()
            if self._chat_bubble.isVisible():
                self._chat_bubble.sync_view()
        if hasattr(self, "multipet"):
            self.multipet.on_primary_changed()

    @property
    def chat_bubble(self):
        if self._chat_bubble is None:
            from .chat_bubble import ChatBubble

            self._chat_bubble = ChatBubble(self)
        return self._chat_bubble

    @property
    def task_center(self):
        if self._task_center is None:
            from .task_center import TaskCenterWindow

            self._task_center = TaskCenterWindow(self)
        return self._task_center

    def open_task_center(self, *, platform=None, project=None, status=None):
        if not self.sleeping:
            if self.stashed:
                self.restore()
            self.task_center.open_center(platform=platform, project=project, status=status)

    def open_chat_bubble(self, role=None, anchor=None):
        if self.panel.isVisible() and self.panel.page == 5:
            if self.panel._chat is not None:
                self.controller.chat.set_draft(self.panel._chat.entry.toPlainText())
            self.panel.hide()
        self.chat_bubble.open_chat(role=role, anchor=anchor)

    def toggle_chat_bubble(self):
        if (
            self._chat_bubble is not None
            and self._chat_bubble.isVisible()
            and self._chat_bubble.target_role == self.name
        ):
            self._chat_bubble.hide()
        else:
            self.open_chat_bubble(role=self.name, anchor=self)

    def make_menu(self):
        m = self.menu
        for action in m.actions():
            if action.menu():
                action.menu().deleteLater()
        m.clear()
        m.addAction(
            "显示桌宠" if self.stashed else "隐藏到托盘", self.restore if self.stashed else self.stash
        )
        m.addAction("额度详情", lambda: self.show_panel(0))
        m.addAction("立即刷新", lambda: self.controller.poll(True))
        m.addAction("用量统计", lambda: self.show_panel(1))
        total_unread = max(self.unread, self.controller.task_history.unread_count())
        m.addAction(
            f"多平台任务中心 ({total_unread})" if total_unread else "多平台任务中心",
            self.open_task_center,
        )
        m.addAction(
            f"任务列表 ({self.unread})" if self.unread else "任务列表",
            lambda: self.show_panel(6),
        )
        m.addAction("和桌宠聊天", lambda: self.show_panel(5, chat_role=self.name))
        m.addAction("快捷气泡聊天", lambda: self.open_chat_bubble(role=self.name, anchor=self))
        pets = m.addMenu("切换角色")
        follow = pets.addAction("跟随主任务自动换宠")
        follow.setCheckable(True)
        follow.setChecked(self.behavior.flags.get("auto_pet", False))
        follow.triggered.connect(lambda checked: self.behavior.option("auto_pet", checked))
        pets.addSeparator()
        for name in characters(self.controller.store):
            a = pets.addAction(name.replace("&", "&&"))
            a.setCheckable(True)
            a.setChecked(name == self.name)
            a.triggered.connect(lambda checked=False, n=name: self.pick_pet(n))
        pets.addAction("导入图片…", lambda: self.show_panel(2))
        mp = m.addMenu("多宠协作")
        for mkey, mlabel in MULTIPET_MODES.items():
            a = mp.addAction(mlabel)
            a.setCheckable(True)
            a.setChecked(self.multipet.mode == mkey)
            a.triggered.connect(lambda checked=False, k=mkey: self.multipet.set_mode(k))
        mp.addSeparator()
        for r in self.multipet.available_secondary_roles():
            if r in self.multipet.companions:
                mp.addAction(f"暂时隐藏 {r}", lambda checked=False, role=r: self.multipet.hide_pet(role))
                mp.addAction(f"解散 {r}", lambda checked=False, role=r: self.multipet.dismiss(role))
            else:
                mp.addAction(f"召回 {r} 同屏", lambda checked=False, role=r: self.multipet.summon(role))
        if self.multipet.companions:
            mp.addSeparator()
            mp.addAction("集合到主宠旁", self.multipet.gather)
            mp.addAction("恢复各自布局", self.multipet.restore_layout)
            mp.addAction("一键退回单宠", self.multipet.return_to_single)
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
        if self.sprite.player:
            m.addAction("动作图鉴", lambda: self.show_panel(4))
        if self.behavior.edge:
            m.addAction("展开桌宠", self.behavior.expand)
        self.behavior.menu(m)
        m.addAction("设置", lambda: self.show_panel(3))
        m.addSeparator()
        m.addAction("退出 TriPet", self.shutdown)

    def reload_packs(self):
        from tripet.pet.local_packs import dragon_pack, tripet_pack, whale_pack

        for loader in (dragon_pack, whale_pack, tripet_pack):
            loader.cache_clear()
        self.choose(self.name, force=True)
        if hasattr(self, "multipet"):
            self.multipet.reload_packs()

    def perform(self, key):
        self.behavior.expand()
        if self.stashed:
            self.restore()
        self.sprite.play(key)

    def quota_action(self):
        if self.name == DRAGON:
            self.sprite.play("quota")
        elif self.name == STARCAT and self.sprite.player:
            d = self.controller.data.get("Antigravity")
            if "Antigravity" in self.controller.errors or not d or time.time() - d.timestamp > 360:
                return
            low = bool(d and any(w.percent is not None and w.percent <= 20 for w in d.windows))
            if low and "warning" in self.sprite.player.pack.clips:
                self.sprite.play("warning")
            elif "quota" in self.sprite.player.pack.clips:
                self.sprite.play("quota")
        elif self.name == WHALE:
            value = balance_clip(self.controller.data.get("DeepSeek"), self.controller.limits)
            if value and "DeepSeek" not in self.controller.errors:
                self.sprite.play(value)

    def contextMenuEvent(self, e):
        self.menu.popup(e.globalPos())

    def tray_action(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.restore() if self.stashed else self.stash()

    def active_pause_reason(self) -> str:
        """Return the highest-priority reason animation is legitimately paused, or ''."""
        if self.sleeping:
            return self.sleep_reason or "locked"
        if self.stashed:
            return "stashed"
        if self.behavior.covered:
            return "fullscreen"
        if self.behavior.edge:
            return "edge"
        if self.behavior.mode == "capsule":
            return "capsule"
        return ""

    def sync_pause_state(self):
        reason = self.active_pause_reason()
        self.controller.diagnostics.record_pause(bool(reason), reason)
        self.capsule.schedule()

    def stash(self):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.stashed = True
        self.pause(self.sleeping, self.sleep_reason)

    def restore(self):
        self.stashed = False
        self.pause(self.sleeping, self.sleep_reason)
        self.clamp()

    def pause(self, sleeping, reason=None):
        was_paused = self.controller.paused
        self.sleeping = bool(sleeping)
        if self.sleeping:
            self.sleep_reason = reason or self.sleep_reason or "locked"
        else:
            self.sleep_reason = ""
        flag = self.stashed or self.sleeping or self.behavior.covered
        self.sync_pause_state()
        self.controller.pause(flag, fullscreen=self.behavior.covered)
        self.capsule.schedule()
        if flag:
            self.behavior.flush_presence()
            self._proactive_event_id = ""
            self.note = ""
            self.note_timer.stop()
            self.panel.hide()
            self.bubble.hide()
            if self._chat_bubble is not None:
                self._chat_bubble.hide()
            if hasattr(self, "multipet"):
                self.multipet.pause(True)
            self.hide()
        else:
            if was_paused:
                self.behavior.resume_companion()
            self.show()
            self.sync_bubble()
            if hasattr(self, "multipet"):
                self.multipet.pause(False)

    def show_panel(self, n, *, chat_role=None):
        if not self.sleeping:
            if self.stashed:
                self.restore()
            self.behavior.expand()
            if n == 5 and self._chat_bubble is not None and self._chat_bubble.isVisible():
                self.controller.chat.set_draft(self._chat_bubble.entry.toPlainText())
                self._chat_bubble.hide()
            self.panel.show_page(n, chat_role=chat_role)
            if n == 0:
                self.quota_action()

    def clamp(self):
        clamp_window(self)

    def save_position(self, snap=True):
        self.clamp()
        if snap:
            self.behavior.fold(self.screen().availableGeometry())
        self.controller.store.set("position", [self.x(), self.y()])
        if snap and self.panel.isVisible():
            self.panel.show_page(self.panel.page)

    def _compute_capsule_sig(self):
        c = self.controller
        now = time.time()
        parts = [
            self.behavior.mode,
            self.behavior.edge,
            self.behavior.theme,
            self.behavior.scheme,
            self.behavior.palette.dark,
            self.unread,
            c.active_harness,
            self.capsule.mode,
            tuple(self.capsule.order),
            tuple(sorted(self.capsule.hidden)),
        ]
        for name in COLORS:
            d = c.data.get(name)
            v, pct, _ = summary(name, d)
            stale_after = max(360, c.idle_interval(name) + 60)
            stale = name in c.errors or bool(d and now - d.timestamp > stale_after)
            cur = (
                (
                    tuple(d.windows),
                    tuple(d.balances),
                    d.alert(c.limits),
                    d.timestamp if self.capsule.mode == "detail" else None,
                )
                if d
                else None
            )
            parts.append((name, v, pct, stale, bool(c.sources[name]), cur))
        return tuple(parts)

    def sync_primary_task(self):
        c = self.controller
        main = c.focus.primary
        if hasattr(self, "multipet") and self.multipet.companions:
            delegated = {HARNESS_BY_PET[r] for r in self.multipet.companions if r in HARNESS_BY_PET}
            primary_task = c.focus.pick_excluding(delegated)
        else:
            primary_task = main
        key = primary_task.key if primary_task else None
        previous = self._primary_key
        self._primary_key = key
        state = self.sprite.state
        state.task = primary_task.state if primary_task else "idle"
        if primary_task and (key != previous or primary_task.state == "waiting") and not state.drag:
            state.until = 0
            player = self.sprite.player
            if player and player.manual and (previous or primary_task.state == "waiting"):
                player.manual = False
            if player and previous is None and primary_task.state != "waiting" and not player.manual:
                cue = player.select("started")
                if cue != "idle":
                    self.sprite.play(cue)

    def sync(self):
        c = self.controller
        c.refresh_focus()
        main = c.focus.primary
        self.focus_task = (
            next((t for t in c.tasks if t.sid == main.sid), None)
            if main and main.platform == "Codex"
            else None
        )
        if not main:
            self.focus_task = next((t for t in c.tasks if t.unread), None)
        if main and self.behavior.flags.get("auto_pet"):
            target = HARNESS_PETS.get(main.platform)
            if target and target != self.name:
                self.choose(target)
        if hasattr(self, "multipet"):
            self.multipet.sync(update_primary=False)
        self.sync_primary_task()
        self.sprite.state.music = bool(self.behavior.flags.get("music_link") and c.media.playing)
        self.unread = sum(t.unread for t in c.tasks)
        tips = []
        for name in COLORS:
            v, _, detail = summary(name, c.data.get(name))
            mode = " · 任务中" if c.sources[name] else ""
            burn = c.burn.platform_hint(
                name,
                c.data.get(name),
                stale=c.is_quota_stale(name),
                stale_after=c.stale_after_for(name),
            )
            burn_str = f" · {burn}" if burn else ""
            tips.append(f"{name}  {v}  {detail}{mode}{burn_str}  {c.errors.get(name, '')}".rstrip())
        if c.energy.tokens > 0:
            tips.append(f"今日专注 {c.energy.focus_text} · {short_tokens(c.energy.tokens)} Token")
        if self.sprite.state.music:
            tips.append(f"♪ {c.media.label}")
        self.setToolTip("\n".join(tips) + "\n点击展开详情 · 右键菜单")
        self.sync_bubble()
        self.capsule.sync()
        sig = self._compute_capsule_sig()
        if sig != self._capsule_sig:
            self._capsule_sig = sig
            if not self.behavior.edge and self.behavior.mode != "pet":
                self.update(0, 0, self.width(), self.capsule.height)

    def sync_bubble(self):
        c = self.controller
        t = self.focus_task
        main = c.focus.primary
        if main:
            waiting = sum(r.state == "waiting" and r.key != main.key for r in c.focus.rows)
            warning = main.state == "waiting" or waiting
            info = f"{main.platform} · {LABELS[main.state]}"
            if waiting:
                info += f" · 另有{waiting}项待确认"
            elif main.title:
                info += f" · {main.title}"
            self.bubble.set_content(info, kind="warning" if warning else "task", unread=self.unread)
            return
        if self.note:
            self.bubble.set_content(self.note, kind=self.note_kind, unread=0)
            return
        if t and t.unread:
            self.bubble.set_content(
                LABELS[t.state] + " · " + t.title,
                kind="warning" if t.state == "error" else "task",
                unread=self.unread,
            )
            return
        if self.sprite.state.music:
            track = c.media.label
            if track and track != self.bubble.dismissed_track:
                self.bubble.set_content(track, kind="music", unread=0)
                return
        else:
            self.bubble.dismissed_track = ""
        self.bubble.set_content("")

    def _apply_proactive_polish(self, event_id: str, text: str):
        if (
            event_id
            and event_id == self._proactive_event_id
            and self.note
            and text
            and self.controller.proactive.config["ai_lines_enabled"]
        ):
            self.note = text
            self.sync_bubble()
            self.update()

    def show_proactive(self, msg):
        """Display a local proactive companion message (lifestyle or task-aware)."""
        busy = self.controller.focus.primary is not None
        if not busy and msg.action:
            self.sprite.state.flash(msg.action, 2.8)
            if self.sprite.player and msg.action in self.sprite.player.pack.clips:
                self.sprite.play(msg.action)
        if msg.chime:
            play_chime(msg.chime, enabled=self.behavior.flags.get("sound", True))
        self._proactive_event_id = msg.event_id
        self.note = msg.text
        self.note_kind = msg.kind
        self.note_timer.start(5500)
        self.sync_bubble()
        self.update()
        if msg.ai_prompt:
            self.controller.polish_proactive(msg)

    def notify(self, mode, msg):
        busy = self.controller.focus.primary is not None
        if not busy:
            self.sprite.state.flash(mode, 3)
        if mode in ("happy", "warning", "waiting", "error"):
            play_chime(
                "done" if mode == "happy" else "warning",
                enabled=self.behavior.flags.get("sound", True),
            )
        if busy:
            # A background completion may add a line but never replace the current work animation.
            if mode == "waiting":
                self.sync_bubble()
                return
        elif "任务完成" in msg or "任务异常" in msg:
            if self.sprite.player:
                self.sprite.play(self.sprite.player.select(mode))
        elif msg.startswith("DeepSeek") and self.name == WHALE:
            self.quota_action()
        elif msg.startswith("Antigravity") and self.name == STARCAT and self.sprite.player:
            clip = "warning" if mode in ("warning", "error", "waiting") else "quota"
            if clip in self.sprite.player.pack.clips:
                self.sprite.play(clip)
        elif self.sprite.player:
            self.sprite.play(self.sprite.player.select(mode))

        # Enrich task completion and quota notices with role-tailored local companion lines when enabled.
        display_msg = msg
        proactive_msg = None
        plat = next((p for p in ("Codex", "Antigravity", "DeepSeek") if msg.startswith(p)), "")
        if mode == "happy" and "任务完成" in msg and plat:
            ev_id = self.controller.last_task_event.get(plat, "")
            if hasattr(self, "multipet"):
                self.multipet.on_task_completed(plat, event_id=ev_id)
            proactive_msg = self.controller.proactive.trigger(
                "task",
                ev_id or f"task:{plat}:{int(time.time())}",
                self.name,
                context={"platform": plat},
            )
        elif (
            mode in ("warning", "happy")
            and plat
            and ("剩余额度偏低" in msg or "余额偏低" in msg or "已恢复" in msg)
        ):
            rem, rst = self.controller.quota_brief(plat)
            proactive_msg = self.controller.proactive.trigger(
                "quota",
                f"quota:{plat}:{mode}:{rem}:{int(time.time() // 60)}",
                self.name,
                context={"platform": plat, "remaining": rem, "reset": rst, "recovered": mode == "happy"},
            )
        if proactive_msg is not None:
            display_msg = proactive_msg.text
            self._proactive_event_id = proactive_msg.event_id
            if proactive_msg.ai_prompt:
                self.controller.polish_proactive(proactive_msg)
        else:
            self._proactive_event_id = ""
        self.note = display_msg
        self.note_kind = "warning" if mode in ("warning", "waiting", "error") else "note"
        self.note_timer.start(4500)
        self.sync_bubble()
        self.update()

    def chat_action(self, action):
        role = self.controller.chat.role
        if role == self.name:
            if self.sprite.state.task != "idle":
                return
            target_sprite = self.sprite
        elif hasattr(self, "multipet") and role in self.multipet.companions:
            comp = self.multipet.companions[role]
            if comp.sprite.state.task != "idle":
                return
            target_sprite = comp.sprite
        else:
            return
        if action == "thinking":
            target_sprite.state.flash("thinking", 125)
        elif action == "replying":
            target_sprite.state.flash("replying", 125)
        elif target_sprite.state.special in ("thinking", "replying"):
            target_sprite.state.flash(action, 2.2 if action in ("happy", "error") else 0.1)
        if action in ("happy", "error") and target_sprite.player:
            target_sprite.play(target_sprite.player.select(action))

    def clear_note(self):
        self._proactive_event_id = ""
        self.note = ""
        self.note_kind = "note"
        self.sync_bubble()
        self.update()

    def moveEvent(self, e):
        super().moveEvent(e)
        if hasattr(self, "bubble") and self.bubble.text:
            self.bubble.reposition()
        if getattr(self, "_chat_bubble", None) is not None and self._chat_bubble.isVisible():
            self._chat_bubble.reposition()

    def showEvent(self, e):
        super().showEvent(e)
        self.capsule.schedule()
        if hasattr(self, "bubble"):
            self.sync_bubble()
        if hasattr(self, "multipet"):
            self.multipet.sync_visibility()

    def hideEvent(self, e):
        super().hideEvent(e)
        self.capsule.schedule()
        if hasattr(self, "bubble"):
            self.bubble.hide()
        if getattr(self, "_chat_bubble", None) is not None:
            self._chat_bubble.hide()

    def jump(self, t):
        if open_thread(t):
            self.controller.read(t)
            self.panel.hide()
        else:
            copy_resume(t)
            self.notify("warning", "已复制会话恢复命令")

    def event(self, e):
        if e.type() == QEvent.ToolTip and hasattr(self, "behavior") and self.capsule.show_tip(e):
            return True
        return super().event(e)

    def leaveEvent(self, e):
        if self.capsule.hover is not None:
            self.capsule.hover = None
            self.unsetCursor()
            self.update(self.capsule.rect().toAlignedRect())
        super().leaveEvent(e)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.press = e.globalPosition().toPoint()
            self.origin = self.pos()

    def mouseMoveEvent(self, e):
        if self.press is not None:
            self.move(self.origin + e.globalPosition().toPoint() - self.press)

        elif not self.behavior.edge and self.behavior.mode != "pet":
            hovered = next((n for n, box in self.capsule.items() if box.contains(e.position())), None)
            if hovered != self.capsule.hover:
                self.capsule.hover = hovered
                self.setCursor(Qt.PointingHandCursor if hovered else Qt.ArrowCursor)
                self.update(self.capsule.rect().toAlignedRect())

    def hit_test(self, pt):
        if self.behavior.edge:
            x = 0 if self.behavior.edge == "left" else self.width() - 34
            y = self.height() // 2 - 39
            return QRectF(x, y, 34, 78).contains(QPointF(pt))
        if self.behavior.mode in ("full", "capsule") and self.capsule.rect().contains(QPointF(pt)):
            return True
        if self.behavior.mode in ("full", "pet") and self.sprite.isVisible():
            sp = self.sprite.mapFromParent(pt)
            if self.sprite.rect().contains(sp) and self.sprite.hit_opaque(sp.x(), sp.y()):
                return True
        return False

    def nativeEvent(self, event_type, message):
        if (
            event_type == b"windows_generic_MSG"
            and self.behavior.flags.get("pixel_click")
            and not self.behavior.flags.get("passthrough")
            and self.press is None
            and self.sprite.press is None
        ):
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == WM_NCHITTEST:
                pt = self.mapFromGlobal(QCursor.pos())
                if not self.hit_test(pt):
                    return True, HTTRANSPARENT
        return super().nativeEvent(event_type, message)

    def mouseReleaseEvent(self, e):
        if self.press is None:
            return
        delta = e.globalPosition().toPoint() - self.press
        self.press = None
        if self.behavior.edge:
            self.behavior.expand()
        elif delta.manhattanLength() > 4:
            self.save_position()
        elif self.behavior.mode in ("full", "capsule") and self.capsule.rect().contains(e.position()):
            if self.panel.isVisible():
                self.panel.hide()
            else:
                self.show_panel(0)

    def closeEvent(self, e):
        if self.closing:
            e.accept()
        elif QSystemTrayIcon.isSystemTrayAvailable():
            e.ignore()
            self.stash()
        else:
            self.shutdown()

    def shutdown(self):
        self.closing = True
        self.behavior.flush_presence()
        self.controller.chat.stop()
        self.tray.hide()
        self.controller.pause(True)
        self.sprite.release()
        self.panel.hide()
        self.bubble.hide()
        if self._chat_bubble is not None:
            self._chat_bubble.hide()
        if self._task_center is not None:
            self._task_center.hide()
            self._task_center.deleteLater()
            self._task_center = None
        if hasattr(self, "multipet"):
            self.multipet.close_all()
        self.hide()
        if not self.controller.store.on_exit:
            self.controller.diagnostics.close()
        QApplication.quit()

    def paintEvent(self, event):
        # Sprite invalidations propagate to the translucent parent on every frame.
        if not self.behavior.edge and (
            self.behavior.mode == "pet" or event.rect().top() >= self.capsule.height
        ):
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        if self.behavior.edge:
            self.behavior.paint_tab(p)
            p.end()
            return
        if self.behavior.mode == "pet":
            p.end()
            return
        self.capsule.paint(p)
        p.end()

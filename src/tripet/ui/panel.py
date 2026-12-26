import gc
import time
from contextlib import suppress
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QPoint, QSize, Qt, QTimer, Slot
from PySide6.QtGui import QPixmap, QPixmapCache
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMenu,
    QMessageBox,
    QProgressBar,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from tripet import __version__
from tripet.core.assistant import ADVISORY_NOTICE, BUDGET_MODES, TASK_TYPES, recommend_models
from tripet.core.companion import deepseek_discount
from tripet.pet.character import BUILTINS, STARCAT, characters, import_pet
from tripet.pet.local_packs import Pack
from tripet.pet.player import preview
from tripet.providers.activity import LABELS
from tripet.providers.chat import resolve_model
from tripet.system import desktop, memory

from .accounts import AccountsDialog
from .capsule import visible_windows
from .chat import ChatPage
from .icons import icon, pix
from .settings import Settings
from .style import COLORS, ComboBox, button, card, label, mix, row
from .usage import Dashboard

MUTED = "#747990"
PURPLE = "#6454d6"
OK = "#197a5e"
ERR = "#ac5037"


class MotionPreview(QLabel):
    def __init__(self, sprite, title):
        super().__init__()
        self.sprite = sprite
        self.title = title
        self.setFixedHeight(132)
        self.setAlignment(Qt.AlignCenter)
        sprite.frame_changed.connect(self.refresh_frame)
        self.render_frame()

    @Slot()
    def refresh_frame(self):
        if self.isVisible():
            self.render_frame()

    def render_frame(self):
        player = self.sprite.player
        if not player:
            return
        ratio = self.devicePixelRatioF()
        picture = QPixmap.fromImage(player.frame).scaled(
            round(295 * ratio), round(132 * ratio), Qt.KeepAspectRatio, Qt.SmoothTransformation
        )
        picture.setDevicePixelRatio(ratio)
        self.setPixmap(picture)
        self.title.setText(player.pack.clips[player.key].title[:22])


class Panel(QWidget):
    def __init__(self, pet):
        super().__init__(
            pet,
            Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.pet = pet
        self.c = pet.controller
        self.page = -1
        self._heavy_view = False
        self._trim_pending = False
        self._released_cold_pages = False
        self._trim_timer = QTimer(self)
        self._trim_timer.setSingleShot(True)
        self._trim_timer.timeout.connect(self._trim_if_quiet)
        self._release_timer = QTimer(self)
        self._release_timer.setSingleShot(True)
        self._release_timer.timeout.connect(self._release_surface)
        self._page_sig = None
        self._pet_thumbs: dict[str, QPixmap] = {}
        self._advisor_task = "coding"
        self._advisor_budget = "balanced"
        self.setObjectName("shell")
        self.setFixedSize(440, 638)
        self.settings = Settings(self)
        self.setWindowTitle("TriPet")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(12)
        self.brand = QLabel()
        self.refresh = button("刷新", self.refresh_current, "quiet")
        self.close_button = button("", self.hide, "icon")
        self.close_button.setFixedSize(30, 30)
        self.close_button.setAccessibleName("收起面板")
        self.close_button.setToolTip("收起面板  Esc")
        layout.addLayout(
            row(self.brand, 2, label("TriPet", 21, bold=True), None, self.refresh, self.close_button)
        )
        self.tabs = []
        self.routes = {0: "额度", 1: "用量", 5: "聊天", 2: "换宠", 3: "设置"}
        for i, t in self.routes.items():
            b = button(t, lambda n=i: self.navigate(n), "tab")
            b.setIconSize(QSize(16, 16))
            b.setCheckable(True)
            self.tabs.append(b)
        rail = QWidget()
        rail.setObjectName("rail")
        buttons = QHBoxLayout(rail)
        buttons.setContentsMargins(4, 4, 4, 4)
        buttons.setSpacing(2)
        for b in self.tabs:
            buttons.addWidget(b, 1)
        layout.addWidget(rail)
        self.scroll = QScrollArea()
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setWidgetResizable(True)
        self.scroll.viewport().setObjectName("viewport")
        self.scroll.viewport().setStyleSheet("QWidget#viewport { background: transparent; }")
        layout.addWidget(self.scroll)
        self.dashboard = Dashboard(self)
        self._chat = None
        self.footer = label("", 11, MUTED)
        layout.addLayout(row(self.footer, None, label(f"v{__version__}", 11, MUTED)))
        self.c.changed.connect(self.refresh_data)
        self.c.indexed.connect(self.on_indexed)
        self.c.imported.connect(self.on_import)
        self.c.result.connect(self._on_panel_result)
        self.clock = QTimer(self)
        self.clock.setInterval(30000)
        self.clock.timeout.connect(self.refresh_data)
        self.health_clock = QTimer(self)
        self.health_clock.setInterval(1000)
        self.health_clock.timeout.connect(self.update_health)

    @property
    def chat(self):
        if self._chat is None:
            self._chat = ChatPage(self)
            self.layout().insertWidget(self.layout().indexOf(self.scroll) + 1, self._chat, 1)
            self._chat.hide()
        return self._chat

    def navigate(self, n):
        if n == 3:
            self.settings.section = None
        self.select(n)

    def restyle(self, pal):
        self.brand.setPixmap(pix("brand", pal.inverse, 32, pal.accent))
        self.refresh.setIcon(icon("refresh", pal.muted, 16))
        self.close_button.setIcon(icon("close", pal.muted))
        self.update_tabs(pal)
        if self.isVisible() and self.page >= 0:
            if self.page == 5:
                self.chat.render_messages()
            else:
                self.select(self.page)

    def update_tabs(self, pal):
        for i, b in zip(self.routes, self.tabs, strict=True):
            checked = i == self.page or (self.page == 4 and i == 2)
            b.setChecked(checked)
            b.setIcon(icon(b.text(), pal.inverse if checked else pal.muted, 16))

    def paintEvent(self, event):
        from PySide6.QtGui import QColor, QPainter, QPen

        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setBrush(QColor(self.pet.behavior.colors[2]))
        p.setPen(QPen(QColor(self.pet.behavior.palette.border), 1))
        p.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 22, 22)
        p.end()

    def show_page(self, n=0, *, chat_role=None):
        area = self.pet.screen().availableGeometry()
        self.setFixedHeight(min(638, area.height() - 16))
        p = self.pet.geometry()
        x = p.left() - self.width() + 42
        if x < area.left():
            x = p.right() - 42
        x = max(area.left(), min(x, area.right() - self.width()))
        y = max(area.top(), min(p.bottom() - self.height(), area.bottom() - self.height()))
        self.move(QPoint(x, y))
        if n == 3 and not self.isVisible():
            self.settings.section = None
        self.select(n, chat_role=chat_role)
        self.show()
        self.raise_()
        self.activateWindow()
        self.clock.start()
        if self.page == 0:
            self.health_clock.start()
        self.update_health()

    def hideEvent(self, e):
        self.clock.stop()
        self.health_clock.stop()
        self.schedule_trim()
        self.settings.threshold_draft.clear()
        # Pages are rebuilt on open. Release hidden scroll contents, icon caches,
        # and an idle chat widget when no unsent drafts or active replies exist.
        old_page = self.scroll.takeWidget()
        if old_page is not None:
            old_page.deleteLater()
        if (
            self._chat is not None
            and not self.c.chat.ticket
            and not self._chat.entry.toPlainText().strip()
            and not any(v.strip() for v in self._chat.drafts.values())
        ):
            with suppress(RuntimeError, TypeError):
                self.c.chat.changed.disconnect(self._chat.changed)
            with suppress(RuntimeError, TypeError):
                self.c.chat.draft_changed.disconnect(self._chat._apply_external_draft)
            self._chat.render_timer.stop()
            self.layout().removeWidget(self._chat)
            self._chat.setParent(None)
            self._chat.deleteLater()
            self._chat = None
        self._pet_thumbs.clear()
        pix.cache_clear()
        QPixmapCache.clear()
        QTimer.singleShot(0, self._reclaim_hidden)

    def _reclaim_hidden(self):
        if not self.isVisible():
            started = time.perf_counter()
            gc.collect()
            self.c.diagnostics.record_ui_work("panel_gc", started)
            if self._heavy_view:
                self._release_timer.start(3000)

    def _release_surface(self):
        if self.isVisible() or not self._heavy_view or self._chat is not None:
            return
        started = time.perf_counter()
        self._heavy_view = False
        # Release the hidden native backing store. Qt recreates it on show().
        self.destroy()
        ok = memory.compact_heaps()
        self.c.diagnostics.record_ui_work("panel_release", started, ok)
        self._trim_pending = not self._released_cold_pages
        self.schedule_trim()

    def schedule_trim(self):
        # Do not evict hot pages during initial decoding or between rapid opens.
        if self._trim_pending:
            self._trim_timer.start(30000)

    def _trim_if_quiet(self):
        center = getattr(self.pet, "_task_center", None)
        if (
            not self._trim_pending
            or self.isVisible()
            or self._chat is not None
            or (center and center.isVisible())
        ):
            return
        self._trim_pending = False
        self._released_cold_pages = True
        started = time.perf_counter()
        ok = memory.release_working_set()
        self.c.diagnostics.record_ui_work("working_set", started, ok)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.hide()
        else:
            super().keyPressEvent(e)

    def _quota_sig(self):
        disc = deepseek_discount()
        ds_spend = self.c.today_ds_spend
        items = [
            int(time.time() // 60),
            self.c.refresh_summary(),
            tuple(sorted(self.c.disabled_platforms)),
            tuple(sorted(self.c.secondary.watch)),
            tuple((pid, r[0]) for pid, r in self.c.secondary.results.items()),
            disc.off_peak,
            disc.countdown,
            self.c.today_totals.get("Codex", 0),
            self.c.today_totals.get("Antigravity", 0),
            str(ds_spend.total_spend) if ds_spend else "0",
            self._advisor_task,
            self._advisor_budget,
        ]
        for name in COLORS:
            d = self.c.data.get(name)
            items.append(
                (
                    name,
                    self.c.connection_state(name),
                    self.c.errors.get(name, ""),
                    round(self.c.last_ok.get(name) or 0),
                    round(d.timestamp) if d else None,
                    d.available if d else None,
                    (d.auth_method, d.hint, d.plan, d.credits) if d else None,
                    tuple(
                        (
                            w.group,
                            w.bucket_id,
                            w.period,
                            w.value,
                            w.countdown(),
                            self.c.window_forecast(name, w).status,
                            self.c.window_forecast(name, w).summary,
                        )
                        for w in (d.windows if d else ())
                    ),
                    tuple(
                        (
                            b.currency,
                            b.total,
                            b.paid,
                            b.gift,
                            self.c.burn.balance_eta(
                                name,
                                b,
                                account=d.account if d else "",
                                stale=self.c.is_quota_stale(name),
                                stale_after=self.c.stale_after_for(name),
                            ),
                        )
                        for b in (d.balances if d else ())
                    ),
                )
            )
        return tuple(items)

    def _tasks_sig(self):
        return (
            self.c.errors.get("tasks", ""),
            self.c.focus.pinned,
            self.c.focus.primary.key if self.c.focus.primary else None,
            tuple((r.key, r.state, r.title) for r in self.c.focus.rows),
            tuple(
                (t.sid, t.state, t.turn, t.unread, round(t.stamp), t.title) for t in self.c.tasks[:20]
            ),
        )

    def _sync_refresh_btn(self, n):
        self.refresh.setVisible(n in (0, 1))
        busy = "usage" in self.c.busy if n == 1 else bool(set(COLORS) & self.c.busy)
        self.refresh.setText("同步中…" if busy else "刷新")
        self.refresh.setEnabled(not busy)

    def refresh_data(self):
        if not self.isVisible():
            return
        if self.page == 0:
            self._sync_refresh_btn(0)
            sig = self._quota_sig()
            if sig != self._page_sig:
                self.select(0, _sig=sig)
        elif self.page == 6:
            sig = self._tasks_sig()
            if sig != self._page_sig:
                self.select(6, _sig=sig)
        elif self.page == 5:
            self.update_chat_footer()

    def refresh_current(self):
        if self.page == 1:
            if not self.c.read_logs:
                self.footer.setText("读取已关闭 · 设置 → 隐私与数据")
                return
            self.c.scan_usage(force=True)
            self.refresh.setText("统计中…")
            self.refresh.setEnabled(False)
        else:
            self.c.poll(True)

    def on_indexed(self):
        if self.isVisible() and self.page == 1:
            self.select(1)
        elif self.isVisible() and self.page == 0:
            self.refresh_data()

    def select(self, n, *, _sig=None, chat_role=None):
        if n == 0 and (self.page != 0 or not self.isVisible()):
            self.c.open_quota()
        if n == 1 and self.page != 1 and self.c.timer.isActive():
            self.c.scan_usage()
        old = self.scroll.verticalScrollBar().value() if n == self.page else 0
        self.page = n
        self._trim_timer.stop()
        self._heavy_view |= n in (1, 2, 3, 4, 5, 6)
        if n != 3 or self.settings.section != "monitor":
            self.settings.threshold_draft.clear()
        if n == 0 and self.isVisible():
            self.health_clock.start()
        else:
            self.health_clock.stop()
        self._page_sig = (
            _sig
            if _sig is not None
            else (self._quota_sig() if n == 0 else (self._tasks_sig() if n == 6 else None))
        )
        self.update_tabs(self.pet.behavior.palette)
        self.footer.setToolTip("")
        self._sync_refresh_btn(n)
        disc = deepseek_discount()
        self.footer.setText(
            [
                self.c.refresh_summary(),
                "本机 Codex / Antigravity / DeepSeek · 用量统计",
                "轻点摸头  /  拖动移动  /  右键菜单",
                "设置保存在本机",
                "点播一次后自动跟随任务状态",
                f"DeepSeek {disc.badge} · {disc.countdown} · 按量计费",
                "三平台活动 · 最近 20 条 Codex 会话",
            ][n]
        )
        if n == 1 and self.c.scan_result is False:
            self.footer.setText("索引失败，暂时显示上次统计")
        elif n == 1 and self.c.scan_result and self.c.scan_result[1]:
            self.footer.setText(f"有 {self.c.scan_result[1]} 份日志暂不可读")
        self.update_health()
        self.scroll.setVisible(n != 5)
        if self._chat is not None:
            self._chat.setVisible(n == 5)
        if n == 5:
            bubble = getattr(self.pet, "_chat_bubble", None)
            if bubble is not None and bubble.isVisible():
                self.c.chat.set_draft(bubble.entry.toPlainText())
                bubble.hide()
            self.chat.show()
            old_page = self.scroll.takeWidget()
            if old_page is not None:
                old_page.deleteLater()
            self.update_chat_footer()
            self.chat.activate(chat_role)
            return
        page = QWidget()
        page.setObjectName("content")
        page.setStyleSheet("QWidget#content{background:transparent;}")
        body = QVBoxLayout(page)
        body.setContentsMargins(0, 0, 5, 0)
        body.setSpacing(9)
        {
            0: self.quota,
            1: self.dashboard.build,
            2: self.pets,
            3: self.settings.build,
            4: self.gallery,
            6: self.tasks,
        }[n](body)
        body.addStretch()
        prev = self.scroll.takeWidget()
        if prev is not None:
            prev.deleteLater()
        self.scroll.setWidget(page)
        self.scroll.verticalScrollBar().setValue(old)

    def _status_badge(self, name: str):
        state = self.c.connection_state(name)
        last_ok = self.c.last_ok.get(name)
        ts_text = time.strftime("%H:%M:%S", time.localtime(last_ok)) if last_ok else ""
        if state == "syncing":
            txt = f"同步中 · {ts_text}" if ts_text else "同步中…"
            tip = f"正在刷新 {name} 额度"
            return txt, PURPLE, tip
        if state == "error":
            eta = self.c.retry_eta(name)
            txt = f"异常 · {ts_text}" if ts_text else "连接异常"
            tip = self.c.errors.get(name, "连接异常")
            if last_ok:
                tip += f"\n上次成功：{ts_text}"
            if eta > 0:
                tip += f"\n约 {eta} 秒后自动重试"
            return txt, ERR, tip
        if state == "stale":
            txt = f"缓存 · {ts_text}" if ts_text else "缓存数据"
            tip = f"当前展示上次成功数据（{ts_text}）" if ts_text else "当前展示缓存数据"
            return txt, MUTED, tip
        if state == "ok":
            txt = f"正常 · {ts_text}" if ts_text else "连接正常"
            tip = f"上次成功更新：{ts_text} · 空闲每 {self.c.idle_interval(name) // 60} 分钟刷新"
            return txt, OK, tip
        return "未连接", MUTED, "尚未获取有效数据"

    def update_health(self):
        if self.page != 0 or not self.isVisible():
            return
        states = [self.c.connection_state(n) for n in COLORS]
        ok = states.count("ok")
        if "error" in states:
            status = f"{states.count('error')} 个连接异常"
        elif "syncing" in states:
            status = "正在同步"
        elif ok == len(states):
            status = "监控正常"
        else:
            status = f"{ok} / {len(states)} 已连接"
        latest = max((d.timestamp for d in self.c.data.values()), default=None)
        if latest:
            age = max(0, int(time.time() - latest))
            status += "   ·   最近更新 " + (f"{age} 秒前" if age < 60 else f"{age // 60} 分钟前")
        self.footer.setToolTip(self.c.refresh_summary())
        self.footer.setText("●  " + status)

    def quota(self, body):
        from .usage import short

        pal = self.pet.behavior.palette
        for name, color in COLORS.items():
            ink = pal.platforms[name]
            c = card(body, 15)
            c.setSpacing(10)
            d = self.c.data.get(name)
            err = self.c.errors.get(name)
            status_txt, status_col, status_tip = self._status_badge(name)
            status_lbl = label(status_txt, 11, status_col)
            status_lbl.setToolTip(status_tip)
            badge = QLabel()
            badge.setPixmap(pix(name, ink, 30, pal.shade(ink), dark=pal.dark))
            if name == "DeepSeek":
                rep = self.c.today_ds_spend
                usage = f"今日约 {rep.money(rep.total_spend)}" if rep and rep.total_spend else "查看消费"
            else:
                total = self.c.today_totals.get(name, 0)
                usage = f"今日 {short(total)}" if total else "查看用量"
            pill = button(usage + "  ›", lambda n=name: self.open_usage(n), "pill")
            pill.setMaximumWidth(115)
            pill.setText(pill.fontMetrics().elidedText(usage, Qt.ElideRight, 81) + "  ›")
            pill.setToolTip(f"{usage} · 查看 {name} 用量明细")
            if name in self.c.disabled_platforms:
                status_lbl = label("已暂停", 11, MUTED)
            c.addLayout(row(badge, 2, label(name, 16, bold=True), 3, pill, None, status_lbl))
            if name in self.c.disabled_platforms:
                c.addLayout(row(label("自动同步已关闭", 12, MUTED), None,
                                button("设置连接", lambda n=name: self.connect_platform(n), "pill")))
                continue
            if err:
                problem = label(err, 12, ERR)
                problem.setWordWrap(True)
                c.addLayout(row(problem, None, button("修复连接", lambda n=name: self.open_accounts(n), "quiet")))
            if not d:
                if not err:
                    c.addWidget(
                        label("正在读取额度…" if name in self.c.busy else "等待首次同步", 12, MUTED)
                    )
                if name == "DeepSeek":
                    disc = deepseek_discount()
                    hint = label(disc.badge, 12, OK if disc.off_peak else "#ae5425", True)
                    hint.setToolTip(disc.tooltip)
                    cd = label(disc.countdown, 11, MUTED)
                    cd.setToolTip(disc.tooltip)
                    c.addLayout(row(hint, None, cd))
                continue
            if name in ("Codex", "Antigravity"):
                identity = self.c.accounts.description(name, d.account)
                details = [d.auth_method, d.plan, identity]
                if d.credits:
                    details.append(f"Credits {d.credits}")
                account_label = label(" · ".join(item for item in details if item), 11, MUTED)
                account_label.setWordWrap(True)
                c.addWidget(account_label)
            wins = visible_windows(name, d.windows)
            for index in range(0, len(wins), 2):
                cols = QHBoxLayout()
                cols.setSpacing(22)
                for w in wins[index : index + 2]:
                    stack = QVBoxLayout()
                    stack.setSpacing(5)
                    title = w.period + "剩余"
                    heading = label(title, 12, MUTED)
                    group = w.group.removesuffix(" Models")
                    if (
                        w.bucket_id
                        and sum(x.group == w.group and x.period == w.period for x in wins) > 1
                    ):
                        group = w.bucket_id
                    if name == "Antigravity" and group != "Gemini":
                        heading.setText(
                            heading.fontMetrics().elidedText(
                                group + " · " + w.period, Qt.ElideMiddle, 95
                            )
                        )
                    heading.setToolTip(group + " · " + w.period)
                    level = (
                        2
                        if w.percent is not None and w.percent <= 5 or w.count == 0
                        else 1
                        if w.percent is not None and w.percent <= 20
                        else 0
                    )
                    value = label(
                        w.value, 21, ERR if level == 2 else "#ae5425" if level else color, True
                    )
                    value.setToolTip(w.reset_tip())
                    stack.addLayout(row(heading, None, value))
                    if w.percent is not None:
                        bar = QProgressBar()
                        bar.setTextVisible(False)
                        bar.setFixedHeight(7)
                        bar.setRange(0, 1000)
                        bar.setValue(round(w.percent * 10))
                        fill = pal.error if level == 2 else pal.warning if level else ink
                        end = mix(fill, "#ffffff", 0.22)
                        bar.setStyleSheet(
                            f"QProgressBar{{background:{pal.shade(ink)};border:0;border-radius:3px;}}"
                            f"QProgressBar::chunk{{background:qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 {fill},stop:1 {end});border-radius:3px;}}"
                        )
                        bar.setToolTip(w.reset_tip())
                        stack.addWidget(bar)
                    cd = label(w.countdown(), 11, MUTED)
                    cd.setToolTip(w.reset_tip())
                    stack.addWidget(cd)
                    fc = self.c.window_forecast(name, w)
                    if fc.status == "stale":
                        stale_lbl = label("预测暂停（数据过期或离线）", 10, MUTED)
                        stale_lbl.setWordWrap(True)
                        stale_lbl.setToolTip(fc.detail)
                        stack.addWidget(stale_lbl)
                    elif fc.status in ("depleting", "sufficient", "exhausted"):
                        rate_lbl = label(
                            "预测 · " + fc.summary,
                            11,
                            "#ae5425" if fc.status in ("depleting", "exhausted") else OK,
                        )
                        rate_lbl.setWordWrap(True)
                        rate_lbl.setToolTip(fc.detail)
                        stack.addWidget(rate_lbl)
                    else:
                        unknown = d.account == "unverified"
                        detail = "暂无明显消耗" if fc.status == "zero" else "正在积累样本"
                        if w.percent is None:
                            detail = "按次额度暂不预测"
                        insuff = label("账户未识别，暂停预测" if unknown else detail, 10, MUTED)
                        insuff.setToolTip("无法核对当前账户，仅展示原始额度。" if unknown else fc.detail)
                        stack.addWidget(insuff)
                    stack.addStretch()
                    cols.addLayout(stack, 1)
                c.addLayout(cols)
            for b in d.balances:
                lo, critical = self.c.limits.get(b.currency, (0, 0))
                amount = float(b.total)
                balance = label(
                    b.money(b.total, precise=True),
                    23,
                    ERR if amount <= critical else "#ae5425" if amount <= lo else color,
                    True,
                )
                detail = QVBoxLayout()
                detail.setSpacing(2)
                detail.addWidget(label("充值   " + b.money(b.paid), 12, MUTED))
                detail.addWidget(label("赠金   " + b.money(b.gift), 12, MUTED))
                line = row(balance, None)
                line.addLayout(detail)
                c.addLayout(line)
                bfc = self.c.burn.balance_forecast(
                    name,
                    b,
                    account=d.account,
                    stale=self.c.is_quota_stale(name),
                    stale_after=self.c.stale_after_for(name),
                )
                if bfc.status == "ok":
                    blbl = label(bfc.summary, 11, MUTED)
                    blbl.setToolTip(bfc.detail)
                    c.addWidget(blbl)
                elif bfc.status == "stale":
                    slbl = label("余额速率预测已暂停（数据过期）", 10, MUTED)
                    slbl.setToolTip(bfc.detail)
                    c.addWidget(slbl)
            if name == "DeepSeek":
                disc = deepseek_discount()
                hint = label(disc.badge, 12, OK if disc.off_peak else "#ae5425", True)
                hint.setToolTip(disc.tooltip)
                cd = label(disc.countdown, 11, MUTED)
                cd.setToolTip(disc.tooltip)
                c.addLayout(row(hint, None, cd))
            if not d.available:
                c.addWidget(label("当前余额不可用", 12, ERR))

        secondary = self.c.secondary
        extra = sorted(secondary.watch - {secondary.current_ds, secondary.current_home})
        if extra:
            from .health import note

            box = card(body)
            box.addLayout(row(label("额外监控", 14, bold=True), None, button("管理账号", self.open_accounts, "pill")))
            from tripet.providers.quota.secondary import ROUTER, home_id
            from tripet.system.credentials import list_deepseek_profiles

            names = {p["id"]: p["name"] for p in list_deepseek_profiles(self.c.store)}
            names.update({home_id(path): Path(path).name for path in self.c.accounts.homes})
            names["env"] = "环境变量"
            for i, pid in enumerate(extra, 1):
                name = "OpenRouter" if pid == ROUTER else "Codex" if pid.startswith("cx-") else "DeepSeek"
                alias = names.get(pid, "")
                result = secondary.results.get(pid)
                title = label(f"{i:02}   {name}  ·  {alias}".rstrip(" ·"), 12, bold=True)
                title.setWordWrap(True)
                box.addWidget(title)
                box.addWidget(note(str(result[1]) if result else "正在等待首次检测"))
        # Cross-platform synergy hints (advisory only, never auto-switches or forwards context).
        synergy = self.c.synergy_hints()
        if synergy:
            sc = card(body, 12)
            sc.addWidget(label("✦ 跨平台协同提示", 13, PURPLE, True))
            for hint in synergy:
                sc.addWidget(label(hint.title, 12, COLORS.get(hint.target_platform, PURPLE), True))
                msg_lbl = label(hint.message, 11, MUTED)
                msg_lbl.setWordWrap(True)
                sc.addWidget(msg_lbl)
            note = label(ADVISORY_NOTICE, 10, MUTED)
            note.setWordWrap(True)
            sc.addWidget(note)

        # User-driven Task & Budget Model Advisor
        ac = card(body, 12)
        ac.addWidget(label("✦ 任务与预算模型建议", 13, bold=True))
        task_box = ComboBox()
        for k, t_label in TASK_TYPES:
            task_box.addItem(t_label, k)
        task_box.setCurrentIndex(max(0, task_box.findData(self._advisor_task)))
        task_box.currentIndexChanged.connect(
            lambda _i, box=task_box: self._set_advisor(task=str(box.currentData() or "coding"))
        )
        budget_box = ComboBox()
        for k, b_label in BUDGET_MODES:
            budget_box.addItem(b_label, k)
        budget_box.setCurrentIndex(max(0, budget_box.findData(self._advisor_budget)))
        budget_box.currentIndexChanged.connect(
            lambda _i, box=budget_box: self._set_advisor(budget=str(box.currentData() or "balanced"))
        )
        ac.addLayout(row(task_box, budget_box))
        recs = recommend_models(
            self._advisor_task,
            self._advisor_budget,
            snapshots=self.c.data,
            errors=self.c.errors,
            stale_after={n: self.c.stale_after_for(n) for n in self.c.data},
        )
        for idx, rec in enumerate(recs[:2]):
            prefix = "首选 · " if idx == 0 else "备选 · "
            ac.addLayout(
                row(
                    label(prefix + rec.model_name, 12, COLORS.get(rec.platform, PURPLE), True),
                    None,
                    label(f"匹配 {rec.score}", 11, OK if rec.available else ERR, True),
                )
            )
            r_lbl = label(rec.reason, 11, MUTED)
            r_lbl.setWordWrap(True)
            ac.addWidget(r_lbl)
            if rec.caution:
                c_lbl = label("注意：" + rec.caution, 10, "#ae5425")
                c_lbl.setWordWrap(True)
                ac.addWidget(c_lbl)
        notice_lbl = label(ADVISORY_NOTICE, 10, MUTED)
        notice_lbl.setWordWrap(True)
        ac.addWidget(notice_lbl)

    def _set_advisor(self, *, task: str | None = None, budget: str | None = None):
        if task is not None:
            self._advisor_task = task
        if budget is not None:
            self._advisor_budget = budget
        if self.isVisible() and self.page == 0:
            self.select(0)

    def update_chat_footer(self):
        if self.page != 5 or self._chat is None:
            return
        spec = resolve_model(self.c.store, self.chat.current_model_id())
        if spec and spec.provider == "local":
            self.footer.setText("本地趣聊 · 预设回应，不联网")
        elif spec and spec.provider != "deepseek":
            self.footer.setText(f"{spec.name} · 自定义 OpenAI 兼容接口")
        else:
            disc = deepseek_discount()
            self.footer.setText(f"DeepSeek {disc.badge} · {disc.countdown} · 按量计费")

    def connect_platform(self, name):
        self.open_accounts(name)
        if name in self.c.disabled_platforms and QMessageBox.question(
            self, "启用同步", f"为 {name} 启用自动额度同步？"
        ) == QMessageBox.Yes:
            self.c.set_platform_enabled(name, True)
            self.c.refresh_quotas(force=True, only=name)
            self.select(0)

    def open_usage(self, platform):
        self.dashboard.platform = platform
        self.c.store.set("usage_platform", platform)
        self.dashboard.month = None
        self.select(1)

    def tasks(self, body):
        cur_proj = self.c.current_task_project()
        top_actions = [button("独立任务中心 ↗", self.pet.open_task_center, "primary")]
        if cur_proj:
            top_actions.append(
                button(
                    "同项目记录",
                    lambda p=cur_proj: self.pet.open_task_center(project=p),
                    "pill",
                )
            )
        body.addLayout(row(*top_actions, None))
        focus = self.c.focus
        if focus.rows:
            head = card(body, 11)
            head.addLayout(
                row(
                    label(f"进行中 · {len(focus.rows)}", 13, PURPLE, True),
                    None,
                    button(
                        "恢复自动关注" if focus.pinned else "自动关注中",
                        lambda: self.c.follow(),
                        "quiet",
                    ),
                )
            )
            for index, r in enumerate(focus.rows):
                current = r == focus.primary
                title = r.title or ("平台活动" if not r.sid else f"会话 {index + 1}")
                tag = label("", 12, PURPLE if current else MUTED, current)
                tag.setText(
                    tag.fontMetrics().elidedText(
                        f"{r.platform} · {LABELS[r.state]}  {title}", Qt.ElideRight, 225
                    )
                )
                head.addLayout(
                    row(
                        tag,
                        None,
                        button(
                            "取消锁定" if r.key == focus.pinned else "关注",
                            lambda key=r.key: self.c.follow(None if focus.pinned == key else key),
                            "quiet",
                        ),
                    )
                )
        items = self.c.tasks
        if "tasks" in self.c.errors:
            body.addWidget(label(self.c.errors["tasks"], 12, ERR))
        if not items and focus.rows:
            return
        if not items:
            body.addWidget(label("暂时没有任务。在 Codex 中发起一次对话即可。", 12, MUTED))
            return
        unread = sum(t.unread for t in items)
        body.addLayout(
            row(
                label(f"Codex · {unread} 条未读", 12, PURPLE, True),
                None,
            )
        )
        for t in sorted(items, key=lambda t: not t.unread)[:20]:
            c = card(body, 11)
            title = button("", lambda task=t: self.pet.jump(task), "title")
            title.setText(
                title.fontMetrics()
                .elidedText(t.title.replace("\n", " "), Qt.TextElideMode.ElideRight, 257)
                .replace("&", "&&")
            )
            title.setToolTip("打开 Codex 会话")
            c.addLayout(row(title, None, button("•••", lambda task=t: self.task_menu(task), "quiet")))
            stamp = time.strftime("%m/%d  %H:%M", time.localtime(t.stamp))
            c.addLayout(
                row(
                    label(
                        ("●  " if t.unread else "") + LABELS.get(t.state, "未知"),
                        12,
                        PURPLE if t.unread else MUTED,
                    ),
                    None,
                    label(stamp, 11, MUTED),
                )
            )

    def read_all(self):
        self.c.read_all()

    def task_menu(self, t):
        from PySide6.QtGui import QCursor

        m = QMenu(self)
        m.addAction("在 Codex 打开", lambda: self.pet.jump(t))
        m.addAction("复制恢复命令", lambda: desktop.copy_resume(t))
        m.addAction("打开项目目录", lambda: desktop.open_project(t))
        if t.unread:
            m.addAction("标为已读", lambda: self.c.read(t))
        m.exec(QCursor.pos())
        m.deleteLater()

    def gallery(self, body):
        player = self.pet.sprite.player
        if not player:
            return
        pack = player.pack
        body.addLayout(
            row(
                button("‹  换宠", lambda: self.select(2)),
                None,
                label(f"{self.pet.name}   ·   {len(pack.clips)} 个动作", 14, bold=True),
            )
        )
        c = card(body, 10)
        current = label("", 12, self.pet.behavior.colors[0], True)
        current.setAlignment(Qt.AlignCenter)
        c.addWidget(MotionPreview(self.pet.sprite, current))
        c.addWidget(current)
        from .arrange import Editor

        body.addWidget(Editor(self))

    def cache_pet_thumb(self, name, source, img):
        key = f"{name}:{source.idle.file() if isinstance(source, Pack) else source}"
        if key not in self._pet_thumbs and not img.isNull():
            self._pet_thumbs[key] = QPixmap.fromImage(img).scaled(
                74,
                74,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )

    def _pet_thumb(self, name, source) -> QPixmap | None:
        key = f"{name}:{source.idle.file() if isinstance(source, Pack) else source}"
        cached = self._pet_thumbs.get(key)
        if cached is not None:
            return cached
        try:
            if (
                name == self.pet.name
                and self.pet.sprite.player
                and self.pet.sprite.player.pack == source
            ):
                img = self.pet.sprite.player.frame
                if source.idle.count and img.width() > img.height():
                    img = img.copy((img.width() - img.height()) // 2, 0, img.height(), img.height())
            else:
                img = preview(source)
            pix = QPixmap.fromImage(img).scaled(
                74,
                74,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self._pet_thumbs[key] = pix
            return pix
        except (OSError, ValueError):
            return None

    def pets(self, body):
        from tripet.pet.arrangement import move_pet
        from tripet.pet.pack_manager import (
            format_bytes,
            pack_disk_bytes,
            scan_quarantined,
            warm_pack_sizes,
        )

        from .arrange import Grip, arrows
        from .pack_center import handle_drop_or_path
        from .pack_preview import ClipPreviewDialog, DropImportBox

        options = characters(self.c.store)
        visible = {
            name: (path, thumb)
            for name, path in options.items()
            if (thumb := self._pet_thumb(name, path)) is not None
        }
        rows = []
        uncached_sizes = []

        def move(i, j):
            move_pet(
                self.c.store,
                options,
                list(options).index(list(visible)[i]),
                list(options).index(list(visible)[j]),
            )
            self.select(2)

        def reset_order():
            self.c.store.set("pets/order", [])
            self.select(2)

        def open_clip_preview(title, src):
            dlg = ClipPreviewDialog(self, title, src)
            dlg.exec()
            dlg.deleteLater()

        body.addLayout(
            row(
                label("我的伙伴", 14, bold=True),
                None,
                button("管理动作包", lambda: self.settings.open("motion"), "pill"),
                button("默认顺序", reset_order, "pill"),
            )
        )
        quarantined = scan_quarantined(self.c.store)
        if quarantined:
            qc = card(body, 9)
            q_lbl = label(f"已隔离 {len(quarantined)} 个异常角色包，主程序不受影响。", 11, ERR)
            q_lbl.setWordWrap(True)
            qc.addLayout(row(q_lbl, None, button("查看", lambda: self.settings.open("motion"), "quiet")))
        for i, (name, (path, thumb)) in enumerate(visible.items()):
            c = card(body, 9)
            rows.append(c.parentWidget())
            pic = QLabel()
            pic.setPixmap(thumb)
            active = name == self.pet.name
            pick = button(
                "陪伴中" if active else "切换",
                lambda s=name: self.choose(s),
                "primary" if active else "",
            )
            desc = label("", 14, bold=True)
            desc.setText(desc.fontMetrics().elidedText(name, Qt.ElideMiddle, 140))
            desc.setToolTip(name)
            raw_bytes = pack_disk_bytes(path, fast=True)
            if raw_bytes < 0:
                uncached_sizes.append(path)
            disk = f" · {format_bytes(raw_bytes)}" if raw_bytes >= 0 else ""
            info = f"内置 · 立绘{disk}" if name in BUILTINS else f"已导入{disk}"
            if isinstance(path, Pack):
                source = {"bundled": "内置", "import": "已导入"}.get(path.origin, "本地")
                ver = f" · v{path.version}" if path.version and path.version[0].isdigit() else ""
                info = f"{source} · {len(path.clips)} 动作{ver}{disk}"
            elif name == STARCAT:
                info = f"内置 · 4 姿势{disk}"
            summary = QWidget()
            text = QVBoxLayout(summary)
            text.setContentsMargins(0, 0, 0, 0)
            text.setSpacing(3)
            text.addStretch()
            text.addWidget(desc)
            info_lbl = label("", 11, MUTED)
            info_lbl.setText(info_lbl.fontMetrics().elidedText(info, Qt.TextElideMode.ElideRight, 165))
            info_lbl.setToolTip(info)
            text.addWidget(info_lbl)
            text.addStretch()
            c.addLayout(row(Grip(rows, i, move), pic, summary, None, pick))
            if active and self.pet.sprite.player:
                title = label("", 11, MUTED)
                motion_box = MotionPreview(self.pet.sprite, title)
                c.addWidget(motion_box)
                c.addWidget(title)
                actions = button("动作图鉴  ·  分类与轮播", lambda: self.select(4), "pill")
                actions.setToolTip("动作分类、轮播顺序与恢复默认")
                c.addLayout(row(actions, None, *arrows(i, len(visible), move)))
            elif isinstance(path, Pack):
                prev_btn = button("预览动作", lambda n=name, s=path: open_clip_preview(n, s), "pill")
                c.addLayout(row(prev_btn, None, *arrows(i, len(visible), move)))
            else:
                actions = label("轻点互动 · 双击聊天" if name in BUILTINS else "自定义形象", 11, MUTED)
                c.addLayout(row(actions, None, *arrows(i, len(visible), move)))

        if uncached_sizes and "pack_sizes" not in self.c.busy:
            self.c.submit("pack_sizes", lambda srcs=list(uncached_sizes): warm_pack_sizes(srcs))
        drop_box = DropImportBox(self.pet.behavior.palette, "拖放 ZIP、图片或动作目录导入")
        drop_box.dropped.connect(lambda p: handle_drop_or_path(self.settings, p))
        body.addWidget(drop_box)
        plus = button(
            "导入中…" if "import" in self.c.busy else "＋  导入图片、动图或 ZIP 动作包", self.pick_file
        )
        plus.setEnabled("import" not in self.c.busy)
        body.addWidget(plus)
        hint = label(
            "支持 PNG、GIF、WebP、ZIP 与本地目录。ZIP 需含 manifest.json（tripet.pack.v1）和 idle 动作。",
            11,
            MUTED,
        )
        hint.setWordWrap(True)
        body.addWidget(hint)

    def _on_panel_result(self, key, value):
        if (
            key == "pack_sizes"
            and not isinstance(value, Exception)
            and self.isVisible()
            and (self.page == 2 or (self.page == 3 and self.settings.section == "motion"))
        ):
            self.select(self.page)

    def choose(self, name):
        self.pet.pick_pet(name)
        self.select(2)

    def pick_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择图片或 TriPet 动作包", "", "宠物素材 (*.png *.gif *.webp *.zip)"
        )
        if path:
            self.c.submit("import", lambda: import_pet(self.c.store, Path(path)))
            self.select(2)

    def on_import(self, value):
        if isinstance(value, Exception):
            QMessageBox.warning(
                self,
                "导入失败",
                str(value) if isinstance(value, (TypeError, ValueError)) else "无法读取或保存文件",
            )
            if self.page in (2, 3):
                self.select(self.page)
        else:
            self._pet_thumbs.clear()
            self.pet.pick_pet(value)
            if self.page in (2, 3):
                self.select(self.page)

    def _apply_preset(self, preset: str):
        self.c.apply_refresh_preset(preset)
        if self.page == 3:
            self.select(3)

    def _set_interval(self, platform: str, seconds: int):
        if seconds:
            self.c.set_platform_interval(platform, int(seconds))
            if self.page == 3:
                self.select(3)

    def export_diagnostics(self):
        default_name = f"tripet-diagnostics-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
        dest, _ = QFileDialog.getSaveFileName(
            self, "导出脱敏诊断报告", default_name, "诊断报告 (*.json)"
        )
        if not dest:
            return
        try:
            self.c.diagnostics.export(Path(dest), self.c, self.pet)
        except OSError as exc:
            QMessageBox.warning(self, "导出失败", f"无法写入诊断报告：{exc}")
            return
        QMessageBox.information(
            self,
            "导出完成",
            f"已导出脱敏诊断报告至：\n{dest}\n（不含密钥、对话内容与本机用户名路径）",
        )

    def open_accounts(self, name=None, *, parent=None):
        dlg = AccountsDialog(self, parent=parent)
        if name in dlg.tabs:
            dlg.select(name)
        dlg.exec()
        dlg.deleteLater()
        if self.isVisible() and self.page in (0, 3):
            self.select(self.page)

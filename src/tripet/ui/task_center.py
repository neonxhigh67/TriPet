"""Independent resizable multi-platform Task Center window (v0.9.0)."""

from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLineEdit,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from tripet.core.tasks import PLATFORM_FILTERS, STATUS_FILTERS, TaskRecord, norm_project
from tripet.providers.activity import ACTIVE
from tripet.system import desktop

from .style import COLORS, ComboBox, button, label, row, theme_style

MUTED = "#747990"
OK = "#197a5e"
ERR = "#ac5037"
WARN = "#ae5425"
PURPLE = "#6454d6"


class TaskCenterWindow(QWidget):
    """Standalone multi-platform task window with platform/status/project filtering and safe actions."""

    def __init__(self, pet):
        super().__init__(None, Qt.WindowType.Window)
        self.pet = pet
        self.c = pet.controller
        self.platform_filter = "all"
        self.status_filter = "all"
        self.project_filter = ""
        self.search_text = ""
        self._suppress_filters = False

        self.setWindowTitle("TriPet · 多平台任务中心")
        self.setMinimumSize(660, 480)
        self.resize(760, 560)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        # Header
        self.summary_lbl = label("", 12, MUTED)
        self.current_proj_btn = button("仅看当前任务同项目", self.toggle_current_project, "pill")
        self.read_all_btn = button("全部标为已读", self.mark_all_read, "quiet")
        self.refresh_btn = button("刷新", self.refresh_now, "quiet")
        root.addLayout(
            row(
                label("多平台任务中心", 18, bold=True),
                8,
                self.summary_lbl,
                None,
                self.current_proj_btn,
                self.read_all_btn,
                self.refresh_btn,
            )
        )

        # Platform pills + status/project/search filters
        self.platform_buttons: dict[str, object] = {}
        plat_row = QHBoxLayout()
        plat_row.setSpacing(6)
        for key, title in PLATFORM_FILTERS:
            btn = button(title, lambda p=key: self.set_platform(p))
            self.platform_buttons[key] = btn
            plat_row.addWidget(btn)
        plat_row.addStretch()
        root.addLayout(plat_row)

        self.status_combo = ComboBox()
        for key, title in STATUS_FILTERS:
            self.status_combo.addItem(title, key)
        self.status_combo.currentIndexChanged.connect(self._on_status_changed)

        self.project_combo = ComboBox()
        self.project_combo.setMinimumWidth(180)
        self.project_combo.currentIndexChanged.connect(self._on_project_changed)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("筛选会话标题、项目或 ID…")
        self.search_edit.textChanged.connect(self._on_search_changed)

        root.addLayout(
            row(
                label("状态", 12, MUTED),
                self.status_combo,
                8,
                label("项目", 12, MUTED),
                self.project_combo,
                8,
                self.search_edit,
            )
        )

        # Scroll list
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.viewport().setObjectName("viewport")
        root.addWidget(self.scroll, 1)
        self._content = QWidget()
        self._content.setObjectName("content")
        self.scroll.setWidget(self._content)
        self._stride = 122
        self._records = []
        self._cards = {}
        self._card_timer = QTimer(self)
        self._card_timer.setSingleShot(True)
        self._card_timer.timeout.connect(self._render_visible)
        self._change_timer = QTimer(self)
        self._change_timer.setSingleShot(True)
        self._change_timer.timeout.connect(self._refresh_if_changed)
        self._adjusting = False
        self._last_state = None
        self._filters = None
        self._project_choices = None
        self._empty = label("当前筛选条件下暂无任务记录。", 13, MUTED)
        self._empty.setParent(self._content)
        self._empty.move(16, 16)
        self._empty.adjustSize()
        self.scroll.verticalScrollBar().valueChanged.connect(self._render_visible)
        self.scroll.viewport().installEventFilter(self)

        self.footer = label("按各平台日志能力提供跳转、打开项目目录或复制恢复命令；缺少信息标为未知。", 11, MUTED)
        root.addWidget(self.footer)

        self._release_timer = QTimer(self)
        self._release_timer.setSingleShot(True)
        self._release_timer.timeout.connect(self._release_surface)
        self.live_timer = QTimer(self)
        self.live_timer.setInterval(1000)
        self.live_timer.timeout.connect(self._tick_live)

        self.c.changed.connect(self._on_controller_changed)
        self.restyle(self.pet.behavior.palette)

    def prepare_native(self, *, offscreen=False):
        if offscreen:
            self.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.winId()

    def restyle(self, pal):
        style = f"TaskCenterWindow {{ background: {pal.base}; }}" + theme_style(pal)
        if self.styleSheet() != style:
            self.setStyleSheet(style)
        if self.isVisible():
            self.rebuild()

    def open_center(self, *, platform: str | None = None, project: str | None = None, status: str | None = None):
        if platform is not None:
            self.platform_filter = platform
        if project is not None:
            self.project_filter = norm_project(project)
        if status is not None:
            self.status_filter = status
        self.restyle(self.pet.behavior.palette)
        if not self.isVisible():
            self.rebuild()
        self.show()
        self.raise_()
        self.activateWindow()
        self._sync_live_timer()

    def showEvent(self, event):
        self._release_timer.stop()
        self.pet.panel._trim_timer.stop()
        super().showEvent(event)
        self._render_visible()

    def hideEvent(self, event):
        self.live_timer.stop()
        self._change_timer.stop()
        self._records = []
        self._render_visible()
        super().hideEvent(event)
        self._release_timer.start(3000)
        self.pet.panel.schedule_trim()

    def _release_surface(self):
        if not self.isVisible():
            from tripet.system.memory import compact_heaps

            started = time.perf_counter()
            # Retain the HWND, but drop the list cards, records and unused heap segments.
            ok = compact_heaps()
            self.c.diagnostics.record_ui_work("center_release", started, ok)

    def closeEvent(self, event):
        self.live_timer.stop()
        event.ignore()
        self.hide()

    def _state(self):
        return self.c.task_history.revision, self.c.focus.rows, self.c.focus.pinned

    def _on_controller_changed(self):
        # Merge bursts of log and quota notifications; don't query SQLite inside
        # the controller's result handler while the sprites are awaiting a tick.
        if self.isVisible() and not self._change_timer.isActive() and self._state() != self._last_state:
            self._change_timer.start(45)

    def _refresh_if_changed(self):
        if self.isVisible() and self._state() != self._last_state:
            self.rebuild()

    def _tick_live(self):
        if not self.isVisible() or not self.c.focus.rows:
            self.live_timer.stop()
            return
        now = time.time()
        for (rec, _, _), _, timer in self._cards.values():
            if rec.is_active:
                text = rec.duration_text(now)
                if timer.text() != text:
                    timer.setText(text)

    def _sync_live_timer(self):
        if self.isVisible() and any(sig[0].is_active for sig, _, _ in self._cards.values()):
            if not self.live_timer.isActive():
                self.live_timer.start()
        else:
            self.live_timer.stop()

    def set_platform(self, key: str):
        self.platform_filter = key
        self.rebuild()

    def _on_status_changed(self, _index: int):
        if self._suppress_filters:
            return
        self.status_filter = str(self.status_combo.currentData() or "all")
        self.rebuild()

    def _on_project_changed(self, _index: int):
        if self._suppress_filters:
            return
        self.project_filter = str(self.project_combo.currentData() or "")
        self.rebuild()

    def _on_search_changed(self, text: str):
        self.search_text = text
        self.rebuild()

    def toggle_current_project(self):
        cur = norm_project(self.c.current_task_project())
        if not cur:
            self.footer.setText("当前活跃任务缺少项目路径，无法按当前项目筛选。")
            return
        self.project_filter = "" if self.project_filter == cur else cur
        self.rebuild()

    def filter_project(self, project: str):
        self.project_filter = norm_project(project)
        self.rebuild()

    def mark_all_read(self):
        self.c.read_all()
        self.footer.setText("已将全部未读任务标为已读。")
        self.rebuild()

    def refresh_now(self):
        self.c.poll(True)
        self.footer.setText("正在刷新各平台活动状态…")

    @staticmethod
    def _button_style(btn, name):
        if btn.objectName() != name:
            btn.setObjectName(name)
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def _sync_filter_controls(self, resolve):
        self._suppress_filters = True
        try:
            for key, btn in self.platform_buttons.items():
                self._button_style(btn, "primary" if self.platform_filter == key else "")
            s_idx = self.status_combo.findData(self.status_filter)
            if s_idx >= 0 and s_idx != self.status_combo.currentIndex():
                self.status_combo.setCurrentIndex(s_idx)

            # Rebuild project list from task history + live tasks
            projects = set(self.c.task_history.projects(self.platform_filter))
            for r in self.c.focus.rows:
                p = norm_project(getattr(r, "project", "") or resolve(r.platform, r.sid))
                if p and (self.platform_filter == "all" or r.platform == self.platform_filter):
                    projects.add(p)
            if self.project_filter:
                projects.add(self.project_filter)
            if projects != self._project_choices:
                self.project_combo.clear()
                self.project_combo.addItem("全部项目", "")
                for p in sorted(projects, key=lambda p: (Path(p).name.lower(), p.lower())):
                    self.project_combo.addItem(Path(p).name or p, p)
                    idx = self.project_combo.count() - 1
                    self.project_combo.setItemData(idx, p, Qt.ItemDataRole.ToolTipRole)
                self._project_choices = projects
            p_idx = self.project_combo.findData(self.project_filter)
            self.project_combo.setCurrentIndex(max(0, p_idx))

            cur_proj = norm_project(self.c.current_task_project(resolve=resolve))
            self.current_proj_btn.setEnabled(bool(cur_proj))
            active_cur = bool(cur_proj and self.project_filter == cur_proj)
            self.current_proj_btn.setText(
                f"取消同项目筛选（{Path(cur_proj).name}）" if active_cur else "仅看当前任务同项目"
            )
            self._button_style(self.current_proj_btn, "primary" if active_cur else "pill")
        finally:
            self._suppress_filters = False

    def _open_client(self, rec: TaskRecord):
        if desktop.open_thread(rec):
            self.c.mark_history_read(rec)
            self.footer.setText(f"已尝试在 {rec.platform} 中打开会话。")
        elif desktop.copy_resume(rec):
            self.footer.setText("未能直接拉起客户端，已复制恢复命令。")
        else:
            self.footer.setText(f"{rec.platform} 暂不支持直接跳转该会话。")

    def _open_project(self, rec: TaskRecord):
        if desktop.open_project(rec):
            self.footer.setText(f"已打开项目目录：{rec.project_name}")
        else:
            self.footer.setText("项目目录不存在或信息未知。")

    def _copy_resume(self, rec: TaskRecord):
        if desktop.copy_resume(rec):
            self.footer.setText(
                "已复制 Codex 恢复命令。" if rec.platform == "Codex" else "已复制会话标识。"
            )
        else:
            self.footer.setText("缺少可用会话标识。")

    def _copy_sid(self, rec: TaskRecord):
        if desktop.copy_session_id(rec):
            self.footer.setText(f"已复制会话标识：{rec.sid[:16]}")
        else:
            self.footer.setText("当前为平台级摘要，缺少会话标识。")

    def _toggle_follow(self, rec: TaskRecord):
        key = (rec.platform, rec.sid, rec.turn)
        self.c.follow(None if self.c.focus.pinned == key else key)

    def rebuild(self):
        self._last_state = self._state()
        # Filters, current project and cards share one snapshot for this rebuild.
        # Do not retain results across account, privacy or activity changes.
        projects = {}

        def resolve(platform, sid):
            key = platform, sid
            if key not in projects:
                projects[key] = self.c.project_for_live(platform, sid)
            return projects[key]

        self._sync_filter_controls(resolve)
        records = self.c.task_records(
            resolve=resolve,
            platform=self.platform_filter,
            status=self.status_filter,
            project=self.project_filter,
            search=self.search_text,
            limit=120,
        )
        live_count = len(self.c.focus.rows)
        wait_count = sum(1 for r in self.c.focus.rows if r.state == "waiting")
        unread_count = self.c.task_history.unread_count()
        self.summary_lbl.setText(f"进行中 {live_count}  ·  等待审批 {wait_count}  ·  未读 {unread_count}")
        self.read_all_btn.setEnabled(unread_count > 0 or any(t.unread for t in self.c.tasks))

        # Keep the viewport and its scroll position alive. Only materialize visible
        # cards plus one row on either side, even for long histories.
        bar = self.scroll.verticalScrollBar()
        filters = (self.platform_filter, self.status_filter, self.project_filter, self.search_text)
        pos = bar.value() if filters == self._filters else 0
        self._filters = filters
        index, offset = divmod(pos, self._stride)
        if pos and index < len(self._records):
            anchor = self._records[index].task_key
            index = next((i for i, rec in enumerate(records) if rec.task_key == anchor), index)
            pos = index * self._stride + offset
        self._records = records
        self._empty.setVisible(not records)
        # Geometry changes can also fire valueChanged. Render once at the final offset.
        self._adjusting = True
        try:
            self._content.setMinimumHeight(self._stride * len(records))
            bar.setValue(pos)
        finally:
            self._adjusting = False
        self._render_visible()

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Resize and obj is self.scroll.viewport():
            self._render_visible()
        return super().eventFilter(obj, event)

    def _render_visible(self):
        if self._adjusting:
            return
        self._card_timer.stop()
        if not self.isVisible():
            for _, box, _ in self._cards.values():
                box.hide()
                box.deleteLater()
            self._cards.clear()
            self._sync_live_timer()
            return
        started = time.perf_counter()
        made = 0
        more = False
        top = self.scroll.verticalScrollBar().value()
        viewport = self.scroll.viewport()
        first = max(0, top // self._stride - 1)
        end = min(len(self._records), (top + viewport.height()) // self._stride + 2)
        visible = {}
        for i in range(first, end):
            rec = self._records[i]
            pinned = (rec.platform, rec.sid, rec.turn) == self.c.focus.pinned
            signature = (rec, pinned, self.project_filter)
            entry = self._cards.get(rec.task_key)
            if entry is None or entry[0] != signature:
                # Never queue record objects. A new filter or scroll supersedes pending rows.
                if made and (made >= 2 or time.perf_counter() - started >= 0.006):
                    more = True
                    continue
                box, timer = self._make_card(rec)
                made += 1
                entry = signature, box, timer
            else:
                self._cards.pop(rec.task_key)
            visible[rec.task_key] = entry
            box = entry[1]
            box.setGeometry(0, i * self._stride, max(1, viewport.width() - 6), self._stride - 8)
            box.show()
        for _, box, _ in self._cards.values():
            box.hide()
            box.deleteLater()
        self._cards = visible
        if more:
            self._card_timer.start(8)
        self._sync_live_timer()
        if time.perf_counter() - started >= 0.04:
            self.c.diagnostics.record_ui_work("center_cards", started)

    def _make_card(self, rec: TaskRecord):
        box = QWidget(self._content)
        box.setObjectName("card")
        c = QVBoxLayout(box)
        c.setContentsMargins(11, 9, 11, 9)
        c.setSpacing(6)
        timer = label(rec.duration_text(time.time()), 11, MUTED)
        plat_color = COLORS.get(rec.platform, PURPLE)
        if rec.state == "waiting":
            state_color = WARN
        elif rec.state == "error":
            state_color = ERR
        elif rec.state == "done":
            state_color = OK
        elif rec.state in ACTIVE:
            state_color = plat_color
        else:
            state_color = MUTED

        prefix = "● " if rec.unread else ""
        title_lbl = label(f"{prefix}{rec.display_title}", 13, bold=True)
        title_lbl.setToolTip(title_lbl.text())
        title_lbl.setText(title_lbl.fontMetrics().elidedText(title_lbl.text(), Qt.ElideRight, 310))
        c.addLayout(
            row(
                label(rec.platform, 12, plat_color, True),
                6,
                label(rec.state_label, 12, state_color, True),
                8,
                title_lbl,
                None,
                timer,
            )
        )

        proj_lbl = label(f"项目：{rec.project_name}", 11, MUTED)
        if rec.project:
            proj_lbl.setToolTip(rec.project)
            proj_lbl.setText(proj_lbl.fontMetrics().elidedText(proj_lbl.text(), Qt.ElideMiddle, 250))
        sid_text = rec.sid[:12] if rec.sid else "未知（平台级摘要）"
        stamp_text = time.strftime("%m/%d %H:%M", time.localtime(rec.updated)) if rec.updated else "未知"
        c.addLayout(
            row(
                proj_lbl,
                10,
                label(f"会话：{sid_text}", 11, MUTED),
                None,
                label(f"更新：{stamp_text}", 11, MUTED),
            )
        )

        # Scrolling should never probe offline drives. open_project checks on click.
        acts = desktop.available_task_actions(rec, check_folder=False)
        btn_items = []
        if rec.is_active:
            key = (rec.platform, rec.sid, rec.turn)
            pinned = self.c.focus.pinned == key
            btn_items.append(
                button(
                    "取消锁定" if pinned else "锁定关注",
                    lambda r=rec: self._toggle_follow(r),
                    "primary" if pinned else "pill",
                )
            )
        if acts["open_client"]:
            btn_items.append(button("在 Codex 打开", lambda r=rec: self._open_client(r), "pill"))
        if acts["open_project"]:
            btn_items.append(button("打开项目目录", lambda r=rec: self._open_project(r), "pill"))
        if acts["copy_resume"]:
            btn_items.append(button("复制恢复命令", lambda r=rec: self._copy_resume(r), "quiet"))
        elif acts["copy_sid"]:
            btn_items.append(button("复制会话 ID", lambda r=rec: self._copy_sid(r), "quiet"))
        if acts["has_project"] and self.project_filter != rec.project:
            btn_items.append(button("同项目", lambda p=rec.project: self.filter_project(p), "quiet"))
        if rec.unread:
            btn_items.append(button("标为已读", lambda r=rec: self.c.mark_history_read(r), "quiet"))
        if btn_items:
            c.addLayout(row(*btn_items, None))
        return box, timer

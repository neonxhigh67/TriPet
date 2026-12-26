"""Desktop quick-chat bubble anchored beside the pet, sharing session, draft, and stream with ChatPage."""

from __future__ import annotations

from html import escape

from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QTextBrowser, QVBoxLayout, QWidget

from tripet.pet.local_packs import LEGACY_NAMES

from .chat import GREETINGS, Composer, memory_preview
from .style import button, label, row, theme_style

MUTED = "#70768c"


class ChatBubble(QWidget):
    """Floating quick chat bubble beside the pet, separate from task/notification bubbles."""

    def __init__(self, pet):
        super().__init__(
            pet,
            Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.pet = pet
        self.c = pet.controller
        self.chat = self.c.chat
        self._syncing_draft = False
        self.target_role = ""
        self._follow_primary = True
        self._anchor = None
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setObjectName("chatBubble")
        self.setFixedSize(316, 356)
        self.setWindowTitle("TriPet 气泡聊天")

        self.render_timer = QTimer(self)
        self.render_timer.setSingleShot(True)
        self.render_timer.timeout.connect(self.render_messages)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(13, 11, 13, 11)
        layout.setSpacing(6)

        self.title = label("", 13, bold=True)
        self.replying_tag = label("", 11, "#6454d6", True)
        self.expand_btn = button("完整窗口", self.open_full_chat, "pill")
        self.expand_btn.setToolTip("切换到主面板完整聊天窗口（保留当前对话与草稿）")
        self.close_btn = button("×", self.hide, "quiet")
        self.close_btn.setFixedSize(24, 24)
        self.close_btn.setAccessibleName("关闭气泡聊天")
        layout.addLayout(row(self.title, self.replying_tag, None, self.expand_btn, self.close_btn))

        self.log = QTextBrowser()
        self.log.setOpenLinks(False)
        # Leave space for the complete confirmation bar inside the fixed-height tool window.
        self.log.setMinimumHeight(78)
        layout.addWidget(self.log, 1)

        # Inline confirmation bar for local memory candidates (hidden unless a candidate exists).
        self.mem_bar = QWidget()
        self.mem_bar.setObjectName("card")
        mem_lay = QVBoxLayout(self.mem_bar)
        mem_lay.setContentsMargins(8, 6, 8, 6)
        mem_lay.setSpacing(4)
        self.mem_text = memory_preview()
        mem_lay.addWidget(self.mem_text)
        self.mem_role_btn = button("记入角色", lambda: self.chat.confirm_candidate("role"), "pill")
        self.mem_proj_btn = button("记入项目", lambda: self.chat.confirm_candidate("project"), "pill")
        self.mem_shared_btn = button("共同记忆", lambda: self.chat.confirm_candidate("shared"), "pill")
        self.mem_drop_btn = button("忽略", self.chat.dismiss_candidate, "quiet")
        mem_lay.addLayout(
            row(self.mem_role_btn, self.mem_proj_btn, self.mem_shared_btn, None, self.mem_drop_btn)
        )
        self.mem_bar.hide()
        layout.addWidget(self.mem_bar)

        self.status = label("", 11, MUTED)
        self.copy_btn = button("复制", self.copy_reply, "quiet")
        self.regen_btn = button("重新生成", self.regenerate, "quiet")
        layout.addLayout(row(self.status, None, self.copy_btn, self.regen_btn))

        self.entry = Composer()
        self.entry.setPlaceholderText("快捷聊天… Enter 发送，Shift+Enter 换行")
        self.entry.setFixedHeight(48)
        self.entry.submit.connect(self.send)
        self.entry.textChanged.connect(self._on_draft_edited)
        self.send_btn = button("发送", self.toggle_send, "primary")
        self.send_btn.setFixedHeight(46)
        self.send_btn.setFixedWidth(56)
        layout.addLayout(row(self.entry, self.send_btn))

        self.chat.changed.connect(self.sync_view)
        self.chat.draft_changed.connect(self._apply_external_draft)
        self.restyle(pet.behavior.palette)
        self.hide()

    def restyle(self, pal):
        self.setStyleSheet(theme_style(pal))
        self.update()
        if self.isVisible():
            self.render_messages()

    def sync_primary_role(self):
        if self._follow_primary:
            if self.isVisible() and (self.chat.ticket or self.chat.error):
                self.target_role = self.chat.role
                return
            self.target_role = self.pet.name
            self._anchor = self.pet
            if (
                self.isVisible()
                and not self.chat.ticket
                and not self.chat.error
                and self.chat.role != self.target_role
            ):
                self.chat.select(self.target_role, None)

    def open_chat(self, role: str | None = None, anchor=None):
        if self.pet.closing or self.pet.sleeping:
            return
        if self.pet.stashed:
            self.pet.restore()
        self.pet.behavior.expand()
        if self.chat.ticket:
            target = self.chat.role
            anchor = None
        elif role is not None and str(role).strip():
            target = LEGACY_NAMES.get(role.strip(), role.strip())
        elif self.chat.role and self.chat.role in getattr(self.pet, "multipet", None).companions:
            target = self.chat.role
        else:
            target = self.pet.name
        self.target_role = target
        self._follow_primary = target == self.pet.name
        if anchor is not None:
            self._anchor = anchor
        elif target == self.pet.name:
            self._anchor = self.pet
        else:
            self._anchor = self.pet.multipet.companions.get(target, self.pet)
        if not self.chat.ticket and (self.chat.role != target or not self.chat.role):
            self.chat.select(target, None)
        self._apply_external_draft(self.chat.draft())
        self.sync_view()
        self.reposition()
        self.setWindowOpacity(self.pet.behavior.opacity / 100.0)
        self.show()
        self.raise_()
        self.activateWindow()
        self.entry.setFocus()

    def open_full_chat(self):
        self.chat.set_draft(self.entry.toPlainText())
        target = self.target_role or self.chat.role or self.pet.name
        self.hide()
        self.pet.show_panel(5, chat_role=target)

    def _current_anchor(self):
        anchor = self._anchor
        if anchor is not None and not getattr(anchor, "disposed", False) and anchor.isVisible():
            return anchor
        comp = self.pet.multipet.companions.get(self.target_role) if hasattr(self.pet, "multipet") else None
        if comp is not None and not comp.disposed and comp.isVisible():
            return comp
        return self.pet

    def reposition(self):
        pet = self.pet
        anchor = self._current_anchor()
        area = (anchor.screen() or pet.screen() or QGuiApplication.primaryScreen()).availableGeometry()
        pg = anchor.geometry()
        # Keep separate from the task/notification bubble when both are visible beside primary.
        beside_primary = anchor is pet
        prefer_right = beside_primary and pet.bubble.isVisible() and pet.bubble.side == "left"
        prefer_left = beside_primary and pet.bubble.isVisible() and pet.bubble.side == "right"
        x_left = pg.left() - self.width() - 8
        x_right = pg.right() + 8
        if prefer_right and x_right + self.width() <= area.right():
            x = x_right
        elif (prefer_left and x_left >= area.left()) or x_left >= area.left():
            x = x_left
        elif x_right + self.width() <= area.right():
            x = x_right
        else:
            x = max(area.left() + 4, min(pg.left(), area.right() - self.width() - 4))
        y = max(area.top() + 6, min(pg.bottom() - self.height(), area.bottom() - self.height() - 6))
        self.move(QPoint(round(x), round(y)))

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.hide()
        else:
            super().keyPressEvent(e)

    def hideEvent(self, e):
        self.render_timer.stop()
        super().hideEvent(e)

    def _on_draft_edited(self):
        if not self._syncing_draft:
            self.chat.set_draft(self.entry.toPlainText())

    def _apply_external_draft(self, text: str):
        if self.entry.toPlainText() == text:
            return
        self._syncing_draft = True
        try:
            self.entry.setPlainText(text)
        finally:
            self._syncing_draft = False

    def current_model_id(self) -> str:
        return self.c.store.get("chat_model", "Flash") or "Flash"

    def toggle_send(self):
        if self.chat.ticket:
            self.chat.stop()
        else:
            self.send()

    def send(self):
        if self.chat.send(self.entry.toPlainText(), self.current_model_id()):
            self._apply_external_draft("")

    def regenerate(self):
        self.chat.regenerate(self.current_model_id())

    def copy_reply(self):
        text = self.chat.reply or (self.chat.history[-1]["content"] if self.chat.history else "")
        if text:
            QGuiApplication.clipboard().setText(text)
            self.status.setText("已复制到剪贴板")

    def sync_view(self):
        c = self.chat
        active = bool(c.ticket)
        expected = self.target_role or self.pet.name
        role_shown = c.replying_role if active else (c.role or expected)
        self.title.setText("气泡聊天" if active else f"{role_shown} · 气泡聊天")
        if active and c.replying_role and c.replying_role != self.pet.name:
            self.replying_tag.setText(f"正在回复：{c.replying_role}")
            self.replying_tag.show()
        elif active:
            self.replying_tag.setText("回复中…")
            self.replying_tag.show()
        else:
            self.replying_tag.hide()
        if active and c.reply and self.isVisible():
            if not self.render_timer.isActive():
                self.render_timer.start(48)
            return
        self.render_timer.stop()

        self.entry.setEnabled(not active)
        self.send_btn.setText("停止" if active else "发送")
        self.regen_btn.setEnabled(c.can_regenerate())
        self.copy_btn.setEnabled(bool(c.reply or c.history))

        if not active and c.error and c.question and not self.entry.toPlainText():
            self._apply_external_draft(c.question)

        cand = c.pending_candidate
        if cand and self.c.memory.enabled:
            self.mem_text.setPlainText(f"是否记住（需确认）：{cand.content}")
            proj = cand.project
            self.mem_proj_btn.setToolTip(proj)
            self.mem_proj_btn.setVisible(bool(proj))
            self.mem_bar.show()
        else:
            self.mem_bar.hide()

        self.render_messages()

    def render_messages(self):
        c = self.chat
        pal = self.pet.behavior.palette
        role_label = c.replying_role or c.role or self.pet.name
        msgs = c.history[-16:].copy()
        if c.question:
            msgs.append({"role": "user", "content": c.question})
        if c.reply:
            msgs.append({"role": "assistant", "content": c.reply})
        if not msgs:
            greet = escape(GREETINGS.get(role_label, "你好，想聊点什么呀？"))
            self.log.setHtml(
                f'<p style="margin:12px 4px;color:{pal.muted};line-height:1.5">{greet}</p>'
            )
        else:
            parts = []
            for msg in msgs:
                mine = msg["role"] == "user"
                who = "我" if mine else escape(role_label)
                content = escape(msg["content"]).replace("\n", "<br>")
                color = pal.accent if mine else pal.ink
                parts.append(
                    f'<p align="{"right" if mine else "left"}" style="margin:4px 0 2px;color:{color};font-size:11px"><b>{who}</b></p>'
                    f'<p align="{"right" if mine else "left"}" style="margin:0 0 8px;color:{pal.ink};font-size:12px">{content}</p>'
                )
            bar = self.log.verticalScrollBar()
            follow = bar.value() >= bar.maximum() - 15 or not c.ticket
            old = bar.value()
            self.log.setHtml("".join(parts))
            bar.setValue(bar.maximum() if follow else old)

        if c.error:
            st = c.error
        elif c.ticket:
            who = c.replying_role or c.role
            st = f"{who} 正在回复…" if c.reply else f"{who} 正在思考…"
        elif not self.c.memory.enabled:
            st = "记忆已关闭"
        else:
            st = f"{len(c.history) // 2} 轮 · 共用主会话" if c.history else "与主窗口共用会话"
        self.status.setText(self.status.fontMetrics().elidedText(st, Qt.ElideRight, 152))
        self.status.setToolTip(st)
        self.copy_btn.setEnabled(bool(c.reply or c.history))
        self.regen_btn.setEnabled(c.can_regenerate())

    def paintEvent(self, event):
        pal = self.pet.behavior.palette
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(QColor(self.pet.behavior.colors[2]))
        p.setPen(QPen(QColor(pal.border), 1.2))
        p.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 18, 18)
        p.end()

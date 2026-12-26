from datetime import datetime
from html import escape

import pywintypes
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QInputDialog,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QStackedWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from tripet.pet.character import BUILTINS
from tripet.providers.chat import (
    PERSONAS,
    PRESETS,
    ChatError,
    all_models,
    delete_custom_model,
    load_custom_models,
    save_custom_model,
)
from tripet.system.credentials import get_secret

from .style import ComboBox, button, label, row

MUTED = "#70768c"
GREETINGS = {
    "Gemini": "一起闪耀吧！今天想聊点什么呀？这里也有一颗小星星送给你~",
    "GPT": "哼，有什么棘手的事就快说吧，我勉为其难帮你理清楚。",
    "DeepSeek": "咕噜~ 海盐奶茶刚泡好，先摸两分钟鱼，还是告诉我今天要做什么呀？",
}


def memory_preview():
    preview = QPlainTextEdit()
    preview.setReadOnly(True)
    preview.setFixedHeight(56)
    preview.setStyleSheet("padding:2px;font-size:11px;border:0;background:transparent;")
    preview.setAccessibleName("待确认的记忆")
    return preview


class Composer(QPlainTextEdit):
    submit = Signal()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and not event.modifiers() & Qt.ShiftModifier:
            self.submit.emit()
            event.accept()
        else:
            super().keyPressEvent(event)


class ModelDialog(QDialog):
    """Add, edit, or remove custom OpenAI-compatible chat models."""

    def __init__(self, parent, store, current_id=""):
        super().__init__(parent)
        self.store = store
        self.selected_id = None
        self.setWindowTitle("自定义聊天模型 API")
        self.setFixedWidth(368)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)
        hint = label(
            "支持所有 OpenAI 兼容接口（OpenAI / Gemini / OpenRouter / Ollama 等）。密钥存于 Windows 凭据管理器。",
            11,
            MUTED,
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.picker = ComboBox()
        self.picker.currentIndexChanged.connect(self.load_selected)
        layout.addLayout(row(label("已存模型", 12), self.picker))

        self.preset = ComboBox()
        self.preset.addItem("选择预设模板快速填入…")
        for title, *_ in PRESETS:
            self.preset.addItem(title)
        self.preset.activated.connect(self.apply_preset)
        layout.addLayout(row(label("快速模板", 12), self.preset))

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("显示名称，例如 GPT-4o mini / Ollama Qwen")
        layout.addWidget(label("显示名称", 11, MUTED))
        layout.addWidget(self.name_edit)

        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("https://api.openai.com/v1（自动补全 /chat/completions）")
        layout.addWidget(label("API Base URL", 11, MUTED))
        layout.addWidget(self.url_edit)

        self.model_edit = QLineEdit()
        self.model_edit.setPlaceholderText("模型 ID，例如 gpt-4o-mini / gemini-2.5-flash")
        layout.addWidget(label("模型 ID", 11, MUTED))
        layout.addWidget(self.model_edit)

        self.key_edit = QLineEdit()
        self.url_edit.textChanged.connect(self.key_edit.clear)
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_edit.setPlaceholderText("输入 API Key（安全保存至 Windows 凭据管理器）")
        layout.addWidget(label("API Key", 11, MUTED))
        layout.addWidget(self.key_edit)

        self.no_key = QCheckBox("无需密钥（例如本机 Ollama / LM Studio）")
        self.no_key.toggled.connect(self._toggle_key)
        layout.addWidget(self.no_key)

        self.del_btn = button("删除", self.remove_current, "quiet")
        layout.addLayout(
            row(
                self.del_btn,
                None,
                button("取消", self.reject),
                button("保存并使用", self.save_current, "primary"),
            )
        )
        self._reload_picker(current_id)

    def _toggle_key(self, checked):
        self.key_edit.setEnabled(not checked)

    def _reload_picker(self, target_id=""):
        self.picker.blockSignals(True)
        self.picker.clear()
        self.picker.addItem("＋ 新建自定义模型", "")
        for spec in load_custom_models(self.store):
            self.picker.addItem(f"{spec.name} ({spec.model})", spec.id)
        idx = self.picker.findData(target_id) if target_id else 0
        self.picker.setCurrentIndex(max(idx, 0))
        self.picker.blockSignals(False)
        self.load_selected()

    def load_selected(self):
        mid = self.picker.currentData() or ""
        spec = next((s for s in load_custom_models(self.store) if s.id == mid), None)
        self.del_btn.setEnabled(spec is not None)
        self.key_edit.clear()
        if spec is None:
            self.name_edit.clear()
            self.url_edit.clear()
            self.model_edit.clear()
            self.no_key.setChecked(False)
            self.key_edit.setPlaceholderText("输入 API Key（安全保存至 Windows 凭据管理器）")
        else:
            self.name_edit.setText(spec.name)
            self.url_edit.setText(spec.base_url)
            self.model_edit.setText(spec.model)
            self.no_key.setChecked(not spec.requires_key)
            try:
                has_key = bool(get_secret(spec.secret_slot))
            except (ChatError, pywintypes.error, OSError, ValueError):
                has_key = False
            self.key_edit.setPlaceholderText(
                "地址不变可留空，更换地址需重新输入"
                if has_key
                else "输入 API Key（安全保存至 Windows 凭据管理器）"
            )

    def apply_preset(self, idx):
        if idx <= 0:
            return
        name, url, model, req_key = PRESETS[idx - 1]
        if url:
            self.name_edit.setText(name.split(" ")[0])
            self.url_edit.setText(url)
            self.model_edit.setText(model)
        self.no_key.setChecked(not req_key)
        self.preset.setCurrentIndex(0)

    def save_current(self):
        mid = self.picker.currentData() or ""
        raw_key = self.key_edit.text().strip()
        requires_key = not self.no_key.isChecked()
        key_arg = "" if not requires_key else (raw_key if raw_key else (None if mid else ""))
        try:
            spec = save_custom_model(
                self.store,
                name=self.name_edit.text(),
                base_url=self.url_edit.text(),
                model=self.model_edit.text(),
                requires_key=requires_key,
                key=key_arg,
                model_id=mid,
            )
        except ChatError as exc:
            QMessageBox.warning(self, "请检查配置", str(exc))
            return
        self.selected_id = spec.id
        self.accept()

    def remove_current(self):
        mid = self.picker.currentData() or ""
        if not mid:
            return
        if (
            QMessageBox.question(self, "删除自定义模型", "删除该模型配置并清除对应密钥？")
            != QMessageBox.Yes
        ):
            return
        delete_custom_model(self.store, mid)
        self.selected_id = ""
        self._reload_picker("")


class ChatPage(QWidget):
    def __init__(self, panel):
        super().__init__()
        self.panel = panel
        self.chat = panel.c.chat
        self._syncing_draft = False
        self.target_role = ""
        self._threads_role = self.chat.role
        self._follow_primary = True
        self.render_timer = QTimer(self)
        self.render_timer.setSingleShot(True)
        self.render_timer.timeout.connect(self.render_messages)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(7)
        self.avatar = label("")
        self.name = label("", 14, bold=True)
        self.model = ComboBox()
        self.model.setMinimumWidth(142)
        self.model.setMaximumWidth(164)
        self.model.currentIndexChanged.connect(self.on_model_changed)
        self.api_btn = button("API", self.manage_models, "quiet")
        self.api_btn.setFixedWidth(46)
        self.api_btn.setToolTip("配置自定义模型与 OpenAI 兼容 API")
        self.custom = button("人设", self.personality)
        self.custom.setFixedWidth(50)
        layout.addLayout(row(self.avatar, self.name, None, self.model, self.api_btn, self.custom))
        self.reload_models(panel.c.store.get("chat_model", "Flash"))
        self.threads = ComboBox()
        self.threads.setMinimumWidth(136)
        self.threads.activated.connect(self.switch_thread)
        self.new = button("新对话", lambda: self.change(""))
        self.bubble_btn = button("气泡", self.open_bubble, "quiet")
        self.bubble_btn.setToolTip("切换到桌面气泡聊天（共用当前会话与草稿）")
        self.remove = button("删除", self.delete, "quiet")
        self.search_btn = button("搜索", self.search_history, "quiet")
        layout.addLayout(row(self.threads, None, self.new, self.bubble_btn, self.search_btn, self.remove))
        self.log = QTextBrowser()
        self.log.setOpenLinks(False)
        self.log.anchorClicked.connect(self.message_action)
        self.pages = QStackedWidget()
        self.pages.addWidget(self.log)
        welcome = QWidget()
        welcome.setObjectName("card")
        intro = QVBoxLayout(welcome)
        self.portrait = label("✦", 38)
        self.portrait.setAlignment(Qt.AlignCenter)
        self.greeting = label("", 13, bold=True)
        self.greeting.setWordWrap(True)
        self.greeting.setAlignment(Qt.AlignCenter)
        intro.addStretch()
        intro.addWidget(self.portrait)
        intro.addWidget(self.greeting)
        intro.addSpacing(7)
        intro.addLayout(
            row(
                None,
                button("梳理计划", lambda: self.suggest("帮我把今天的事情排个优先级。我的清单是")),
                button("想个点子", lambda: self.suggest("一起想三个有趣的点子吧，主题是")),
                button("休息一下", lambda: self.suggest("给我一个两分钟的休息建议。")),
                None,
            )
        )
        intro.addStretch()
        self.pages.addWidget(welcome)
        layout.addWidget(self.pages, 1)
        self.mem_bar = QWidget()
        self.mem_bar.setObjectName("card")
        mem_lay = QVBoxLayout(self.mem_bar)
        mem_lay.setContentsMargins(10, 7, 10, 7)
        mem_lay.setSpacing(5)
        self.mem_text = memory_preview()
        mem_lay.addWidget(self.mem_text)
        self.mem_role_btn = button("记入当前角色", lambda: self.chat.confirm_candidate("role"), "pill")
        self.mem_proj_btn = button("记入项目", lambda: self.chat.confirm_candidate("project"), "pill")
        self.mem_shared_btn = button("三角色共享", lambda: self.chat.confirm_candidate("shared"), "pill")
        self.mem_drop_btn = button("忽略", self.chat.dismiss_candidate, "quiet")
        mem_lay.addLayout(
            row(self.mem_role_btn, self.mem_proj_btn, self.mem_shared_btn, None, self.mem_drop_btn)
        )
        self.mem_bar.hide()
        layout.addWidget(self.mem_bar)
        self.status = label("", 11, MUTED)
        self.regen = button("重新生成", self.regenerate, "quiet")
        self.copy = button("复制回复", self.copy_reply, "quiet")
        layout.addLayout(row(self.status, None, self.regen, self.copy))
        self.entry = Composer()
        self.entry.setPlaceholderText("发消息…  Shift + Enter 换行")
        self.entry.setFixedHeight(62)
        self.entry.submit.connect(self.send)
        self.entry.textChanged.connect(self._on_draft_edited)
        self.send_button = button("发送", self.toggle, "primary")
        self.send_button.setFixedHeight(58)
        layout.addLayout(row(self.entry, self.send_button))
        self.chat.changed.connect(self.changed)
        self.chat.draft_changed.connect(self._apply_external_draft)

    def suggest(self, text):
        if not self.entry.toPlainText():
            self.entry.insertPlainText(text)
        self.entry.setFocus()

    @property
    def drafts(self):
        # A profile switch swaps this dictionary while the panel may still be alive.
        return self.chat.drafts

    def _on_draft_edited(self):
        if not self._syncing_draft:
            self.chat.set_draft(self.entry.toPlainText())

    def _apply_external_draft(self, text):
        if self.entry.toPlainText() == text:
            return
        self._syncing_draft = True
        try:
            self.entry.setPlainText(text)
        finally:
            self._syncing_draft = False

    def sync_primary_role(self):
        if self._follow_primary:
            if self.isVisible() and (self.chat.ticket or self.chat.error):
                self.target_role = self.chat.role
                return
            self.target_role = self.panel.pet.name
            if (
                self.isVisible()
                and not self.chat.ticket
                and not self.chat.error
                and self.chat.role != self.target_role
            ):
                self.change(None)

    def open_bubble(self):
        self.chat.set_draft(self.entry.toPlainText())
        role = self.chat.role or self.target_role or self.panel.pet.name
        self.panel.hide()
        self.panel.pet.open_chat_bubble(role=role)

    def activate(self, role: str | None = None):
        # An in-flight reply owns the visible conversation, even across panel switches.
        if self.chat.ticket:
            role = self.chat.role
        if role is not None and str(role).strip():
            self.target_role = role.strip()
            self._follow_primary = self.target_role == self.panel.pet.name
        elif self._follow_primary or not self.target_role:
            self.target_role = self.panel.pet.name
            self._follow_primary = True
        expected = self.target_role or self.panel.pet.name
        if self.chat.role != expected and not self.chat.ticket:
            self.change(None)
        else:
            self._apply_external_draft(self.chat.draft())
            self.changed()
        self.entry.setFocus()

    def change(self, tid):
        c = self.chat
        if c.ticket:
            return
        # Existing IDs belong to the role that populated the thread picker.
        role = self._threads_role if tid else self.target_role or self.panel.pet.name
        c.select(role, tid)
        self._apply_external_draft(c.draft())
        self.entry.setFocus()

    def switch_thread(self, index):
        if index >= 0:
            self.change(self.threads.itemData(index))

    def delete(self):
        c = self.chat
        if not c.tid or c.ticket:
            return
        if QMessageBox.question(self, "删除对话", "从本机删除当前对话？") == QMessageBox.Yes:
            c.drafts.pop((c.role, c.tid), None)
            self.entry.clear()
            c.delete()

    def reload_models(self, select_id=""):
        self.model.blockSignals(True)
        self.model.clear()
        for spec in all_models(self.chat.store):
            self.model.addItem(spec.name, spec.id)
            idx = self.model.count() - 1
            self.model.setItemData(idx, f"{spec.model}\n{spec.base_url}", Qt.ItemDataRole.ToolTipRole)
        target = select_id or self.chat.store.get("chat_model", "Flash")
        idx = self.model.findData(target)
        if idx < 0:
            idx = self.model.findText(target)
        self.model.setCurrentIndex(max(idx, 0))
        self.model.blockSignals(False)
        self.on_model_changed()

    def current_model_id(self):
        return self.model.currentData() or self.model.currentText() or "Flash"

    def on_model_changed(self):
        mid = self.current_model_id()
        self.chat.store.set("chat_model", mid)
        tip = self.model.itemData(self.model.currentIndex(), Qt.ItemDataRole.ToolTipRole)
        self.model.setToolTip(tip or mid)
        if hasattr(self.panel, "update_chat_footer"):
            self.panel.update_chat_footer()

    def manage_models(self):
        if self.chat.ticket:
            return
        cur = self.current_model_id()
        dlg = ModelDialog(self, self.chat.store, cur if cur not in ("Flash", "Pro") else "")
        dlg.exec()
        pick = dlg.selected_id if dlg.selected_id else self.current_model_id()
        self.reload_models(pick)

    def personality(self):
        key = "personality/" + self.chat.role
        base = PERSONAS.get(self.chat.role, "你是友善可靠的桌面伙伴。")
        prompt = f"内置人设：{base}\n\n附加偏好（最多 400 字，将追加在内置人设后发送）："
        text, ok = QInputDialog.getMultiLineText(
            self, f"{self.chat.role} · 人设", prompt, self.chat.store.get(key, "")
        )
        if ok:
            self.chat.store.set(key, text.strip()[:400])

    def toggle(self):
        if self.chat.ticket:
            self.chat.stop()
        else:
            self.send()

    def send(self):
        if self.chat.send(self.entry.toPlainText(), self.current_model_id()):
            self._apply_external_draft("")

    def regenerate(self):
        if self.chat.error and self.chat.question:
            text = self.entry.toPlainText().strip() or self.chat.question
            if self.chat.send(text, self.current_model_id()):
                self._apply_external_draft("")
        else:
            self.chat.regenerate(self.current_model_id())

    def search_history(self):
        from .history import HistorySearch

        if self.chat.ticket or not self.chat.persist:
            return
        dlg = HistorySearch(self)
        dlg.exec()
        dlg.deleteLater()

    def message_action(self, url):
        action, _, raw = url.toString().partition(":")
        c = self.chat
        if c.ticket or not raw.isdecimal():
            return
        i = int(raw)
        if not 0 <= i < len(c.history):
            return
        msg = c.history[i]
        if action == "copy":
            QGuiApplication.clipboard().setText(msg["content"])
            self.status.setText("已复制到剪贴板")
        elif action == "remove":
            owner = (c.owner, c.tid)
            if (QMessageBox.question(self, "删除消息", "从本机删除这条消息？此操作无法撤销。",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes
                    and owner == (c.owner, c.tid) and i < len(c.history) and c.history[i] is msg):
                c.delete_message(i)

    def copy_reply(self):
        text = self.chat.reply or (self.chat.history[-1]["content"] if self.chat.history else "")
        if text:
            QGuiApplication.clipboard().setText(text)
            self.status.setText("已复制到剪贴板")

    def _portrait_pixmap(self, role: str) -> QPixmap:
        pet = self.panel.pet
        if role == pet.name and pet.sprite.cache:
            return QPixmap.fromImage(pet.sprite.cache.frame)
        comp = pet.multipet.companions.get(role) if hasattr(pet, "multipet") else None
        if comp is not None and comp.sprite.cache:
            return QPixmap.fromImage(comp.sprite.cache.frame)
        if role in BUILTINS:
            return QPixmap(str(BUILTINS[role]))
        return QPixmap()

    def changed(self):
        c = self.chat
        active = bool(c.ticket)
        expected = self.target_role or self.panel.pet.name
        shown_role = c.replying_role if active else c.role
        title_text = f"{shown_role}（回复中）" if active and shown_role != expected else shown_role
        self.name.setText(self.name.fontMetrics().elidedText(title_text, Qt.ElideMiddle, 112))
        if active and c.reply:
            if not self.render_timer.isActive():
                self.render_timer.start(48)
            return
        self.render_timer.stop()
        portrait = self._portrait_pixmap(c.role)
        if not portrait.isNull():
            self.avatar.setPixmap(portrait.scaled(36, 36, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            self.portrait.setPixmap(
                portrait.scaled(160, 102, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            )
        else:
            self.avatar.setText("✦")
            self.portrait.setText("✦")
        self.greeting.setText(GREETINGS.get(c.role, "你好，我是你的桌面伙伴。"))
        self._threads_role = c.role
        self.threads.clear()
        if not c.tid:
            self.threads.addItem("新的对话", "")
        for tid, stamp in c.threads():
            self.threads.addItem(
                datetime.fromtimestamp(stamp).strftime("%m/%d  %H:%M") + "  ·  " + tid[:4], tid
            )
        self.threads.setCurrentIndex(self.threads.findData(c.tid))
        for control in (self.threads, self.custom, self.api_btn, self.new, self.model, self.entry):
            control.setEnabled(not active)
        self.remove.setEnabled(bool(c.tid) and not active)
        self.search_btn.setEnabled(c.persist and not active)
        self.send_button.setText("停止" if active else "发送")
        if not active and c.error and c.question and not self.entry.toPlainText():
            self._apply_external_draft(c.question)
        cand = c.pending_candidate
        if cand and self.panel.c.memory.enabled:
            self.mem_text.setPlainText(f"检测到可长期记住的信息（需确认）：{cand.content}")
            proj = cand.project
            self.mem_proj_btn.setToolTip(proj)
            self.mem_proj_btn.setVisible(bool(proj))
            self.mem_bar.show()
        else:
            self.mem_bar.hide()
        self.render_messages()
        if not active and self.isVisible():
            self.entry.setFocus()

    def render_messages(self, *, focus=None):
        c = self.chat
        active = bool(c.ticket)
        pal = self.panel.pet.behavior.palette
        start = max(0, len(c.history)-60) if focus is None else max(0, focus-20)
        msgs = c.history[start:start+60].copy()
        if c.question:
            msgs.append({"role": "user", "content": c.question})
        if c.reply:
            msgs.append({"role": "assistant", "content": c.reply})
        self.pages.setCurrentIndex(0 if msgs else 1)
        parts = []
        for index, msg in enumerate(msgs, start):
            mine = msg["role"] == "user"
            name = "我" if mine else escape(c.role)
            content = escape(msg["content"]).replace("\n", "<br>")
            color = pal.accent if mine else pal.ink
            actions = ""
            if not c.ticket and index < len(c.history):
                actions = (f' &nbsp; <a href="copy:{index}" style="color:{pal.muted}">复制</a>'
                           f' &nbsp; <a href="remove:{index}" style="color:{pal.muted}">删除</a>')
            if msg.get("local"):
                name += " · 本地"
            parts.append(
                f'<p align="{"right" if mine else "left"}" style="margin:6px 0 3px;color:{color}"><a name="msg{index}"></a><b>{name}</b>{actions}</p>'
                f'<p align="{"right" if mine else "left"}" style="margin:0 0 11px;color:{pal.ink}">{content}</p>'
            )
        bar = self.log.verticalScrollBar()
        follow = bar.value() >= bar.maximum() - 15 or not c.ticket
        old = bar.value()
        self.log.setHtml("".join(parts))
        bar.setValue(bar.maximum() if follow else old)
        if focus is not None:
            self.log.scrollToAnchor(f"msg{focus}")
        if c.error:
            status = c.error
        elif c.ticket:
            who = c.replying_role or c.role
            prefix = f"{who} " if who and who != self.panel.pet.name else ""
            status = f"{prefix}正在回复…" if c.reply else f"{prefix}正在思考…"
        elif self.current_model_id() == "local":
            status = "本地预设回应 · 不联网"
        elif not self.panel.c.memory.enabled:
            status = "记忆已关闭 · 仅发送当前对话和人设"
        else:
            status = f"本机加密保存 · {len(c.history) // 2} 轮" if c.history else "仅发送当前对话和人设"
        self.status.setText(self.status.fontMetrics().elidedText(status, Qt.ElideRight, 190))
        self.status.setToolTip(status)
        self.copy.setEnabled(bool(c.reply or c.history))
        retry = bool(c.error and c.question and not active)
        self.regen.setText("重试" if retry else "重新生成")
        self.regen.setEnabled(retry or c.can_regenerate())

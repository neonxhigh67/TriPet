"""Role-scoped encrypted history search."""

from datetime import datetime

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QDialog, QLineEdit, QListWidget, QVBoxLayout

from tripet.core.controller import Worker

from .style import button, label, row


class HistorySearch(QDialog):
    ready = Signal(str, object)

    def __init__(self, page):
        super().__init__(page)
        self.page, self.chat = page, page.chat
        self.owner = self.chat.owner
        self.setWindowTitle("搜索聊天历史")
        self.resize(418, min(450, self.screen().availableGeometry().height() - 70))
        body = QVBoxLayout(self)
        self.query = QLineEdit()
        self.query.setMaxLength(120)
        self.query.setPlaceholderText("在当前账号和角色中搜索…")
        self.go = button("搜索", self.search, "primary")
        body.addLayout(row(self.query, self.go))
        self.feedback = label("仅在本机解密搜索，最多显示 80 条。", 12, "#747990")
        body.addWidget(self.feedback)
        self.items = QListWidget()
        self.items.setWordWrap(True)
        self.items.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body.addWidget(self.items, 1)
        self.open_btn = button("打开消息", self.open_match)
        self.open_btn.setEnabled(False)
        body.addLayout(row(button("关闭", self.reject, "quiet"), None, self.open_btn))
        self.items.itemDoubleClicked.connect(lambda _: self.open_match())
        self.go.setDefault(True)
        self.ready.connect(self.show_matches)
        self.chat.changed.connect(self.guard)

    def guard(self):
        if self.chat.owner != self.owner or self.chat.ticket or not self.chat.persist:
            self.items.clear()
            self.reject()

    def search(self):
        query, owner, chat = self.query.text().strip(), self.owner, self.chat
        if not query or not self.go.isEnabled() or chat.owner != owner:
            return
        self.items.clear()
        self.open_btn.setEnabled(False)
        self.go.setEnabled(False)
        self.query.setReadOnly(True)
        self.feedback.setText("正在本机搜索…")
        chat.controller.pool.start(
            Worker("history", lambda: chat.search_history(owner, query), self.ready)
        )

    def show_matches(self, _, results):
        self.go.setEnabled(True)
        self.query.setReadOnly(False)
        if self.chat.owner != self.owner or not self.chat.persist:
            self.reject()
            return
        if isinstance(results, Exception):
            self.feedback.setText("查询失败，请稍后重试。")
            return
        self.matches = results
        for _, stamp, _, text in results:
            self.items.addItem(
                f"{datetime.fromtimestamp(stamp):%m/%d %H:%M}   " + " ".join(text.split())
            )
        if results:
            self.items.setCurrentRow(0)
        self.open_btn.setEnabled(bool(results))
        self.feedback.setText(f"显示 {len(results)} 条匹配消息" if results else "没有匹配的消息")

    def open_match(self):
        i = self.items.currentRow()
        if i < 0 or self.chat.owner != self.owner or self.chat.ticket or not self.chat.persist:
            return
        tid, _, index, _ = self.matches[i]
        self.page.change(tid)
        self.page.render_messages(focus=index)
        self.accept()

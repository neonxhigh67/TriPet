"""Explicit, interactive-only installation and startup preferences."""

import os
import threading
from contextlib import suppress

from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QVBoxLayout,
)

from tripet import __version__
from tripet.core.controller import Worker
from tripet.storage.safety import StorageError, backup
from tripet.system import releases, startup

from .health import note
from .style import button, card, label, row, theme_style


def open_updates(panel):
    dialog = UpdateDialog(panel)
    try:
        dialog.exec()
    finally:
        dialog.deleteLater()


class UpdateDialog(QDialog):
    done_work = Signal(str, object)

    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel
        self.store = panel.c.store
        self.release = self.artifact = None
        self.busy = False
        self._stage = ""
        self._cancel = threading.Event()
        self.setWindowTitle("TriPet · 启动与更新")
        self.setStyleSheet(theme_style(panel.pet.behavior.palette))
        bounds = self.screen().availableGeometry()
        self.resize(min(510, bounds.width() - 32), min(585, bounds.height() - 52))
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(11)
        root.addLayout(row(label("启动与更新", 18, bold=True), None, label(f"v{__version__}", 12)))
        box = card(root)
        self.autorun = button("开机自启", self.toggle)
        box.addLayout(row(label("登录 Windows 时启动", 14, bold=True), None, self.autorun))
        self.start_tip = note("")
        box.addWidget(self.start_tip)
        self.refresh_run()
        root.addWidget(label("GitHub 发布仓库", 14, bold=True))
        self.repo = QLineEdit()
        self.repo.setPlaceholderText("owner/repo · 仅填写可信项目")
        saved = self.store.get("updates/repo", "")
        if isinstance(saved, str):
            self.repo.setText(saved)
        self.repo.setMaxLength(140)
        self.beta = QCheckBox("包括 Beta 与 RC")
        self.beta.setChecked(self.store.get("updates/beta", False) is True)
        self.check_button = button("检查更新", self.check)
        self.action = button("下载并校验", self.next_step, "primary")
        root.addLayout(row(self.repo, self.check_button))
        root.addWidget(self.beta)
        root.addWidget(note("手动检查最近 30 条 GitHub Releases。未签名的程序可能触发系统提示。"
                            "校验值不能证明发布者身份，请核实仓库和来源。"))
        self.status = note("")
        self.status.setTextFormat(Qt.PlainText)
        root.addWidget(self.status)
        self.notes = QPlainTextEdit()
        self.notes.setReadOnly(True)
        self.notes.setMinimumHeight(70)
        root.addWidget(self.notes, 1)
        self.close_btn = button("关闭", self.on_close_click)
        root.addLayout(row(button("查看备份", self.backups, "quiet"), None, self.close_btn, self.action))
        self.done_work.connect(self.receive)
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._cancel.set)
        self.repo.textChanged.connect(self.reset)
        self.beta.toggled.connect(self.reset)
        self.reset()

    def on_close_click(self):
        if self.busy and self._stage == "download":
            self._cancel.set()
            self.close_btn.setEnabled(False)
            self.status.setText("正在取消下载…")
            return
        self.reject()

    def reject(self):
        if self.busy:
            if self._stage == "download":
                self._cancel.set()
                self.close_btn.setEnabled(False)
                self.status.setText("正在取消下载…")
            return
        super().reject()

    def done(self, result):
        self._cancel.set()
        app = QApplication.instance()
        if app is not None:
            with suppress(RuntimeError, TypeError):
                app.aboutToQuit.disconnect(self._cancel.set)
        super().done(result)

    def refresh_run(self):
        self.exe = startup.executable()
        try:
            self.previous = startup.read()
        except OSError:
            self.start_tip.setText("无法读取当前用户的启动项。")
            self.autorun.setEnabled(False)
            return
        self.active = bool(self.exe and startup.same_command(self.previous, startup.command(self.exe)))
        self.autorun.setText("关闭自启" if self.active else "切换到此版本" if self.previous else "启用自启")
        self.autorun.setEnabled(bool(self.exe))
        self.start_tip.setText(
            "源码模式不写入启动项。" if not self.exe else
            "已启用当前程序。" if self.active else
            "启动项指向其他位置。切换前请确认版本。" if self.previous else
            "仅为当前用户设置。移动便携版后请手动启动一次。"
        )

    def toggle(self):
        if self.previous and not self.active and QMessageBox.question(
            self, "更改自启", "将当前用户的 TriPet 自启项改为本程序？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        ) != QMessageBox.Yes:
            return
        try:
            startup.configure(self.exe, not self.active, self.previous)
        except (OSError, ValueError):
            QMessageBox.warning(self, "未更改", "无法设置自启，请检查程序路径和当前用户权限。")
        self.refresh_run()

    def backups(self):
        try:
            folder = self.store.folder / "backups"
            folder.mkdir(exist_ok=True)
            os.startfile(folder)
        except OSError:
            self.status.setText("无法打开备份目录。")

    def reset(self):
        self.release = self.artifact = None
        self.notes.setPlainText("安装前自动备份设置与数据库。安装版保留上个版本，"
                                "便携版通过安装器升级时保留原解压目录。")
        self.status.setText("尚未检查" if self.repo.text() else "尚未设置更新源，不会发起网络请求。")
        self.action.setText("下载并校验")
        self.action.setEnabled(False)

    def run_job(self, stage, fn):
        self.busy = True
        self._stage = stage
        self._cancel.clear()
        if stage == "backup":
            self.panel.c.busy.add("backup")
        self.status.setText({"check": "正在检查…", "download": "正在下载并核对 SHA-256…",
                             "backup": "正在备份本地数据…"}[stage])
        for w in (self.repo, self.beta, self.check_button, self.action):
            w.setEnabled(False)
        if stage == "download":
            self.close_btn.setText("取消下载")
            self.close_btn.setEnabled(True)
        else:
            self.close_btn.setEnabled(False)
        self.panel.c.pool.start(Worker(stage, fn, self.done_work))

    def check(self):
        self.reset()
        try:
            repo = releases.repository(self.repo.text().strip())
        except releases.UpdateError as exc:
            self.status.setText(str(exc))
            return
        beta = self.beta.isChecked()
        self.run_job("check", lambda: releases.check(repo, beta))

    def next_step(self):
        if not self.release or self.busy:
            return
        rel = self.release
        installing = self.artifact is not None
        if installing:
            c = self.panel.c
            if c.chat.ticket or c.busy.intersection({"backup", "import", "prune"}):
                QMessageBox.information(self, "暂无法安装", "请先等待当前对话、备份、导入或数据维护结束。")
                return
        prompt = ("请先保存工作。备份成功后退出当前版本并启动安装器？" if installing
                  else f"从 GitHub 的 {rel.repo} 下载 {rel.tag}（{rel.size / 2**20:.1f} MiB）？")
        if QMessageBox.question(self, "确认安装" if installing else "确认下载", prompt,
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        store = self.store
        if installing:
            self.run_job("backup", lambda: backup(store))
        else:
            cancel = self._cancel
            self.run_job("download", lambda: releases.download(rel, store.folder, cancel=cancel))

    @Slot(str, object)
    def receive(self, stage, value):
        self.busy = False
        self._stage = ""
        if stage == "backup":
            self.panel.c.busy.discard("backup")
        self.close_btn.setText("关闭")
        for w in (self.repo, self.beta, self.check_button, self.close_btn):
            w.setEnabled(True)
        if isinstance(value, Exception):
            self.action.setEnabled(bool(self.release))
            self.status.setText(str(value) if isinstance(value, (releases.UpdateError, StorageError))
                                else "操作失败，检查网络、仓库、访问频率或磁盘空间后重试。")
            return
        if stage == "check":
            self.store.set_many({"updates/repo": self.repo.text().strip(), "updates/beta": self.beta.isChecked()})
            self.release = value
            if not value:
                self.status.setText("所选通道暂无更高版本。")
                return
            self.notes.setPlainText(value.notes)
            self.status.setText(f"可升级至 {value.tag} · 请先阅读发布说明")
        elif stage == "download":
            self.artifact = value
            self.notes.appendPlainText("\nSHA-256\n" + value[1])
            self.status.setText("校验通过。确认安装后会退出 TriPet。")
            self.action.setText("备份并安装")
        else:
            QApplication.instance().pending_installer = self.artifact
            self.accept()
            self.panel.pet.shutdown()
            return
        self.action.setEnabled(True)

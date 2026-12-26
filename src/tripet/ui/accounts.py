"""Manage the CLI quota sources and opt-in API balances without handling OAuth tokens."""

import os
import time
from pathlib import Path

import pywintypes
from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QInputDialog,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from tripet.core.accounts import clean_alias, home_id, quota_summary
from tripet.providers.chat import load_custom_models
from tripet.providers.quota.secondary import ROUTER
from tripet.system import credentials

from .chat import ModelDialog
from .style import COLORS, ComboBox, button, card, label, row, theme_style

MUTED = "#747990"
OK = "#197a5e"
ERR = "#ac5037"
CLI = ("Codex", "Antigravity")


def _fmt_time(ts, fmt="%H:%M:%S"):
    return time.strftime(fmt, time.localtime(ts)) if ts else ""


def note(text, size=12, color=MUTED):
    w = label(text, size, color)
    w.setWordWrap(True)
    return w


def account_status(controller, *, ds_title=None):
    rows = []
    for name in (*CLI, "DeepSeek"):
        snap = controller.data.get(name)
        if name in controller.busy:
            status, ok = "正在核对…", False
        elif name in controller.errors:
            status, ok = controller.errors[name], False
        elif snap:
            method = snap.auth_method or "已连接"
            if name == "DeepSeek" and ds_title is not None:
                method = ds_title or "API Key"
            elif name == "DeepSeek":
                active = credentials.active_deepseek_id(controller.store)
                method = next(
                    (
                        p["name"]
                        for p in credentials.list_deepseek_profiles(controller.store)
                        if p["id"] == active
                    ),
                    "环境变量" if active == "env" else "API Key",
                )
            ok = not controller.is_quota_stale(name)
            status = f"{method} · {_fmt_time(snap.timestamp)}" if ok else "数据过期，请刷新"
        elif name == "DeepSeek" and not (
            ds_title if ds_title is not None else credentials.active_deepseek_id(controller.store)
        ):
            status, ok = "未配置密钥", False
        else:
            status, ok = "待检测", False
        rows.append((name, status, ok))
    return rows


class AccountsDialog(QDialog):
    def __init__(self, panel, *, parent=None):
        super().__init__(parent or panel)
        self.panel, self.c = panel, panel.c
        self.book = self.c.accounts
        self.setWindowTitle("TriPet  ·  账号与认证中心")
        self.setMinimumWidth(480)
        self.resize(544, min(610, self.screen().availableGeometry().height() - 60))
        self.setStyleSheet(theme_style(panel.pet.behavior.palette))
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 15, 18, 14)
        root.setSpacing(10)
        root.addLayout(
            row(label("账号与认证", 18, bold=True), None, button("全部检测", self.recheck_all, "pill"))
        )
        self.tabs = {}
        nav = row()
        for name in (*CLI, "DeepSeek", "其他服务"):
            b = button(name, lambda n=name: self.select(n), "tab")
            b.setCheckable(True)
            nav.addWidget(b, 1)
            self.tabs[name] = b
        root.addLayout(nav)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.scroll.setStyleSheet("QScrollArea, QWidget#accountBody {background:transparent}")
        root.addWidget(self.scroll, 1)
        self.feedback = note("凭据留在本机，登录授权由各平台完成。", 11)
        footer = row(self.feedback, button("完成", self.accept, "primary"))
        footer.setStretch(0, 1)
        root.addLayout(footer)
        self.page = "Codex"
        self.build()
        self.c.changed.connect(self.sync)

    def select(self, name):
        self.page = name
        for k, tab in self.tabs.items():
            tab.setChecked(k == name)
        self.stack.setCurrentIndex(tuple(self.tabs).index(name))
        self.scroll.verticalScrollBar().setValue(0)
        self.sync()

    def build(self):
        from PySide6.QtWidgets import QStackedWidget

        self.stack = QStackedWidget()
        self.stack.setObjectName("accountBody")
        self.status = {}
        self.details = {}
        self.people = {}
        self.person_notes = {}
        self.aliases = {}
        self.extra_labels = {}
        for name in self.tabs:
            widget = QWidget()
            widget.setObjectName("accountBody")
            layout = QVBoxLayout(widget)
            layout.setContentsMargins(0, 0, 6, 0)
            layout.setSpacing(9)
            if name in (*CLI, "DeepSeek"):
                top = card(layout, 13)
                title = label(name, 15, COLORS[name], True)
                top.addLayout(
                    row(title, None, button("重新检测", lambda n=name: self.recheck(n), "pill"))
                )
                self.status[name] = note("", 12)
                self.details[name] = note("", 12)
                top.addWidget(self.status[name])
                top.addWidget(self.details[name])
            if name in CLI:
                self._cli(layout, name)
            elif name == "DeepSeek":
                self._deepseek(layout)
            else:
                self._extras(layout)
            layout.addStretch()
            self.stack.addWidget(widget)
        old = self.scroll.takeWidget()
        if old is not None:
            old.hide()
            old.deleteLater()
        self.scroll.setWidget(self.stack)
        self.select(self.page)
        for b in self.findChildren(type(self.tabs["Codex"])):
            b.setAutoDefault(False)

    def _cli(self, layout, name):
        manage = card(layout, 12)
        manage.addWidget(label("已识别账号", 13, bold=True))
        combo = self.people[name] = ComboBox()
        combo.setSizeAdjustPolicy(ComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        combo.setMinimumContentsLength(10)
        combo.currentIndexChanged.connect(lambda: self._person(name))
        choices = row(
            combo,
            button("锁定", lambda: self._pin(name, True), "pill"),
            button("跟随登录", lambda: self._pin(name, False), "quiet"),
        )
        choices.setStretch(0, 1)
        manage.addLayout(choices)
        self.person_notes[name] = note("", 11)
        manage.addWidget(self.person_notes[name])
        alias = self.aliases[name] = QLineEdit()
        alias.setMaxLength(32)
        alias.setPlaceholderText("本地备注，例如个人或工作")
        manage.addLayout(
            row(
                alias,
                button("保存备注", lambda: self._rename(name)),
                button("移除记录", lambda: self._forget(name), "quiet"),
            )
        )
        manage.addWidget(
            note("默认跟随 CLI。锁定后只显示匹配账号的额度。选择历史记录不会替你登录。", 11)
        )
        source = card(layout, 12)
        if name == "Codex":
            source.addWidget(label("额度来源  ·  CODEX_HOME", 13, bold=True))
            self.homes = ComboBox()
            self.homes.addItem("默认 CLI 配置", "")
            for path in self.book.homes:
                self.homes.addItem(Path(path).name, path)
                self.homes.setItemData(self.homes.count() - 1, path, Qt.ToolTipRole)
            self.homes.setCurrentIndex(max(0, self.homes.findData(self.book.home)))
            self.homes.setSizeAdjustPolicy(
                ComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
            )
            self.homes.setMinimumContentsLength(8)
            self.home_watch = button("同时监控", self._toggle_home, "pill")
            self.homes.currentIndexChanged.connect(self._sync_home)
            self._sync_home()
            source.addLayout(
                row(
                    self.homes,
                    self.home_watch,
                    button("切换", self._change_home, "primary"),
                    button("添加目录", self._add_home),
                    button("移除", self._forget_home, "quiet"),
                )
            )
            source.addWidget(
                note("选择已登录且可信的配置目录，仅切换额度来源。任务与用量继续读取默认目录。", 11)
            )
            for path in self.book.homes:
                pid = home_id(path)
                if pid in self.c.secondary.watch and pid != self.c.secondary.current_home:
                    self.extra_labels[pid] = note("")
                    source.addWidget(self.extra_labels[pid])
            commands = [("登录", "codex login"), ("设备码", "codex login --device-auth")]
            url = "https://developers.openai.com/codex/auth/"
        else:
            source.addWidget(label("Google 登录  ·  agy 1.5.22+", 13, bold=True))
            source.addWidget(
                note(
                    "请与桌面端使用同一个 Google 账号。换号时在终端执行 agy logout，再用 agy login 登录并重新检测。Gemini API Key 用量请到 AI Studio 查看。"
                )
            )
            commands = [("登录", "agy login"), ("无浏览器", "agy login --no-browser")]
            url = "https://antigravity.google/docs/install/?tab=cli"
        source.addLayout(
            row(
                *(
                    button("复制" + title + "命令", lambda v=cmd: self._copy(v), "pill")
                    for title, cmd in commands
                ),
                None,
                button("官方指引 ↗", lambda: QDesktopServices.openUrl(QUrl(url)), "quiet"),
            )
        )

    def _person(self, name):
        combo = self.people[name]
        scope = combo.currentData()
        person = self.book.people.get(name, {}).get(scope, {})
        pin = self.book.pins.get(name)
        text = ("锁定 " + self.book.description(name, pin)) if pin else "跟随当前登录"
        if person:
            text += (
                "   ·   上次记录 "
                + _fmt_time(person["stamp"], "%m/%d %H:%M")
                + "   "
                + person["summary"]
            )
        else:
            text += "   ·   首次成功识别后自动添加"
        self.person_notes[name].setText(text)

    def _pin(self, name, lock):
        scope = self.people[name].currentData()
        if lock and not scope:
            self.feedback.setText("尚无可锁定的账号")
            return
        try:
            self.c.select_login(name, pin=scope if lock else "")
        except ValueError as e:
            self.feedback.setText(str(e))

    def _rename(self, name):
        scope = self.people[name].currentData()
        if not scope:
            return
        try:
            self.book.rename(name, scope, self.aliases[name].text())
        except ValueError as e:
            self.feedback.setText(str(e))
            return
        self.aliases[name].clear()
        self.c.changed.emit()

    def _forget(self, name):
        scope = self.people[name].currentData()
        if not scope:
            return
        snap = self.c.data.get(name)
        if (snap and snap.account == scope) or self.book.pins.get(name) == scope:
            self.feedback.setText("请先解除锁定并切换到其他账号。")
            return
        self.book.forget(name, scope)
        self.sync()

    def _copy(self, cmd):
        if cmd.startswith("codex ") and self.book.home:
            path = self.book.home.replace("'", "''")
            cmd = f"$env:CODEX_HOME = '{path}'\n{cmd}"
        QGuiApplication.clipboard().setText(cmd)
        self.feedback.setText("已复制，请在 PowerShell 中完成登录后重新检测。")

    def _sync_home(self):
        path = self.homes.currentData()
        self.home_watch.setEnabled(bool(path and home_id(path) != self.c.secondary.current_home))
        self.home_watch.setText("停止监控" if home_id(path) in self.c.secondary.watch else "同时监控")

    def _toggle_home(self):
        path = self.homes.currentData()
        if path and path != self.book.home:
            pid = home_id(path)
            self.c.secondary.set_watch(pid, pid not in self.c.secondary.watch)
            self.build()

    def _change_home(self):
        try:
            self.c.select_login("Codex", home=self.homes.currentData())
            self.build()
        except ValueError as e:
            self.feedback.setText(str(e))

    def _add_home(self):
        path = QFileDialog.getExistingDirectory(self, "选择可信的 Codex 账号目录")
        if path:
            try:
                self.c.select_login("Codex", home=path)
                self.build()
            except ValueError as e:
                self.feedback.setText(str(e))

    def _forget_home(self):
        path = self.homes.currentData()
        if not path or path == self.book.home:
            self.feedback.setText("只能移除非当前的自定义目录。")
            return
        self.c.secondary.set_watch(home_id(path), False)
        self.book.forget_home(path)
        self.build()

    def _deepseek(self, layout):
        c3 = card(layout, 12)
        c3.addWidget(label("主账号与余额监控", 13, bold=True))
        c3.addWidget(
            note("主账号用于额度和内置聊天。其他账号可单独开启每 5 分钟查询，按密钥和币种记录余额。", 11)
        )
        profiles = credentials.list_deepseek_profiles(self.c.store)
        active = credentials.active_deepseek_id(self.c.store)
        if os.environ.get("DEEPSEEK_API_KEY", "").strip() or active == "env":
            profiles.insert(0, {"name": "环境变量", "id": "env"})
        self.ds_names = {p["id"]: p["name"] for p in profiles}
        self.ds_title = self.ds_names.get(active, "")
        self._ds_ids = []
        self.ds_combo = ComboBox()
        self.ds_combo.setSizeAdjustPolicy(
            ComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.ds_combo.setMinimumContentsLength(9)
        for p in profiles:
            pid = p["id"]
            self._ds_ids.append(pid)
            self.ds_combo.addItem(p["name"] + "  " + p.get("hint", ""), pid)
        self.ds_combo.setCurrentIndex(self.ds_combo.findData(active))
        self.ds_del_btn = button("删除", self.delete_ds_profile, "quiet")
        self.ds_switch = button("切换主账号", self.switch_ds_profile, "primary")
        self.ds_watch = button("同时监控", self.toggle_watch, "pill")
        self.ds_rename = button("改备注", self.rename_ds, "quiet")
        self.ds_combo.currentIndexChanged.connect(self._sync_ds_buttons)
        self._sync_ds_buttons()
        c3.addLayout(row(self.ds_combo, self.ds_switch, self.ds_watch, self.ds_del_btn))
        for p in profiles:
            pid = p["id"]
            if pid in self.c.secondary.watch and pid != active:
                self.extra_labels[pid] = note("")
                c3.addWidget(self.extra_labels[pid])
        editor = card(layout, 12)
        editor.addWidget(label("DeepSeek API Key", 13, bold=True))
        self.ds_name = QLineEdit()
        self.ds_name.setMaxLength(32)
        self.ds_name.setPlaceholderText("账号备注，例如个人或公司")
        editor.addLayout(row(self.ds_name, self.ds_rename))
        self.ds_key = QLineEdit()
        self.ds_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.ds_key.setPlaceholderText("新密钥保存在 Windows 凭据管理器")
        editor.addWidget(self.ds_key)
        editor.addLayout(
            row(
                button("添加并启用", self.add_ds_profile, "primary"),
                None,
                button(
                    "开放平台 ↗",
                    lambda: QDesktopServices.openUrl(QUrl("https://platform.deepseek.com/")),
                    "quiet",
                ),
            )
        )
        editor.addWidget(note("也可使用 DEEPSEEK_API_KEY。网页登录与手机登录不能代替开放平台密钥。", 11))

        if self.c.chat.old_threads():
            editor.addWidget(button("查看和关联旧版对话", self.review_legacy))
        editor.addWidget(
            note("切换主密钥会切换聊天历史、草稿、长期记忆和陪伴手账。角色人设与养成状态仍属本机。", 11)
        )

    def review_legacy(self):
        chat = self.c.chat
        if chat.ticket or "DeepSeek" in self.c.busy:
            self.feedback.setText("请等查询和对话结束后再关联。")
            return
        threads = chat.old_threads()
        choices = [
            f"{i + 1}  {role}  {_fmt_time(ts, '%Y-%m-%d %H:%M')}"
            for i, (_, role, ts) in enumerate(threads)
        ]
        choice, ok = QInputDialog.getItem(self, "旧版对话", "选择要在本机预览的对话", choices, 0, False)
        if not ok or not choice:
            return
        tid, role, _ = threads[choices.index(choice)]
        try:
            messages = chat.old_messages(tid)
        except (pywintypes.error, ValueError):
            self.feedback.setText("此对话无法解密。")
            return
        target = chat.scope
        popup = QDialog(self)
        popup.setWindowTitle("关联旧版对话")
        popup.resize(450, 380)
        body = QVBoxLayout(popup)
        body.addWidget(note("请核对内容。关联后仅在当前主账号下继续这段对话，本次操作不会发送消息。"))
        view = QPlainTextEdit()
        view.setReadOnly(True)
        view.setPlainText(
            "\n\n".join(str(m.get("content", "")) for m in messages if isinstance(m, dict))
        )
        body.addWidget(view)
        body.addLayout(
            row(
                button("取消", popup.reject),
                button("关联到 " + (self.ds_title or "本地对话"), popup.accept, "primary"),
            )
        )
        if popup.exec() and target == chat.scope and chat.adopt_thread(tid, role):
            if chat.role == role and chat.persist:
                chat.select(role, tid)
            else:
                chat.changed.emit()
            self.feedback.setText("已关联，可在相应角色的聊天记录中查看。")
            self.build()
        popup.deleteLater()

    def _extras(self, layout):
        router = card(layout, 13)
        router.addWidget(label("OpenRouter  ·  余额查询", 14, bold=True))
        router.addWidget(
            note(
                "只向 openrouter.ai 发送此处填写的专用密钥。每 5 分钟查询额度与用量差额，组织密钥需有相应权限。"
            )
        )
        self.extra_labels[ROUTER] = note("")
        router.addWidget(self.extra_labels[ROUTER])
        self.router_edit = QLineEdit()
        self.router_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.router_edit.setPlaceholderText("OpenRouter API Key，与聊天密钥分开保存")
        router.addWidget(self.router_edit)
        router.addLayout(
            row(
                button("保存并监控", lambda: self.router(True), "primary"),
                button("关闭并移除", lambda: self.router(False), "quiet"),
            )
        )
        custom = card(layout, 13)
        custom.addWidget(label("自定义聊天模型 API", 14, bold=True))
        custom.addWidget(
            note(
                f"已配置 {len(load_custom_models(self.c.store))} 个模型。支持 OpenAI 兼容的聊天接口，聊天与额度授权分开管理。"
            )
        )
        custom.addWidget(button("管理聊天模型", self.open_custom_models))

    def router(self, enable):
        if "balance/" + ROUTER in self.c.busy:
            self.feedback.setText("正在读取余额，请稍后操作。")
            return
        raw = self.router_edit.text().strip() if enable else ""
        if enable and not raw.startswith("sk-or-"):
            self.feedback.setText("需要 OpenRouter 专用密钥。")
            return
        if (
            not enable
            and QMessageBox.question(self, "移除凭据", "关闭余额查询并删除 OpenRouter 余额密钥？")
            != QMessageBox.Yes
        ):
            return
        try:
            credentials.save_router_key(raw)
        except (pywintypes.error, OSError):
            self.feedback.setText("无法写入 Windows 凭据管理器。")
            return
        self.router_edit.clear()
        self.c.secondary.set_watch(ROUTER, enable)

    def sync(self):
        for name, status, ok in account_status(self.c, ds_title=self.ds_title):
            snap = self.c.data.get(name)
            self.status[name].setText(status)
            tone = "good" if ok else ("error" if name in self.c.errors else "muted")
            if self.status[name].property("tone") != tone:
                self.status[name].setProperty("tone", tone)
                self.status[name].style().polish(self.status[name])
            method = self.book.methods.get(name, "")
            if name in CLI:
                group = self.book.people.get(name, {})
                combo = self.people[name]
                items = [(self.book.description(name, k), k) for k in group]
                if items != [(combo.itemText(i), combo.itemData(i)) for i in range(combo.count())]:
                    selected = (
                        combo.currentData() or self.book.pins.get(name) or (snap.account if snap else "")
                    )
                    combo.blockSignals(True)
                    combo.clear()
                    for title, k in items:
                        combo.addItem(title, k)
                    if items:
                        combo.setCurrentIndex(max(0, combo.findData(selected)))
                    combo.blockSignals(False)
                self._person(name)
            if snap:
                details = []
                if name in CLI:
                    details.extend([self.book.description(name, snap.account), snap.plan])
                details.append(quota_summary(snap))
                if snap.credits:
                    details.append(f"Credits {snap.credits}")
                if name in self.c.errors:
                    details.insert(0, "上次成功结果")
                elif name in CLI and snap.account == "unverified":
                    details.append("暂停预测")
                self.details[name].setText("   ·   ".join(x for x in details if x))
            else:
                self.details[name].setText(
                    method
                    or {
                        "Codex": "ChatGPT 登录可查订阅额度，API Key 使用独立计费。",
                        "Antigravity": "通过 agy 核对 Google 登录后读取模型额度。",
                        "DeepSeek": "通过官方 API 查询充值余额和赠金。",
                    }[name]
                )
        if self.page in ("Codex", "DeepSeek", "其他服务"):
            names = dict(self.ds_names)
            names.update({home_id(h): Path(h).name for h in self.book.homes})
            for pid, lbl in self.extra_labels.items():
                text = "未启用"
                if pid in self.c.secondary.watch:
                    result = self.c.secondary.results.get(pid)
                    text = "查询中…" if not result else f"{result[1]}   ·   {_fmt_time(result[0])}"
                lbl.setText(names.get(pid, "环境变量" if pid == "env" else pid) + "   " + text)

    def _sync_ds_buttons(self):
        pid = self.ds_combo.currentData()
        active = credentials.active_deepseek_id(self.c.store)
        self.ds_del_btn.setEnabled(bool(pid and pid != "env"))
        self.ds_rename.setEnabled(self.ds_del_btn.isEnabled())
        self.ds_switch.setEnabled(bool(pid and pid != active))
        self.ds_watch.setEnabled(bool(pid and pid != active))
        self.ds_watch.setText("停止监控" if pid in self.c.secondary.watch else "同时监控")

    def toggle_watch(self):
        pid = self.ds_combo.currentData()
        if pid:
            self.c.secondary.set_watch(pid, pid not in self.c.secondary.watch)
            self.build()

    def rename_ds(self):
        try:
            credentials.rename_deepseek_profile(
                self.c.store, self.ds_combo.currentData(), clean_alias(self.ds_name.text())
            )
        except ValueError as e:
            self.feedback.setText(str(e))
            return
        self.build()

    def recheck(self, name):
        self.c.refresh_quotas(force=True, only=name)
        if name in ("DeepSeek", "Codex"):
            self.c.secondary.refresh(True, only=name)
        self.sync()

    def recheck_all(self):
        self.c.refresh_quotas(force=True)
        self.c.secondary.refresh(True)
        self.sync()

    def add_ds_profile(self):
        if self.c.chat.ticket:
            self.feedback.setText("请等待当前对话结束或先停止生成。")
            return
        if "DeepSeek" in self.c.busy:
            QMessageBox.information(self, "正在查询余额", "请等待本次查询结束后再修改密钥。")
            return
        raw = self.ds_key.text().strip()
        if not raw:
            QMessageBox.warning(self, "请输入密钥", "请填写有效的 DeepSeek API Key。")
            return
        name = (
            self.ds_name.text().strip()
            or f"账号 {len(credentials.list_deepseek_profiles(self.c.store)) + 1}"
        )
        try:
            entry = credentials.add_deepseek_profile(self.c.store, clean_alias(name), raw, activate=True)
        except (pywintypes.error, ValueError, TypeError) as exc:
            QMessageBox.warning(self, "保存失败", str(exc) or "请检查 Windows 凭据管理器")
            return
        self.ds_name.clear()
        self.ds_key.clear()
        self.c.reset_balance(entry["scope"])
        self.c.refresh_quotas(force=True, only="DeepSeek")
        self.build()

    def switch_ds_profile(self):
        if not self.ds_combo or self.ds_combo.currentIndex() < 0:
            return
        if self.c.chat.ticket:
            self.feedback.setText("请等待当前对话结束或先停止生成。")
            return
        if "DeepSeek" in self.c.busy:
            QMessageBox.information(self, "正在查询余额", "请等待本次查询结束后再切换密钥。")
            return
        pid = self._ds_ids[self.ds_combo.currentIndex()]
        try:
            scope = credentials.select_deepseek_profile(self.c.store, pid)
        except (pywintypes.error, ValueError, TypeError) as exc:
            QMessageBox.warning(self, "切换失败", str(exc) or "请检查 Windows 凭据管理器")
            return
        self.c.reset_balance(scope)
        self.c.refresh_quotas(force=True, only="DeepSeek")
        self.build()

    def delete_ds_profile(self):
        if not self.ds_combo or self.ds_combo.currentIndex() < 0:
            return
        pid = self._ds_ids[self.ds_combo.currentIndex()]
        if pid == credentials.ENV_PROFILE_ID:
            return
        if self.c.chat.ticket:
            self.feedback.setText("请等待当前对话结束或先停止生成。")
            return
        if "DeepSeek" in self.c.busy:
            QMessageBox.information(self, "正在查询余额", "请等待本次查询结束后再删除密钥。")
            return
        target = next(
            (p["scope"] for p in credentials.list_deepseek_profiles(self.c.store) if p["id"] == pid), ""
        )
        dialog = QMessageBox(self)
        dialog.setWindowTitle("删除 DeepSeek 密钥")
        dialog.setText("是否同时清除此密钥对应的余额采样、对话、记忆和手账？备份不受影响。")
        keep = dialog.addButton("仅删除密钥", QMessageBox.ButtonRole.AcceptRole)
        purge = dialog.addButton("同时清除数据", QMessageBox.ButtonRole.DestructiveRole)
        cancel = dialog.addButton(QMessageBox.StandardButton.Cancel)
        dialog.setDefaultButton(cancel)
        if target and target == credentials.balance_scope(credentials.profile_key("env")):
            purge.setEnabled(False)
            dialog.setInformativeText("此密钥也由环境变量提供，保留共用数据。")
        dialog.exec()
        if dialog.clickedButton() not in (keep, purge):
            return
        try:
            scope = credentials.delete_deepseek_profile(self.c.store, pid)
        except (pywintypes.error, OSError):
            self.feedback.setText("删除失败，请检查凭据管理器。")
            return
        self.c.secondary.set_watch(pid, False)
        if scope != self.c.usage.account:
            self.c.reset_balance(scope)
            self.c.refresh_quotas(force=True, only="DeepSeek")
        if dialog.clickedButton() == purge and target and target != scope:
            import sqlite3

            from tripet.storage.privacy import remove_partition

            try:
                remove_partition(self.c.store, target)
                self.c.chat._drafts_by_scope.pop(target, None)
                self.c.memory.invalidate_cache()
                self.c.changed.emit()
            except sqlite3.Error:
                QMessageBox.warning(
                    self, "未清除数据", "密钥已移除，关联数据清理失败。请检查数据库占用。"
                )
        self.build()

    def open_custom_models(self):
        dlg = ModelDialog(self, self.c.store)
        dlg.exec()
        pick = dlg.selected_id if dlg.selected_id else self.panel.chat.current_model_id()
        self.panel.chat.reload_models(pick)
        self.build()

"""Privacy controls and maintenance actions. Data replacement runs after worker shutdown."""

from pathlib import Path

from PySide6.QtCore import QObject, Slot
from PySide6.QtWidgets import QFileDialog, QMessageBox
from shiboken6 import isValid

from tripet.storage import privacy, safety

from .style import ComboBox, button, card, label, row


def note(box, text):
    hint = label(text, 11, "#747990")
    hint.setWordWrap(True)
    box.addWidget(hint)
    return hint


class PrivacyTools(QObject):
    def __init__(self, settings):
        super().__init__(settings.panel)
        self.settings = settings
        self.panel = settings.panel
        self.c = settings.c
        self.store = self.c.store
        self.summary = None
        self.c.result.connect(self.completed)

    @Slot(str, object)
    def completed(self, key, value):
        if key == "privacy_sizes" and self.summary is not None and isValid(self.summary):
            self.summary.setText(
                "无法统计空间"
                if isinstance(value, Exception)
                else "   ·   ".join(f"{k} {v / 1048576:.1f} MiB" for k, v in value.items())
            )
        if key == "backup" and not self.settings.pet.closing:
            if isinstance(value, Exception):
                QMessageBox.warning(
                    self.panel,
                    "备份未完成",
                    str(value)
                    if isinstance(value, safety.StorageError)
                    else "检查磁盘空间和写入权限后重试。",
                )
            else:
                QMessageBox.information(
                    self.panel, "备份完成", "已校验并保存至本机，请勿公开分享。\n" + str(value)
                )

    def build(self, body):
        from .settings import Switch

        c = self.c
        box = card(body)
        box.addWidget(label("读取和保存", 14, bold=True))

        def network(flag):
            self.store.set("privacy/network", flag)
            c.optional_network = flag

        def chat(flag):
            if c.chat.ticket:
                self.settings.open("privacy")
                return
            self.store.set("privacy/chat", flag)
            c.chat.persist = flag
            c.chat.select(c.chat.role, "")

        for title, current, callback in (
            ("读取本机任务与用量日志", c.read_logs, c.set_log_access),
            ("保存聊天历史", c.chat.persist, chat),
            ("使用已确认的长期记忆", c.memory.enabled, c.memory.set_enabled),
            ("允许可选联网", c.optional_network, network),
        ):
            switch = Switch(title, current, callback, self.settings.pal)
            if callback is chat and c.chat.ticket:
                switch.setEnabled(False)
                switch.setToolTip("请在聊天结束后重新打开设置")
            box.addWidget(switch)
        note(
            box,
            "关闭日志读取后不再发起扫描，已开始的扫描可完成。切换聊天保存会新开对话，原记录保留。可选联网控制在线汇率和主动台词润色，额度查询与手动聊天独立。",
        )
        box = card(body)
        combo = ComboBox()
        combo.setAccessibleName("历史保留期限")
        for days in privacy.RETENTION:
            combo.addItem(f"{days} 天" if days else "长期保留", days)
        combo.setCurrentIndex(combo.findData(self.store.retention_days))
        combo.activated.connect(lambda i: self.retention(combo, i))
        box.addLayout(row(label("历史保留期限", 13, bold=True), None, combo))
        note(box, "每天清理到期的任务、用量明细和余额采样。聊天、记忆与备份单独管理。")
        box = card(body)
        box.addWidget(label("本地存储", 14, bold=True))
        self.summary = note(box, "正在统计…")
        store = self.store
        c.submit("privacy_sizes", lambda: privacy.sizes(store))
        labels = {
            "cache": "清额度缓存",
            "tasks": "清任务历史",
            "usage": "清用量与余额",
            "chat": "清所有对话",
            "all": "重置本地数据",
        }

        def action(key):
            return button(labels[key], lambda: self.clear(key, labels[key]), "quiet")

        box.addLayout(row(action("cache"), action("tasks")))
        box.addLayout(row(action("usage"), action("chat")))
        box.addLayout(row(action("all"), button("脱敏诊断报告", self.panel.export_diagnostics, "quiet")))
        note(box, "清理覆盖所有本地账号。手动备份、凭据、外部日志与角色文件保留。")

    def retention(self, combo, index):
        days = combo.itemData(index)
        if (
            days
            and QMessageBox.question(
                self.panel,
                "保留期限",
                f"清除超过 {days} 天的历史记录？此操作无法撤销。",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            != QMessageBox.Yes
        ):
            combo.setCurrentIndex(combo.findData(self.store.retention_days))
            return
        self.store.set("privacy/retention", days)
        self.store.retention_days = days
        self.c._prune_due = 0

    def offline(self, title, description, operation):
        if self.c.chat.ticket or self.c.busy.intersection({"backup", "import", "prune"}):
            QMessageBox.information(self.panel, title, "请先等待当前对话、备份或数据维护结束。")
            return
        if (
            QMessageBox.question(
                self.panel,
                title,
                description + "\n将关闭 TriPet 后执行，请先保存草稿。继续吗？",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            == QMessageBox.Yes
        ):
            self.store.on_exit = operation
            self.settings.pet.shutdown()

    def clear(self, key, title):
        message = "将清除所有账号的相应记录，无法撤销。"
        if key == "all":
            message = (
                "将重置偏好、历史、记忆和养成数据。保留隐私开关、账号连接、备份与素材。此操作无法撤销。"
            )
        self.offline(title, message, lambda: privacy.clear_offline(self.store, key))

    def system(self, body):
        box = card(body)
        box.addWidget(label("备份与恢复", 14, bold=True))
        store = self.store
        box.addLayout(
            row(
                button(
                    "创建本地备份",
                    lambda: self.c.submit("backup", lambda: safety.backup(store)),
                    "primary",
                ),
                button("恢复备份…", self.restore),
            )
        )
        note(box, "数据库备份含个人记录，仅供本机保管。恢复前会自动备份当前数据库。")
        box.addLayout(row(button("导出偏好…", self.export), button("导入偏好…", self.load)))
        note(box, "仅导出外观与桌宠行为，不含密钥、账号、个人路径或对话。")

    def restore(self):
        name, _ = QFileDialog.getOpenFileName(
            self.panel, "选择自己的 TriPet 备份", str(self.store.folder), "TriPet 数据库备份 (*.bak)"
        )
        if name:
            self.offline(
                "恢复备份",
                "仅恢复本人创建的可信备份。将替换当前数据库并保留恢复前副本。",
                lambda: safety.restore_offline(self.store, Path(name)),
            )

    def export(self):
        name, _ = QFileDialog.getSaveFileName(
            self.panel, "导出偏好", "TriPet-preferences.json", "JSON (*.json)"
        )
        if not name:
            return
        try:
            if Path(name).suffix.lower() != ".json":
                raise ValueError
            Path(name).write_text(safety.preferences(self.store), encoding="utf8")
        except (ValueError, OSError):
            QMessageBox.warning(self.panel, "导出失败", "请选择可写入的 JSON 文件。")

    def load(self):
        name, _ = QFileDialog.getOpenFileName(self.panel, "导入偏好", "", "JSON (*.json)")
        if not name:
            return
        try:
            path = Path(name)
            if path.stat().st_size > 16384:
                raise ValueError
            prefs = safety.parse_preferences(path.read_text("utf8"))
        except (ValueError, OSError, RecursionError):
            QMessageBox.warning(self.panel, "导入失败", "请选择由 TriPet 导出的有效偏好文件。")
            return
        self.offline(
            "导入偏好", f"应用 {len(prefs)} 项外观与桌宠偏好。", lambda: self.store.set_many(prefs)
        )

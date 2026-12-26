"""First-run setup; never start a platform test just by opening the wizard."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QCheckBox, QDialog, QProgressBar, QVBoxLayout

from tripet.core.controller import Worker
from tripet.pet.character import BUILTINS
from tripet.pet.local_packs import LEGACY_REVERSE
from tripet.system.health import PLATFORMS, discover

from .behavior import SIZES
from .capsule import MODES
from .health import TIPS, ConnectionTest, body_for, note, scroll_area
from .style import SCHEMES, THEMES, ComboBox, Palette, button, card, label, row, theme_style

STEPS = ("欢迎来到 TriPet", "选一位桌面伙伴", "检测本机连接", "连接你的平台", "调整桌面外观")


def options(items, selected, change):
    box = ComboBox()
    for key, text in items.items():
        box.addItem(text, key)
    box.setCurrentIndex(max(0, box.findData(selected)))
    box.currentIndexChanged.connect(lambda _: change(box.currentData()))
    return box


def launch_wizard(panel, *, first=False):
    wizard = Wizard(panel, first=first)
    wizard.exec()
    wizard.deleteLater()


class Wizard(QDialog):
    detected = Signal(str, object)

    def __init__(self, panel, *, first=False):
        super().__init__(None if first else panel)
        self.panel, self.pet, self.c = panel, panel.pet, panel.c
        self.first = first
        b = self.pet.behavior
        self.values = {
            "pet": self.pet.name,
            "size": b.size,
            "theme": b.theme,
            "scheme": b.scheme,
            "layout": self.pet.capsule.mode,
            "snap": b.flags["snap"],
            "fullscreen": b.flags["fullscreen"],
        }
        self.enabled = set(PLATFORMS) - self.c.disabled_platforms if not first else set()
        self.found = None
        self.allow_logs = False if first else self.c.read_logs
        self.test = ConnectionTest(self.c, self)
        self.test.changed.connect(self.update_test)
        self.detected.connect(self.on_detected)
        self.setWindowTitle("TriPet · 开始使用")
        self.setStyleSheet(theme_style(b.palette))
        bounds = self.screen().availableGeometry()
        self.resize(min(508, bounds.width() - 30), min(594, bounds.height() - 64))
        outer = QVBoxLayout(self)
        outer.setContentsMargins(22, 20, 22, 18)
        outer.setSpacing(12)
        self.counter = label("", 12, "#6454d6", True)
        self.title = label("", 22, bold=True)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(5)
        self.progress.setRange(0, 5)
        self.style_progress(b.palette)
        outer.addLayout(row(label("✦  TriPet", 16, "#6454d6", True), None, self.counter))
        outer.addWidget(self.progress)
        outer.addWidget(self.title)
        self.area = scroll_area()
        outer.addWidget(self.area, 1)
        self.skip = button("跳过平台", self.skip_platforms, "quiet")
        self.back = button("上一步", lambda: self.show_step(self.step - 1))
        self.next = button("下一步", self.forward, "primary")
        self.next.setMinimumSize(106, 36)
        self.next.setDefault(True)
        outer.addLayout(row(self.skip, None, self.back, self.next))
        self.show_step(0)

    def style_progress(self, pal):
        self.progress.setStyleSheet(
            f"QProgressBar{{background:{pal.border};border:0;border-radius:2px;}}"
            f"QProgressBar::chunk{{background:{pal.accent};border-radius:2px;}}"
        )

    def show_step(self, index):
        self.step = index
        self.title.setText(STEPS[index])
        self.counter.setText(f"设置向导    0{index + 1}   /   05")
        self.progress.setValue(index + 1)
        self.back.setVisible(index > 0)
        self.next.setText("开始陪伴" if index == 4 else "下一步")
        self.skip.setVisible(index in (2, 3))
        self.next.setEnabled(True)
        body = body_for(self.area)
        if index == 0:
            c = card(body, 18)
            art = row(None)
            for path in BUILTINS.values():
                art.addWidget(self.image(path, 98))
            art.addStretch()
            c.addLayout(art)
            c.addWidget(label("桌宠、额度与任务提醒", 15, bold=True))
            c.addWidget(note("拖动伙伴来移动，轻点摸头，双击聊天。点额度条查看用量，右键打开任务中心。"))
            c = card(body)
            c.addWidget(label("你决定连接哪些服务", 14, bold=True))
            c.addWidget(
                note(
                    "设置与历史保存在本机。额度查询会联系所选平台，云端聊天会发送当前对话和已启用的记忆。无需账号也可使用本地趣聊。"
                )
            )
            check = QCheckBox("读取本机任务日志，显示进度并统计用量")
            check.setChecked(self.allow_logs)
            check.toggled.connect(lambda v: setattr(self, "allow_logs", v))
            c.addWidget(check)
        elif index == 1:
            c = card(body)
            line = row()
            choices = {}
            for name, path in BUILTINS.items():
                cell = QVBoxLayout()
                cell.addWidget(self.image(path, 102))
                select = button(LEGACY_REVERSE[name], lambda n=name: self.pick(n, choices), "tab")
                select.setCheckable(True)
                select.setChecked(self.values["pet"] == name)
                choices[name] = select
                cell.addWidget(select)
                line.addLayout(cell, 1)
            c.addLayout(line)
            self.combo(c, "角色大小", "size", {n: f"{n}%" for n in SIZES})
            c.addWidget(note("之后可在「换宠」中预览动作、切换伙伴或导入自己的图片。"))
        elif index == 2:
            body.addWidget(note("勾选要自动同步额度的平台。此处只检查本机。全部跳过将关闭主账号同步。"))
            if self.found is None:
                self.next.setEnabled(False)
                body.addWidget(note("正在查找命令行工具与凭据…"))
                store = self.c.store
                self.c.pool.start(Worker("detect", lambda: discover(store), self.detected))
            else:
                tools, has_key = self.found
                for name in PLATFORMS:
                    c = card(body)
                    check = QCheckBox(name)
                    check.setChecked(name in self.enabled)
                    check.toggled.connect(lambda v, n=name: self.enable(n, v))
                    c.addWidget(check)
                    if name == "DeepSeek":
                        hint = "已检测到密钥" if has_key else "未配置密钥，可在下一步添加"
                    else:
                        argv, _, on_path = tools[name]
                        hint = (
                            ("已找到 CLI" if on_path else "已找到 CLI，未加入 PATH")
                            if argv
                            else "未找到 CLI，可在下一步查看安装说明"
                        )
                    c.addWidget(note(hint))
                body.addWidget(button("重新检测", self.rescan, "quiet"))
        elif index == 3:
            self.lines = {}
            if not self.enabled:
                body.addWidget(
                    note("暂未选择平台，将使用本地趣聊。可返回上一步选择，或稍后在设置中连接。", 14)
                )
            for name in PLATFORMS:
                if name not in self.enabled:
                    continue
                c = card(body, 10)
                action = "配置密钥" if name == "DeepSeek" else "登录指引"
                c.addLayout(
                    row(
                        label(name, 14, bold=True),
                        None,
                        button(action, lambda n=name: self.configure(n), "pill"),
                    )
                )
                c.addWidget(note(TIPS[name]))
                self.lines[name] = note("")
                c.addWidget(self.lines[name])
            self.test_btn = button("测试所选平台", lambda: self.test.start(self.enabled), "primary")
            body.addWidget(self.test_btn)
            self.test_btn.setVisible(bool(self.enabled))
            self.update_test()
        else:
            c = card(body)
            self.combo(c, "主题", "theme", {n: n for n in THEMES})
            self.combo(c, "明暗模式", "scheme", SCHEMES)
            self.combo(c, "额度胶囊", "layout", MODES)
            for key, text in (("snap", "拖至屏幕边缘时收纳"), ("fullscreen", "全屏时自动让位")):
                check = QCheckBox(text)
                check.setChecked(self.values[key])
                check.toggled.connect(lambda v, k=key: self.values.update({k: v}))
                c.addWidget(check)
            body.addWidget(
                note(
                    "额度同步 · " + ("、".join(n for n in PLATFORMS if n in self.enabled) or "全部关闭")
                )
            )
            body.addWidget(note("可从「设置 → 系统与诊断」再次打开向导。账号中心里保存的更改即时生效。"))
        body.addStretch()
        self.area.verticalScrollBar().setValue(0)

    def combo(self, layout, title, key, items):
        def change(value):
            self.values[key] = value
            if key in ("theme", "scheme"):
                dark = self.values["scheme"] == "dark" or (
                    self.values["scheme"] == "system" and self.pet.behavior.palette.dark
                )
                palette = Palette(self.values["theme"], dark)
                self.style_progress(palette)
                self.setStyleSheet(theme_style(palette))

        widget = options(items, self.values[key], change)
        widget.setFixedWidth(162)
        layout.addLayout(row(label(title), None, widget))

    @staticmethod
    def image(path, size):
        pic = label("")
        pic.setAlignment(Qt.AlignCenter)
        art = QPixmap(str(path)).scaled(size * 2, size * 2, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        art.setDevicePixelRatio(2)
        pic.setPixmap(art)
        return pic

    def pick(self, role, buttons):
        self.values["pet"] = role
        for name, item in buttons.items():
            item.setChecked(name == role)

    def rescan(self):
        self.found = None
        self.show_step(2)

    def on_detected(self, key, result):
        if isinstance(result, Exception):
            result = ({n: ([], "", False) for n in PLATFORMS}, False)
        self.found = result
        if self.step == 2:
            self.show_step(2)

    def enable(self, name, checked):
        (self.enabled.add if checked else self.enabled.discard)(name)

    def configure(self, name):
        self.panel.open_accounts(name, parent=self)
        self.test.results.pop(name, None)
        self.found = None
        self.update_test()

    def update_test(self):
        if self.step != 3:
            return
        self.test_btn.setEnabled(not self.test.pending)
        for n, line in self.lines.items():
            result = self.test.results.get(n)
            line.setText("检测中…" if n in self.test.pending else result[1] if result else "尚未测试")

    def skip_platforms(self):
        self.enabled.clear()
        self.show_step(4)

    def forward(self):
        if self.step < 4:
            self.show_step(self.step + 1)
            return
        self.apply()
        self.accept()

    def done(self, result):
        self.test.timeout.stop()
        self.test.pending.clear()
        super().done(result)

    def reject(self):
        if self.first:
            self.enabled.clear()
            self.allow_logs = False
            self.apply()
        super().reject()

    def apply(self):
        b, v = self.pet.behavior, self.values
        was_disabled = set(self.c.disabled_platforms)
        self.c.disabled_platforms = set(PLATFORMS) - self.enabled
        self.c.store.set("quota_disabled", sorted(self.c.disabled_platforms))
        if self.first:
            self.c.read_logs = self.allow_logs
            self.c.live_codex = None if self.allow_logs else ()
            self.c.store.set("privacy/logs", self.c.read_logs)
            if not self.c.usage.account or "DeepSeek" not in self.enabled:
                self.c.store.set("chat_model", "local")
        else:
            if self.allow_logs != self.c.read_logs:
                self.c.set_log_access(self.allow_logs)
            for name in sorted(was_disabled & self.enabled):
                self.c.refresh_quotas(force=True, only=name)
        if v["pet"] != self.pet.name:
            self.pet.choose(v["pet"])
        if v["size"] != b.size:
            b.resize(v["size"])
        b.change_theme(v["theme"])
        b.change_scheme(v["scheme"])
        self.pet.capsule.configure(mode=v["layout"])
        for key in ("snap", "fullscreen"):
            if v[key] != b.flags[key]:
                b.option(key, v[key])
        self.c.store.set("welcome_pending", False)
        self.c.changed.emit()

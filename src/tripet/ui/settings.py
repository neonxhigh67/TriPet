"""Preferences, grouped by use rather than controller implementation."""

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QGridLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QVBoxLayout,
)

from tripet import __version__
from tripet.core.controller import DEFAULT_LIMITS, REFRESH_PRESETS
from tripet.pet.local_packs import LEGACY_REVERSE, find_pack
from tripet.providers.chat import load_custom_models

from .accounts import account_status
from .behavior import MODES, OPACITIES, OPTIONS, SIZES
from .capsule import MODES as LAYOUTS
from .icons import icon, pix
from .style import COLORS, SCHEMES, THEMES, ComboBox, NumberBox, Palette, button, card, label, row

MUTED = "#747990"
OK = "#197a5e"
ERR = "#ac5037"
INTERVAL_CHOICES = (60, 120, 180, 300, 600, 900, 1800)
SECTIONS = {
    "appearance": ("外观", "主题与配色、额度胶囊、显示模式"),
    "desktop": ("桌宠行为", "贴边收纳、漫游、穿透与互动"),
    "account": ("账号与连接", "平台账号、API Key 与自定义模型"),
    "monitor": ("额度监控", "刷新频率、余额预警与通知"),
    "companion": ("智能陪伴", "角色人设、记忆管理、主动提醒与养成"),
    "motion": ("动画管理", "动作包、素材目录与缓存"),
    "privacy": ("隐私与数据", "日志权限、保存期限与本地清理"),
    "system": ("系统与诊断", "备份恢复、配置与诊断报告"),
}


SEARCH = {
    "appearance": "大小 透明度 深色 浅色 颜色 缩放 卡片",
    "desktop": "托盘 全屏 隐藏 贴边 鼠标 穿透 触摸 摸头",
    "account": "Codex agy Antigravity Google DeepSeek 登录 密钥 授权 同步 OpenRouter",
    "monitor": "阈值 低额度 间隔 速率 通知 提醒",
    "companion": "免打扰 静音 生日 手账 久坐 提醒",
    "motion": "导入 预览 立绘 路径 加载 动作包 校验 SHA 缓存 卸载 更新 拖放 隔离",
    "privacy": "清除 删除 隐私 历史 对话 联网 权限",
    "system": "首次 引导 向导 修复 错误 日志 版本 更新 自启 开机 升级 CPU 内存 退出 导出 备份 还原",
}
RESET = {
    "appearance": "恢复双子星、跟随系统、100% 大小与透明度、完整模式和标准胶囊。",
    "desktop": "恢复全屏让位、贴边、摸头台词与透明区域穿透，关闭漫游和整窗穿透。",
    "account": "恢复三个主平台的自动额度同步，会向已配置平台查询额度。不修改登录与密钥。",
    "monitor": "恢复均衡刷新和默认低余额阈值。",
    "companion": "恢复主动提醒规则、免打扰时间、任务提示音和音乐联动。保留人设和本地记录。",
    "motion": "恢复默认动作包搜索目录并启用动作包。不会删除本地文件。",
    "privacy": "恢复为不限保存期限，停止定期清理。不会重新开启任何已关闭的授权或恢复已删除记录。",
}


class Switch(QCheckBox):
    def __init__(self, text, checked, callback, pal):
        super().__init__(text)
        self.pal = pal
        self.setChecked(checked)
        self.clicked.connect(callback)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(33)

    def hitButton(self, pt):
        return self.rect().contains(pt)

    def paintEvent(self, event):
        pal = self.pal
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(QColor(pal.accent if self.hasFocus() or self.underMouse() else pal.ink))
            p.drawText(
                self.rect(), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text()
            )
            x = self.width() - 35
            y = (self.height() - 19) // 2
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(pal.accent if self.isChecked() else pal.muted))
            p.drawRoundedRect(x, y, 34, 19, 10, 10)
            p.setBrush(QColor(pal.inverse if self.isChecked() else "#ffffff"))
            p.drawEllipse(x + (18 if self.isChecked() else 3), y + 3, 13, 13)


class Settings:
    def __init__(self, panel):
        self.panel = panel
        self.pet = panel.pet
        self.c = panel.c
        self.section = None
        self.threshold_draft = {}
        from .privacy import PrivacyTools

        self.data_tools = PrivacyTools(self)

    @property
    def pal(self):
        return self.pet.behavior.palette

    def open(self, key):
        self.section = key
        self.panel.select(3)
        self.panel.scroll.verticalScrollBar().setValue(0)

    def reset(self):
        key = self.section
        if key not in RESET or QMessageBox.question(
            self.panel, "恢复本类默认值", RESET[key], QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        ) != QMessageBox.Yes:
            return
        b = self.pet.behavior
        if key == "appearance":
            cap = self.pet.capsule
            cap.order, cap.hidden = list(COLORS), set()
            cap.configure(mode="standard")
            b.change_mode("full")
            b.resize(100)
            b.change_opacity(100)
            b.change_theme("双子星")
            b.change_scheme("system")
        elif key == "desktop":
            for k in ("fullscreen", "snap", "talk", "pixel_click", "wander", "passthrough"):
                b.option(k, k not in ("wander", "passthrough"))
        elif key == "account":
            self.c.disabled_platforms.clear()
            self.c.store.set("quota_disabled", [])
            self.c.refresh_quotas(force=True)
        elif key == "monitor":
            self.threshold_draft.clear()
            self.c.limits = {k: list(v) for k, v in DEFAULT_LIMITS.items()}
            self.c.store.set("limits", self.c.limits)
            self.c.apply_refresh_preset("balanced")
        elif key == "companion":
            self.c.proactive.save_config({})
            b.flags["break_remind"] = self.c.proactive.config["categories"]["break_nudge"]
            for k in ("music_link", "sound", "auto_pet"):
                b.option(k, k != "auto_pet")
        elif key == "motion":
            self.c.store.set_many({"pack/"+n: "" for n in (*LEGACY_REVERSE, *LEGACY_REVERSE.values())})
            self.toggle_packs(True)
            return
        elif key == "privacy":
            self.c.store.set("privacy/retention", 0)
            self.c.store.retention_days = 0
        self.open(key)

    def build(self, body):
        p = self.pal
        if self.section:
            back = button("设置", lambda: self.open(None), "quiet")
            back.setIcon(icon("left", p.muted))
            head = row(back, label(SECTIONS[self.section][0], 15, bold=True), None)
            if self.section in RESET:
                head.addWidget(button("恢复默认", self.reset, "quiet"))
            body.addLayout(head)
            getattr(self, self.section)(body)
            return
        body.setSpacing(7)
        search = QLineEdit()
        search.setPlaceholderText("搜索设置，例如「密钥」「透明度」「诊断」")
        search.setClearButtonEnabled(True)
        search.setAccessibleName("搜索设置")
        body.addWidget(search)
        entries = {}
        for i, (key, (title, info)) in enumerate(SECTIONS.items()):
            b = button("", lambda k=key: self.open(k))
            b.setAccessibleName(title)
            b.setFixedHeight(50)
            b.setStyleSheet(
                f"QPushButton{{background:{p.surface};border:1px solid {p.border};border-radius:14px;}} QPushButton:hover,QPushButton:focus{{background:{p.soft};border-color:{p.accent};}}"
            )
            ink = (
                p.accent,
                p.platforms["DeepSeek"],
                p.good,
                p.warning,
                p.accent,
                p.platforms["Codex"],
                p.good,
                p.muted,
            )[i]
            logo = QLabel()
            logo.setPixmap(pix(key, ink, 34, p.shade(ink)))
            arrow = QLabel()
            arrow.setPixmap(pix("right", p.muted, 16))
            line = row(logo, 5)
            line.setContentsMargins(13, 5, 14, 5)
            col = QVBoxLayout()
            col.setSpacing(1)
            col.addWidget(label(title, 13, bold=True))
            col.addWidget(label(info, 11, MUTED))
            line.addLayout(col, 1)
            line.addWidget(arrow)
            b.setLayout(line)
            for child in b.findChildren(QLabel):
                child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            body.addWidget(b)
            entries[key] = b
        empty = label("未找到匹配的设置，试试更短的关键词。", 12, MUTED)
        body.addWidget(empty)
        empty.hide()

        def filter_settings(text):
            words = text.casefold().split()
            count = 0
            for k, btn in entries.items():
                match = all(word in (" ".join(SECTIONS[k]) + " " + SEARCH[k]).casefold() for word in words)
                btn.setVisible(match)
                count += int(match)
            empty.setVisible(not count)

        search.textChanged.connect(filter_settings)

    def appearance(self, body):
        behavior = self.pet.behavior
        cap = self.pet.capsule
        c = card(body)
        c.addLayout(row(label("主题", 14, bold=True), None, label("点击即时预览并保存", 11, MUTED)))
        c.addLayout(
            row(
                *(
                    button(
                        v,
                        lambda k=k: behavior.change_scheme(k),
                        "primary" if k == behavior.scheme else "",
                    )
                    for k, v in SCHEMES.items()
                )
            )
        )
        for group in (list(THEMES)[:4], list(THEMES)[4:]):
            line = row()
            for theme in group:
                item = button(theme, lambda t=theme: behavior.change_theme(t))
                part = Palette(theme, self.pal.dark)
                selected = theme == behavior.theme
                item.setIcon(icon("check" if selected else "brand", part.accent, 14))
                edge = part.accent if selected else part.soft
                item.setStyleSheet(
                    f"QPushButton{{background:{part.soft};color:{part.accent};border:1px solid {edge};padding:5px 2px;}} QPushButton:hover{{border-color:{part.accent};}}"
                )
                line.addWidget(item, 1)
            c.addLayout(line)
        c = card(body)
        c.addLayout(row(label("额度胶囊", 14, bold=True), None, label("至少保留一个平台", 11, MUTED)))
        c.addLayout(
            row(
                *(
                    button(v, lambda k=k: self.configure(mode=k), "primary" if k == cap.mode else "")
                    for k, v in LAYOUTS.items()
                )
            )
        )
        for i, name in enumerate(cap.order):
            check = Switch(
                name, name in cap.names, lambda checked, n=name: self.configure(toggle=n), self.pal
            )
            check.setEnabled(name in cap.hidden or len(cap.names) > 1)
            line = row(check, 12)
            line.setStretch(0, 1)
            for direction, step, text in (("up", -1, "上移"), ("down", 1, "下移")):
                arrow = button("", lambda n=name, s=step: self.configure(move=(n, s)), "icon")
                arrow.setFixedSize(28, 28)
                enabled = 0 <= i + step < len(cap.order)
                arrow.setIcon(icon(direction, self.pal.muted if enabled else self.pal.border, 16))
                arrow.setAccessibleName(text + name)
                arrow.setToolTip(text + name)
                arrow.setEnabled(enabled)
                line.addWidget(arrow)
            c.addLayout(line)
        c = card(body)
        c.addWidget(label("桌面显示", 14, bold=True))
        size = ComboBox()
        size.addItems([f"{n}%" for n in SIZES])
        size.setCurrentIndex(SIZES.index(behavior.size))
        size.currentIndexChanged.connect(lambda index: behavior.resize(SIZES[index]))
        mode_keys = list(MODES)
        mode_box = ComboBox()
        mode_box.addItems(list(MODES.values()))
        mode_box.setCurrentIndex(mode_keys.index(behavior.mode))
        mode_box.currentIndexChanged.connect(lambda idx: behavior.change_mode(mode_keys[idx]))
        opacity_box = ComboBox()
        opacity_box.addItems([f"{n}%" for n in OPACITIES])
        opacity_box.setCurrentIndex(OPACITIES.index(behavior.opacity))
        opacity_box.currentIndexChanged.connect(lambda idx: behavior.change_opacity(OPACITIES[idx]))
        for title, box in (("角色大小", size), ("显示模式", mode_box), ("透明度", opacity_box)):
            box.setAccessibleName(title)
            box.setFixedWidth(144)
            c.addLayout(row(label(title), None, box))

    def configure(self, **kw):
        self.pet.capsule.configure(**kw)
        self.panel.select(3)

    def switches(self, body, keys):
        c = card(body)
        behavior = self.pet.behavior
        for key in keys:
            c.addWidget(
                Switch(
                    OPTIONS[key],
                    behavior.flags[key],
                    lambda state, k=key: behavior.option(k, state),
                    self.pal,
                )
            )

    def desktop(self, body):
        self.switches(body, ("fullscreen", "snap", "wander", "talk", "pixel_click", "passthrough"))

    def companion(self, body):
        from .companion_settings import build_companion_section

        build_companion_section(self, body)

    def edit_persona(self):
        self.panel.select(5)
        self.panel.chat.personality()

    def motion(self, body):
        from .pack_center import build_motion_section

        build_motion_section(self, body)

    def choose_pack(self, name):
        path = QFileDialog.getExistingDirectory(self.panel, f"选择 {name} 素材目录")
        if not path:
            return
        try:
            find_pack(name, Path(path))
        except (ValueError, KeyError, TypeError, OSError):
            QMessageBox.warning(self.panel, "无法加载", "未找到匹配的角色动作包，请检查目录。")
            return
        self.set_path(name, path)

    def set_path(self, name, path):
        self.c.store.set("pack/" + name, path)
        self.c.store.set("pack/" + LEGACY_REVERSE[name], "")
        self.toggle_packs(True)

    def toggle_packs(self, enabled):
        self.c.store.set("local_packs", enabled)
        self.reload()

    def reload(self):
        self.panel._pet_thumbs.clear()
        self.pet.reload_packs()
        self.panel.select(3)

    def account(self, body):
        # Unified account & connection card
        c = card(body, 10)
        c.addLayout(
            row(
                label("账号与连接", 14, bold=True),
                None,
                button("管理账号 ›", self.panel.open_accounts, "primary"),
            )
        )
        for plat, st_text, is_ok in account_status(self.c):
            st_lbl = label("", 11, OK if is_ok else ERR)
            st_lbl.setText(st_lbl.fontMetrics().elidedText(st_text, Qt.TextElideMode.ElideRight, 182))
            st_lbl.setToolTip(st_text)
            c.addLayout(row(label("●", 10, COLORS[plat]), label(plat, 12, bold=True), None, st_lbl))
        sync = card(body)
        sync.addWidget(label("主账号自动额度同步", 14, bold=True))
        for n in COLORS:
            sync.addWidget(Switch(n, n not in self.c.disabled_platforms,
                                  lambda v, name=n: self.toggle_sync(name, v), self.pal))
        custom_count = len(load_custom_models(self.c.store))
        if custom_count:
            c.addWidget(label(f"✦ 已配置 {custom_count} 个自定义聊天模型 API", 11, MUTED))

    def toggle_sync(self, name, enabled):
        self.c.set_platform_enabled(name, enabled)
        if enabled:
            self.c.refresh_quotas(force=True, only=name)

    def monitor(self, body):
        # Per-platform refresh policy card
        c = card(body, 10)
        c.addWidget(label("额度刷新策略", 14, bold=True))
        cur_preset = self.c.refresh_policy.get("preset", "balanced")
        preset_btns = []
        for pkey, cfg in REFRESH_PRESETS.items():
            b = button(
                cfg["label"],
                lambda k=pkey: self.panel._apply_preset(k),
                "primary" if cur_preset == pkey else "",
            )
            preset_btns.append(b)
        c.addLayout(row(*preset_btns))
        policy_hint = label("下方为各平台的空闲刷新间隔，任务期间会自动加速。", 11, MUTED)
        policy_hint.setWordWrap(True)
        c.addWidget(policy_hint)
        for plat in COLORS:
            cur_sec = self.c.idle_interval(plat)
            choices = list(INTERVAL_CHOICES)
            if cur_sec not in choices:
                choices.append(cur_sec)
                choices.sort()
            combo = ComboBox()
            combo.setFixedWidth(144)
            combo.setAccessibleName(plat + " 空闲刷新间隔")
            for sec in choices:
                combo.addItem(f"每 {sec // 60} 分钟", sec)
            combo.setCurrentIndex(choices.index(cur_sec))
            combo.currentIndexChanged.connect(
                lambda idx, p=plat, box=combo: self.panel._set_interval(p, box.itemData(idx))
            )
            c.addLayout(row(label("●", 10, COLORS[plat]), label(plat, 12, bold=True), None, combo))

        # DeepSeek balance alerts card
        c = card(body)
        c.addWidget(label("DeepSeek · 余额提醒", 14, bold=True))
        hint = label("余额偏低或恢复时提醒，同一周期内不重复通知。", 11, MUTED)
        hint.setWordWrap(True)
        c.addWidget(hint)
        grid = QGridLayout()
        grid.setSpacing(8)
        grid.setColumnStretch(0, 1)
        c.addLayout(grid)
        for col, heading in enumerate(("币种", "偏低", "紧急")):
            grid.addWidget(
                label(heading, 12, MUTED),
                0,
                col,
                Qt.AlignCenter if col else Qt.AlignLeft | Qt.AlignVCenter,
            )
        inputs = {}
        for r, (cur, values) in enumerate(self.c.limits.items(), 1):
            grid.addWidget(label(cur), r, 0)
            fields = []
            for col, v in enumerate(values, 1):
                spin = NumberBox()
                spin.setRange(0, 999999)
                spin.setFixedWidth(120)
                spin.setAlignment(Qt.AlignCenter)
                spin.setAccessibleName(cur + (" 偏低" if col == 1 else " 紧急"))
                key = cur, col
                spin.setValue(self.threshold_draft.get(key, v))
                spin.valueChanged.connect(lambda value, k=key: self.threshold_draft.update({k: value}))
                fields.append(spin)
                grid.addWidget(spin, r, col)
            inputs[cur] = fields

        def save():
            values = {k: [a.value(), b.value()] for k, (a, b) in inputs.items()}
            if any(lo < hi for lo, hi in values.values()):
                QMessageBox.warning(self.panel, "检查阈值", "紧急金额不能大于偏低金额")
                return
            self.c.limits = values
            self.c.warnings.pop("DeepSeek", None)
            self.c.store.set("limits", values)
            self.threshold_draft.clear()
            if snap := self.c.data.get("DeepSeek"):
                level = snap.alert(values)
                self.c.warnings["DeepSeek"] = level
                if level > 0:
                    self.c.alert.emit("warning", "DeepSeek 余额偏低")
            self.pet.sync()
            self.panel.select(0)

        c.addWidget(button("保存提醒", save, "primary"))

    def privacy(self, body):
        self.data_tools.build(body)

    def system(self, body):
        from .health import HealthDialog, note
        from .onboarding import launch_wizard

        def diagnose():
            dlg = HealthDialog(self.panel)
            dlg.exec()
            dlg.deleteLater()

        tools = card(body)
        tools.addWidget(label("连接与运行检查", 14, bold=True))
        tools.addWidget(note("检查登录、工具版本、数据库、动作文件和资源占用，按结果修复。"))
        tools.addLayout(row(button("一键诊断", diagnose, "primary"),
                            button("重新打开引导", lambda: launch_wizard(self.panel))))
        from .updates import open_updates

        tools.addWidget(button("启动与更新", lambda: open_updates(self.panel)))
        self.data_tools.system(body)
        body.addWidget(label(f"TriPet  ·  v{__version__}", 14, bold=True))
        # Diagnostics & maintenance card
        c = card(body, 10)
        c.addLayout(
            row(
                label("诊断与日志", 14, bold=True),
                None,
                button("导出诊断报告…", self.panel.export_diagnostics, "quiet"),
            )
        )
        diag_hint = label(
            "自动记录本地异常与动画暂停原因；导出报告已脱敏，不含 API Key、对话正文与个人路径。",
            11,
            MUTED,
        )
        diag_hint.setWordWrap(True)
        c.addWidget(diag_hint)

        body.addWidget(button("隐藏到系统托盘", self.pet.stash))
        body.addWidget(button("退出 TriPet", self.pet.shutdown))

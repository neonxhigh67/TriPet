"""Manual preflight with the controller's existing account and serial CLI lanes."""

import platform
import time
from datetime import datetime

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QDialog, QScrollArea, QVBoxLayout, QWidget

from tripet.providers.quota import error_code
from tripet.system.health import PLATFORMS, TOOLS, local_checks

from .style import button, card, label, row, theme_style

TIPS = {
    "Codex": "安装 Codex CLI 后执行 codex login，选择 ChatGPT 登录。API Key 不提供订阅额度。",
    "Antigravity": "安装 agy 1.5.22 或更新版本，执行 agy login 并使用同一 Google 账号。Gemini API Key 不适用。",
    "DeepSeek": "配置开放平台 API Key 或 DEEPSEEK_API_KEY。网页版账号不能查询 API 余额。",
}


def note(text, size=12, color="#747990"):
    w = label(text, size, color)
    w.setWordWrap(True)
    w.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return w


def scroll_area():
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    area.setFrameShape(QScrollArea.NoFrame)
    area.setStyleSheet("QScrollArea,QWidget#checkBody{background:transparent;}")
    return area


def body_for(area):
    page = QWidget()
    page.setObjectName("checkBody")
    body = QVBoxLayout(page)
    body.setContentsMargins(0, 0, 6, 0)
    body.setSpacing(9)
    old = area.takeWidget()
    if old is not None:
        old.deleteLater()
    area.setWidget(page)
    return body


def result_text(name, controller, result):
    if isinstance(result, Exception):
        return error_code(result), controller.errors.get(name) or "检测失败"
    current = controller.data.get(name)
    newer = (
        name == "Codex"
        and current
        and current.account == result.account
        and current.timestamp >= result.timestamp
        and name not in controller.auth_errors
    )
    if (current is not result and not newer) or name in controller.errors:
        return "unverified", controller.errors.get(name) or "账号状态已变化，请重新检测"
    method = "API Key" if name == "DeepSeek" else result.auth_method
    return "ok", "已连接 · " + (method or "已授权")


class ConnectionTest(QObject):
    changed = Signal()

    def __init__(self, controller, parent):
        super().__init__(parent)
        self.c = controller
        self.pending = set()
        self.results = {}
        self.timeout = QTimer(self, singleShot=True, interval=65000)
        self.timeout.timeout.connect(self.expire)
        self.c.result.connect(self.receive)

    def start(self, names):
        if self.pending:
            return
        self.pending = set(names)
        self.results.clear()
        for name in tuple(self.pending):
            if not self.c.paused:
                self.c.refresh_quotas(force=True, only=name)
            if name not in self.c.busy:
                self.pending.remove(name)
                self.results[name] = ("paused", "已暂停，请恢复桌宠后再试")
        if self.pending:
            self.timeout.start()
        self.changed.emit()

    def expire(self):
        for name in self.pending:
            self.results[name] = ("timeout", "检测超时，请检查网络和代理")
        self.pending.clear()
        self.changed.emit()

    def receive(self, key, result):
        if key not in self.pending:
            return
        self.pending.remove(key)
        self.results[key] = result_text(key, self.c, result)
        if not self.pending:
            self.timeout.stop()
        self.changed.emit()


class HealthDialog(QDialog):
    def __init__(self, panel):
        super().__init__(panel)
        self.panel, self.c = panel, panel.c
        self.setWindowTitle("TriPet · 系统与诊断")
        self.setStyleSheet(theme_style(panel.pet.behavior.palette))
        bounds = self.screen().availableGeometry()
        self.resize(min(540, bounds.width() - 32), min(660, bounds.height() - 64))
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        self.run_btn = button("开始诊断", self.run, "primary")
        root.addLayout(row(label("连接与运行检查", 18, bold=True), None, self.run_btn))
        self.summary = note("将调用本机 CLI 并查询已配置平台的额度与余额，不发送聊天内容。")
        root.addWidget(self.summary)
        self.area = scroll_area()
        root.addWidget(self.area, 1)
        self.export = button("导出脱敏报告…", panel.export_diagnostics)
        self.export.setEnabled(False)
        root.addLayout(row(self.export, None, button("完成", self.accept)))
        self.test = ConnectionTest(self.c, self)
        self.test.changed.connect(self.render)
        self.c.result.connect(self.receive)
        self.wait = QTimer(self, singleShot=True, interval=250)
        self.wait.timeout.connect(self.dispatch)
        self.checking = False
        self.safe = {}
        self.paths = {}
        self.render()

    def done(self, result):
        self.wait.stop()
        self.checking = False
        self.test.timeout.stop()
        self.test.pending.clear()
        super().done(result)

    def run(self):
        if self.checking or self.test.pending:
            return
        self.checking = True
        self.wait_started = time.monotonic()
        self.safe = {}
        self.test.results.clear()
        self.export.setEnabled(False)
        self.run_btn.setEnabled(False)
        self.render()
        self.dispatch()

    def dispatch(self):
        if self.c.paused or time.monotonic() - self.wait_started > 50:
            self.receive("self_check", RuntimeError())
            return
        if any(k in (*TOOLS, "self_check") or k.startswith("balance/cx-") for k in self.c.busy):
            self.summary.setText("等待正在进行的 CLI 查询完成…")
            self.wait.start()
            return
        self.summary.setText("正在检查命令行版本、数据库、动作文件与资源占用…")
        pet = self.panel.pet
        pets = [pet, *pet.multipet.companions.values()]
        packs = [w.sprite.player.pack for w in pets if w.sprite.player]
        store = self.c.store
        self.c.submit("self_check", lambda: local_checks(store, packs))

    def receive(self, key, value):
        if key != "self_check" or not self.checking or self.wait.isActive():
            return
        self.checking = False
        if isinstance(value, Exception):
            self.summary.setText("检测中断，请恢复桌宠并检查本机文件权限后重试。")
            self.run_btn.setEnabled(True)
            return
        self.safe, self.paths = value
        self.safe["checked_at"] = datetime.now().isoformat(timespec="seconds")
        self.safe["scale_pct"] = [round(s.devicePixelRatio() * 100) for s in QGuiApplication.screens()]
        self.test.start(
            [
                n
                for n in PLATFORMS
                if self.paths.get(n) or (n == "DeepSeek" and self.safe["credential_present"])
            ]
        )

    def render(self):
        pos = self.area.verticalScrollBar().value()
        body = body_for(self.area)
        env = card(body)
        scale = " / ".join(f"{round(s.devicePixelRatio() * 100)}%" for s in QGuiApplication.screens())
        env.addWidget(label("本机环境", 14, bold=True))
        env.addWidget(note(f"{platform.system()} {platform.release()}  ·  屏幕缩放 {scale}"))
        if not self.safe:
            env.addWidget(note("报告只记录版本和检查结果。CLI 路径仅在此处显示。"))
            body.addStretch()
            return
        data = self.safe
        env.addWidget(
            note(
                f"CPU {data['cpu_pct']:.3f}%（{data['sample_s']} 秒采样）  ·  工作集 {data['rss_mib']} MiB"
            )
        )
        uptime = int(time.monotonic() - self.c.diagnostics.started_mono)
        env.addWidget(note(f"句柄 {data['handles']}  ·  运行 {uptime // 60} 分 {uptime % 60} 秒"))
        issues = 0
        states = {}
        for name in PLATFORMS:
            c = card(body)
            c.addLayout(
                row(
                    label(name, 14, bold=True),
                    None,
                    button("账号设置", lambda n=name: self.panel.open_accounts(n), "pill"),
                )
            )
            if name in TOOLS:
                info = data["tools"][name]
                v = info["version"]
                if v != "missing":
                    ver = v if v != "unreadable" else "版本读取失败"
                    path_hint = "PATH 已配置" if info["on_path"] else "未加入 PATH，可从安装目录启动"
                    c.addWidget(note(f"{TOOLS[name]} {ver}  ·  {path_hint}"))
                    path = self.paths[name]
                    path_label = note(path, 11)
                    path_label.setToolTip(path)
                    c.addWidget(path_label)
                    if v == "unreadable" or (
                        name == "Antigravity" and tuple(map(int, v.split("."))) < (1, 5, 22)
                    ):
                        c.addWidget(note("请升级或重新安装 CLI 并重启 TriPet。", color="#ac5037"))
                        issues += 1
            code, text = self.test.results.get(
                name, ("missing", "未找到 CLI" if name in TOOLS else "未配置密钥")
            )
            if name in self.test.pending:
                code, text = "pending", "正在验证登录与额度…"
            states[name] = code
            c.addWidget(note(text, 12, "#197a5e" if code == "ok" else "#ac5037"))
            if code not in ("ok", "pending"):
                c.addWidget(note(TIPS[name]))
                issues += 1
        system = card(body)
        system.addWidget(label("数据与动画", 14, bold=True))
        db = "快速检查正常" if data["quick_check"] else "异常，请先备份并在系统设置中恢复可靠副本"
        system.addWidget(note(f"数据库 v{data['schema']} · {db}"))
        pets = [self.panel.pet, *self.panel.pet.multipet.companions.values()]
        cache = sum(p.sprite.cache_bytes() for p in pets) / 1048576
        disk = sum(p.sprite.player.loop_store.size for p in pets if p.sprite.player) / 1048576
        system.addWidget(
            note(f"已加载 {data['clips']} 个动作  ·  循环缓存 {cache:.1f} MiB  ·  临时帧 {disk:.1f} MiB")
        )
        bad = data["unreadable_assets"] + sum(len(p.sprite.player.bad) for p in pets if p.sprite.player)
        system.addWidget(
            note(
                f"{bad} 项异常，请在动画管理中重新加载动作包。"
                if bad
                else "内置立绘与已加载动作文件检查正常"
            )
        )
        issues += int(not data["quick_check"]) + int(bool(bad))
        body.addStretch()
        self.area.verticalScrollBar().setValue(pos)
        if self.test.pending:
            self.summary.setText("正在查询平台余额与授权方式…")
        else:
            self.summary.setText(
                f"检查完成 · {issues} 项需留意。未配置的平台可跳过。"
                if issues
                else "检查完成 · 各项正常"
            )
            self.c.diagnostics.health_snapshot = {**data, "connections": states}
            self.run_btn.setText("重新检测")
            self.run_btn.setEnabled(True)
            self.export.setEnabled(True)

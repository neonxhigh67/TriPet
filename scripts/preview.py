import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter
from PySide6.QtWidgets import QApplication

from tripet.core.controller import Controller
from tripet.core.models import BalanceItem, Snapshot, Task, WindowBucket
from tripet.pet.character import CAT_POSES, STARCAT
from tripet.storage import Store
from tripet.ui.style import STYLE
from tripet.ui.window import PetWindow

app = QApplication([])
app.setStyle("Fusion")
app.setStyleSheet(STYLE)
temp = tempfile.TemporaryDirectory()
c = Controller(Store(temp.name))
local = "--local" in sys.argv
c.store.set("local_packs", local)
future = time.time() + 3600 * 2.6
c.data = {
    "Codex": Snapshot(
        [
            WindowBucket("Codex", "5 小时", 82, reset=future),
            WindowBucket("Codex", "每周", 56, reset=future),
        ]
    ),
    "Antigravity": Snapshot(
        [
            WindowBucket(g, p, percent, reset=future)
            for g in ("Gemini Models", "Claude and GPT Models")
            for p, percent in [("5 小时", 62), ("每周", 78)]
        ]
    ),
    "DeepSeek": Snapshot(balances=[BalanceItem("CNY", "26.80", "21.80", "5.00")]),
}
c.tasks = [Task("demo", "优化桌宠动画与额度显示", "", "working", "a", time.time())]
w = PetWindow(c)
w.setAttribute(Qt.WA_DontShowOnScreen)
w.panel.setAttribute(Qt.WA_DontShowOnScreen)
w.bubble.setAttribute(Qt.WA_DontShowOnScreen)
w.show()
Path(".local").mkdir(exist_ok=True)
for n in range(4):
    w.show_panel(n)
    app.processEvents()
    w.panel.grab().save(f".local/page{n}.png")
w.panel.hide()
image = QImage(1052, 292, QImage.Format.Format_ARGB32)
image.fill(QColor("#e9ecfa"))
p = QPainter(image)
for i, name in enumerate(("白龙娘", "星猫娘", "鲸鱼女仆")):
    w.choose(name)
    w.sprite.state.until = 0
    w.sprite.state.task = "idle"
    w.focus_task = None
    app.processEvents()
    p.drawPixmap(i * 350 + 4, 10, w.grab())
p.end()
image.save(".local/installed-preview.png" if local else "docs/preview.png")
if not local:
    w.choose(STARCAT)
    assert set(w.sprite.poses) == set(CAT_POSES)
    sheet = QImage(960, 246, QImage.Format.Format_ARGB32)
    sheet.fill(QColor("#f1f0ff"))
    painter = QPainter(sheet)
    painter.setPen(QColor("#38316b"))
    painter.setFont(QFont("Microsoft YaHei UI", 11, QFont.Weight.DemiBold))
    for i, (mode, title) in enumerate(CAT_POSES.items()):
        w.sprite.play(mode)
        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#ffffff"))
        painter.drawRoundedRect(QRect(i * 240 + 5, 5, 230, 236), 18, 18)
        painter.restore()
        painter.drawPixmap(240 * i + 8, 10, w.grab(QRect(60, w.sprite.y(), 224, 183)))
        painter.drawText(QRect(240 * i, 195, 240, 32), Qt.AlignmentFlag.AlignCenter, title)
    painter.end()
    sheet.save("docs/starcat.png")
    c.store.set("local_packs", True)
    c.store.set("pack/" + STARCAT, ":bundled:")
    w.choose(STARCAT)
    w.sprite.state.task = "idle"
    w.show_panel(4)
    w.perform("working")
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QComboBox

    w.panel.scroll.widget().findChild(QComboBox).setCurrentText("任务")
    loop = QEventLoop()
    QTimer.singleShot(690, loop.quit)
    loop.exec()
    w.panel.grab().save("docs/gallery.png")
    w.panel.hide()
    actions = [
        ("idle", "双星待机"),
        ("thinking", "好奇思考"),
        ("working", "专注工作"),
        ("quota", "查阅额度"),
        ("touch", "摸头回应"),
        ("wink", "眨眼卖萌"),
        ("drag", "拎起晃脚"),
        ("landing", "轻盈落地"),
        ("warning", "低额提醒"),
        ("happy", "闪耀开唱"),
        ("cheer", "星光应援"),
        ("sleep", "抱猫小憩"),
    ]
    sheet = QImage(880, 660, QImage.Format.Format_ARGB32)
    sheet.fill(QColor("#ebeafa"))
    painter = QPainter(sheet)
    painter.setRenderHint(QPainter.Antialiasing)
    for index, (mode, title) in enumerate(actions):
        x, y = index % 4 * 220, index // 4 * 220
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#ffffff"))
        painter.drawRoundedRect(QRect(x + 5, y + 5, 210, 210), 20, 20)
        w.perform(mode)
        while w.sprite.player.transition:
            w.sprite.player.due = 0
            w.sprite.player.tick("idle")
        for _ in range(w.sprite.cache.count // 4):
            w.sprite.cache.advance()
        # Capture a settled pose instead of the transient crossfade between clips.
        w.sprite.player.blend_until = 0
        painter.drawPixmap(x + 10, y + 4, w.grab(QRect(72, w.sprite.y(), 200, 183)))
        painter.setPen(QColor("#403867"))
        painter.setFont(QFont("Microsoft YaHei UI", 11, QFont.Weight.DemiBold))
        painter.drawText(QRect(x, y + 177, 220, 28), Qt.AlignCenter, title)
    painter.end()
    sheet.save("docs/starcat-actions.png")
w.hide()
c.diagnostics.close()

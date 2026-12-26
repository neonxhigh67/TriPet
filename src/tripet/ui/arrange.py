"""Touch-friendly ordering and per-character animation settings."""

from functools import partial

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QInputDialog, QLabel, QMessageBox, QVBoxLayout, QWidget

from tripet.pet.arrangement import Arrangement

from .style import ComboBox, button, card, label, row

MUTED = "#747990"


class Grip(QLabel):
    def __init__(self, rows, index, move):
        super().__init__("⠿")
        self.rows, self.index, self.move_item = rows, index, move
        self.setFixedWidth(18)
        self.setAlignment(Qt.AlignCenter)
        self.setCursor(Qt.OpenHandCursor)
        self.setToolTip("拖动排序")
        self.target = None

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.setCursor(Qt.ClosedHandCursor)
            self.target = self.index

    def mouseMoveEvent(self, e):
        if self.target is None:
            return
        pos = e.globalPosition().toPoint()
        self.mark(None)
        self.target = min(
            range(len(self.rows)),
            key=lambda i: abs(self.rows[i].mapFromGlobal(pos).y() - self.rows[i].height() / 2),
        )
        self.mark(self.target)

    def mark(self, index):
        if self.target is not None:
            self.rows[self.target].setStyleSheet("")
        if index is not None and index != self.index:
            self.rows[index].setStyleSheet("background-color:rgba(128,110,225,0.20);")

    def mouseReleaseEvent(self, e):
        self.setCursor(Qt.OpenHandCursor)
        if self.target is None:
            return
        self.mouseMoveEvent(e)
        target = self.target
        self.mark(None)
        self.target = None
        if target != self.index:
            self.move_item(self.index, target)


def arrows(i, n, move):
    up = button("↑", partial(move, i, i - 1), "pill")
    down = button("↓", partial(move, i, i + 1), "pill")
    for b, enabled, hint in [(up, i > 0, "上移"), (down, i < n - 1, "下移")]:
        b.setFixedSize(28, 26)
        b.setEnabled(enabled)
        b.setToolTip(hint)
        b.setAccessibleName(hint)
    return up, down


def clear(layout):
    while layout.count():
        widget = layout.takeAt(0).widget()
        widget.hide()
        widget.deleteLater()


def short(widget, title, width):
    widget.setText(widget.fontMetrics().elidedText(title, Qt.ElideRight, width).replace("&", "&&"))
    widget.setToolTip(title)


class Editor(QWidget):
    def __init__(self, panel):
        super().__init__()
        self.panel = panel
        self.player = panel.pet.sprite.player
        self.pack = self.player.pack
        self.uid = panel.pet.arrangement_id
        self.prefs = Arrangement.read(panel.c.store, self.uid)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(9)
        self.groups = ComboBox()
        self.groups.setMinimumContentsLength(7)
        self.groups.setSizeAdjustPolicy(ComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.groups.setMaximumWidth(218)
        self.groups.currentTextChanged.connect(self.show_clips)
        c = card(layout, 10)
        self.enable = QCheckBox("待机轮播")
        self.enable.setChecked(self.prefs.enabled)
        self.enable.toggled.connect(self.toggle)
        self.total = label("", 11, MUTED)
        c.addLayout(row(self.enable, self.total, None, button("恢复默认", self.reset, "pill")))
        self.queue = QVBoxLayout()
        c.addLayout(self.queue)
        layout.addLayout(row(label("动作分类", 13, bold=True), None, self.groups))
        self.choices = QVBoxLayout()
        layout.addLayout(self.choices)
        self.render_queue()
        self.populate(self.category(self.player.key))

    def category(self, key):
        return self.prefs.categories.get(key, self.pack.clips[key].category)

    def populate(self, group):
        self.groups.blockSignals(True)
        self.groups.clear()
        self.groups.addItems(list(dict.fromkeys(self.category(k) for k in self.pack.clips)))
        self.groups.setCurrentText(group)
        self.groups.blockSignals(False)
        self.show_clips(self.groups.currentText())

    def show_clips(self, group):
        clear(self.choices)
        for key, clip in self.pack.clips.items():
            if self.category(key) != group:
                continue
            w = QWidget()
            play = button("", partial(self.play, key), "title")
            short(play, "▷   " + clip.title, 170)
            add = button(
                "已加入" if key in self.prefs.keys else "＋ 待机", partial(self.add, key), "pill"
            )
            add.setEnabled(key not in self.prefs.keys)
            add.setToolTip("加入待机列表")
            line = row(play, None, button("分类", partial(self.edit, key), "pill"), add)
            line.setContentsMargins(2, 0, 2, 0)
            w.setLayout(line)
            self.choices.addWidget(w)
            w.show()

    def play(self, key):
        if self.panel.pet.sprite.player is self.player:
            self.panel.pet.perform(key)
            if key in self.player.bad:
                self.render_queue()
                QMessageBox.warning(
                    self, "无法点播", f"动作文件不可用：{self.pack.clips[key].file().name}"
                )

    def save(self):
        self.prefs.save(self.panel.c.store, self.uid)
        if self.panel.pet.sprite.player is self.player:
            self.player.configure(self.prefs)
        self.render_queue()
        self.show_clips(self.groups.currentText())

    def toggle(self, enabled):
        self.prefs.enabled = enabled
        self.save()

    def add(self, key):
        if key not in self.prefs.keys:
            self.prefs.keys.append(key)
            self.save()

    def move_item(self, i, j):
        self.prefs.keys.insert(j, self.prefs.keys.pop(i))
        self.save()

    def remove(self, key):
        self.prefs.keys.remove(key)
        self.save()

    def reset(self):
        self.prefs = Arrangement()
        self.enable.blockSignals(True)
        self.enable.setChecked(False)
        self.enable.blockSignals(False)
        self.save()
        self.populate(self.category(self.player.key))

    def edit(self, key):
        options = [self.groups.itemText(i) for i in range(self.groups.count())]
        name, ok = QInputDialog.getItem(
            self,
            "动作分类",
            "选择已有分类，或输入新名称",
            options,
            options.index(self.category(key)),
            True,
        )
        if not ok or not name.strip():
            return
        self.prefs.categories[key] = " ".join(name.split())[:14]
        self.save()
        self.populate(self.category(key))

    def remap(self, key):
        choices = [k for k in self.pack.clips if k not in self.prefs.keys and k not in self.player.bad]
        if not choices:
            QMessageBox.information(self, "替换动作", "暂无未加入的动作，请先移除一项。")
            return
        titles = [f"{i + 1} · {self.pack.clips[k].title}" for i, k in enumerate(choices)]
        value, ok = QInputDialog.getItem(self, "替换动作", "选择新动作，保留原位置", titles, 0, False)
        if ok:
            new = choices[titles.index(value)]
            self.prefs.replace(key, new)
            self.save()
            self.populate(self.category(new))

    def render_queue(self):
        clear(self.queue)
        keys = self.prefs.keys
        self.total.setText(f"{len(keys)} 项" if keys else "默认随机")
        if not keys:
            self.queue.addWidget(label("点下方「＋ 待机」添加动作，开启后按顺序播放", 11, MUTED))
            return
        rows = []
        for i, k in enumerate(keys):
            w = QWidget()
            rows.append(w)
            grip = Grip(rows, i, self.move_item)
            bad = k not in self.pack.clips or k in self.player.bad
            pick = button("", partial(self.remap if bad else self.play, k), "title")
            short(pick, ("失效 · 替换 " + k) if bad else f"{i + 1:02}  " + self.pack.clips[k].title, 147)
            line = row(
                grip,
                pick,
                None,
                *arrows(i, len(keys), self.move_item),
                button("移除", partial(self.remove, k), "pill"),
            )
            line.setContentsMargins(0, 0, 0, 0)
            w.setLayout(line)
            self.queue.addWidget(w)
            w.show()

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

COLORS = {"Codex": "#087f71", "Antigravity": "#6e58d7", "DeepSeek": "#3266d5"}
DARK_COLORS = {"Codex": "#62d9ba", "Antigravity": "#b7a4ff", "DeepSeek": "#89b8ff"}
SCHEMES = {"system": "跟随系统", "light": "浅色", "dark": "深色"}
STYLE = """
QWidget {font-family:"Microsoft YaHei UI","Segoe UI";font-size:13px;}
QWidget#content,QWidget#viewport,QScrollArea {border:none;background:transparent;}
QPushButton{padding:6px 10px;border:0;border-radius:9px;font-weight:600;}
QPushButton#tab {padding:8px 4px; border-radius:10px;}
QPushButton#icon {padding:0;border-radius:10px;}
QPushButton#title {text-align:left;padding:3px 2px;}
QPushButton#pill {padding:4px 9px;border-radius:9px;font-size:11px;}
QMenu{padding:6px;border-radius:10px;}
QMenu::item{padding:7px 22px;border-radius:6px;}
QMenu::separator{height:1px;margin:5px;}
QComboBox,QLineEdit,QDoubleSpinBox,QSpinBox {padding:6px 9px; border-radius:9px;}
QComboBox{padding-right:21px;}
QComboBox::drop-down{width:21px;border:none;}
QDoubleSpinBox{padding-right:22px;}
QDoubleSpinBox::up-button,QDoubleSpinBox::down-button{background:transparent;border:none;width:22px;}
QDoubleSpinBox::up-button{subcontrol-origin:border;subcontrol-position:top right;}
QDoubleSpinBox::down-button{subcontrol-origin:border;subcontrol-position:bottom right;}
QComboBox QAbstractItemView{padding:4px;outline:0;}
QCheckBox{spacing:8px;padding:4px;}
QScrollBar:vertical{background:transparent;width:6px;margin:0;}
QScrollBar::handle:vertical{border-radius:3px;min-height:28px;}
QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{height:0;}
QScrollBar::add-page:vertical,QScrollBar::sub-page:vertical{background:transparent;}
QToolTip{background:#25263b;color:white;padding:8px;border:none;}
QTextBrowser,QPlainTextEdit{padding:9px;border-radius:13px;}
"""


class NumberBox(QDoubleSpinBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        from .icons import pix

        with QPainter(self) as p:
            for direction, center in (("up", self.height() // 4), ("down", self.height() * 3 // 4)):
                p.drawPixmap(
                    self.width() - 18,
                    center - 7,
                    pix(direction, self.palette().text().color().name(), 14),
                )


class ComboBox(QComboBox):
    """Keep the dropdown indicator legible on both Windows colour schemes."""

    def paintEvent(self, event):
        super().paintEvent(event)
        from .icons import pix

        with QPainter(self) as p:
            p.drawPixmap(
                self.width() - 20,
                (self.height() - 14) // 2,
                pix("down", self.palette().text().color().name(), 14),
            )


def mix(a, b, t):
    x, y = QColor(a), QColor(b)
    return QColor(
        *(round(u * (1 - t) + v * t) for u, v in zip(x.getRgb()[:3], y.getRgb()[:3], strict=True))
    ).name()


class Palette:
    def __init__(self, theme, dark):
        accent, tint, _, strip, highlight = THEMES[theme]
        self.dark = dark
        self.accent = mix(highlight, "#ffffff", 0.08) if dark else accent
        self.inverse = "#161524" if dark else "#ffffff"
        self.ink = "#f0f1fb" if dark else "#24253c"
        self.muted = "#a7afc5" if dark else "#676e86"
        self.surface = mix("#222533", accent, 0.055) if dark else "#ffffff"
        self.base = mix("#151722", accent, 0.055) if dark else mix("#f6f7fb", tint, 0.56)
        self.border = "#383b50" if dark else mix("#e3e6ef", accent, 0.045)
        self.soft = mix(self.surface, self.accent, 0.14 if dark else 0.09)
        self.subtle = mix(self.surface, self.muted, 0.11 if dark else 0.08)
        self.warning = "#ffba70" if dark else "#ac551b"
        self.error = "#ff9297" if dark else "#bd3546"
        self.good = "#72d7af" if dark else "#13765d"
        self.platforms = DARK_COLORS if dark else COLORS
        self.colors = (self.accent, mix(self.surface, self.accent, 0.045), self.base, strip, highlight)

    def shade(self, ink):
        return mix(self.surface, ink, 0.15 if self.dark else 0.085)


def theme_style(p):
    tones = {
        "muted": p.muted,
        "accent": p.accent,
        "error": p.error,
        "good": p.good,
        "warning": p.warning,
        **p.platforms,
    }
    labels = "".join(f'QLabel[tone="{tone}"] {{color:{ink};}}' for tone, ink in tones.items())
    return (
        labels
        + f"""
    QWidget {{color:{p.ink};selection-background-color:{p.accent};selection-color:{p.inverse};}}
    QDialog,QMessageBox {{background:{p.base};}}
    QWidget#card,QWidget#rail {{background:{p.surface};border:1px solid {p.border};border-radius:16px;}}
    QWidget#rail {{border-radius:13px;}}
    QPushButton {{background:{p.subtle};color:{p.ink};}}
    QPushButton#quiet,QPushButton#tab,QPushButton#title,QPushButton#icon {{background:transparent;color:{p.muted};}}
    QPushButton#title {{color:{p.ink};}}
    QPushButton#pill {{background:{p.subtle};color:{p.muted};}}
    QPushButton:hover,QPushButton#pill:hover,QPushButton#quiet:hover,QPushButton#icon:hover,QPushButton#title:hover,QPushButton#tab:hover {{background:{p.soft};color:{p.accent};}}
    QPushButton:checked,QPushButton#tab:checked,QPushButton#primary {{background:{p.accent};color:{p.inverse};}}
    QPushButton#primary:hover,QPushButton:pressed {{background:{mix(p.accent, p.ink, 0.16)};color:{p.inverse};}}
    QPushButton:disabled,QPushButton#quiet:disabled {{color:{mix(p.muted, p.surface, 0.3)};}}
    QLineEdit,QDoubleSpinBox,QSpinBox,QComboBox,QTextBrowser,QPlainTextEdit,QMenu,QComboBox QAbstractItemView {{
        background:{p.surface};border:1px solid {p.border};color:{p.ink};}}
    QLineEdit:focus,QDoubleSpinBox:focus,QSpinBox:focus,QComboBox:hover,QPlainTextEdit:focus {{border:1px solid {p.accent};}}
    QMenu::item:selected {{background:{p.soft};color:{p.accent};}}
    QMenu::separator,QScrollBar::handle:vertical{{background:{mix(p.surface, p.muted, 0.32)};}}
    QScrollBar::handle:vertical:hover{{background:{p.muted};}}
    """
    )


TONES = {
    "#747990": "muted",
    "#70768c": "muted",
    "#716f91": "muted",
    "#6454d6": "accent",
    "#ac5037": "error",
    "#197a5e": "good",
    "#ae5425": "warning",
    **{ink: name for name, ink in COLORS.items()},
}


def label(text, size=13, color="#272b44", bold=False):
    w = QLabel(str(text))
    w.setTextFormat(Qt.TextFormat.PlainText)
    w.setProperty("tone", TONES.get(color, "ink"))
    w.setStyleSheet(f"font-size:{size}px;font-weight:{650 if bold else 400};")
    return w


def button(text, cb, kind=""):
    w = QPushButton(text)
    w.setObjectName(kind)
    w.setCursor(Qt.CursorShape.PointingHandCursor)
    w.clicked.connect(lambda checked=False: cb())
    return w


def row(*items):
    layout = QHBoxLayout()
    layout.setSpacing(6)
    for item in items:
        if item is None:
            layout.addStretch()
        elif isinstance(item, int):
            layout.addSpacing(item)
        else:
            layout.addWidget(item)
    return layout


def card(layout, pad=13):
    box = QWidget()
    box.setObjectName("card")
    c = QVBoxLayout(box)
    c.setContentsMargins(pad, pad, pad, pad)
    c.setSpacing(7)
    layout.addWidget(box)
    return c


# Accent, capsule, panel, task strip and highlight.
THEMES = {
    "双子星": ("#6454d6", "#fdfdff", "#f4f3fe", "#24223f", "#bdb6ff"),
    "薄荷": ("#107867", "#edfff8", "#e4f7ef", "#164e47", "#95f4d8"),
    "樱花": ("#ad4068", "#fff3f8", "#ffedf5", "#602e4a", "#ffc0da"),
    "海盐": ("#315bad", "#f2f8ff", "#e8f3ff", "#153968", "#9fdcff"),
    "琥珀": ("#99570e", "#fff9ed", "#fff1da", "#56351e", "#ffd595"),
    "杏桃": ("#b44334", "#fff5ed", "#ffeadf", "#682f32", "#ffc4ac"),
    "青竹": ("#467335", "#f7fff1", "#eff8e7", "#2a452d", "#caef9c"),
    "雾灰": ("#505972", "#f6f7fa", "#e8eaf0", "#262d3a", "#d9e2f5"),
}

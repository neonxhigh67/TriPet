"""Single-clip dynamic preview dialog (releases decoders immediately on close) and drag-drop box."""

from __future__ import annotations

import time
from math import ceil
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QDialog, QFrame, QLabel, QVBoxLayout

from tripet.pet.frame_cache import FrameCache
from tripet.pet.local_packs import Pack
from tripet.pet.pack_manager import CORE_ACTIONS, format_bytes, pack_disk_bytes
from tripet.pet.player import Sequence

from .style import ComboBox, button, card, label, row

MUTED = "#747990"
ERR = "#ac5037"
PREVIEW_PX = 216
SUPPORTED_DROPS = {".zip", ".png", ".gif", ".webp"}


class DropImportBox(QFrame):
    """Drag-and-drop area accepting ZIP packs, images, or local animation directories."""

    dropped = Signal(object)

    def __init__(self, pal, hint_text="拖放 ZIP 动作包、图片或本地目录到此处", parent=None):
        super().__init__(parent)
        self.pal = pal
        self._active = False
        self.setAcceptDrops(True)
        self.setObjectName("dropBox")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(2)
        self.title_lbl = label(hint_text, 12, bold=True)
        self.title_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title_lbl.setWordWrap(True)
        self.sub_lbl = label("支持 .zip / .webp / .gif / .png 或动作包目录", 10, MUTED)
        self.sub_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.sub_lbl.setWordWrap(True)
        layout.addWidget(self.title_lbl)
        layout.addWidget(self.sub_lbl)
        self._apply_style(False)

    def _apply_style(self, active: bool):
        self._active = active
        p = self.pal
        border = p.accent if active else p.border
        bg = p.soft if active else p.surface
        self.setStyleSheet(
            f"QFrame#dropBox{{background:{bg};border:1.5px dashed {border};border-radius:12px;}}"
        )

    @staticmethod
    def extract_path(mime) -> Path | None:
        if not mime or not mime.hasUrls():
            return None
        for url in mime.urls():
            if not url.isLocalFile():
                continue
            p = Path(url.toLocalFile())
            if p.is_dir() or p.suffix.lower() in SUPPORTED_DROPS:
                return p
        return None

    def dragEnterEvent(self, event):
        if self.extract_path(event.mimeData()) is not None:
            self._apply_style(True)
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        self._apply_style(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        self._apply_style(False)
        path = self.extract_path(event.mimeData())
        if path is not None:
            event.acceptProposedAction()
            self.dropped.emit(path)
        else:
            event.ignore()


class ClipPreviewDialog(QDialog):
    """Standalone single-clip preview that immediately releases FrameCache/Sequence on close."""

    def __init__(self, parent, title: str, source: Pack | Path, initial_key: str | None = None):
        super().__init__(parent)
        self.source = source
        self._cache = None
        self._paused = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._tick)
        self.setWindowTitle(f"动作预览 · {title}")
        self.setFixedWidth(360)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        raw_bytes = pack_disk_bytes(source, fast=True)
        disk = f" · {format_bytes(raw_bytes)}" if raw_bytes >= 0 else ""
        if isinstance(source, Pack):
            ver = f" · v{source.version}" if source.version else ""
            sub = f"{len(source.clips)} 个动作{ver}{disk}"
        else:
            sub = f"单图 / 动图{disk}"
        layout.addLayout(row(label(title, 15, bold=True), None, label(sub, 11, MUTED)))

        box = card(layout, 10)
        self.canvas = QLabel()
        self.canvas.setFixedHeight(PREVIEW_PX)
        self.canvas.setAlignment(Qt.AlignmentFlag.AlignCenter)
        box.addWidget(self.canvas)

        self.meta_lbl = label("", 11, MUTED)
        self.meta_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.meta_lbl.setWordWrap(True)
        box.addWidget(self.meta_lbl)

        self.clip_box = None
        self.pause_btn = button("暂停", self._toggle_pause, "pill")
        if isinstance(source, Pack):
            self.clip_box = ComboBox()
            self.clip_box.setAccessibleName("预览动作")
            keys = list(source.clips)
            for key in keys:
                clip = source.clips[key]
                self.clip_box.addItem(f"{clip.category} · {clip.title}", key)
            start_key = initial_key if initial_key in source.clips else ("idle" if "idle" in source.clips else keys[0])
            self.clip_box.setCurrentIndex(keys.index(start_key))
            self.clip_box.currentIndexChanged.connect(self._on_clip_changed)
            layout.addLayout(row(self.clip_box, self.pause_btn))

            # Compact fallback coverage line
            mapped = [m for m in CORE_ACTIONS if source.choices(m)]
            fb = label(f"核心动作覆盖：{len(mapped)}/{len(CORE_ACTIONS)}（缺失动作自动回退待机）", 11, MUTED)
            fb.setWordWrap(True)
            layout.addWidget(fb)
        else:
            layout.addLayout(row(None, self.pause_btn))

        layout.addLayout(row(None, button("关闭", self.accept, "primary")))

        if isinstance(source, Pack):
            self._load_clip(self.clip_box.currentData())
        else:
            self._load_image(source)

    def release_resources(self):
        """Stop playback timer and immediately close active decoder/frame buffers."""
        self._timer.stop()
        if self._cache is not None:
            self._cache.close()
            self._cache = None
        self.canvas.clear()

    def _toggle_pause(self):
        self._paused = not self._paused
        self.pause_btn.setText("继续" if self._paused else "暂停")
        if self._paused:
            self._timer.stop()
        elif self._cache is not None and self._cache.count > 1:
            self._timer.start(16)

    def _on_clip_changed(self, _index):
        if self.clip_box is not None:
            self._load_clip(self.clip_box.currentData())

    def _render_current(self):
        if self._cache is None:
            return
        frame = self._cache.frame
        if frame.isNull():
            return
        ratio = self.devicePixelRatioF()
        px = round(PREVIEW_PX * ratio)
        pix = QPixmap.fromImage(frame).scaled(
            px, px, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
        )
        pix.setDevicePixelRatio(ratio)
        self.canvas.setPixmap(pix)

    def _load_image(self, path: Path):
        self.release_resources()
        try:
            ratio = self.devicePixelRatioF()
            px = round(PREVIEW_PX * ratio)
            self._cache = FrameCache(path, display_size=QSize(px, px), cache_loop=False)
            self._render_current()
            src = self._cache.source_size
            self.meta_lbl.setText(f"{src.width()}×{src.height()} · {self._cache.count} 帧 · {self._cache.kind.upper()}")
            self.pause_btn.setEnabled(self._cache.count > 1)
            if not self._paused and self._cache.count > 1:
                self._timer.start(max(16, ceil(self._cache.delay * 1000)))
        except (OSError, ValueError) as exc:
            self.release_resources()
            self.meta_lbl.setStyleSheet(f"color:{ERR};")
            self.meta_lbl.setText(f"预览失败：{exc}")
            self.pause_btn.setEnabled(False)

    def _load_clip(self, key: str):
        self.release_resources()
        if not isinstance(self.source, Pack) or key not in self.source.clips:
            return
        clip = self.source.clips[key]
        ratio = self.devicePixelRatioF()
        px = round(PREVIEW_PX * ratio)
        target = QSize(px, px)
        try:
            if clip.count:
                self._cache = Sequence(clip, target, stride=1, storage=None, cache_loop=False)
                info = f"序列帧 · {clip.count} 帧 · {clip.fps:g} FPS"
            else:
                self._cache = FrameCache(
                    clip.path, local_animation=True, display_size=target, cache_loop=False
                )
                src = self._cache.source_size
                info = f"WebP · {src.width()}×{src.height()} · {self._cache.count} 帧"
            self.meta_lbl.setStyleSheet(f"color:{MUTED};")
            self.meta_lbl.setText(info)
            self._render_current()
            self.pause_btn.setEnabled(self._cache.count > 1)
            if not self._paused and self._cache.count > 1:
                self._timer.start(max(16, ceil(self._cache.delay * 1000)))
        except (OSError, ValueError) as exc:
            self.release_resources()
            self.meta_lbl.setStyleSheet(f"color:{ERR};")
            self.meta_lbl.setText(f"无法预览此动作：{exc}")
            self.pause_btn.setEnabled(False)

    def _tick(self):
        if self._paused or self._cache is None or not self.isVisible():
            return
        try:
            self._cache.advance()
            self._render_current()
            if self._cache.count > 1:
                wait_ms = max(16, ceil((self._cache.due - time.perf_counter()) * 1000))
                self._timer.start(wait_ms)
        except (OSError, ValueError) as exc:
            self.release_resources()
            self.meta_lbl.setStyleSheet(f"color:{ERR};")
            self.meta_lbl.setText(f"播放中断：{exc}")

    def hideEvent(self, event):
        self.release_resources()
        super().hideEvent(event)

    def closeEvent(self, event):
        self.release_resources()
        super().closeEvent(event)

    def done(self, result):
        self.release_resources()
        super().done(result)

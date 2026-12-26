"""Pack Management Center mounted under Settings -> 动画管理."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtWidgets import QDialog, QFileDialog, QMessageBox, QVBoxLayout

from tripet.core.controller import Worker
from tripet.pet.character import import_pet
from tripet.pet.local_packs import DRAGON, STARCAT, find_pack
from tripet.pet.pack_manager import (
    cache_stats,
    clear_all_caches,
    detect_local_directory,
    format_bytes,
    list_pack_records,
    remove_quarantined,
    scan_quarantined,
    uninstall_imported_pack,
    update_imported_pack,
    verify_pack_integrity,
    warm_pack_sizes,
)

from .pack_preview import ClipPreviewDialog, DropImportBox
from .style import button, card, label, row

MUTED = "#747990"
OK = "#197a5e"
ERR = "#ac5037"


class _PackOperation(QDialog):
    """Keep the GUI event loop responsive during disk reads, hashing and full decode."""
    finished_work = Signal(str, object)

    def __init__(self, panel, message):
        super().__init__(panel)
        self.setWindowTitle("TriPet · 动作包管理")
        self.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, False)
        QVBoxLayout(self).addWidget(label(message, 13))
        self.value = None
        self.finished_work.connect(self.receive)

    def reject(self):
        # Closing is deferred until the filesystem transaction has finished.
        pass

    @Slot(str, object)
    def receive(self, key, value):
        self.value = value
        self.accept()


def _run_operation(panel, message, fn):
    if "import" in panel.c.busy:
        raise ValueError("正在导入，请稍后再试")
    dlg = _PackOperation(panel, message)
    try:
        panel.c.pool.start(Worker("pack", fn, dlg.finished_work))
        dlg.exec()
        result = dlg.value
        if isinstance(result, Exception):
            raise ValueError(str(result) or "操作失败") from result  # noqa: TRY004 - show worker errors in UI
        if result is None:
            raise ValueError("操作已中断")
        return result
    finally:
        dlg.deleteLater()


def _open_preview(panel, title: str, source):
    dlg = ClipPreviewDialog(panel, title, source)
    dlg.exec()
    dlg.deleteLater()


def _verify_and_report(panel, record):
    install_dir = (
        panel.c.store.folder / "characters" / record.folder_id if record.folder_id else None
    )
    try:
        rep = _run_operation(panel, "正在校验动作文件和安装记录…",
                             lambda: verify_pack_integrity(record.source, install_dir=install_dir))
    except ValueError as exc:
        QMessageBox.warning(panel, "校验失败", str(exc))
        return
    lines = [
        f"角色：{record.name}",
        f"结果：{rep.summary}",
        f"占用：{format_bytes(rep.total_bytes)}",
    ]
    if rep.fingerprint:
        lines.append(f"SHA-256 指纹：{rep.fingerprint[:16]}…")
    if rep.issues:
        lines.append("")
        lines.append("发现的问题：")
        lines.extend("• " + item for item in rep.issues[:8])
        if len(rep.issues) > 8:
            lines.append(f"……其余 {len(rep.issues) - 8} 项已省略")
        QMessageBox.warning(panel, "完整性校验未通过", "\n".join(lines))
    else:
        QMessageBox.information(panel, "完整性校验通过", "\n".join(lines))


def handle_drop_or_path(settings, path: Path):
    """Handle a dropped or selected ZIP, image, or local directory smartly."""
    panel = settings.panel
    path = Path(path)
    if path.is_dir():
        try:
            detected = _run_operation(panel, '正在识别动作目录…', lambda: detect_local_directory(path))
        except ValueError as exc:
            QMessageBox.warning(panel, "未识别到动作包", str(exc))
            return
        if detected.role is not None:
            ver = f"（v{detected.version}）" if detected.version else ""
            msg = (
                f"已识别为「{detected.role}」本地动作目录{ver}：\n"
                f"• 动作数量：{detected.clip_count} 个\n"
                f"• 占用空间：{format_bytes(detected.disk_bytes)}\n\n"
                f"是否设为 {detected.role} 的本地素材目录？（文件保留在原位置）"
            )
            if (
                QMessageBox.question(
                    panel,
                    "识别到本地动作目录",
                    msg,
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes,
                )
                == QMessageBox.StandardButton.Yes
            ):
                settings.set_path(detected.role, str(detected.root))
            return
        # Generic tripet.pack.v1 directory -> import into private characters directory
        panel.c.submit("import", lambda p=detected.root: import_pet(panel.c.store, p))
        if panel.page in (2, 3):
            panel.select(panel.page)
        return

    if path.is_file():
        panel.c.submit("import", lambda p=path: import_pet(panel.c.store, p))
        if panel.page in (2, 3):
            panel.select(panel.page)


def build_motion_section(settings, body):
    """Build the full Pack Management Center inside Settings -> 动画管理."""
    from .settings import Switch

    panel = settings.panel
    pet = settings.pet
    store = settings.c.store
    enabled = store.get("local_packs", True) is not False

    # 1. Master switch & cache maintenance
    top = card(body, 11)
    top.addWidget(Switch("启用角色动作包", enabled, settings.toggle_packs, settings.pal))
    stats = cache_stats(pet, store)
    cache_line = f"临时帧缓存 {format_bytes(stats['temp_bytes'])} · 内存循环 {format_bytes(stats['memory_bytes'])}"
    if stats["orphan_bytes"]:
        cache_line += f" · 残留临时 {format_bytes(stats['orphan_bytes'])}"
    cache_lbl = label(cache_line, 11, MUTED)
    cache_lbl.setWordWrap(True)
    top.addWidget(cache_lbl)

    def clean_caches():
        freed = clear_all_caches(pet, store, allow_orphan_cleanup="import" not in settings.c.busy)
        QMessageBox.information(
            panel,
            "缓存已清理",
            f"已清理临时帧缓存、内存循环与无效残留（释放约 {format_bytes(freed['total_freed'])}）。",
        )
        panel.select(3)

    top.addLayout(
        row(
            button("清理缓存", clean_caches, "pill"),
            button("重载动作包", settings.reload, "pill"),
        )
    )

    # 2. Drag-and-drop import & smart directory detection
    drop_card = card(body, 10)
    drop_box = DropImportBox(settings.pal, "拖放 ZIP、图片或本地动作目录")
    drop_box.dropped.connect(lambda p: handle_drop_or_path(settings, p))
    drop_card.addWidget(drop_box)

    def pick_smart_dir():
        folder = QFileDialog.getExistingDirectory(panel, "选择本地动作包目录")
        if folder:
            handle_drop_or_path(settings, Path(folder))

    importing = "import" in settings.c.busy
    import_btn = button("导入中…" if importing else "导入 ZIP / 图片", panel.pick_file, "primary")
    import_btn.setEnabled(not importing)
    dir_btn = button("识别本地目录", pick_smart_dir)
    dir_btn.setEnabled(not importing)
    drop_card.addLayout(row(import_btn, dir_btn))

    # 3. Inventory list: 3 built-in roles + imported packs (non-blocking size check on UI thread)
    records = list_pack_records(store, fast_sizes=True)
    uncached = [r.source for r in records if r.disk_bytes < 0]
    if uncached and "pack_sizes" not in settings.c.busy:
        settings.c.submit("pack_sizes", lambda srcs=list(uncached): warm_pack_sizes(srcs))
    builtins = [r for r in records if r.kind == "builtin"]
    imported = [r for r in records if r.kind != "builtin"]

    for rec in builtins:
        c = card(body, 10)
        c.addLayout(row(label(rec.name, 13, bold=True), None, label(rec.source_label, 11, OK if rec.clip_count > 1 else MUTED)))
        parts = [f"{rec.clip_count} 个动作"]
        if rec.version:
            parts.append(f"v{rec.version}" if rec.version[0].isdigit() else rec.version)
        parts.append(format_bytes(rec.disk_bytes) if rec.disk_bytes >= 0 else "体积统计中…")
        if rec.fingerprint:
            parts.append(f"SHA {rec.fingerprint[:8]}")
        meta_lbl = label(" · ".join(parts), 11, MUTED)
        meta_lbl.setWordWrap(True)
        c.addWidget(meta_lbl)
        if rec.missing_arrange:
            hint = label(
                "待机列表失效：" + "、".join(rec.missing_arrange) + "。请在动作图鉴中替换。", 11, ERR
            )
            hint.setWordWrap(True)
            c.addWidget(hint)
        if rec.saved_path:
            p_lbl = label("", 11, MUTED)
            p_lbl.setText(p_lbl.fontMetrics().elidedText(rec.saved_path, Qt.TextElideMode.ElideMiddle, 336))
            p_lbl.setToolTip(rec.saved_path)
            c.addWidget(p_lbl)

        def choose_role_dir(role=rec.name):
            folder = QFileDialog.getExistingDirectory(panel, f"选择 {role} 素材目录")
            if not folder:
                return
            try:
                find_pack(role, Path(folder))
            except (ValueError, KeyError, TypeError, OSError):
                QMessageBox.warning(panel, "无法加载", "未找到匹配的角色动作包，请检查目录。")
                return
            settings.set_path(role, folder)

        c.addLayout(
            row(
                button("预览", lambda r=rec: _open_preview(panel, r.name, r.source), "pill"),
                button("校验", lambda r=rec: _verify_and_report(panel, r), "pill"),
                button("选目录", choose_role_dir, "pill"),
            )
        )
        if rec.name == STARCAT:
            c.addLayout(
                row(
                    button("恢复内置包", lambda n=rec.name: settings.set_path(n, ":bundled:"), "quiet"),
                    button("仅用立绘", lambda n=rec.name: settings.set_path(n, ":builtin:"), "quiet"),
                )
            )
        else:
            c.addLayout(
                row(
                    button("自动查找本地", lambda n=rec.name: settings.set_path(n, ""), "quiet"),
                    button("恢复内置立绘", lambda n=rec.name: settings.set_path(n, ":builtin:"), "quiet"),
                )
            )

    if imported:
        body.addWidget(label(f"已导入角色与动作包（{len(imported)}）", 13, bold=True))
        for rec in imported:
            c = card(body, 10)
            title = label("", 13, bold=True)
            title.setText(title.fontMetrics().elidedText(rec.name, Qt.TextElideMode.ElideRight, 180))
            title.setToolTip(rec.name)
            c.addLayout(row(title, None, label(rec.source_label, 11, MUTED)))
            parts = [f"{rec.clip_count} 个动作"]
            if rec.version:
                parts.append(f"v{rec.version}" if rec.version[0].isdigit() else rec.version)
            parts.append(format_bytes(rec.disk_bytes) if rec.disk_bytes >= 0 else "体积统计中…")
            if rec.fingerprint:
                parts.append(f"SHA {rec.fingerprint[:8]}")
            meta_lbl = label(" · ".join(parts), 11, MUTED)
            meta_lbl.setWordWrap(True)
            c.addWidget(meta_lbl)
            if rec.missing_arrange:
                hint = label(
                    "待机列表失效：" + "、".join(rec.missing_arrange) + "。", 11, ERR
                )
                hint.setWordWrap(True)
                c.addWidget(hint)

            def do_update(r=rec):
                src, _ = QFileDialog.getOpenFileName(
                    panel, f"更新「{r.name}」", "", "宠物素材 (*.zip *.webp *.gif *.png)"
                )
                if not src:
                    return
                try:
                    new_name, old_name = _run_operation(
                        panel, "正在校验并更新角色…",
                        lambda: update_imported_pack(store, r.folder_id, Path(src)),
                    )
                except (ValueError, TypeError, OSError) as exc:
                    QMessageBox.warning(panel, "更新失败", str(exc))
                    return
                panel._pet_thumbs.clear()
                if pet.name == old_name:
                    pet.choose(new_name, force=True)
                else:
                    pet.reload_packs()
                QMessageBox.information(panel, "更新完成", f"已更新为「{new_name}」，保留原排序与轮播设置。")
                panel.select(3)

            def do_uninstall(r=rec):
                if (
                    QMessageBox.question(
                        panel,
                        "卸载角色包",
                        f"确定卸载「{r.name}」并删除已导入的本地文件？此操作无法撤销。",
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        QMessageBox.StandardButton.No,
                    )
                    != QMessageBox.StandardButton.Yes
                ):
                    return
                # Release active desktop or companion references before deleting files on Windows
                if pet.name == r.name:
                    pet.choose(DRAGON, force=True)
                if r.name in pet.multipet.companions:
                    pet.multipet.dismiss(r.name)
                try:
                    uninstall_imported_pack(store, r.folder_id)
                except (ValueError, OSError) as exc:
                    QMessageBox.warning(panel, "卸载失败", str(exc))
                    return
                panel._pet_thumbs.clear()
                pet.reload_packs()
                panel.select(3)

            c.addLayout(
                row(
                    button("预览", lambda r=rec: _open_preview(panel, r.name, r.source), "pill"),
                    button("校验", lambda r=rec: _verify_and_report(panel, r), "pill"),
                    button("更新", do_update, "pill"),
                    button("卸载", do_uninstall, "quiet"),
                )
            )

    # 4. Anomaly Quarantine section (only displayed when broken imported packs are detected)
    quarantined = scan_quarantined(store)
    if quarantined:
        qcard = card(body, 10)
        qcard.addWidget(label(f"异常资源隔离（{len(quarantined)} 项）", 13, ERR, True))
        q_hint = label("以下已导入目录存在清单损坏或文件缺失，已自动隔离，不影响主程序运行。", 11, MUTED)
        q_hint.setWordWrap(True)
        qcard.addWidget(q_hint)
        for item in quarantined:
            name_lbl = label(f"{item.name} · {format_bytes(item.disk_bytes)}", 12, bold=True)
            name_lbl.setWordWrap(True)
            reason_lbl = label(f"原因：{item.reason}", 11, ERR)
            reason_lbl.setWordWrap(True)
            qcard.addWidget(name_lbl)
            qcard.addWidget(reason_lbl)

            def repair_item(q=item):
                src, _ = QFileDialog.getOpenFileName(
                    panel, f"重新导入以修复「{q.name}」", "", "宠物素材 (*.zip *.webp *.gif *.png)"
                )
                if not src:
                    return
                try:
                    new_name, _ = _run_operation(
                        panel, "正在校验并修复角色…",
                        lambda: update_imported_pack(store, q.folder_id, Path(src)),
                    )
                except (ValueError, TypeError, OSError) as exc:
                    QMessageBox.warning(panel, "修复失败", str(exc))
                    return
                panel._pet_thumbs.clear()
                pet.reload_packs()
                QMessageBox.information(panel, "已修复", f"已重新导入「{new_name}」。")
                panel.select(3)

            def remove_item(q=item):
                if QMessageBox.question(
                    panel, "移除异常角色包", f"确定永久删除已导入的「{q.name}」目录及其全部文件？",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
                ) != QMessageBox.Yes:
                    return
                try:
                    remove_quarantined(store, q.folder_id)
                except (ValueError, OSError) as exc:
                    QMessageBox.warning(panel, "清理失败", str(exc))
                    return
                panel._pet_thumbs.clear()
                panel.select(3)

            qcard.addLayout(
                row(
                    button("重新导入", repair_item, "pill"),
                    button("清理移除", remove_item, "quiet"),
                )
            )

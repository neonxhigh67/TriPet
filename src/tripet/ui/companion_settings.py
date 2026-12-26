"""UI section for Settings -> 智能陪伴: controllable memory, proactive rules, journal & nurture."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTime
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
)

from tripet.core.memory import KINDS, SCOPES, MemoryItem
from tripet.core.proactive import CATEGORY_LABELS, normalize_birthday
from tripet.core.relations import INTERACTION_LABELS
from tripet.pet.character import BUILTINS

from .multipet import MULTIPET_MODES
from .style import ComboBox, button, card, label, row

MUTED = "#747990"


class MemoryDialog(QDialog):
    """Add or edit a single local memory entry with explicit scope selection."""

    def __init__(self, parent, memory_store, current_role: str, default_project: str = "", item: MemoryItem | None = None):
        super().__init__(parent)
        self.memory = memory_store
        self.item = item
        self.saved: MemoryItem | None = None
        self.setWindowTitle("编辑记忆" if item else "新增本地记忆")
        self.setFixedWidth(366)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)

        hint = label(
            "记忆保存在本机。聊天时，适用的记忆会随请求发送给所选模型。只有「共同记忆」跨角色共享。",
            11,
            MUTED,
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.scope_box = ComboBox()
        for key, text in SCOPES.items():
            self.scope_box.addItem(text, key)
        self.scope_box.currentIndexChanged.connect(self._sync_scope_fields)
        layout.addLayout(row(label("适用范围", 12), None, self.scope_box))

        self.role_box = ComboBox()
        roles = list(BUILTINS.keys())
        if current_role and current_role not in roles:
            roles.append(current_role)
        if item and item.role and item.role not in roles:
            roles.append(item.role)
        for r in roles:
            self.role_box.addItem(r, r)
        self.role_row_lbl = label("适用角色", 12)
        layout.addLayout(row(self.role_row_lbl, None, self.role_box))

        self.proj_lbl = label("项目目录", 12)
        self.proj_edit = QLineEdit()
        self.proj_edit.setPlaceholderText("当前 Codex 工作目录")
        self.browse = button("选择", self.choose_folder, "quiet")
        layout.addLayout(row(self.proj_lbl, self.proj_edit, self.browse))

        self.kind_box = ComboBox()
        for key, text in KINDS.items():
            self.kind_box.addItem(text, key)
        layout.addLayout(row(label("记忆类型", 12), None, self.kind_box))

        layout.addWidget(label("记忆内容（最多 300 字）", 11, MUTED))
        self.content_edit = QPlainTextEdit()
        self.content_edit.setFixedHeight(84)
        self.content_edit.setPlaceholderText("例如：称呼我为阿明 / 回答尽量给可执行步骤 / 当前正在做 v0.8.0")
        layout.addWidget(self.content_edit)

        layout.addLayout(row(None, button("取消", self.reject), button("保存", self.save, "primary")))

        # Populate initial values.
        init_scope = item.scope if item else "role"
        init_role = (item.role if item and item.role else current_role) or "GPT"
        init_proj = item.project if item else default_project
        init_kind = item.kind if item else "preference"
        self.scope_box.setCurrentIndex(max(0, self.scope_box.findData(init_scope)))
        self.role_box.setCurrentIndex(max(0, self.role_box.findData(init_role)))
        self.proj_edit.setText(init_proj)
        self.kind_box.setCurrentIndex(max(0, self.kind_box.findData(init_kind)))
        if item:
            self.content_edit.setPlainText(item.content)
        self._sync_scope_fields()

    def choose_folder(self):
        path = QFileDialog.getExistingDirectory(self, "选择项目目录", self.proj_edit.text())
        if path:
            self.proj_edit.setText(path)

    def _sync_scope_fields(self):
        scope = self.scope_box.currentData() or "role"
        show_role = scope != "shared"
        show_proj = scope == "project"
        self.browse.setVisible(show_proj)
        self.role_row_lbl.setVisible(show_role)
        self.role_box.setVisible(show_role)
        self.proj_lbl.setVisible(show_proj)
        self.proj_edit.setVisible(show_proj)

    def save(self):
        scope = self.scope_box.currentData() or "role"
        role = self.role_box.currentData() if scope != "shared" else ""
        project = self.proj_edit.text().strip() if scope == "project" else ""
        kind = self.kind_box.currentData() or "preference"
        content = self.content_edit.toPlainText().strip()
        try:
            if scope == "project" and not Path(project).is_absolute():
                raise ValueError("请选择项目目录或输入完整的工作目录路径")
            if self.item:
                self.saved = self.memory.update(
                    self.item.id,
                    content=content,
                    scope=scope,
                    role=role,
                    project=project,
                    kind=kind,
                    approved=True,
                )
            else:
                self.saved = self.memory.add(
                    content,
                    scope=scope,
                    role=role,
                    project=project,
                    kind=kind,
                    source="manual",
                    approved=True,
                )
        except ValueError as exc:
            QMessageBox.warning(self, "请检查内容", str(exc))
            return
        self.accept()


def build_companion_section(settings, body):
    from .settings import Switch

    pet = settings.pet
    c = settings.c
    pal = settings.pal
    mem = c.memory
    pro = c.proactive
    nurture = c.nurture
    journal = c.journal

    # 1. Persona card
    pc = card(body)
    pc.addLayout(
        row(
            label(pet.name, 14, bold=True),
            None,
            button("编辑当前角色人设", settings.edit_persona, "primary"),
        )
    )
    settings.switches(body, ("auto_pet", "music_link", "sound"))

    # 2. Controllable local memory card
    mc = card(body, 11)
    mc.addLayout(
        row(
            label("可控本地记忆", 14, bold=True),
            None,
            button("＋ 新增", lambda: _open_memory_dialog(settings, None), "primary"),
        )
    )

    def toggle_memory(checked):
        mem.set_enabled(bool(checked))
        if not checked:
            c.chat.dismiss_candidate()
        settings.panel.select(3)

    mc.addWidget(Switch("启用跨会话本地记忆", mem.enabled, toggle_memory, pal))
    m_hint = label(
        "聊天时会将适用的记忆发送给所选模型。关闭后停止提取与注入。只有「共同记忆」跨角色共享。",
        11,
        MUTED,
    )
    m_hint.setWordWrap(True)
    mc.addWidget(m_hint)

    mem_filter = getattr(settings, "memory_filter", "all")
    filter_buttons = []
    for key, title in (("all", "全部"), ("role", "角色"), ("project", "项目"), ("shared", "共同")):
        def _pick(k=key):
            settings.memory_filter = k
            settings.memory_page = 0
            settings.panel.select(3)

        filter_buttons.append(button(title, _pick, "primary" if mem_filter == key else "pill"))
    mc.addLayout(row(*filter_buttons))

    scope_arg = None if mem_filter == "all" else mem_filter
    items = mem.list_items(scope=scope_arg)
    if not items:
        mc.addWidget(label("暂无本地记忆条目，可手动新增或在聊天中确认保存。", 11, MUTED))
    else:
        last_page = (len(items) - 1) // 20
        page = min(last_page, getattr(settings, "memory_page", 0))
        for item in items[page * 20 : (page + 1) * 20]:
            meta = f"{item.scope_label} · {item.kind_label} · {item.source_label}"
            if not item.approved:
                meta += " · 待确认"
            meta_lbl = label("", 11, MUTED)
            meta_lbl.setText(meta_lbl.fontMetrics().elidedText(meta, Qt.TextElideMode.ElideRight, 240))
            meta_lbl.setToolTip(meta)
            edit_btn = button("编辑", lambda it=item: _open_memory_dialog(settings, it), "quiet")
            del_btn = button("删除", lambda mid=item.id: _delete_memory(settings, mid), "quiet")
            mc.addLayout(row(meta_lbl, None, edit_btn, del_btn))
            text_lbl = label(item.content, 12)
            text_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            text_lbl.setToolTip(item.content)
            text_lbl.setWordWrap(True)
            mc.addWidget(text_lbl)
        if last_page:
            def turn_page(n):
                settings.memory_page = n
                settings.panel.select(3)

            prev = button("上一页", lambda: turn_page(page - 1), "quiet")
            nxt = button("下一页", lambda: turn_page(page + 1), "quiet")
            prev.setEnabled(page > 0)
            nxt.setEnabled(page < last_page)
            mc.addLayout(row(prev, None, label(f"{page + 1} / {last_page}", 11), None, nxt))
        mc.addLayout(row(None, button("清空所有记忆", lambda: _clear_memories(settings), "quiet")))

    # 3. Proactive companion rules card
    ac = card(body, 11)
    ac.addWidget(label("主动陪伴与免打扰", 14, bold=True))
    cfg = pro.config
    for cat_key, cat_title in CATEGORY_LABELS.items():
        def _toggle_cat(checked, k=cat_key):
            pro.set_category(k, bool(checked))
            if k == "break_nudge":
                pet.behavior.flags["break_remind"] = bool(checked)
                c.store.set("break_remind", bool(checked))

        ac.addWidget(Switch(cat_title, cfg["categories"].get(cat_key, True), _toggle_cat, pal))

    def _toggle_dnd(checked):
        new_cfg = dict(pro.config)
        new_cfg["dnd_enabled"] = bool(checked)
        pro.save_config(new_cfg)
        settings.panel.select(3)

    ac.addWidget(Switch("启用免打扰时段", cfg["dnd_enabled"], _toggle_dnd, pal))
    dnd_hint = label("全屏、锁屏与免打扰期间生活类提醒静默，恢复后丢弃过期提醒不补发。", 11, MUTED)
    dnd_hint.setWordWrap(True)
    ac.addWidget(dnd_hint)

    start_edit = QLineEdit(cfg["dnd_start"])
    start_edit.setFixedWidth(74)
    start_edit.setPlaceholderText("23:00")
    end_edit = QLineEdit(cfg["dnd_end"])
    end_edit.setFixedWidth(74)
    end_edit.setPlaceholderText("08:00")
    ac.addLayout(row(label("免打扰时段", 12), None, start_edit, label("至", 11, MUTED), end_edit))

    iv_spin = QSpinBox()
    iv_spin.setRange(1, 240)
    iv_spin.setSuffix(" 分钟")
    iv_spin.setFixedWidth(104)
    iv_spin.setValue(int(cfg["min_interval_min"]))
    ac.addLayout(row(label("生活提醒最小间隔", 12), None, iv_spin))

    cap_spin = QSpinBox()
    cap_spin.setRange(1, 50)
    cap_spin.setSuffix(" 条/天")
    cap_spin.setFixedWidth(104)
    cap_spin.setValue(int(cfg["daily_limit"]))
    ac.addLayout(row(label("生活提醒每日上限", 12), None, cap_spin))

    bday_edit = QLineEdit(cfg["birthday"])
    bday_edit.setFixedWidth(104)
    bday_edit.setPlaceholderText("MM-DD，如 05-20")
    ac.addLayout(row(label("我的生日（彩蛋）", 12), None, bday_edit))

    def _save_proactive():
        new_cfg = dict(pro.config)
        new_cfg["dnd_start"] = start_edit.text().strip()
        new_cfg["dnd_end"] = end_edit.text().strip()
        if not all(QTime.fromString(new_cfg[k], "HH:mm").isValid() for k in ("dnd_start", "dnd_end")):
            QMessageBox.warning(settings.panel, "时间格式", "请使用 24 小时制，例如 23:00 和 08:00。")
            return
        new_cfg["min_interval_min"] = iv_spin.value()
        new_cfg["daily_limit"] = cap_spin.value()
        raw_bday = bday_edit.text().strip()
        if raw_bday and not normalize_birthday(raw_bday):
            QMessageBox.warning(settings.panel, "日期格式", "生日请使用 MM-DD 格式，例如 05-20。")
            return
        new_cfg["birthday"] = normalize_birthday(raw_bday)
        pro.save_config(new_cfg)
        settings.panel.select(3)

    ac.addLayout(row(None, button("保存陪伴规则", _save_proactive, "primary")))

    def _toggle_ai_lines(checked):
        if checked:
            ans = QMessageBox.question(
                settings.panel,
                "启用 AI 生成主动台词",
                "开启后会将提醒原文（可能包含额度或用量）发给所选模型润色，可能产生额外 API 费用。确定开启？",
            )
            if ans != QMessageBox.Yes:
                settings.panel.select(3)
                return
        new_cfg = dict(pro.config)
        new_cfg["ai_lines_enabled"] = bool(checked)
        pro.save_config(new_cfg)
        settings.panel.select(3)

    ac.addWidget(
        Switch(
            "启用 AI 润色主动台词（默认关闭）",
            cfg["ai_lines_enabled"],
            _toggle_ai_lines,
            pal,
        )
    )
    ai_hint = label("开启后可能产生额外 API 费用；关闭时仅使用本地规则，不发起模型请求。", 11, MUTED)
    ai_hint.setWordWrap(True)
    ac.addWidget(ai_hint)

    # 4. Journal & Nurture card
    jc = card(body, 11)
    jc.addWidget(label("陪伴手账与养成", 14, bold=True))

    def _toggle_journal(checked):
        journal.set_enabled(bool(checked))
        settings.panel.select(3)

    jc.addWidget(Switch("记录陪伴手账", journal.enabled, _toggle_journal, pal))

    def _clear_journal():
        if QMessageBox.question(settings.panel, "清除陪伴手账", "清除所有日期的陪伴手账统计？") == QMessageBox.Yes:
            journal.clear()
            settings.panel.select(3)

    j_hint = label("在「用量 → 今日」日报展示当日小结，仅保存必要统计不存正文。", 11, MUTED)
    j_hint.setWordWrap(True)
    jc.addWidget(j_hint)
    jc.addLayout(row(None, button("清除手账", _clear_journal, "quiet")))

    def _toggle_nurture(checked):
        nurture.set_enabled(bool(checked))
        settings.panel.select(3)

    jc.addWidget(Switch("启用养成系统", nurture.enabled, _toggle_nurture, pal))
    n_hint = label("关闭后任务动作、手动点播与额度提醒均不受影响。", 11, MUTED)
    n_hint.setWordWrap(True)
    jc.addWidget(n_hint)
    if nurture.enabled:
        st = nurture.state(pet.name)
        jc.addLayout(
            row(
                label(f"{st.role} · Lv.{st.level} {st.title}", 13, pal.accent, True),
                None,
                label(f"陪伴 {st.days} 天", 11, MUTED),
            )
        )
        jc.addWidget(
            label(
                f"好感度 {st.affection}   ·   心情 {st.mood}/100   ·   活力 {st.vitality}/100",
                11,
                MUTED,
            )
        )
        clips = pet.sprite.player.pack.clips if pet.sprite.player else pet.sprite.poses
        unlocked = nurture.unlocked_actions(pet.name, clips)
        if unlocked:
            btns = [
                button(f"✦ {title}", lambda k=key: pet.perform(k), "pill")
                for title, key in unlocked
            ]
            jc.addLayout(row(label("已解锁互动：", 11, MUTED), *btns, None))
        else:
            jc.addWidget(label("多摸头或聊天可提升好感，解锁专属互动彩蛋。", 11, MUTED))

    # 5. Multi-pet collaboration & pet-to-pet relations card (v0.8.1)
    mp = pet.multipet
    rel = c.relations
    mpc = card(body, 11)
    mpc.addLayout(
        row(
            label("多宠同屏与角色关系", 14, bold=True),
            None,
            label(f"当前 {1 + len(mp.companions)} 宠", 11, pal.accent, True),
        )
    )
    mp_hint = label(
        "默认单宠。多宠共用一套托盘、面板与额度查询，副宠空闲降频，等待和执行保持原速。",
        11,
        MUTED,
    )
    mp_hint.setWordWrap(True)
    mpc.addWidget(mp_hint)

    def _set_mp_mode(mkey):
        mp.set_mode(mkey)
        settings.panel.select(3)

    mpc.addLayout(
        row(
            *(
                button(
                    {"single": "单宠", "dual": "双宠", "triple": "三宠"}[k],
                    lambda m=k: _set_mp_mode(m),
                    "primary" if mp.mode == k else "",
                )
                for k in MULTIPET_MODES
            )
        )
    )
    mpc.addWidget(
        Switch(
            "其他平台活动时自动显示副宠",
            mp.config["auto_summon"],
            lambda checked: mp.set_option("auto_summon", checked),
            pal,
        )
    )
    mpc.addWidget(
        Switch(
            "副宠空闲降频，随机动作错峰",
            mp.config["idle_throttle"],
            lambda checked: mp.set_option("idle_throttle", checked),
            pal,
        )
    )

    for role in mp.available_secondary_roles()[:4]:
        online = role in mp.companions
        hidden = role in mp.config["hidden"]
        st_txt = "同屏中" if online else ("已暂隐" if hidden else "未召回")
        btns = []
        if online:
            btns.append(
                button("暂隐", lambda r=role: (mp.hide_pet(r), settings.panel.select(3)), "quiet")
            )
            btns.append(
                button("解散", lambda r=role: (mp.dismiss(r), settings.panel.select(3)), "quiet")
            )
        else:
            btns.append(
                button("召回", lambda r=role: (mp.summon(r), settings.panel.select(3)), "pill")
            )
        mpc.addLayout(row(label(role, 12, bold=True), label(st_txt, 11, MUTED), None, *btns))

    if mp.companions:
        mpc.addLayout(
            row(
                button("集合", lambda: mp.gather(), "pill"),
                button("恢复布局", lambda: mp.restore_layout(), "pill"),
                None,
                button("一键退回单宠", lambda: (mp.return_to_single(), settings.panel.select(3)), "quiet"),
            )
        )

    # Pet-to-pet relationship display & toggles
    def _toggle_rel(key, checked):
        rel.set_option(key, bool(checked))
        settings.panel.select(3)

    mpc.addWidget(
        Switch("启用角色间关系与互动", rel.config["enabled"], lambda ch: _toggle_rel("enabled", ch), pal)
    )
    rel_hint = label("与用户好感度分开计算；仅用本地模板，不读取私聊和项目记忆。", 11, MUTED)
    rel_hint.setWordWrap(True)
    mpc.addWidget(rel_hint)
    if rel.config["enabled"]:
        for rkey, rtitle in INTERACTION_LABELS.items():
            mpc.addWidget(
                Switch(rtitle, rel.config[rkey], lambda ch, k=rkey: _toggle_rel(k, ch), pal)
            )
        for st in rel.all_states():
            mpc.addLayout(
                row(
                    label(f"{st.role_a} ↔ {st.role_b}", 12, bold=True),
                    None,
                    label(f"Lv.{st.level} {st.title} · {st.affinity} · 协作{st.coop_count}", 11, MUTED),
                )
            )


def _open_memory_dialog(settings, item: MemoryItem | None):
    dlg = MemoryDialog(
        settings.panel,
        settings.c.memory,
        settings.pet.name,
        default_project=settings.c.chat.current_project(),
        item=item,
    )
    if dlg.exec() == QDialog.DialogCode.Accepted:
        settings.panel.select(3)


def _delete_memory(settings, memory_id: str):
    settings.c.memory.delete(memory_id)
    settings.panel.select(3)


def _clear_memories(settings):
    if QMessageBox.question(settings.panel, "清空本地记忆", "删除本机保存的全部记忆条目？") == QMessageBox.Yes:
        settings.c.memory.clear()
        settings.c.chat.dismiss_candidate()
        settings.panel.select(3)

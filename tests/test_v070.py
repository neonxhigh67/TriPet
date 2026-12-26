"""v0.7.0 GUI regression coverage using offline snapshots."""

import time
from itertools import pairwise

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QPushButton

from tripet.core.controller import Controller
from tripet.core.models import BalanceItem, Snapshot, WindowBucket
from tripet.storage import Store
from tripet.ui.capsule import MODES, Capsule
from tripet.ui.settings import SECTIONS
from tripet.ui.style import STYLE, THEMES
from tripet.ui.window import PetWindow


@pytest.fixture
def pet(tmp_path, qtbot, qapp):
    store = Store(tmp_path)
    store.set("local_packs", False)
    store.set("music_link", False)
    store.set("scheme", "light")
    c = Controller(store)
    c.publish(
        "Codex", Snapshot([WindowBucket("Codex", "5 小时", 62), WindowBucket("Codex", "每周", 71)])
    )
    c.publish("Antigravity", Snapshot([WindowBucket("Gemini", "每日", count=33)]))
    c.publish("DeepSeek", Snapshot(balances=[BalanceItem("CNY", "21", "20", "1")]))
    previous = qapp.styleSheet()
    qapp.setStyleSheet(STYLE)
    win = PetWindow(c)
    qtbot.addWidget(win)
    for item in (win, win.panel, win.bubble):
        item.setAttribute(Qt.WA_DontShowOnScreen)
    win.show()
    yield win
    win.panel.hide()
    win.hide()
    win.sprite.release()
    c.diagnostics.close()
    qapp.setStyleSheet(previous)


def test_modes_reorder_visibility_and_hit_area(pet):
    cap = pet.capsule
    bottom = pet.geometry().bottom()
    for mode in MODES:
        cap.configure(mode=mode)
        assert pet.sprite.y() == cap.height
        assert pet.geometry().bottom() == bottom
        assert not pet.grab().isNull()
        for box in dict(cap.items()).values():
            assert pet.hit_test(box.center().toPoint())
    pet.controller.track("Antigravity", "logs", True)
    rects = dict(cap.items())
    assert rects["Antigravity"].width() > rects["Codex"].width()
    cap.configure(move=("DeepSeek", -1))
    cap.configure(toggle="Antigravity")
    assert cap.names == ["Codex", "DeepSeek"]
    assert not cap.timer.isActive()
    pet.behavior.change_mode("capsule")
    cap.configure(toggle="Codex")
    cap.configure(toggle="DeepSeek")
    assert cap.names == ["DeepSeek"] and pet.width() == cap.width
    restored = Capsule(pet)
    assert restored.names == cap.names and restored.order == cap.order and restored.mode == "dynamic"
    assert "充值" in cap.tooltip("DeepSeek")
    assert "33 次" in cap.tooltip("Antigravity")
    pet.controller.errors["Codex"] = "<offline>"
    assert "&lt;offline&gt;" in cap.tooltip("Codex")


def test_animation_stops_on_idle_pause_and_account_change(pet, qtbot):
    c = pet.controller
    cap = pet.capsule
    assert not cap.timer.isActive()
    c.data["Codex"] = Snapshot([WindowBucket("Codex", "5 小时", 42)])
    pet.sync()
    t0 = cap.tweens["Codex"][0]
    assert 42 < cap.current("Codex", t0 + 0.2) < 62
    qtbot.waitUntil(lambda: not cap.timer.isActive(), timeout=1800)
    assert cap.current("Codex", time.monotonic()) == 42
    c.data["DeepSeek"] = Snapshot(balances=[BalanceItem("CNY", "45", "45", "0")], account="other")
    pet.sync()
    assert not cap.tweens
    c.track("Codex", "logs", True)
    assert cap.timer.isActive()
    pet.behavior.change_mode("pet")
    assert not cap.timer.isActive()
    pet.behavior.change_mode("capsule")
    assert cap.timer.isActive()
    pet.hide()
    assert not cap.timer.isActive()
    pet.show()
    assert cap.timer.isActive()
    c.track("Codex", "logs", False)
    assert not cap.timer.isActive()


def test_rates_require_sufficient_samples(pet):
    c = pet.controller
    cap = pet.capsule
    snap = c.data["Codex"]
    assert cap.rate_label("Codex", snap) == "速率待采样"
    sample = Snapshot([WindowBucket("Codex", "5 小时", 60)], timestamp=snap.timestamp + 600)
    c.burn.record("Codex", sample)
    assert "12.0%/时" in cap.rate_label("Codex", sample)
    snap = c.data["DeepSeek"]
    sample = Snapshot(balances=[BalanceItem("CNY", "20", "20", "0")], timestamp=snap.timestamp + 600)
    c.burn.record("DeepSeek", sample)
    # Expiring gift credit by itself does not indicate paid API consumption.
    assert cap.rate_label("DeepSeek", sample) == "速率待采样"
    sample = Snapshot(balances=[BalanceItem("CNY", "18", "18", "0")], timestamp=snap.timestamp + 1200)
    c.burn.record("DeepSeek", sample)
    assert "¥6.00/时" in cap.rate_label("DeepSeek", sample)


def test_desktop_display_rows(pet, qapp):
    pet.show_panel(3)
    panel = pet.panel
    panel.settings.open("appearance")
    qapp.processEvents()
    boxes = panel.scroll.widget().findChildren(QComboBox)
    assert [box.accessibleName() for box in boxes] == ["角色大小", "显示模式", "透明度"]
    assert len({(box.x(), box.width()) for box in boxes}) == 1
    assert all(a.geometry().bottom() < b.y() for a, b in pairwise(boxes))
    assert panel.scroll.horizontalScrollBar().maximum() == 0
    for box, value in zip(boxes, ("125%", "仅胶囊", "80%"), strict=True):
        box.setCurrentText(value)
    assert (pet.behavior.size, pet.behavior.mode, pet.behavior.opacity) == (125, "capsule", 80)


def test_navigation_theme_preview_and_settings(pet, qapp):
    panel = pet.panel
    pet.show_panel(3)
    assert [b.text() for b in panel.tabs] == ["额度", "用量", "聊天", "换宠", "设置"]

    def click(name):
        next(
            b
            for b in panel.scroll.widget().findChildren(QPushButton)
            if name in (b.accessibleName(), b.text())
        ).click()
        qapp.processEvents()

    assert len(SECTIONS) == 8
    for key, (title, _) in SECTIONS.items():
        click(title)
        assert panel.settings.section == key
        assert panel.scroll.horizontalScrollBar().maximum() == 0
        assert not panel.grab().isNull()
        click("设置")
    click("外观")
    click("深色")
    assert pet.behavior.palette.dark
    for theme in THEMES:
        click(theme)
        assert pet.controller.store.get("theme") == theme
    click("详细")
    assert pet.capsule.mode == "detail"
    click("跟随系统")
    assert pet.behavior.palette.dark == (qapp.styleHints().colorScheme() == Qt.ColorScheme.Dark)
    click("浅色")
    assert not pet.behavior.palette.dark
    panel.navigate(3)
    assert panel.settings.section is None
    panel.navigate(0)
    assert "监控正常" in panel.footer.text()
    assert panel.health_clock.isActive()
    panel.hide()
    assert not panel.health_clock.isActive()
    # Selecting quota while hidden must not leak a running 1s health timer.
    panel.select(0)
    assert not panel.health_clock.isActive()


def test_review_fixes_motion_names_menu_and_deepseek_banner(pet, qapp):
    from PySide6.QtWidgets import QLabel

    # 1. Motion settings use unified GPT/Gemini/DeepSeek names, never legacy names.
    pet.show_panel(3)
    pet.panel.settings.open("motion")
    qapp.processEvents()
    texts = [lbl.text() for lbl in pet.panel.scroll.widget().findChildren(QLabel)]
    for modern in ("GPT", "Gemini", "DeepSeek"):
        assert modern in texts
    for legacy in ("白龙娘", "星猫娘", "鲸鱼女仆"):
        assert legacy not in texts

    # 2. Right-click desktop preferences menu exposes light/dark/system scheme switcher.
    pet.make_menu()
    pref_menu = next(a.menu() for a in pet.menu.actions() if a.text() == "桌面偏好")
    sub_titles = [a.text() for a in pref_menu.actions() if a.menu()]
    assert "外观模式" in sub_titles

    # 3. DeepSeek discount banner still renders even before balance data arrives.
    pet.controller.data.pop("DeepSeek", None)
    pet.show_panel(0)
    qapp.processEvents()
    qtexts = [lbl.text() for lbl in pet.panel.scroll.widget().findChildren(QLabel)]
    assert any("折" in t or "高峰" in t for t in qtexts)

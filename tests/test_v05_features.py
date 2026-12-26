"""Tests for Antigravity activity linkage, auto-pet, burn-rate ETA, pixel hit-test, display modes & opacity."""

import time

import pytest
from PySide6.QtCore import QPoint, Qt

from tripet.core.burn import BurnTracker
from tripet.core.controller import Controller
from tripet.core.models import BalanceItem, Snapshot, Task, WindowBucket
from tripet.pet.local_packs import DRAGON, STARCAT
from tripet.providers.activity.external import Activity
from tripet.storage import Store
from tripet.ui.window import PetWindow


@pytest.fixture
def win(qtbot, tmp_path):
    c = Controller(Store(tmp_path))
    w = PetWindow(c)
    w.setAttribute(Qt.WA_DontShowOnScreen)
    w.panel.setAttribute(Qt.WA_DontShowOnScreen)
    qtbot.addWidget(w)
    w.show()
    yield w
    c.chat.stop()
    c.pool.waitForDone()
    w.closing = True
    w.panel.hide()
    w.hide()


def test_burn_tracker_eta_and_reset():
    bt = BurnTracker()
    t0 = 1_700_000_000.0
    # 5h window dropping 10% in 15 minutes (40%/hr) with 50% left -> ~1.3h left, reset in 4h
    w1 = WindowBucket("Gemini", "5 小时", 60.0, reset=t0 + 4 * 3600)
    w2 = WindowBucket("Gemini", "5 小时", 50.0, reset=t0 + 4 * 3600)
    bt.record("Antigravity", Snapshot([w1], timestamp=t0))
    bt.record("Antigravity", Snapshot([w2], timestamp=t0 + 900))
    eta = bt.window_eta("Antigravity", w2)
    assert "-10%" in eta and "小时后耗尽" in eta

    # Slow burn (1% in 15 min = 4%/hr) with 80% left & reset in 3h -> plenty before reset
    w3 = WindowBucket("Codex", "5 小时", 81.0, reset=t0 + 3 * 3600)
    w4 = WindowBucket("Codex", "5 小时", 80.0, reset=t0 + 3 * 3600)
    bt.record("Codex", Snapshot([w3], timestamp=t0))
    bt.record("Codex", Snapshot([w4], timestamp=t0 + 900))
    assert "重置前充裕" in bt.window_eta("Codex", w4)

    # Quota reset jump clears old series
    w5 = WindowBucket("Gemini", "5 小时", 100.0, reset=t0 + 5 * 3600)
    bt.record("Antigravity", Snapshot([w5], timestamp=t0 + 1200))
    assert bt.window_eta("Antigravity", w5) == ""

    # DeepSeek monetary burn rate + top-up reset
    b1 = BalanceItem("CNY", "100.00", "100.00", "0.00")
    b2 = BalanceItem("CNY", "99.70", "99.70", "0.00")
    bt.record("DeepSeek", Snapshot(balances=[b1], timestamp=t0))
    bt.record("DeepSeek", Snapshot(balances=[b2], timestamp=t0 + 900))
    assert "-¥0.30" in bt.balance_eta("DeepSeek", b2) and "/时" in bt.balance_eta("DeepSeek", b2)
    b3 = BalanceItem("CNY", "150.00", "150.00", "0.00")
    bt.record("DeepSeek", Snapshot(balances=[b3], timestamp=t0 + 1000))
    assert bt.balance_eta("DeepSeek", b3) == ""


def test_antigravity_activity_and_auto_pet(win):
    c = win.controller
    win.choose(DRAGON)
    assert win.name == DRAGON

    # Even with auto_pet off, Antigravity activity drives pet working animation!
    c.receive("external", Activity({"Antigravity"}, states={"Antigravity": "working"}))
    assert win.sprite.state.task == "working"
    assert win.name == DRAGON

    # Turn auto_pet ON -> Antigravity active switches automatically to StarCat
    win.behavior.option("auto_pet", True)
    c.receive("external", Activity({"Antigravity"}, states={"Antigravity": "thinking"}))
    assert win.name == STARCAT
    assert win.sprite.state.task == "thinking"

    # Codex task starts -> automatically switches to White Dragon
    task = Task("00000000-0000-0000-0000-000000000001", "demo", "", "working", "t1", time.time())
    c.receive("tasks", ([task], None))
    assert win.name == DRAGON

    # Antigravity finishes -> emits happy alert
    alerts = []
    c.alert.connect(lambda m, msg: alerts.append((m, msg)))
    c.receive("external", Activity(set(), {"Antigravity"}))
    assert ("happy", "Antigravity 任务完成") in alerts


def test_pixel_hit_testing(win):
    win.choose(STARCAT)
    win.behavior.change_mode("full")
    # Top quota capsule is clickable
    assert win.hit_test(QPoint(100, 24))
    # Empty transparent side margin beside character passes through
    assert not win.hit_test(QPoint(5, 160))
    # Character opaque body center is clickable
    assert win.hit_test(QPoint(172, 185))


def test_display_modes_and_opacity(win):
    win.behavior.change_mode("capsule")
    assert win.height() == 62
    assert not win.sprite.isVisible()
    assert win.controller.store.get("display_mode") == "capsule"

    win.behavior.change_mode("pet")
    assert win.sprite.isVisible()
    assert win.sprite.y() == 0
    assert not win.hit_test(QPoint(8, 8))

    win.behavior.change_mode("full")
    assert win.sprite.y() == 62

    win.behavior.change_opacity(70)
    assert win.windowOpacity() == pytest.approx(0.7, abs=0.02)
    assert win.controller.store.get("opacity") == 70

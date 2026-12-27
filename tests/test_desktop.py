import time
import uuid

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QPushButton

from tripet.core.checks import check_codecs
from tripet.core.controller import Controller
from tripet.core.models import Snapshot, WindowBucket
from tripet.pet.character import ASSETS, BUILTINS, CAT_POSES, STARCAT, characters, import_pet
from tripet.pet.frame_cache import FrameCache
from tripet.pet.state_machine import State
from tripet.storage import Store
from tripet.system import credentials
from tripet.ui.style import STYLE
from tripet.ui.window import PetWindow


@pytest.fixture
def win(qtbot, qapp, tmp_path):
    qapp.setStyleSheet(STYLE)
    c = Controller(Store(tmp_path))
    w = PetWindow(c)
    w.setAttribute(Qt.WA_DontShowOnScreen)
    w.panel.setAttribute(Qt.WA_DontShowOnScreen)
    qtbot.addWidget(w)
    w.show()
    yield w
    w.closing = True
    w.hide()
    w.panel.hide()


def test_pets(win, qtbot):
    assert all(check_codecs().values())
    win.show_panel(2)
    pick = next(b for b in win.panel.findChildren(QPushButton) if b.text() == "切换")
    qtbot.mouseClick(pick, Qt.LeftButton)
    assert win.name == "Gemini"
    for _ in range(5):
        for name in BUILTINS:
            win.choose(name)
            assert win.sprite.cache.frame.hasAlphaChannel()
            assert win.sprite.cache.frame.height() <= 512
    for file in ("sample.gif", "sample.webp", "sample.png"):
        name = import_pet(win.controller.store, ASSETS / file)
        assert name in characters(win.controller.store)
        win.choose(name)
        if file != "sample.png":
            for _ in range(4):
                win.sprite.cache.advance()
    qtbot.mouseClick(win.sprite, Qt.LeftButton)
    assert win.sprite.state.action() == "touch"


def test_limits(tmp_path, qapp):
    from PIL import Image

    p = tmp_path / "large.png"
    Image.new("RGBA", (4096, 2048)).save(p)
    cache = FrameCache(p)
    assert cache.frame.width() == 512 and cache.frame.height() == 256
    p.write_bytes(b"x")
    with pytest.raises(ValueError):
        FrameCache(p)


def test_starcat(win):
    win.choose(STARCAT)
    sprite = win.sprite
    assert sprite.player is not None
    assert len(sprite.player.pack.clips) >= 10
    assert sprite.cache.frame.hasAlphaChannel()
    assert sprite.cache.frame.pixelColor(0, 0).alpha() == 0
    win.make_menu()
    menu = next(a.menu() for a in win.menu.actions() if a.text() == "播放动作")
    actions = [a for g in menu.actions() for a in g.menu().actions()]
    assert len(actions) >= 10
    actions[0].trigger()
    assert not sprite.grab().isNull()
    sprite.state.until = 0
    sprite.state.task = "editing"
    assert sprite.state.action() == "working"
    win.notify("happy", "任务完成")
    assert sprite.state.action() == "happy"
    # Fallback static 4-pose mode when local_packs is disabled
    win.controller.store.set("local_packs", False)
    win.choose(STARCAT)
    assert sprite.player is None
    assert set(sprite.poses) == set(CAT_POSES)
    for frame in sprite.poses.values():
        assert frame.hasAlphaChannel()
        assert max(frame.width(), frame.height()) <= 512
        assert frame.pixelColor(0, 0).alpha() == 0
    win.choose("GPT")
    assert not sprite.poses


def test_pause(win, monkeypatch):
    calls = []
    monkeypatch.setattr(win.controller, "poll", lambda force=False: calls.append(force))
    win.pause(True)
    assert not win.sprite.timer.isActive() and not win.controller.timer.isActive()
    win.pause(False)
    assert win.sprite.timer.isActive() and calls == [True]


def test_stale(win):
    c = win.controller
    s = Snapshot([WindowBucket("Codex", "5h", 12)], account="sample")
    c.receive("Codex", s)
    c.receive("Codex", TimeoutError())
    assert c.data["Codex"] == s
    assert c.due["Codex"] > time.monotonic()
    assert "超时" in c.errors["Codex"]
    # Restart must verify the current login before displaying cached CLI quotas.
    restarted = Controller(c.store)
    assert "Codex" not in restarted.data
    assert restarted.accounts.people["Codex"]["sample"]["summary"] == "5h 12%"
    restarted.diagnostics.close()
    win.show_panel(0)
    assert win.panel.isVisible()


def test_state():
    s = State()
    assert s.action() == "idle"
    for task, expect in (
        ("thinking", "thinking"),
        ("waiting", "warning"),
        ("editing", "working"),
        ("done", "idle"),
    ):
        s.task = task
        assert s.action() == expect
    s.last -= 305
    assert s.action() == "sleep"
    s.flash("happy")
    assert s.action() == "happy"
    s.drag = True
    assert s.action() == "drag"


def test_credential_store(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", False)
    monkeypatch.setattr(credentials, "TARGET", "TriPetTest/" + uuid.uuid4().hex)
    try:
        credentials.store_key("fake-test-only")
        assert credentials.api_key() == "fake-test-only"
    finally:
        credentials.store_key("")
    assert not credentials.api_key()


def test_gallery_and_desktop(win, qtbot, monkeypatch):
    from PySide6.QtWidgets import QComboBox

    from tripet.system import desktop
    from tripet.ui.style import THEMES

    # Exercise the periodic greeting check while the gallery preview is playing.
    checks = []
    original = win.controller.proactive.check_periodic

    def periodic(*args, **kwargs):
        checks.append(kwargs["occupied"])
        return original(*args, **kwargs)

    monkeypatch.setattr(win.controller.proactive, "check_periodic", periodic)
    win.choose(STARCAT)
    win.show_panel(4)
    page = win.panel.scroll.widget()
    groups = page.findChild(QComboBox)
    groups.setCurrentText("任务")
    work_title = win.sprite.player.pack.clips["working"].title
    b = next(b for b in page.findChildren(QPushButton) if work_title in b.text())
    assert b.isVisible()
    b.click()
    qtbot.waitUntil(lambda: win.sprite.player.key == "working")
    win.note = ""
    win.behavior.check_companion(force=True)
    assert checks[-1]
    qtbot.wait(120)
    assert win.sprite.player.key == "working"
    win.panel.hide()
    for name in THEMES:
        win.behavior.change_theme(name)
        assert win.controller.store.get("theme") == name
    win.behavior.resize(150)
    assert win.sprite.height() > 260 and win.height() > 320
    area = win.screen().availableGeometry()
    for edge, x in [("left", area.left()), ("right", area.right() - win.width())]:
        win.move(x, area.top() + 50)
        win.save_position()
        assert win.behavior.edge == edge and not win.sprite.timer.isActive()
        assert not win.grab().isNull()
        qtbot.mouseClick(win, Qt.LeftButton)
        assert not win.behavior.edge and win.sprite.timer.isActive()
    changes = []
    monkeypatch.setattr(win.controller, "poll", lambda force=False: changes.append(force))
    monkeypatch.setattr(desktop, "foreground_covers", lambda hwnd: True)
    win.behavior.check()
    assert win.behavior.covered and not win.isVisible() and win.controller.paused
    win.pause(True)
    monkeypatch.setattr(desktop, "foreground_covers", lambda hwnd: False)
    win.behavior.check()
    assert not win.isVisible()
    win.pause(False)
    win.behavior.check()
    # When unlocking returns to fullscreen, wait for the last overlay to clear
    # and then resume without a forced CLI burst.
    assert win.isVisible() and changes == [False]
    assert win.controller.cli_resume_at > time.monotonic()


def test_passthrough(win, monkeypatch):
    import win32con
    import win32gui
    from PySide6.QtWidgets import QSystemTrayIcon

    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", lambda: True)
    handle = int(win.winId())
    for value in (True, False):
        win.behavior.option("passthrough", value)
        flags = win32gui.GetWindowLong(handle, win32con.GWL_EXSTYLE)
        assert bool(flags & win32con.WS_EX_TRANSPARENT) == value
        assert win.behavior.flags["passthrough"] == value
    assert win.controller.store.get("passthrough") is None


def test_starcat_all_frames(win):
    win.choose(STARCAT)
    player = win.sprite.player
    for key in player.pack.clips:
        assert player.play(key)
        while player.transition:
            player.due = 0
            player.tick("idle")
        cache = player.cache
        assert cache.count > 1
        for _ in range(cache.count - 1):
            cache.advance()
            assert (
                cache.frame.hasAlphaChannel() and max(cache.frame.width(), cache.frame.height()) <= 512
            )
        player.due = 0
        player.tick("idle")
        assert not player.manual and player.key == "idle"
    assert not player.bad
    win.controller.data["Antigravity"] = Snapshot([WindowBucket("Gemini", "5h", 2)])
    win.controller.errors["Antigravity"] = "offline"
    win.quota_action()
    assert player.key == "idle"
    win.notify("warning", "Antigravity 剩余额度偏低")
    assert player.key == "warning"
    win.reload_packs()
    assert win.sprite.player is not player and win.sprite.player.key == "idle"

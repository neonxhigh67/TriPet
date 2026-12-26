import json
import shutil
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QInputDialog

from tripet.core.controller import Controller
from tripet.pet.arrangement import Arrangement, identity, move_pet
from tripet.pet.character import ASSETS, characters, import_pet
from tripet.pet.frame_cache import LOOP_BUDGET, FrameCache
from tripet.pet.local_packs import STARCAT, Clip, Pack
from tripet.pet.player import Player
from tripet.pet.webp_stream import WebPStream
from tripet.storage import Store
from tripet.ui.arrange import Editor, Grip
from tripet.ui.window import PetWindow


def pack(n=3):
    return Pack(
        "demo",
        {
            key: Clip(key, ASSETS / "sample.webp", "test")
            for key in ("idle", "working", "waiting", "drag", "touch", *(str(i) for i in range(n)))
        },
        {},
    )


def finish(p):
    p.cache.index = p.cache.count
    p.due = 0
    p.tick("idle")


@pytest.mark.parametrize("mode", ["working", "waiting", "drag", "touch"])
def test_interrupt_then_resume(mode, qapp):
    p = Player(pack())
    p.configure(Arrangement(True, ["0", "1", "2"]))
    p.tick("idle")
    assert p.key == "0"
    p.tick(mode)
    assert p.key == mode
    p.tick("idle")
    assert p.key == "1"
    finish(p)
    assert p.key == "2"
    finish(p)
    assert p.key == "0"
    p.play("touch")
    finish(p)
    assert p.key == "1"
    p.configure(Arrangement())
    p.tick("idle")
    assert p.key == "idle"
    p.close()


def test_gaps_fallback_and_repair(tmp_path, qapp):
    source = pack()
    source.clips["bad"] = Clip("bad", tmp_path / "bad.webp", "test")
    p = Player(source)
    a = Arrangement(True, ["gone", "bad", "2"], {"gone": "休息"})
    assert a.missing(source) == ["gone"]
    p.configure(a)
    p.tick("idle")
    assert p.key == "2" and "bad" in p.bad
    a.replace("gone", "1")
    assert a.categories == {"1": "休息"}
    p.configure(Arrangement(True, ["bad", "gone"]))
    p.tick("idle")
    assert p.key == "idle"
    p.configure(Arrangement(True, []))
    assert not p.rotation


@pytest.mark.parametrize("n", [1, 20])
def test_only_current_is_loaded(monkeypatch, qapp, n):
    opened = []
    source = pack(n)
    p = Player(source)
    original = FrameCache.__init__

    def spy(self, path, *a, **kw):
        opened.append(path)
        original(self, path, *a, **kw)

    monkeypatch.setattr(FrameCache, "__init__", spy)
    p.configure(Arrangement(True, [str(i) for i in range(n)]))
    assert not opened
    p.tick("idle")
    assert p.key == "0" and len(opened) == 1
    assert not p.warm_bytes
    p.close()


@pytest.mark.parametrize("origin", ["local", "import"])
def test_manifest_work_clips_reuse_only_complete_loops(tmp_path, qapp, origin):
    from tripet.pet.local_packs import tripet_pack

    manifest = tmp_path / "manifest.json"
    clips = []
    for key in ("idle", "thinking", "working"):
        file = tmp_path / (key + ".webp")
        shutil.copyfile(ASSETS / "sample.webp", file)
        clips.append({"id": key, "file": file.name})
    manifest.write_text(json.dumps({"schema": "tripet.pack.v1", "clips": clips}), encoding="utf8")
    player = Player(tripet_pack(manifest, origin=origin), QSize(344, 175))
    player.start("thinking")
    first = player.cache
    assert first.count > 1
    player.start("working")
    assert first.packed is None and not player.warm_bytes
    work = player.cache
    for key in ("working", "thinking"):
        if key != player.key:
            player.start(key)
        cache = player.cache
        assert cache.packed.budget == LOOP_BUDGET // 2
        for _ in range(cache.count - 1):
            cache.advance()
        assert cache.packed.ready
        assert player.warm_bytes + cache.packed.bytes <= LOOP_BUDGET
    player.start("working")
    assert player.cache is work and work.index == 1
    assert player.warm_bytes
    player.display_size = QSize(344, 190)
    player.start("thinking")
    assert player.cache is not cache and not player.warm_bytes
    player.start("idle")
    assert not player.warm_bytes
    player.close()


def test_large_work_clip_cannot_claim_both_halves_of_budget(monkeypatch, qapp):
    from tripet.pet import frame_cache

    monkeypatch.setattr(frame_cache, "LOOP_BUDGET", 4)
    cache = FrameCache(
        ASSETS / "sample.webp", display_size=QSize(344, 175), local_animation=True, work_loop=True
    )
    assert cache.packed.full and cache.packed.bytes == 0
    assert cache.packed.budget == 2
    cache.advance()
    assert not cache.frame.isNull()
    cache.close()


def test_order_identity_and_restart(tmp_path, qapp):
    db = Store(tmp_path / "data")
    db.set("local_packs", False)
    names = [import_pet(db, ASSETS / "sample.png") for _ in range(2)]
    choices = characters(db)
    assert len(set(names)) == 2
    ids = [identity(n, s, db) for n, s in choices.items()]
    assert len(ids) == len(set(ids)) == 5
    move_pet(db, choices, 4, 0)
    for i, key in enumerate(ids):
        Arrangement(bool(i % 2), [str(i), "x"], {"x": str(i)}).save(db, key)
    db = Store(tmp_path / "data")
    assert next(iter(characters(db))) == next(reversed(choices))
    for i, key in enumerate(ids):
        assert Arrangement.read(db, key) == Arrangement(bool(i % 2), [str(i), "x"], {"x": str(i)})


@pytest.mark.parametrize("broken", ["missing", "damaged", "sequence"])
def test_failed_import_does_not_replace(tmp_path, broken, qapp):
    db = Store(tmp_path / "data")
    prefs = Arrangement(True, ["x"])
    prefs.save(db, "builtin/Gemini")
    before = characters(db)
    path = tmp_path / "broken.zip"
    item = {"id": "idle", "file": "cat.webp"}
    if broken == "sequence":
        item = {"id": "idle", "dir": "idle", "frames": 3}
    with ZipFile(path, "w") as z:
        z.writestr("manifest.json", json.dumps({"schema": "tripet.pack.v1", "clips": [item]}))
        if broken == "damaged":
            z.writestr("cat.webp", b"no")
        elif broken == "sequence":
            for i in [1, 3]:
                z.write(ASSETS / "static.webp", f"idle/f_{i:04d}.webp")
    with pytest.raises(ValueError, match="f_0002.webp" if broken == "sequence" else "cat.webp"):
        import_pet(db, path)
    assert characters(db) == before and Arrangement.read(db, "builtin/Gemini") == prefs


def test_skipped_disposed_frame_retains_alpha(tmp_path, monkeypatch, qapp):
    path = tmp_path / "fake.webp"
    path.write_bytes(bytes(800000))
    img = QImage(200, 200, QImage.Format_ARGB32)

    def read(i):
        img.fill(Qt.red)
        return img, 42

    fake = SimpleNamespace(
        size=img.size(), canvas=img, frames=[SimpleNamespace(delay=42, dispose=True)] * 12, read=read
    )
    monkeypatch.setattr(WebPStream, "open", lambda path: fake)
    f = FrameCache(path, local_animation=True, display_size=QSize(128, 128), idle_fps=True)
    assert f.stride == 2 and f.frame.pixelColor(50, 50).alpha() == 255


def test_editor_drag_save_pause_reset(qtbot, tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.set("pet", STARCAT)
    win = PetWindow(Controller(store))
    qtbot.addWidget(win)
    for w in (win, win.panel):
        w.setAttribute(Qt.WA_DontShowOnScreen)
    win.show()
    win.show_panel(2)
    qtbot.wait(30)

    def drag(grips):
        a, b = grips[:2]
        pt = a.mapFromGlobal(b.mapToGlobal(b.rect().center()))
        qtbot.mousePress(a, Qt.LeftButton)
        qtbot.mouseMove(a, pos=pt)
        qtbot.mouseRelease(a, Qt.LeftButton, pos=pt)
        qtbot.wait(30)

    drag(win.panel.scroll.widget().findChildren(Grip))
    assert next(iter(characters(store))) == STARCAT
    win.panel.select(4)
    e = win.panel.scroll.widget().findChild(Editor)
    e.add("working")
    e.add("thinking")
    e.enable.setChecked(True)
    qtbot.wait(40)
    drag(e.findChildren(Grip))
    assert e.prefs.keys == ["thinking", "working"]
    monkeypatch.setattr(QInputDialog, "getItem", lambda *args: ("我的收藏", True))
    e.edit("thinking")
    assert win.sprite.player.categories["thinking"] == "我的收藏"
    win.behavior.resize(125)
    win.sprite.hide()
    cursor = win.sprite.player.cursor
    qtbot.wait(90)
    assert not win.sprite.timer.isActive() and win.sprite.player.cursor == cursor
    win.sprite.show()
    win.reload_packs()
    assert win.sprite.player.rotation == ("thinking", "working")
    win.panel.select(4)
    e = win.panel.scroll.widget().findChild(Editor)
    e.reset()
    assert Arrangement.read(store, win.arrangement_id) == Arrangement()
    win.closing = True
    win.panel.hide()
    win.hide()


def test_capsule_remaining_prefers_five_hour_window():
    from tripet.core.models import Snapshot, WindowBucket
    from tripet.ui.capsule import remaining, summary

    agy = Snapshot([WindowBucket("Gemini", "5 小时", 98), WindowBucket("Gemini", "每周", 33)])
    assert remaining("Antigravity", agy).period == "5 小时"
    assert summary("Antigravity", agy)[:2] == ("98%", 98)

    codex = Snapshot([WindowBucket("Codex", "每周", 84), WindowBucket("Codex", "5 小时", 93)])
    assert remaining("Codex", codex).period == "5 小时"
    assert summary("Codex", codex)[:2] == ("93%", 93)

    # Without a 5-hour bucket, fall back to the lowest visible remaining window.
    weekly_only = Snapshot([WindowBucket("Gemini", "每周", 33), WindowBucket("Gemini", "每日", 60)])
    assert remaining("Antigravity", weekly_only).period == "每周"

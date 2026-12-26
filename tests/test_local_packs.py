import json
import shutil

import pytest
from PySide6.QtCore import Qt

from tripet.core.controller import DEFAULT_LIMITS, Controller
from tripet.core.models import BalanceItem, Snapshot, WindowBucket
from tripet.pet.character import ASSETS, BUILTINS, characters
from tripet.pet.local_packs import DRAGON, STARCAT, WHALE, find_pack, tripet_pack
from tripet.pet.player import Player, balance_clip
from tripet.storage import Store
from tripet.ui.window import PetWindow


def make_packs(tmp_path):
    store = Store(tmp_path / "db")
    for name in (DRAGON, WHALE):
        store.set("pack/" + name, str(tmp_path))
    shutil.copyfile(ASSETS / "sample.webp", tmp_path / "anim.webp")
    manifest = {
        "idle": {"id": "idle", "playbackFile": "anim.webp"},
        "dragAnimation": {"id": "drag", "playbackFile": "anim.webp"},
        "landingAnimation": {"id": "landing", "playbackFile": "anim.webp"},
        "variants": [{"id": "20", "name": "比心", "playbackFile": "anim.webp"}],
    }
    (tmp_path / "素材清单.json").write_text(json.dumps(manifest), encoding="utf8")
    for group, title in (
        ("idle", "待机"),
        ("click", "点击回应"),
        ("random", "写代码"),
        ("drag", "拖拽"),
        ("events/balance", "余额-袋空如洗"),
    ):
        folder = tmp_path / "frameseq" / group / (title + ".g123")
        folder.mkdir(parents=True)
        (folder / "meta.json").write_text(
            json.dumps({"source": title + ".webm", "frames": 2, "fps": 24})
        )
        for i in range(1, 3):
            shutil.copyfile(ASSETS / "static.webp", folder / f"f_{i:04}.webp")
    return store


def test_animation_boundaries(tmp_path, qapp):
    store = make_packs(tmp_path)
    available = characters(store)
    for name in (DRAGON, WHALE):
        a = Player(available[name])
        assert a.key == "idle"
        a.tick("drag")
        assert a.key == "drag"
        a.play(a.select("touch"))
        for _ in range(2):
            a.due = 0
            a.tick("idle")
        assert a.key == "idle" and not a.manual
        assert a.cache.index == 1
    store.set("local_packs", False)
    assert characters(store) == BUILTINS


def test_missing_frame(tmp_path, qapp):
    make_packs(tmp_path)
    pack = find_pack(WHALE, tmp_path)
    player = Player(pack)
    player.play("写代码")
    pack.clips["写代码"].file(1).unlink()
    player.due = 0
    player.tick("idle")
    assert player.key == "idle" and "写代码" in player.bad


def test_menu_action_and_fallback(tmp_path, qtbot):
    store = make_packs(tmp_path)
    win = PetWindow(Controller(store))
    win.closing = True
    win.setAttribute(Qt.WA_DontShowOnScreen)
    qtbot.addWidget(win)
    win.show()
    win.make_menu()
    menu = next(a.menu() for a in win.menu.actions() if a.text() == "播放动作")
    action = next(a for g in menu.actions() for a in g.menu().actions() if a.text() == "比心")
    action.trigger()
    assert win.sprite.player.key == "20"
    win.choose(WHALE)
    assert win.sprite.player.key == "idle"
    win.controller.data["DeepSeek"] = Snapshot(balances=[BalanceItem("CNY", "1", "1", "0")])
    win.quota_action()
    assert win.sprite.player.key == "余额-袋空如洗"
    win.choose(STARCAT)
    assert win.sprite.player is not None and win.sprite.player.key == "idle"
    assert len(win.sprite.player.pack.clips) >= 10
    win.controller.data["Antigravity"] = Snapshot(windows=[WindowBucket("Gemini Pro", "5h", 80.0)])
    win.quota_action()
    assert win.sprite.player.key == "quota"
    win.controller.data["Antigravity"] = Snapshot(windows=[WindowBucket("Gemini Pro", "5h", 12.0)])
    win.quota_action()
    assert win.sprite.player.key == "warning"
    store.set("local_packs", False)
    win.choose(STARCAT)
    assert win.sprite.player is None


def test_starcat_custom_sequence_pack_override(tmp_path, qapp):
    tripet_pack.cache_clear()
    store = Store(tmp_path / "db")
    pack_dir = store.folder / "packs" / "starcat"
    seq_dir = pack_dir / "idle"
    seq_dir.mkdir(parents=True)
    for i in range(1, 3):
        shutil.copyfile(ASSETS / "static.webp", seq_dir / f"f_{i:04}.webp")
    manifest = {
        "schema": "tripet.pack.v1",
        "name": STARCAT,
        "clips": [
            {
                "id": "idle",
                "name": "24fps视频待机",
                "category": "待机与互动",
                "dir": "idle",
                "frames": 2,
                "fps": 24,
            }
        ],
        "actions": {"idle": ["idle"]},
    }
    (pack_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf8")
    avail = characters(store)
    pack = avail[STARCAT]
    assert pack.origin == "local"
    assert pack.clips["idle"].count == 2
    player = Player(pack)
    assert player.key == "idle"


def test_starcat_idle_auto_random(tmp_path, qapp):
    store = Store(tmp_path / "db")
    pack = characters(store)[STARCAT]
    player = Player(pack)
    assert player.key == "idle"
    player.next_random = 0
    player.tick("idle")
    first = player.key
    assert first in pack.choices("random")
    # Drain any enter bridge clip, then play main clip to end -> returns to idle
    while player.transition:
        player.transition.index = player.transition.count
        player.due = 0
        player.tick("idle")
    player.cache.index = player.cache.count
    player.due = 0
    player.tick("idle")
    assert player.key == "idle"
    # Drain any leave bridge clip back to idle
    while player.transition:
        player.transition.index = player.transition.count
        player.due = 0
        player.tick("idle")
    # Second random trigger avoids immediate repeat
    player.next_random = 0
    player.tick("idle")
    assert player.key in pack.choices("random") and player.key != first


@pytest.mark.parametrize(
    "amount,name",
    [
        ("0", "分文不剩"),
        ("1", "袋空如洗"),
        ("10", "数金皱眉"),
        ("20", "钱袋如常"),
        ("30", "金袋叮当"),
        ("100", "钱袋满溢"),
    ],
)
def test_balance(amount, name):
    assert (
        balance_clip(Snapshot(balances=[BalanceItem("CNY", amount, amount, "0")]), DEFAULT_LIMITS)
        == "余额-" + name
    )


def test_zip_import(tmp_path, qapp):
    from zipfile import ZipFile

    from tripet.pet.character import import_pet

    path = tmp_path / "pack.zip"
    s = Store(tmp_path / "db")
    manifest = {
        "schema": "tripet.pack.v1",
        "name": STARCAT,
        "clips": [{"id": "idle", "file": "cat.webp"}, {"id": "working", "file": "cat.webp"}],
    }
    with ZipFile(path, "w") as z:
        z.writestr("demo/manifest.json", json.dumps(manifest))
        z.write(ASSETS / "sample.webp", "demo/cat.webp")
    name = import_pet(s, path)
    assert name != STARCAT
    pack = characters(s)[name]
    player = Player(pack)
    player.tick("working")
    assert player.key == "working"
    player.tick("warning")
    assert player.key == "idle"
    for invalid in ("../outside.webp", "a:bad.webp", "demo/malware.exe", "aux.webp"):
        with ZipFile(path, "w") as z:
            z.writestr(invalid, b"x")
        with pytest.raises(ValueError):
            import_pet(s, path)
    assert not (tmp_path / "outside.webp").exists()
    assert len(list((s.folder / "characters").iterdir())) == 1


def test_entry_loop_exit(qapp):
    from PySide6.QtCore import QSize

    from tripet.pet.local_packs import BUNDLED_STARCAT

    pack = find_pack(STARCAT, BUNDLED_STARCAT)
    p = Player(pack, QSize(175, 175))
    p.tick("working")
    assert p.transition and p.frame is p.transition.frame
    assert p.transition.path == pack.clips["working"].enter
    for _ in range(p.transition.count):
        p.due = 0
        p.tick("working")
    assert p.transition is None and p.frame is p.cache.frame
    assert p.frame.size() == QSize(175, 175)
    p.tick("idle")
    assert p.transition.path == pack.clips["working"].leave
    p.tick("drag")
    assert p.key == "drag" and p.transition.path == pack.clips["drag"].enter
    assert p.play("landing") and p.transition is None


def test_loop_cache(qapp):
    from PySide6.QtCore import QSize

    from tripet.pet.local_packs import BUNDLED_STARCAT

    pack = find_pack(STARCAT, BUNDLED_STARCAT)
    p = Player(pack, QSize(175, 175))
    cache = p.cache
    assert cache.loop is not None
    first = cache.frame
    for _ in range(cache.count):
        cache.advance()
    assert cache.frame is first and cache.reader is None
    assert sum(f.sizeInBytes() for f, _ in cache.loop) <= 20 * 1024**2
    assert Player(pack, QSize(500, 500)).cache.loop is None

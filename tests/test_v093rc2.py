"""Regression tests for the UI-thread optimizations. No live profiles or external CLIs."""
import time

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QImage

from tripet.core.controller import Controller
from tripet.core.focus import LiveTask
from tripet.pet.frame_cache import PackedLoop
from tripet.storage import Store
from tripet.ui.window import PetWindow


@pytest.fixture
def pet(tmp_path, qtbot):
    store = Store(tmp_path)
    store.set("local_packs", False)
    with store.settings_session():
        c = Controller(store, migrate_keys=False)
        w = PetWindow(c)
        qtbot.addWidget(w)
        w.setAttribute(Qt.WA_DontShowOnScreen)
        try:
            yield w
        finally:
            w.closing = True
            if w._task_center is not None:
                w.task_center.hide()
            w.multipet.close_all()
            w.sprite.release()
            c.pause(True)
            c.pool.waitForDone()
            c.diagnostics.close()


def test_live_project_lookup_is_scoped_to_one_rebuild(pet, monkeypatch):
    c = pet.controller
    center = pet.task_center
    row = LiveTask("Antigravity", "bench", "turn", "working", time.time())
    c.focus.rows = (row,)
    c.focus.primary = row
    seen = []

    def project(platform, sid):
        seen.append((platform, sid))
        return "" if len(seen) == 1 else "changed"

    monkeypatch.setattr(c, "project_for_live", project)
    center.rebuild()
    assert seen == [("Antigravity", "bench")]
    assert not center._records[0].project
    center.rebuild()
    assert len(seen) == 2 and center._records[0].project == "changed"


def test_usage_lookup_reuses_open_ui_connection(pet, monkeypatch):
    c = pet.controller
    with c.store.session_db() as original:
        monkeypatch.setattr(c.store, "connect", lambda: pytest.fail("unexpected connection"))
        assert not c.usage.project_for_session("Codex", "bench", read_external=False)
        assert original.execute("SELECT 1").fetchone()[0] == 1


def test_project_lookup_uses_latest_classified_session_per_platform(pet):
    c = pet.controller
    with c.store.session_db() as db:
        db.executemany(
            "INSERT INTO usage_event (source, platform, sid, pos, stamp, project) "
            "VALUES ('test', ?, 'session', ?, ?, ?)",
            [("Codex", 1, 2, "recent"), ("Codex", 2, 1, "older"),
             ("Codex", 3, 3, "未归类"), ("Antigravity", 4, 4, "other")],
        )
        db.commit()
        indexes = {row[1] for row in db.execute("PRAGMA index_list(usage_event)")}
        assert "usage_session_project" in indexes
    assert c.usage.project_for_session("Codex", "session") == "recent"
    assert c.usage.project_for_session("Antigravity", "session", read_external=False) == "other"
    assert not c.usage.project_for_session("Codex", "missing")


def test_dynamic_capsule_follows_task_and_width(pet):
    cap = pet.capsule
    cap.mode = "dynamic"
    pet.controller.sources["Codex"].add("test")
    first = dict(cap.items())
    assert first["Codex"].width() > first["Antigravity"].width()
    assert first["Codex"] is dict(cap.items())["Codex"]
    pet.controller.sources["Codex"].clear()
    pet.controller.sources["Antigravity"].add("test")
    second = dict(cap.items())
    assert second["Antigravity"].width() > second["Codex"].width()
    cap.hidden.add("DeepSeek")
    pet.setFixedWidth(425)
    last = dict(cap.items())
    assert "DeepSeek" not in last
    assert last["Codex"].left() != second["Codex"].left()


def test_sprite_clock_keeps_precise_and_idle_modes(pet):
    sprite = pet.sprite
    for ms in (166, 180, 41, 33, 100, 4):
        sprite._arm(ms)
        assert sprite.timer.interval() == ms
        assert sprite.timer.timerType() == (Qt.CoarseTimer if ms >= 60 else Qt.PreciseTimer)
    sprite.timer.stop()


def test_geometry_key_invalidated_by_dpr(pet):
    sprite = pet.sprite
    from tripet.pet.local_packs import BUNDLED_STARCAT, STARCAT, find_pack

    sprite.load(find_pack(STARCAT, BUNDLED_STARCAT))
    sprite._update_frame()
    assert sprite._paint_key
    sprite.event(QEvent(QEvent.DevicePixelRatioChange))
    assert sprite._paint_key is None


def test_packed_image_survives_cache_release(qapp):
    frame = QImage(96, 96, QImage.Format_ARGB32_Premultiplied)
    frame.fill(Qt.transparent)
    frame.setPixel(3, 4, 0x80402010)
    loop = PackedLoop(1)
    loop.append(frame, 0.041)
    assert loop.ready
    out, delay = loop.read(0)
    loop.clear()
    assert out == frame and delay == 0.041
    out.fill(Qt.black)
    assert out != frame


def test_dense_frame_keeps_budget_and_pixels(qapp, monkeypatch):
    import zlib

    import lz4.block

    frame = QImage(100, 100, QImage.Format_ARGB32_Premultiplied)
    frame.fill(Qt.red)
    monkeypatch.setattr(lz4.block, "compress", lambda pixels, **_: bytes(pixels))
    budget = len(zlib.compress(frame.constBits(), 1))
    loop = PackedLoop(1, budget)
    loop.append(frame, 0.033)
    assert loop.ready and loop.bytes == budget
    assert loop.read(0)[0] == frame

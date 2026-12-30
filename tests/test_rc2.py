from types import SimpleNamespace

import pytest
from PySide6.QtCore import QEvent, QSize, Qt, Signal
from PySide6.QtWidgets import QWidget

from scripts.cloud_soak import enforce, resource_checks
from tripet import __version__
from tripet.core.checks import PaintGaps
from tripet.pet.engine import Sprite
from tripet.pet.frame_cache import COMPANION_LOOP_BUDGET
from tripet.pet.local_packs import BUNDLED_PACKS, find_pack
from tripet.pet.player import Player
from tripet.system.watcher import LogWatcher


def test_pending_resume_is_cancelled_on_stop_and_native_teardown(qapp, tmp_path):
    from shiboken6 import delete, isValid

    watcher = LogWatcher(tmp_path, [], tmp_path / "bridge", tmp_path / "sessions")
    timer = watcher.resume_timer
    timer.start()
    watcher.stop()
    assert not timer.isActive()
    timer.start()
    delete(watcher._watcher)
    assert not isValid(timer)
    watcher.start()
    assert not watcher.active


def test_resource_gate_detects_rc1_and_rejects_short_or_rounded_results():
    data = {
        "version": __version__,
        "mode": "triple",
        "measured_s": 7209,
        "target_s": 7200,
        "errors": 0,
        "pauses": 0,
        "issues": [],
        "cpu_pct": 0.15,
        "rss_mib": 100,
        "sample_peak_mib": 150,
        "resource_checks": resource_checks(0.15, 100, 150),
    }
    enforce(data, "triple")
    for change in (
        {"cpu_pct": 0.19214},
        {"rss_mib": 100.1},
        {"sample_peak_mib": 151},
        {"target_s": 30},
        {"measured_s": 7199},
        {"mode": "single"},
        {"resource_checks": resource_checks(0.150001, 100, 150)},
    ):
        with pytest.raises(ValueError):
            enforce({**data, **change}, "triple")


def test_single_paint_probe_ignores_grabs_and_repeated_frame(qtbot):
    class FakeSprite(QWidget):
        frame_changed = Signal()

    s = FakeSprite()
    qtbot.addWidget(s)
    s.player = SimpleNamespace(cache=SimpleNamespace(index=1), transition=None, mode="idle")
    probe = PaintGaps(s, 0, dict, autonomous=True)
    paint = QEvent(QEvent.Type.Paint)
    for index in (1, 1, 2, 2, 3):
        s.player.cache.index = index
        s.frame_changed.emit()
        probe.eventFilter(s, paint)
        probe.eventFilter(s, paint)
    assert probe.summary()["intervals"] == 2
    s.player.mode = "sleep"
    s.player.cache.index = 4
    s.frame_changed.emit()
    probe.eventFilter(s, paint)
    assert set(probe.summary()["mode_seconds"]) == {"idle", "sleep"}


@pytest.mark.parametrize("role", ["Gemini", "DeepSeek"])
def test_secondary_idle_promotion_is_lossless_bounded_and_released(qapp, role):
    p = Player(find_pack(role, BUNDLED_PACKS[role]), QSize(262, 262), secondary=True)
    cache = p.cache
    assert cache.rotation_cache and cache.loop is None

    def cycle():
        frames = []
        for _ in range(cache.count):
            cache.advance()
            frames.append((cache.frame.copy(), cache.delay))
        return frames

    try:
        cycle()
        reference = cycle()
        assert cache.rotation_cache is None and len(cache.loop) == cache.count
        assert sum(f.sizeInBytes() for f, _ in cache.loop) <= COMPANION_LOOP_BUDGET
        hits = p.loop_store.hits
        assert cycle() == reference and p.loop_store.hits == hits
        p.change_dpi(QSize(175, 175))
        assert cache.loop is None and cache.rotation_cache is p.loop_store
    finally:
        p.close()


def test_work_blit_matches_original_rgba_and_resets(qapp, qtbot):
    parent = QWidget()
    qtbot.addWidget(parent)
    parent.setAttribute(Qt.WA_TranslucentBackground)
    s = Sprite(parent)
    s.resize(340, round(262 / s.devicePixelRatioF()) + 8)
    parent.setAttribute(Qt.WA_DontShowOnScreen)
    parent.show()
    qapp.processEvents()
    s.load(find_pack("GPT", BUNDLED_PACKS["GPT"]))
    try:
        s.timer.stop()
        p = s.player
        p.mode = "working"
        p.start("working")
        while p.transition:
            p.next_bridge()
        p.prev_frame = None
        s._update_frame()
        assert s._pixel_target is not None
        for _ in range(p.cache.count * 2):
            p.cache.advance()
            s._update_frame()
            actual = s.grab().toImage()
            s._blit_image = lambda frame: frame
            expected = s.grab().toImage()
            del s._blit_image
            assert actual == expected
        assert len(s._blits) == p.cache.count
    finally:
        s.release()
    assert not s._blits and s._blit_loop is None

"""Regression checks for render caches, data collection and run isolation."""

import json
import runpy
from pathlib import Path
from uuid import uuid4

import pytest
from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QImage, QImageReader
from PySide6.QtWidgets import QDoubleSpinBox

from tripet.core.controller import Controller
from tripet.pet.character import ASSETS
from tripet.pet.frame_cache import LOOP_BUDGET, PackedLoop
from tripet.pet.local_packs import BUNDLED_STARCAT, STARCAT, Clip, find_pack
from tripet.pet.player import Player, Sequence
from tripet.pet.webp_stream import WebPStream
from tripet.providers.quota import diagnostic, error_code
from tripet.storage import Store
from tripet.system.diagnostics import Diagnostics
from tripet.ui.window import PetWindow


def test_webp_frames_and_timing_match(qapp, tmp_path):
    clip = find_pack(STARCAT, BUNDLED_STARCAT).clips["working"]
    stream = WebPStream.open(clip.path)
    ref = QImageReader(str(clip.path))
    assert stream and len(stream.frames) == ref.imageCount()
    for i in range(ref.imageCount()):
        frame, delay = stream.read(i)
        expected = ref.read()
        assert frame.convertToFormat(QImage.Format_ARGB32_Premultiplied) == expected.convertToFormat(
            QImage.Format_ARGB32_Premultiplied
        )
        assert delay == ref.nextImageDelay()
    first = QImageReader(str(clip.path)).read()
    assert first.size() == stream.size
    truncated = tmp_path / "incomplete.webp"
    truncated.write_bytes(clip.path.read_bytes()[:80])
    assert WebPStream.open(truncated) is None


def test_work_cache_reuse_and_resize(qapp):
    player = Player(find_pack(STARCAT, BUNDLED_STARCAT), QSize(344, 175))
    for key in ("thinking", "working"):
        player.start(key)
        for _ in range(player.cache.count - 1):
            player.cache.advance()
        assert player.cache.packed.ready
        assert player.warm_bytes + player.cache.packed.bytes <= LOOP_BUDGET
        if key == "thinking":
            first = player.cache
    player.start("thinking")
    assert player.cache is first and player.cache.index == 1
    assert player.transition and player.transition.loop is None and player.transition.packed is None
    player.display_size = QSize(344, 210)
    player.start("working")
    assert not player.warm_bytes
    assert player.cache.frame.width() == 210
    player.close()
    assert not player.warm_bytes


def test_sequence_does_not_reopen_cached_frames(qapp, monkeypatch, tmp_path):
    from tripet.pet import player

    opened = []

    def fake(path, size):
        opened.append(path)
        return QImage(str(ASSETS / "sample.png"))

    monkeypatch.setattr(player, "still", fake)
    seq = Sequence(Clip("test", tmp_path, "idle", 2, 24), QSize(344, 175))
    seq.advance()
    seq.advance()
    assert len(opened) == 2 and not seq.frame.isNull()
    seq.close()
    assert seq.packed.bytes == 0
    tiny = PackedLoop(2, 1)
    tiny.append(seq.frame, 0.03)
    assert tiny.full and not tiny.frames


def test_recovery_uses_first_failure_and_does_not_log_payload(tmp_path, monkeypatch):
    diag = Diagnostics(tmp_path)
    events = []
    diag.set_sink(events.append)
    clock = [10.0]
    with monkeypatch.context() as patch:
        patch.setattr("tripet.system.diagnostics.time.monotonic", lambda: clock[0])
        for err in (ChildProcessError(7), json.JSONDecodeError("secret", "private", 0)):
            diag.record_provider(
                "Antigravity", False, 123, diagnostic("Antigravity", err), error_code(err)
            )
            clock[0] += 10
        diag.record_provider("Antigravity", True, 52)
        diag.record_provider("Antigravity", True, 40)
    assert [e.get("category") for e in events[:2]] == ["cli_exit", "invalid_json"]
    assert events[2]["recovery_s"] == 20 and "recovery_s" not in events[3]
    assert len(diag.provider_events) == 3
    assert "secret" not in str(events) + str(diag.tail_log())
    assert error_code(TimeoutError()) == "timeout"
    diag.close()


def test_monitor_draft_and_cached_capsule(qtbot, qapp, tmp_path):
    store = Store(tmp_path)
    store.set("local_packs", False)
    store.set("music_link", False)
    c = Controller(store)
    w = PetWindow(c)
    qtbot.addWidget(w)
    for widget in (w, w.panel, w.bubble):
        widget.setAttribute(Qt.WA_DontShowOnScreen)
    w.show()
    w.show_panel(3)
    panel = w.panel
    panel.settings.open("monitor")
    qapp.processEvents()
    fields = panel.scroll.widget().findChildren(QDoubleSpinBox)
    assert len(fields) == 4
    assert fields[0].x() == fields[2].x() and fields[1].x() == fields[3].x()
    fields[0].setValue(77.25)
    panel._apply_preset("saver")
    assert panel.scroll.widget().findChild(QDoubleSpinBox).value() == 77.25
    assert c.limits["CNY"][0] != 77.25
    assert panel._chat is None
    panel.hide()
    assert panel.scroll.widget() is None
    c.track("Codex", "logs", True)
    w.grab()
    before = w.capsule.draw_count
    for _ in range(5):
        w.capsule.tick()
        w.grab()
    assert w.capsule.draw_count == before
    w.behavior.change_scheme("dark")
    w.grab()
    assert w.capsule.draw_count > before
    w.hide()
    w.sprite.release()
    c.diagnostics.close()


def test_report_rejects_mixed_runs_and_tracks_both_peaks(tmp_path):
    report = runpy.run_path(str(Path(__file__).parents[1] / "scripts/report.py"))
    folder = tmp_path / uuid4().hex
    folder.mkdir()
    head = {
        "elapsed": 0,
        "version": "0.7.1",
        "pid": 13,
        "target_duration": 90,
        "run_id": folder.name,
        "cores": 32,
        "codecs": {},
    }
    end = {"elapsed": 90, "exit_code": 0, "finished": True, "run_id": folder.name, "error_events": 0}
    sample = {"elapsed": 30, "rss": 112, "peak_rss": 163, "children": [], "cpu": 3}
    beat = {
        "elapsed": 30,
        "heartbeat": True,
        "animation": True,
        "connected": 3,
        "errors": [],
        "peak_mib": 175,
        "paint": 3,
        "capsule_draws": 1,
        "cache_kib": 10,
    }

    def write(name, rows):
        (folder / name).write_text("".join(json.dumps(row) + "\n" for row in rows))

    write("samples.jsonl", [head, sample, end])
    write("diagnostics.jsonl", [head, beat, end])
    m, d = report["load_run"](folder, 90)
    result = report["metrics"](m, d)
    assert result["sampled"] == 112 and result["peak"] == 175
    rendered = report["render"](m, d, "digest")
    assert "短时预检" in rendered and "存在心跳延迟" in rendered and "未知共 1" in rendered
    extended = [head, sample, sample | {"elapsed": 91}, end | {"elapsed": 92}]
    assert "90 秒至进程退出 | 1" in report["render"](extended, d, "digest")
    with pytest.raises(ValueError):
        report["load_run"](folder, 7200)
    for changed in ({"pid": 14}, {"version": "0.6.2"}, {"run_id": uuid4().hex}):
        write("diagnostics.jsonl", [head | changed, beat, end])
        with pytest.raises(ValueError):
            report["load_run"](folder, 90)

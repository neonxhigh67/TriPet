"""v0.9.5 Character & Resource Management regression, fault-tolerance and 100x switch tests."""

from __future__ import annotations

import gc
import json
import shutil
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

import psutil
import pytest
from PySide6.QtCore import QMimeData, Qt, QUrl

from tripet.core.controller import Controller
from tripet.pet.arrangement import Arrangement
from tripet.pet.character import ASSETS, BUILTINS, characters, import_pet
from tripet.pet.local_packs import (
    BUNDLED_DRAGON,
    BUNDLED_STARCAT,
    BUNDLED_WHALE,
    DRAGON,
    STARCAT,
    WHALE,
    find_pack,
    tripet_pack,
)
from tripet.pet.pack_manager import (
    INSTALL_META,
    STAGING_PREFIX,
    cache_stats,
    clear_all_caches,
    compute_pack_checksums,
    detect_local_directory,
    import_pack_dir,
    list_pack_records,
    remove_quarantined,
    scan_quarantined,
    uninstall_imported_pack,
    update_imported_pack,
    validate_pack_dir,
    validate_pack_zip,
    verify_pack_integrity,
)
from tripet.storage import Store
from tripet.ui.pack_preview import ClipPreviewDialog, DropImportBox
from tripet.ui.window import PetWindow


def _make_tripet_dir(folder: Path, *, name="绒球", version="1.0.0", with_seq=False, write_sha=False):
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ASSETS / "sample.webp", folder / "idle.webp")
    shutil.copyfile(ASSETS / "sample.webp", folder / "working.webp")
    clips = [
        {"id": "idle", "name": "待机", "category": "日常", "file": "idle.webp", "fps": 24},
        {"id": "working", "name": "工作", "category": "任务", "file": "working.webp", "fps": 24},
    ]
    if with_seq:
        seq = folder / "typing"
        seq.mkdir(exist_ok=True)
        for i in range(1, 3):
            shutil.copyfile(ASSETS / "static.webp", seq / f"f_{i:04d}.webp")
        clips.append(
            {"id": "typing", "name": "打字", "category": "任务", "dir": "typing", "frames": 2, "fps": 24}
        )
    manifest = {
        "schema": "tripet.pack.v1",
        "version": version,
        "name": name,
        "license": "CC-BY-4.0",
        "clips": clips,
        "actions": {"idle": ["idle"], "working": ["working"]},
    }
    manifest_path = folder / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf8")
    if write_sha:
        manifest["checksums"] = compute_pack_checksums(manifest_path)
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf8")
    return folder


def _zip_dir(folder: Path, out_zip: Path):
    with ZipFile(out_zip, "w") as z:
        for p in sorted(folder.rglob("*")):
            if p.is_file():
                z.write(p, p.relative_to(folder).as_posix())
    return out_zip


@pytest.mark.parametrize("role", [DRAGON, STARCAT, WHALE])
def test_manual_role_binding_and_generic_packs(role, tmp_path):
    for other, path in ((DRAGON, BUNDLED_DRAGON), (STARCAT, BUNDLED_STARCAT), (WHALE, BUNDLED_WHALE)):
        if role != other:
            with pytest.raises(ValueError):
                find_pack(role, path)
    generic = _make_tripet_dir(tmp_path / "custom")
    assert find_pack(role, generic).name == "绒球"


@pytest.mark.parametrize("name", ["深海", "鲸鱼女仆", " DEEPSEEK "])
def test_role_detection_honours_manifest_before_folder(tmp_path, name):
    path = _make_tripet_dir(tmp_path / "dragon_pack", name=name)
    if name == "深海":
        assert find_pack(DRAGON, path).name == name
    else:
        assert detect_local_directory(path).role == WHALE
        with pytest.raises(ValueError):
            find_pack(DRAGON, path)
        assert find_pack(WHALE, path).name == name


def test_bundled_starcat_manifest_and_sha256_integrity(tmp_path, qapp):
    for role, root in (
        (DRAGON, BUNDLED_DRAGON),
        (STARCAT, BUNDLED_STARCAT),
        (WHALE, BUNDLED_WHALE),
    ):
        report = validate_pack_dir(root, verify_frames=True, verify_checksums=True)
        assert report.ok, (role, report.errors)
        assert report.version == "2.0.0"
        assert report.clip_count == 24
        assert report.file_count == 27

        pack = find_pack(role, root)
        assert pack.version == "2.0.0"
        assert pack.origin == "bundled"
        assert len(pack.checksums) == 27
        integrity = verify_pack_integrity(pack)
        assert integrity.ok
        assert integrity.checksum_verified == 27

    # Tampering with a single file must fail SHA-256 verification
    copy_dir = tmp_path / "tampered"
    shutil.copytree(BUNDLED_STARCAT, copy_dir)
    (copy_dir / "idle.webp").write_bytes((copy_dir / "idle.webp").read_bytes() + b"\x00")
    bad = validate_pack_dir(copy_dir, verify_frames=False, verify_checksums=True)
    assert not bad.ok
    assert any(i.code == "checksum_mismatch" for i in bad.errors)
    tripet_pack.cache_clear()
    bad_pack = tripet_pack(copy_dir / "manifest.json", origin="local")
    bad_int = verify_pack_integrity(bad_pack)
    assert not bad_int.ok
    assert any("SHA-256" in msg for msg in bad_int.issues)


def test_validation_fault_tolerance_cases(tmp_path, qapp):
    # 1. Corrupt ZIP
    corrupt_zip = tmp_path / "corrupt.zip"
    corrupt_zip.write_bytes(b"not a zip file")
    rep = validate_pack_zip(corrupt_zip)
    assert not rep.ok and rep.errors[0].code == "bad_zip"

    # 2. Missing idle
    d1 = _make_tripet_dir(tmp_path / "no_idle")
    m1 = json.loads((d1 / "manifest.json").read_text("utf8"))
    m1["clips"] = [c for c in m1["clips"] if c["id"] != "idle"]
    (d1 / "manifest.json").write_text(json.dumps(m1), encoding="utf8")
    rep1 = validate_pack_dir(d1)
    assert not rep1.ok and any(e.code == "missing_idle" for e in rep1.errors)

    # 3. Unsupported schema
    d2 = _make_tripet_dir(tmp_path / "bad_schema")
    m2 = json.loads((d2 / "manifest.json").read_text("utf8"))
    m2["schema"] = "tripet.pack.v99"
    (d2 / "manifest.json").write_text(json.dumps(m2), encoding="utf8")
    rep2 = validate_pack_dir(d2)
    assert not rep2.ok and any(e.code == "schema_unsupported" for e in rep2.errors)

    # 4. Missing sequence frame
    d3 = _make_tripet_dir(tmp_path / "missing_frame", with_seq=True)
    (d3 / "typing" / "f_0002.webp").unlink()
    rep3 = validate_pack_dir(d3)
    assert not rep3.ok and any(e.code == "missing_frame" for e in rep3.errors)

    # 5. Corrupt WebP bytes
    d4 = _make_tripet_dir(tmp_path / "corrupt_webp")
    (d4 / "working.webp").write_bytes(b"RIFF\x00\x00\x00\x00WEBPVP8 broken")
    rep4 = validate_pack_dir(d4)
    assert not rep4.ok and any(e.code == "frame_decode" for e in rep4.errors)

    # 6. Script file inside ZIP rejected
    d5 = _make_tripet_dir(tmp_path / "script_dir")
    (d5 / "run.ps1").write_text("Write-Host hi", encoding="utf8")
    bad_zip = _zip_dir(d5, tmp_path / "with_script.zip")
    rep5 = validate_pack_zip(bad_zip)
    assert not rep5.ok and rep5.errors[0].code == "zip_rejected"

    # 7. Oversized ZIP check via monkeypatch limit or sparse check
    # Verify fallback warnings on valid minimal pack (only idle + working)
    d6 = _make_tripet_dir(tmp_path / "minimal_ok", write_sha=True)
    rep6 = validate_pack_dir(d6)
    assert rep6.ok
    assert rep6.fallbacks["working"] == "working"
    assert rep6.fallbacks["warning"] == "idle"
    assert any(w.code == "action_fallback" for w in rep6.warnings)


def test_smart_local_directory_detection(tmp_path, qapp):
    # Dragon directory
    dragon_dir = tmp_path / "bailong"
    dragon_dir.mkdir()
    shutil.copyfile(ASSETS / "sample.webp", dragon_dir / "idle.webp")
    (dragon_dir / "素材清单.json").write_text(
        json.dumps({"idle": {"id": "idle", "playbackFile": "idle.webp"}}), encoding="utf8"
    )
    det_d = detect_local_directory(dragon_dir)
    assert det_d.kind == "dragon" and det_d.role == DRAGON and det_d.clip_count == 1

    # Whale directory
    whale_dir = tmp_path / "whale" / "frameseq" / "idle" / "待机.g1"
    whale_dir.mkdir(parents=True)
    (whale_dir / "meta.json").write_text(json.dumps({"source": "待机.webm", "frames": 2, "fps": 24}))
    for i in range(1, 3):
        shutil.copyfile(ASSETS / "static.webp", whale_dir / f"f_{i:04d}.webp")
    det_w = detect_local_directory(tmp_path / "whale")
    assert det_w.kind == "whale" and det_w.role == WHALE and det_w.clip_count == 1

    # Bundled TriPet v1 role packs
    det_s = detect_local_directory(BUNDLED_STARCAT)
    assert det_s.kind == "tripet" and det_s.role == STARCAT and det_s.clip_count == 24
    det_bd = detect_local_directory(BUNDLED_DRAGON)
    assert det_bd.kind == "tripet" and det_bd.role == DRAGON and det_bd.clip_count == 24
    det_bw = detect_local_directory(BUNDLED_WHALE)
    assert det_bw.kind == "tripet" and det_bw.role == WHALE and det_bw.clip_count == 24

    # Generic custom tripet.pack.v1 directory
    custom_dir = _make_tripet_dir(tmp_path / "my_custom", name="小狐狸", version="2.1.0")
    det_c = detect_local_directory(custom_dir)
    assert det_c.kind == "tripet" and det_c.role is None and det_c.name == "小狐狸" and det_c.version == "2.1.0"

    # Unrelated empty directory
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(ValueError):
        detect_local_directory(empty)


def test_import_update_uninstall_and_builtin_override(tmp_path, qapp):
    store = Store(tmp_path / "db")
    v1_dir = _make_tripet_dir(tmp_path / "v1", name="小团子", version="1.0.0", write_sha=True)
    v1_zip = _zip_dir(v1_dir, tmp_path / "v1.zip")

    # Import ZIP
    name = import_pet(store, v1_zip)
    assert name == "小团子"
    records = list_pack_records(store)
    imp = next(r for r in records if r.name == "小团子")
    assert imp.kind == "import_pack"
    assert imp.version == "1.0.0"
    assert imp.disk_bytes > 0
    assert len(imp.fingerprint) == 12
    assert (store.folder / "characters" / imp.folder_id / INSTALL_META).is_file()

    # Save custom arrangement and pet order tied to import/<folder_id>
    arr = Arrangement(enabled=True, keys=["idle", "working"], categories={"working": "自定义"})
    arr.save(store, imp.uid)
    store.set("pets/order", [imp.uid, "builtin/GPT", "builtin/Gemini", "builtin/DeepSeek"])

    # Failed update with corrupt ZIP must roll back without losing v1
    bad_zip = tmp_path / "bad.zip"
    bad_zip.write_bytes(b"corrupt")
    with pytest.raises(ValueError):
        update_imported_pack(store, imp.folder_id, bad_zip)
    assert "小团子" in characters(store)

    # Valid update to v2.0.0 preserves folder_id, arrangement, and pet order
    v2_dir = _make_tripet_dir(tmp_path / "v2", name="小团子Pro", version="2.0.0", with_seq=True, write_sha=True)
    v2_zip = _zip_dir(v2_dir, tmp_path / "v2.zip")
    new_name, old_name = update_imported_pack(store, imp.folder_id, v2_zip)
    assert old_name == "小团子" and new_name == "小团子Pro"
    updated = next(r for r in list_pack_records(store) if r.folder_id == imp.folder_id)
    assert updated.name == "小团子Pro" and updated.version == "2.0.0" and updated.clip_count == 3
    assert Arrangement.read(store, imp.uid).keys == ["idle", "working"]
    assert store.get("pets/order")[0] == imp.uid

    # Direct directory import also works
    dir_name = import_pack_dir(store, _make_tripet_dir(tmp_path / "dir_pet", name="目录宠"))
    assert dir_name == "目录宠"

    # Single PNG image import + fast_sizes record listing works without error
    img_name = import_pet(store, ASSETS / "sample.png")
    img_rec = next(r for r in list_pack_records(store, fast_sizes=True) if r.name == img_name)
    assert img_rec.kind == "import_image" and img_rec.disk_bytes > 0

    # Uninstall cleans directory, arrangement, and order
    removed = uninstall_imported_pack(store, imp.folder_id)
    assert removed == "小团子Pro"
    assert not (store.folder / "characters" / imp.folder_id).exists()
    assert imp.uid not in store.get("pets/order", [])
    assert Arrangement.read(store, imp.uid).keys == []

    # Built-in :builtin: override forces static portrait even when local pack exists
    dragon_dir = tmp_path / "dragon_local"
    dragon_dir.mkdir()
    shutil.copyfile(ASSETS / "sample.webp", dragon_dir / "idle.webp")
    (dragon_dir / "素材清单.json").write_text(
        json.dumps({"idle": {"id": "idle", "playbackFile": "idle.webp"}}), encoding="utf8"
    )
    store.set("pack/" + DRAGON, str(dragon_dir))
    assert not isinstance(characters(store)[DRAGON], Path)
    store.set("pack/" + DRAGON, ":builtin:")
    assert characters(store)[DRAGON] == BUILTINS[DRAGON]


def test_quarantine_isolates_corrupt_packs(tmp_path, qapp):
    store = Store(tmp_path / "db")
    chars = store.folder / "characters"
    chars.mkdir(parents=True)

    # 1. Broken manifest JSON
    b1 = chars / "broken_json"
    b1.mkdir()
    (b1 / "manifest.json").write_text("{bad json", encoding="utf8")

    # 2. Valid manifest but corrupted idle.webp bytes
    b2 = _make_tripet_dir(chars / "broken_webp", name="坏图宠")
    (b2 / "idle.webp").write_bytes(b"corrupt")

    # 3. Empty stray folder
    (chars / "empty_dir").mkdir()

    # Valid built-ins still load cleanly without raising
    avail = characters(store)
    assert DRAGON in avail and STARCAT in avail and WHALE in avail

    quarantined = scan_quarantined(store)
    ids = {q.folder_id for q in quarantined}
    assert ids == {"broken_json", "broken_webp", "empty_dir"}

    # Unsafe folder IDs are rejected
    with pytest.raises(ValueError):
        remove_quarantined(store, "../db")

    remove_quarantined(store, "broken_json")
    assert not b1.exists()
    assert {q.folder_id for q in scan_quarantined(store)} == {"broken_webp", "empty_dir"}


def test_clip_preview_releases_decoders_on_close(tmp_path, qtbot):
    pack = find_pack(STARCAT, BUNDLED_STARCAT)
    dlg = ClipPreviewDialog(None, STARCAT, pack)
    dlg.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    qtbot.addWidget(dlg)
    dlg.show()
    assert dlg._cache is not None
    assert not dlg.canvas.pixmap().isNull()

    # Switch to another clip
    dlg.clip_box.setCurrentIndex(1)
    assert dlg._cache is not None

    # Close dialog -> resources must be immediately released
    dlg.done(0)
    assert dlg._cache is None
    assert not dlg._timer.isActive()
    assert dlg.canvas.pixmap().isNull()

    # Also verify sequence clip preview
    seq_dir = _make_tripet_dir(tmp_path / "seq", with_seq=True)
    seq_pack = tripet_pack(seq_dir / "manifest.json", origin="local")
    dlg2 = ClipPreviewDialog(None, "序列测试", seq_pack, initial_key="typing")
    dlg2.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    qtbot.addWidget(dlg2)
    dlg2.show()
    assert dlg2._cache is not None
    dlg2.close()
    assert dlg2._cache is None
    assert not dlg2._timer.isActive()


def test_drop_import_box_filtering(tmp_path, qapp):
    valid_zip = tmp_path / "ok.zip"
    valid_zip.write_bytes(b"")
    valid_dir = tmp_path / "packdir"
    valid_dir.mkdir()
    bad_exe = tmp_path / "malware.exe"
    bad_exe.write_bytes(b"")

    m_zip = QMimeData()
    m_zip.setUrls([QUrl.fromLocalFile(str(valid_zip))])
    assert DropImportBox.extract_path(m_zip) == valid_zip

    m_dir = QMimeData()
    m_dir.setUrls([QUrl.fromLocalFile(str(valid_dir))])
    assert DropImportBox.extract_path(m_dir) == valid_dir

    m_bad = QMimeData()
    m_bad.setUrls([QUrl.fromLocalFile(str(bad_exe))])
    assert DropImportBox.extract_path(m_bad) is None


def test_cache_cleanup_and_100_consecutive_character_switches(tmp_path, qtbot):
    store = Store(tmp_path / "db")
    store.set_many({"privacy/logs": False, "music_link": False, "chat_model": "local"})
    custom_dir = _make_tripet_dir(tmp_path / "custom_pet", name="切换测试宠", with_seq=True)
    custom_name = import_pet(store, custom_dir)

    # Create an orphaned staging dir to test orphan cache cleanup
    stale = store.folder / f"{STAGING_PREFIX}stale01"
    stale.mkdir()
    (stale / "leftover.bin").write_bytes(b"x" * 4096)

    ctrl = Controller(store, migrate_keys=False)
    win = PetWindow(ctrl)
    win.closing = True
    win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    qtbot.addWidget(win)
    win.show()

    names = [DRAGON, STARCAT, WHALE, custom_name]
    proc = psutil.Process()
    gc.collect()
    rss_start = proc.memory_info().rss

    for i in range(100):
        target = names[i % len(names)]
        win.choose(target)
        assert win.name == target
        assert win.sprite.cache is not None
        if win.sprite.player is not None:
            # Switching characters must never carry over a previous character's blend frame
            assert win.sprite.player.prev_frame is None
        win.sprite.tick()
        if i % 10 == 0:
            shot = win.sprite.grab()
            assert not shot.isNull()

    gc.collect()
    rss_end = proc.memory_info().rss
    # Ensure no runaway memory leak across 100 rapid switches (< 80 MiB delta)
    assert rss_end - rss_start < 80 * 1024 * 1024

    # Verify cache stats & cleanup
    before = cache_stats(win, store)
    assert before["orphan_bytes"] >= 4096
    freed = clear_all_caches(win, store)
    assert freed["orphan_freed"] >= 4096
    assert not stale.exists()
    assert (store.folder / "characters").is_dir()

    # Controller must ignore pack_sizes background job results instead of treating them as quota snapshots
    ctrl.receive("pack_sizes", {("pack", "test"): 1234})
    assert "pack_sizes" not in ctrl.data and "pack_sizes" not in ctrl.errors

    # Cleanup
    ctrl.pause(True)
    win.multipet.close_all()
    win.sprite.release()
    ctrl.pool.waitForDone()
    ctrl.diagnostics.close()


def test_cli_validate_pack_workflow(tmp_path):
    script = Path(__file__).resolve().parents[1] / "scripts" / "validate_pack.py"
    target = tmp_path / "starter"

    # 1. Init template
    r1 = subprocess.run(
        [sys.executable, str(script), "--init", str(target), "--name", "星光测试"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r1.returncode == 0, r1.stderr
    assert (target / "manifest.json").is_file()

    # Copy sample WebP files matching template
    for fn in ("idle.webp", "working.webp", "happy.webp"):
        shutil.copyfile(ASSETS / "sample.webp", target / fn)

    # 2. Write checksums & validate
    r2 = subprocess.run(
        [sys.executable, str(script), str(target), "--write-checksums", "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r2.returncode == 0, r2.stderr
    parsed = json.loads(r2.stdout)
    assert parsed["ok"] is True
    assert parsed["clip_count"] == 3

    # 3. Package into ZIP + .sha256
    out_zip = tmp_path / "星光测试.zip"
    r3 = subprocess.run(
        [sys.executable, str(script), str(target), "--pack", str(out_zip)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r3.returncode == 0, r3.stderr
    assert out_zip.is_file() and out_zip.with_suffix(".sha256").is_file()

    # 4. Validate packaged ZIP
    r4 = subprocess.run(
        [sys.executable, str(script), str(out_zip), "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r4.returncode == 0, r4.stderr
    assert json.loads(r4.stdout)["ok"] is True

    # 5. Tamper with manifest checksum -> must fail with exit code 1
    (target / "idle.webp").write_bytes((target / "idle.webp").read_bytes() + b"\x00")
    r5 = subprocess.run(
        [sys.executable, str(script), str(target), "--no-decode"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r5.returncode == 1


def test_import_inventory_excludes_broken_items_and_refreshes(tmp_path, qapp):
    store = Store(tmp_path / "db")
    root = store.folder / "characters"
    pack = _make_tripet_dir(root / "cat", name="cat")
    assert "cat" in characters(store)
    bad = root / "broken"
    bad.mkdir()
    (bad / "character.json").write_text("[]")
    (pack / "idle.webp").write_bytes(b"bad")
    assert {q.folder_id for q in scan_quarantined(store)} == {"broken", "cat"}
    assert not any(r.folder_id for r in list_pack_records(store))
    assert "cat" not in characters(store)
    with pytest.raises(ValueError):
        remove_quarantined(store, "not_a_folder")
    shutil.copyfile(ASSETS / "sample.webp", pack / "idle.webp")
    with pytest.raises(ValueError):
        remove_quarantined(store, "cat")
    assert (pack / "idle.webp").exists()
    (pack / "manifest.json").write_text("[]")
    assert "cat" not in characters(store)


def test_pack_recovery_survives_failed_install_and_rollback(tmp_path, qapp, monkeypatch):
    store = Store(tmp_path / "db")
    target = _make_tripet_dir(store.folder / "characters" / "old", name="old")
    replacement = _make_tripet_dir(tmp_path / "replace", name="new")
    rename = Path.rename

    def fail_into_target(path, dest):
        if dest == target:
            raise PermissionError("locked")
        return rename(path, dest)

    monkeypatch.setattr(Path, "rename", fail_into_target)
    with pytest.raises(OSError):
        update_imported_pack(store, "old", replacement)
    clear_all_caches(None, store)
    assert any(json.loads(p.read_text("utf8"))["name"] == "old"
               for p in store.folder.rglob("manifest.json"))


def test_installed_integrity_uses_independent_snapshot(tmp_path, qapp):
    store = Store(tmp_path / "db")
    path = _make_tripet_dir(tmp_path / "pack", write_sha=True)
    import_pack_dir(store, path)
    record = next(r for r in list_pack_records(store) if r.folder_id)
    root = record.source.root
    assert verify_pack_integrity(record.source, install_dir=root).ok
    clip = root / "working.webp"
    clip.write_bytes(clip.read_bytes() + b"changed")
    manifest = root / "manifest.json"
    data = json.loads(manifest.read_text("utf8"))
    data["checksums"] = compute_pack_checksums(manifest)
    manifest.write_text(json.dumps(data), encoding="utf8")
    tripet_pack.cache_clear()
    modified = tripet_pack(manifest, origin="import")
    assert not verify_pack_integrity(modified, install_dir=root).ok


def test_malformed_install_metadata_no_crash(tmp_path, qapp):
    store = Store(tmp_path / "db")
    import_pet(store, ASSETS / "dragon.png")
    record = next(r for r in list_pack_records(store) if r.folder_id)
    image = record.source
    (image.parent / INSTALL_META).write_text(json.dumps({"files_sha256": {image.name: 42}}))
    assert not verify_pack_integrity(image).ok


def test_slow_resource_operations_keep_ui_responsive(qtbot, monkeypatch):
    import threading
    from types import SimpleNamespace

    from PySide6.QtCore import QThreadPool, QTimer
    from PySide6.QtWidgets import QWidget

    from tripet.ui.pack_center import _PackOperation, _run_operation

    panel = QWidget()
    qtbot.addWidget(panel)
    panel.c = SimpleNamespace(pool=QThreadPool.globalInstance(), busy=set())
    monkeypatch.setattr(_PackOperation, "exec", lambda dlg: _exec_hidden(dlg))
    ready = threading.Event()

    def _exec_hidden(dlg):
        from PySide6.QtWidgets import QDialog

        dlg.setAttribute(Qt.WA_DontShowOnScreen)
        QTimer.singleShot(40, ready.set)
        return QDialog.exec(dlg)

    assert _run_operation(panel, "正在检查", lambda: ready.wait(3))
    with pytest.raises(ValueError, match="file missing"):
        _run_operation(panel, "正在检查", lambda: (_ for _ in ()).throw(OSError("file missing")))


def test_import_legacy_name_stays_selectable(tmp_path, qapp):
    store = Store(tmp_path / "db")
    name = import_pack_dir(store, _make_tripet_dir(tmp_path / "alias", name="星猫娘"))
    assert name != "星猫娘" and name in characters(store)


def test_sprite_band_replaces_transparency_across_frames_and_blends(qtbot, tmp_path):
    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QWidget

    from tripet.pet.engine import Sprite

    parent = QWidget()
    parent.setAttribute(Qt.WA_TranslucentBackground)
    parent.setAttribute(Qt.WA_DontShowOnScreen)
    parent.resize(344, 245)
    qtbot.addWidget(parent)
    child = Sprite(parent)
    child.setGeometry(0, 62, 344, 183)
    parent.show()
    child.load(tripet_pack(_make_tripet_dir(tmp_path / "band") / "manifest.json"))
    child.timer.stop()
    try:
        assert child.testAttribute(Qt.WA_OpaquePaintEvent)
        for i in range(4):
            frame = QImage(150, 150, QImage.Format_ARGB32_Premultiplied)
            frame.fill(Qt.transparent)
            frame.setPixelColor(5 + i, 30, Qt.red)
            child.player.cache.frame = frame
            child._update_frame()
            own = parent.grab().toImage()
            child._own_band = False
            child.setAttribute(Qt.WA_OpaquePaintEvent, False)
            ref = parent.grab().toImage()
            assert own == ref
            child._own_band = True
            child.setAttribute(Qt.WA_OpaquePaintEvent, True)
        child.load(ASSETS / "sample.png")
        assert not child.testAttribute(Qt.WA_OpaquePaintEvent)
    finally:
        child.release()


@pytest.mark.parametrize("ratio", [1.0, 1.25, 1.5, 1.75, 2.0])
def test_native_frame_matches_scaled_rect_with_fractional_origin(qtbot, monkeypatch, ratio):
    from types import SimpleNamespace

    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QImage, QPainter

    from tripet.pet import engine

    child = engine.Sprite(None)
    qtbot.addWidget(child)
    frame = QImage(131, 129, QImage.Format_ARGB32_Premultiplied)
    frame.fill(Qt.transparent)
    frame.setPixelColor(0, 0, Qt.red)
    frame.setPixelColor(130, 128, Qt.green)
    frame.setPixelColor(64, 63, Qt.blue)
    rect = QRectF(7, 9, 131 / ratio, 129 / ratio)
    child.player = SimpleNamespace(frame=frame, prev_frame=None, cache=object())
    child._own_band = False
    child._paint_key = (131, 129)
    child._pixel_target = rect
    monkeypatch.setattr(child, "devicePixelRatioF", lambda: ratio)
    ref = QImage(240, 240, frame.format())
    ref.setDevicePixelRatio(ratio)
    ref.fill(Qt.transparent)
    actual = ref.copy()
    with QPainter(ref) as painter:
        painter.translate(3, 4)
        painter.drawImage(rect, frame)
    painter = QPainter(actual)
    painter.translate(3, 4)
    monkeypatch.setattr(engine, "QPainter", lambda _: painter)
    try:
        child.paintEvent(None)
        assert actual == ref
        assert frame.devicePixelRatio() == 1
    finally:
        if painter.isActive():
            painter.end()
        child.player = None


def test_secondary_idle_turns_stagger_without_blocking_frames_or_work(qapp, monkeypatch):
    from PySide6.QtCore import QSize

    from tripet.pet import player

    pack = find_pack(STARCAT, BUNDLED_STARCAT)
    turns = player.IdleTurns()
    first, second = [player.Player(pack, QSize(220, 175), secondary=True) for _ in range(2)]
    try:
        turns.attach(first)
        turns.attach(second)
        assert turns.reserve(first, 100) is None
        deadline = turns.next_start
        assert 132 <= deadline <= 140
        monkeypatch.setattr(player.time, "perf_counter", lambda: 101)
        second.next_random = second.due = 0
        before = second.cache.index
        assert second.tick("idle")
        assert second.cache.index != before and second.key == "idle"
        assert second.next_random == deadline
        assert turns.reserve(first, deadline) > deadline
        assert turns.reserve(second, deadline) is None
        assert second.tick("working")
        assert second.mode == "working"
        assert turns.reserve(first, deadline + 1) is None
        second.close()
        assert len(turns.players) == 1
    finally:
        first.close()
        second.close()


def test_unthrottled_and_custom_rotation_bypass_idle_turns(qapp):
    from PySide6.QtCore import QSize

    from tripet.pet.player import IdleTurns, Player

    pack = find_pack(STARCAT, BUNDLED_STARCAT)
    turns = IdleTurns()
    first = Player(pack, QSize(220, 175), secondary=True)
    second = Player(pack, QSize(220, 175), secondary=True)
    try:
        turns.attach(first)
        turns.attach(second)
        second.rotation = ("idle", *pack.choices("random"))
        assert turns.reserve(first, 100) is None and turns.next_start == 0
        second.rotation = ()
        second.secondary = False
        assert turns.reserve(first, 101) is None and turns.next_start == 0
        turns.next_start = float("inf")
        second.next_random = 0
        assert second.tick("idle")
        assert second.key in pack.choices("random")
    finally:
        first.close()
        second.close()

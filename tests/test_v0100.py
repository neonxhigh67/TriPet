import hashlib
import shutil
import sqlite3
import subprocess
import winreg
from contextlib import closing
from uuid import uuid4

import httpx
import pytest
from PySide6.QtCore import Qt

from tripet.core.controller import Controller
from tripet.storage import Store
from tripet.system import recovery, releases, startup
from tripet.ui.updates import UpdateDialog
from tripet.ui.window import PetWindow

REPO = "example/tripet"
BLOB = b"MZ test data only"
DIGEST = hashlib.sha256(BLOB).hexdigest()


def row(tag, **extra):
    return {
        "tag_name": tag,
        "body": "<b>plain text</b>",
        "assets": [
            {"name": releases.SETUP, "size": len(BLOB), "state": "uploaded",
             "digest": "sha256:" + DIGEST, "browser_download_url": "https://example.invalid/ignored"},
            {"name": releases.SUM, "state": "uploaded"},
        ], **extra,
    }


def test_rc_channel_and_upgrade_order():
    rc = row("v1.0.0-rc.1", prerelease=True)
    assert releases.version(rc["tag_name"]) == releases.version("1.0.0rc1")
    assert releases.latest([rc], REPO, current="0.10.0b2") is None
    assert releases.latest([rc], REPO, current="0.10.0b2", beta=True).tag == rc["tag_name"]
    assert releases.latest([rc], REPO, current="1.0.0rc1", beta=True) is None
    assert releases.latest([rc, row("v1.0.0")], REPO, current="1.0.0rc1").tag == "v1.0.0"


def test_versions_and_channel():
    data = [row("v0.11.0-beta.2", prerelease=True), row("v42.0.0", draft=True),
            row("v0.10.0"), row("v0.9.9"), row("v0.10.0-rc.2"), row("bad")]
    assert releases.latest(data, REPO, current="0.10.0b1").tag == "v0.10.0"
    assert releases.latest(data, REPO, beta=True, current="0.10.0b1").tag == "v0.11.0-beta.2"
    assert releases.latest(data, REPO, current="0.10.0") is None
    assert releases.version("0.10.0b1") == releases.version("v0.10.0-beta.1")
    assert releases.version("0.10.0b2") < releases.version("0.10.0rc2") < releases.version("0.10.0")
    with pytest.raises(releases.UpdateError):
        releases.latest([row("v1.0.0", assets=[])], REPO)


@pytest.mark.parametrize("repo", ["", "owner/..", "user/repo?x", "a/b/c", "https://example.com/a/b"])
def test_no_request_without_trusted_repo(repo):
    with pytest.raises(releases.UpdateError):
        releases.check(repo, transport=httpx.MockTransport(lambda _: pytest.fail("request")))


def transport(*, target="https://release-assets.githubusercontent.com/asset", body=BLOB, checksum=DIGEST):
    def send(request):
        assert not ({"authorization", "cookie"} & set(request.headers))
        if request.url.host == "api.github.com":
            return httpx.Response(200, json=[row("v1.0.0")])
        if request.url.path.endswith(".sha256"):
            return httpx.Response(200, content=f"{checksum}  TriPet-Setup.exe\n".encode())
        if request.url.host == "github.com":
            assert request.url.path == "/example/tripet/releases/download/v1.0.0/TriPet-Setup.exe"
            return httpx.Response(302, headers={"location": target})
        assert request.url.host == "release-assets.githubusercontent.com"
        return httpx.Response(200, content=body)

    return httpx.MockTransport(send)


def test_download_and_revalidate_after_exit(tmp_path, monkeypatch):
    release = releases.check(REPO, transport=transport())
    path, digest = releases.download(release, tmp_path, transport=transport())
    assert path.read_bytes() == BLOB and digest == DIGEST
    starts = []
    monkeypatch.setattr(subprocess, "Popen", lambda args, **kw: starts.append(args))
    releases.launch(path, digest)
    assert starts == [[str(path)]]
    path.write_bytes(b"changed")
    with pytest.raises(releases.UpdateError):
        releases.launch(path, digest)
    assert len(starts) == 1


@pytest.mark.parametrize("params", [
    {"target": "http://release-assets.githubusercontent.com/x"},
    {"target": "https://release-assets.githubusercontent.com.invalid/x"},
    {"checksum": "1" * 64}, {"checksum": "invalid"}, {"body": b"truncated"},
    {"body": b"A" * len(BLOB)}, {"body": BLOB + b"more"},
])
def test_download_fail_closed(tmp_path, params):
    release = releases.latest([row("v1.0.0")], REPO)
    with pytest.raises(releases.UpdateError):
        releases.download(release, tmp_path, transport=transport(**params))
    assert not list((tmp_path / "updates").iterdir())


def test_wal_backup_and_health_marker(tmp_path, qapp):
    store = Store(tmp_path)
    with closing(store.connect()) as db:
        store.set("test_setting", 123)
        db.execute("SELECT * FROM kv").fetchall()
        snap = recovery.prepare(tmp_path)
    assert recovery.pending(tmp_path)
    store.set("test_setting", 45)
    restored = tmp_path / "test-restore"
    restored.mkdir()
    shutil.copyfile(snap, restored / store.path.name)
    assert Store(restored).get("test_setting") == 123
    assert store.get("test_setting") == 45
    recovery.healthy(tmp_path)
    assert not recovery.pending(tmp_path) and snap.is_file()


def test_incompatible_profile_is_never_replaced(tmp_path, qapp):
    store = Store(tmp_path)
    with closing(store.connect()) as db:
        db.execute("PRAGMA user_version=999")
    with pytest.raises(RuntimeError):
        recovery.prepare(tmp_path)
    with closing(sqlite3.connect(store.path)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 999
    assert not recovery.pending(tmp_path)


def test_startup_move_and_preserve_other_copy(tmp_path, monkeypatch):
    key = "Software\\TriPetFixture\\" + uuid4().hex
    monkeypatch.setattr(startup, "RUN", key)
    first = tmp_path / "old version" / "TriPet.exe"
    first.parent.mkdir()
    second = tmp_path / "TriPet.exe"
    first.touch()
    second.touch()
    try:
        startup.configure(first, True, "")
        previous = startup.read()
        assert previous == f'"{first}" --autostart'
        startup.repair_moved(second)
        assert startup.read() == previous
        first.unlink()
        startup.repair_moved(second)
        assert startup.read() == startup.command(second)
        with pytest.raises(ValueError):
            startup.configure(second, False, previous)
        startup.configure(second, False, startup.read())
        assert not startup.read()
    finally:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)


def test_update_dialog_uses_worker_and_invalidates_results(tmp_path, qtbot, monkeypatch):
    c = Controller(Store(tmp_path), migrate_keys=False)
    win = PetWindow(c)
    win.closing = True
    win.setAttribute(Qt.WA_DontShowOnScreen)
    qtbot.addWidget(win)
    dlg = UpdateDialog(win.panel)
    dlg.setAttribute(Qt.WA_DontShowOnScreen)
    dlg.show()
    try:
        monkeypatch.setattr(releases, "check", lambda repo, beta: releases.latest([row("v1.0.0")], repo))
        dlg.repo.setText(REPO)
        dlg.check_button.click()
        qtbot.waitUntil(lambda: not dlg.busy)
        assert dlg.action.isEnabled() and dlg.notes.toPlainText() == "<b>plain text</b>"
        assert c.store.get("updates/repo") == REPO
        dlg.beta.click()
        assert dlg.release is None and not dlg.action.isEnabled()
    finally:
        dlg.close()
        c.pool.waitForDone()
        c.diagnostics.close()


@pytest.mark.parametrize("name,valid", [
    ("0.10.0b1", True), ("1.0.0rc2", True), ("0.9.5", True),
    ("0.10.0b1/../x", False), ("0.10.0b", False),
])
def test_report_measured_version(tmp_path, name, valid):
    import json
    import runpy
    from pathlib import Path

    load = runpy.run_path(str(Path(__file__).parents[1] / "scripts/report.py"))["load_run"]
    folder = tmp_path / uuid4().hex
    folder.mkdir()
    base = {"run_id": folder.name, "pid": 1, "version": name, "target_duration": 20}
    rows = [dict(base, elapsed=0), {"elapsed": 10}, dict(base, elapsed=20, exit_code=0, finished=True)]
    for filename in ("diagnostics.jsonl", "samples.jsonl"):
        (folder / filename).write_text("\n".join(map(json.dumps, rows)))
    if valid:
        assert load(folder, 20)[0][0]["version"] == name
    else:
        with pytest.raises(ValueError, match="Invalid measured version"):
            load(folder, 20)


def test_prepare_clears_stale_first_launch_lock_and_healthy_cleans_both(tmp_path, qapp):
    Store(tmp_path)
    lock_file = tmp_path / recovery.LAUNCH_LOCK
    lock_file.touch()
    recovery.prepare(tmp_path)
    assert recovery.pending(tmp_path)
    assert not lock_file.exists()
    lock_file.touch()
    recovery.healthy(tmp_path)
    assert not recovery.pending(tmp_path)
    assert not lock_file.exists()


def test_startup_case_insensitive_matching(tmp_path, monkeypatch):
    key = "Software\\TriPetFixture\\" + uuid4().hex
    monkeypatch.setattr(startup, "RUN", key)
    exe = tmp_path / "MixedCase" / "TriPet.exe"
    exe.parent.mkdir()
    exe.touch()
    lowered = f'"{str(exe).lower()}" --autostart'
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as handle:
            winreg.SetValueEx(handle, startup.NAME, 0, winreg.REG_SZ, lowered)
        assert startup.same_command(startup.read(), startup.command(exe))
        startup.repair_moved(exe)
        assert startup.same_command(startup.read(), startup.command(exe))
        startup.configure(exe, False, lowered)
        assert not startup.read()
    finally:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)


def test_download_cancel_prune_proxy_encoding_and_launch_env(tmp_path, monkeypatch):
    import threading

    # 1. Incomplete assets error includes tag name
    with pytest.raises(releases.UpdateError, match="v1.2.3"):
        releases.latest([row("v1.2.3", assets=[])], REPO)

    # 2. Cancel aborts cleanly without leaving .part files
    release = releases.latest([row("v1.0.0")], REPO)
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(releases.UpdateError, match="取消"):
        releases.download(release, tmp_path, transport=transport(), cancel=cancel)
    assert not list((tmp_path / "updates").glob("*.part"))

    # 3. Downloading a new verified installer prunes stale TriPet-Setup-*.exe files
    old_setup = tmp_path / "updates" / ("TriPet-Setup-" + "0" * 64 + ".exe")
    old_setup.write_bytes(b"old")
    dest, digest = releases.download(release, tmp_path, transport=transport())
    assert dest.is_file() and not old_setup.exists()

    # 4. launch() strips unrelated tokens while preserving DEEPSEEK_API_KEY
    captured = {}
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-keep")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_strip_me")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "strip_me")
    monkeypatch.setattr(subprocess, "Popen", lambda args, **kw: captured.update(kw))
    releases.launch(dest, digest)
    assert captured["env"].get("DEEPSEEK_API_KEY") == "sk-test-keep"
    assert "GITHUB_TOKEN" not in captured["env"]
    assert "AWS_SECRET_ACCESS_KEY" not in captured["env"]

    # 5. Case-insensitive identity on assets & gzip allowed on JSON API
    def gzip_api(request):
        if request.url.host == "api.github.com":
            return httpx.Response(200, json=[row("v1.0.0")], headers={"Content-Encoding": "identity"})
        return httpx.Response(200, content=b"x", headers={"Content-Encoding": "gzip"})

    assert releases.check(REPO, transport=httpx.MockTransport(gzip_api)).tag == "v1.0.0"

    # 6. _system_proxy reads HTTP(S) proxy cleanly without enabling .netrc
    monkeypatch.setattr(releases, "getproxies", lambda: {"https": "127.0.0.1:7890"})
    assert releases._system_proxy() == "http://127.0.0.1:7890"


def test_update_dialog_busy_guard_and_privacy_updates_cleanup(tmp_path, qtbot, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from tripet.storage import privacy

    store = Store(tmp_path)
    upd = tmp_path / "updates"
    upd.mkdir()
    (upd / ("TriPet-Setup-" + "a" * 64 + ".exe")).write_bytes(b"12345")
    (upd / "stale.part").write_bytes(b"123")
    assert privacy.sizes(store).get("更新包", 0) == 8
    privacy.clear_offline(store, "cache")
    assert "更新包" not in privacy.sizes(store)

    c = Controller(store, migrate_keys=False)
    win = PetWindow(c)
    win.closing = True
    win.setAttribute(Qt.WA_DontShowOnScreen)
    qtbot.addWidget(win)
    dlg = UpdateDialog(win.panel)
    dlg.setAttribute(Qt.WA_DontShowOnScreen)
    dlg.show()
    try:
        dlg.release = releases.latest([row("v1.0.0")], REPO)
        dlg.artifact = (tmp_path / "fake.exe", DIGEST)
        c.busy.add("import")
        warnings = []
        monkeypatch.setattr(QMessageBox, "information", lambda *a: warnings.append(a))
        dlg.next_step()
        assert warnings and not dlg.busy
    finally:
        c.busy.discard("import")
        dlg.close()
        c.pool.waitForDone()
        c.diagnostics.close()

"""Compile an isolated Inno variant, with no real Run entry or shell shortcuts."""

import argparse
import os
import subprocess
import sys
import tempfile
import time
import winreg
from pathlib import Path
from uuid import uuid4

import win32com.client
from release import check_payload, compile_setup

from tripet.storage import Store
from tripet.system import startup


def shortcut_target(path: Path) -> Path:
    shell = win32com.client.Dispatch("WScript.Shell")
    return Path(shell.CreateShortcut(str(path)).TargetPath)


def write_shortcut(path: Path, target: Path) -> None:
    shell = win32com.client.Dispatch("WScript.Shell")
    shortcut = shell.CreateShortcut(str(path))
    shortcut.TargetPath = str(target)
    shortcut.Save()


def exercise(compiler, base):
    fixture_id = uuid4().hex
    key = "Software\\TriPetFixture\\" + fixture_id
    startup.RUN = key
    profile = base / "profile"
    profile.mkdir()
    data = profile / "TriPet"
    app = base / "custom path"
    setup = compile_setup(compiler, base, fixture_id)
    env = dict(os.environ, LOCALAPPDATA=str(profile), QT_QPA_PLATFORM="offscreen")
    for k in list(env):
        if k.endswith(("_KEY", "_TOKEN", "_SECRET")):
            del env[k]

    def run(exe, *options, success=True):
        proc = subprocess.run(
            [str(exe), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", *options],
            env=env, check=False, cwd=base, timeout=120, creationflags=subprocess.CREATE_NO_WINDOW
        )
        if (proc.returncode == 0) != success:
            print("new files", [p.name for p in (app / "versions").iterdir()])
            if (base / "setup.log").exists():
                for line in (base / "setup.log").read_text("utf8", errors="replace").splitlines():
                    if any(key in line for key in ("error", "exception", "prepare-install", "Exit code", "Exit Code", "启动检查")):
                        print(line.replace(str(base), "<fixture>")[:160])
            raise RuntimeError(f"Unexpected {exe.name} return code {proc.returncode}")

    def install(*args, success=True):
        run(setup, f"/DIR={app}", f"/LOG={base / 'setup.log'}", *args, success=success)

    def uninstall(*args, purge=False):
        # A successful bootstrap exit and missing unins*.exe do not guarantee
        # that Inno's temporary uninstaller has finished usPostUninstall.
        done = base / ("purge.done" if purge else "keep.done")
        assert not done.exists(), "stale uninstall marker"
        run(next(app.glob("unins*.exe")), f"/LOG={base / 'uninst.log'}", *args)
        deadline = time.monotonic() + 30
        while not done.is_file() or list(app.glob("unins*.exe")):
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Incomplete uninstall: {done.name}, marker={done.is_file()}")
            time.sleep(0.1)
        assert done.read_bytes() == b"done"
        assert not list(app.glob("versions/*/TriPet.exe"))
        assert not list((base / "menu").glob("*.lnk"))
        assert not list((base / "desktop").glob("*.lnk"))

    try:
        foreign = app / "versions/build-1/unrelated.txt"
        foreign.parent.mkdir(parents=True)
        foreign.write_bytes(b"not from TriPet")
        install("/TASKS=desktopicon,startup")
        assert foreign.read_bytes() == b"not from TriPet"
        old = app / "versions/build-2/TriPet.exe"
        assert old.is_file() and startup.read() == startup.command(old)
        desk_lnk = base / "desktop/TriPet.lnk"
        assert desk_lnk.exists() and (base / "menu/TriPet.lnk").exists()
        assert shortcut_target(desk_lnk).resolve() == old.resolve()
        assert (data / "pending-upgrade.json").is_file()
        assert not (data / "tripet.sqlite3").exists()
        print("PASS fresh install, custom directory, shortcuts, isolated startup", flush=True)
        clean = {k: env[k] for k in ("SYSTEMROOT", "WINDIR", "COMSPEC", "SYSTEMDRIVE", "OS") if k in env}
        for name in ("USERPROFILE", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP", "HOME"):
            clean[name] = str(profile)
        clean.update(TRIPET_CHECK_SETUP="skip", QT_QPA_PLATFORM="offscreen",
                     PATH=str(Path(os.environ["SYSTEMROOT"]) / "System32"))
        first = subprocess.run([str(old), "--check"], cwd=base, timeout=70, check=False,
                               creationflags=subprocess.CREATE_NO_WINDOW, env=clean)
        assert first.returncode == 0, first.returncode
        print("PASS installed onboarding skip", flush=True)
        store = Store(data)
        store.set("probe", "retained")
        lock = data / "running.lock"
        lock.touch()
        install(success=False)
        lock.unlink()
        assert old.exists() and not (app / "versions/build-3").exists()
        print("PASS busy profile blocked", flush=True)
        store.path.rename(data / "held")
        store.path.write_bytes(b"not a database")
        install(success=False)
        assert old.exists() and startup.read() == startup.command(old)
        assert store.path.read_bytes() == b"not a database"
        (data / "held").replace(store.path)
        print("PASS failed database check retains previous build", flush=True)
        install()
        new = app / "versions/build-3/TriPet.exe"
        assert new.is_file() and old.is_file()
        assert startup.read() == startup.command(new)
        assert shortcut_target(desk_lnk).resolve() == new.resolve()
        assert Store(data).get("probe") == "retained"
        assert any((data / "backups").glob("before-*.bak"))
        assert len(list((base / "menu").glob("*.lnk"))) == 3
        print("PASS upgrade, validated snapshot, old build, startup and shortcut migration", flush=True)
        extra = old.parent / "_internal/user.txt"
        extra.write_bytes(b"custom file")
        changed = old.parent / "Recovery.txt"
        changed.write_bytes(b"user-modified")
        # Simulate a real hard crash leaving a genuine Qt QLockFile with an exited PID.
        crash = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import os, sys; from PySide6.QtCore import QLockFile; "
                    "lf = QLockFile(sys.argv[1]); lf.setStaleLockTime(0); assert lf.tryLock(0); os._exit(1)"
                ),
                str(lock),
            ],
            check=False,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        assert crash.returncode == 1 and lock.is_file()
        (data / "first-launch.lock").touch()
        install()
        third = app / "versions/build-4/TriPet.exe"
        assert third.is_file() and new.is_file() and not old.exists()
        assert not (data / "first-launch.lock").exists()
        assert startup.read() == startup.command(third)
        assert shortcut_target(desk_lnk).resolve() == third.resolve() and shortcut_target(desk_lnk).is_file()
        print("PASS stale lock unblocked, superseded build-2 pruned, shortcut refreshed, stale first-launch lock cleared", flush=True)
        assert foreign.read_bytes() == b"not from TriPet"
        assert extra.read_bytes() == b"custom file"
        assert changed.read_bytes() == b"user-modified"
        print("PASS skipped foreign build, preserved mixed and modified files", flush=True)
        # Unrelated desktop shortcut must not be overwritten when desktopicon is unchecked.
        unrelated_target = Path(os.environ["SYSTEMROOT"]) / "System32" / "notepad.exe"
        write_shortcut(desk_lnk, unrelated_target)
        install()
        assert not new.parent.exists() and third.is_file()
        assert (app / "versions/build-5/TriPet.exe").is_file()
        assert shortcut_target(desk_lnk).resolve() == unrelated_target.resolve()
        desk_lnk.unlink()
        print("PASS fully managed build reclaimed, previous build retained, unrelated shortcut preserved", flush=True)
        # Simulate rolling autostart back to the retained build.
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as fixture:
            winreg.SetValueEx(fixture, "TriPet", 0, winreg.REG_SZ, startup.command(third).lower())
        uninstall()
        assert Store(data).get("probe") == "retained" and not startup.read()
        print("PASS uninstall with data retained and rolled-back autostart cleaned", flush=True)
        install()
        assert Store(data).get("probe") == "retained"
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as fixture:
            winreg.SetValueEx(fixture, "TriPet", 0, winreg.REG_SZ, "other")
        (base / "confirm-purge").touch()
        uninstall(purge=True)
        if data.exists():
            print("Remaining fixture files:", [p.name for p in data.iterdir()])
            for line in (base / "uninst.log").read_text("utf8", errors="replace").splitlines():
                if any(k in line.lower() for k in ("cleanup", "exception", "error:", "runtime error", "linked")):
                    print(line.replace(str(base), "<fixture>")[:160])
        assert not data.exists(), "fixture profile remained"
        assert startup.read() == "other", "unrelated startup changed"
        assert foreign.read_bytes() == b"not from TriPet" and extra.read_bytes() == b"custom file"
        print("PASS reinstall, confirmed fixture purge, preserve unrelated startup", flush=True)
        # Clean install without foreign files must also reclaim empty versions/ directory on uninstall.
        clean_app = base / "clean app"
        run(setup, f"/DIR={clean_app}", f"/LOG={base / 'clean-setup.log'}")
        assert (clean_app / "versions/build-1/TriPet.exe").is_file()
        assert not desk_lnk.exists(), "desktop shortcut created without task or existing managed shortcut"
        (base / "keep.done").unlink(missing_ok=True)
        (base / "confirm-purge").unlink(missing_ok=True)
        run(next(clean_app.glob("unins*.exe")), f"/LOG={base / 'clean-uninst.log'}")
        deadline = time.monotonic() + 30
        while not (base / "keep.done").is_file() or list(clean_app.glob("unins*.exe")):
            if time.monotonic() >= deadline:
                raise TimeoutError("Incomplete clean uninstall")
            time.sleep(0.1)
        assert not (clean_app / "versions").exists(), "empty versions directory remained after clean uninstall"
        print("PASS clean install/uninstall reclaims empty versions directory and respects omitted desktop shortcut", flush=True)
    finally:
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
        except FileNotFoundError:
            pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--iscc", type=Path, required=True)
    args = parser.parse_args()
    check_payload()
    with tempfile.TemporaryDirectory(prefix="tripet-inno-") as directory:
        exercise(args.iscc.resolve(strict=True), Path(directory))

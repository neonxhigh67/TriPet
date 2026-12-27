import os
import sqlite3
import sys
from contextlib import suppress
from pathlib import Path

from PySide6.QtCore import QLockFile
from PySide6.QtGui import QPixmapCache
from PySide6.QtWidgets import QApplication, QMessageBox

from tripet import __version__
from tripet.core.controller import Controller
from tripet.storage import StorageError, Store
from tripet.system.diagnostics import Diagnostics
from tripet.system.power import PowerMonitor
from tripet.ui.style import STYLE
from tripet.ui.window import PetWindow


def _soak_duration(argv: list[str]) -> int | None:
    for arg in argv[1:]:
        if arg == "--check":
            return 15
        if arg == "--soak":
            return 7200
        if arg.startswith("--soak="):
            try:
                return max(10, int(arg.split("=", 1)[1]))
            except ValueError:
                return 7200
    return None


def main():
    if sys.platform == "win32":
        # Keep Qt from mapping the entire system fallback font collection on first show.
        # Explicit QT_QPA_PLATFORM / -platform still takes precedence.
        os.environ.setdefault("QT_QPA_PLATFORM", "windows:fontengine=gdi")
    app = QApplication(sys.argv)
    app.setApplicationName("TriPet")
    app.setApplicationVersion(__version__)
    app.setQuitOnLastWindowClosed(False)
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    QPixmapCache.setCacheLimit(2048)
    if "--preview-tasks" in sys.argv:
        from tripet.core.task_demo import preview

        # Isolate the demo before opening the user's database, lock or pollers.
        preview(Path.cwd() / "TriPet-task-preview")
        return
    folder = Path(os.environ["LOCALAPPDATA"]) / "TriPet"
    soak_seconds = _soak_duration(sys.argv)
    testing = soak_seconds is not None
    if testing:
        import tempfile
        from uuid import UUID, uuid4

        folder.mkdir(parents=True, exist_ok=True)
        run_id = UUID(os.environ.get("TRIPET_RUN_ID") or uuid4().hex).hex
        folder = Path(tempfile.mkdtemp(prefix=f"check-{run_id}-", dir=folder))
    preparing = "--prepare-install" in sys.argv
    if preparing:
        try:
            target = Path(sys.argv[-1]).resolve()
            expected = folder.resolve()
        except OSError:
            return 24
        if testing or len(sys.argv) != 3 or target != expected:
            return 24
    folder.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(folder / "running.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        return 21 if preparing else 0
    from tripet.system import recovery

    if preparing:
        try:
            recovery.prepare(folder)
            return 0
        except (OSError, ValueError, RuntimeError, sqlite3.Error):
            return 22
        finally:
            lock.unlock()
    if not testing:
        with suppress(OSError):
            if recovery.pending(folder):
                lock_file = folder / recovery.LAUNCH_LOCK
                if lock_file.exists():
                    answer = QMessageBox.question(
                        None, "TriPet · 上次启动未完成",
                        "上次升级后的启动未完成。是否继续尝试？选择“否”将打开数据目录，"
                        "可通过开始菜单的恢复指南查找旧版与备份。",
                        QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
                    )
                    if answer != QMessageBox.Yes:
                        lock.unlock()
                        os.startfile(folder)
                        return 23
                lock_file.touch()
    app.pending_installer = None
    diagnostics = Diagnostics(folder)
    diagnostics.install_hooks()
    try:
        try:
            store = Store(folder)
        except (OSError, sqlite3.Error, StorageError) as exc:
            if testing:
                raise
            message = (
                str(exc)
                if isinstance(exc, StorageError)
                else "数据打开或备份失败。请检查磁盘空间、权限及数据库占用后重试。"
            )
            QMessageBox.critical(None, "TriPet · 无法启动", message)
            return 1
        result = _session(app, store, diagnostics, testing, soak_seconds, run_id if testing else None)
        if store.retention_days and not store.on_exit:
            from tripet.storage.privacy import compact

            try:
                compact(store)
            except (StorageError, sqlite3.Error, OSError):
                pass  # Reclamation is optional. Low free space must not block shutdown.
        if store.on_exit:
            try:
                store.on_exit()
            except (OSError, sqlite3.Error, StorageError, ValueError) as exc:
                diagnostics.log_exception("storage.maintenance", exc)
                message = (
                    str(exc)
                    if isinstance(exc, StorageError)
                    else "操作未完成，请检查可用空间和文件权限，并保留原备份。"
                )
                QMessageBox.critical(None, "TriPet · 数据维护", message)
                return 1
            QMessageBox.information(None, "TriPet · 数据维护", "操作完成。请重新启动 TriPet。")
    finally:
        diagnostics.close()
        lock.unlock()
    if not result and app.pending_installer and not testing:
        from tripet.system import releases

        try:
            releases.launch(*app.pending_installer)
        except (OSError, ValueError):
            QMessageBox.critical(None, "更新未启动", "安装文件不可用或校验失败。原版本与备份已保留。")
            return 1
    return result


def _session(app, store, diagnostics, testing, soak_seconds, run_id):
    if store.recovered:
        if not testing:
            QMessageBox.warning(
                None,
                "TriPet · 已隔离损坏的数据库",
                f"原文件已保留为 {store.recovery_backup.name}。已建立空数据库，可在设置 → 系统与诊断恢复本机备份。",
            )
        diagnostics.log_event("storage", "recovered corrupt database")
    if testing:
        starcat_pack = os.environ.get("TRIPET_STARCAT_PACK")
        if os.environ.get("TRIPET_CHECK_BUNDLED") == "1":
            from tripet.pet.local_packs import BUNDLED_PACKS

            store.set_many({f"pack/{role}": ":bundled:" for role in BUNDLED_PACKS})
        elif starcat_pack and Path(starcat_pack).is_dir():
            from tripet.pet.local_packs import STARCAT

            store.set("pack/" + STARCAT, starcat_pack)
    with store.settings_session():
        return _run(app, store, diagnostics, testing, soak_seconds, run_id)


def _run(app, store, diagnostics, testing, soak_seconds, run_id):
    welcome = not testing and (store.first_run or store.get("welcome_pending", False))
    if welcome:
        store.set("welcome_pending", True)
    scenario = os.getenv("TRIPET_CHECK_SETUP") if testing and "--check" in sys.argv else None
    if scenario in ("local", "skip", "deepseek"):
        from tripet.system import credentials

        # Do not access the daily profile's optional art or Windows credentials.
        credentials.TARGET = "TriPet/Checks/" + run_id
        store.set_many({"pack/DeepSeek": str(store.folder / "absent"),
                        "music_link": False, "welcome_pending": True})
    controller = Controller(store, diagnostics=diagnostics, migrate_keys=not testing)
    win = PetWindow(controller)
    if scenario in ("local", "skip", "deepseek"):
        from tripet.core.setup_check import exercise

        return exercise(app, win, scenario)
    # Creating a top-level HWND can stall the event loop. Do it once before
    # animation starts, without showing or populating the task list.
    win.task_center.prepare_native(offscreen=testing)
    power = PowerMonitor(win, win.pause)
    app.installNativeEventFilter(power)
    if testing:
        from tripet.core.checks import soak

        soak(win, soak_seconds, run_id, power=power)
    else:
        if welcome:
            from tripet.ui.onboarding import launch_wizard

            launch_wizard(win.panel, first=True)
        win.tray.show()
        win.show()
        controller.start()
        from PySide6.QtCore import QTimer

        from tripet.system import recovery, startup

        def ready():
            if win.closing or not win.sprite.cache or store.recovered:
                return
            with suppress(OSError, ValueError):
                recovery.healthy(store.folder)
            with suppress(OSError, ValueError):
                startup.repair_moved(startup.executable())

        QTimer.singleShot(3000, ready)
    result = app.exec()
    if not testing and result == 0 and win.sprite.cache and not store.recovered:
        # Clean user exit (e.g. closing during onboarding or within 3s) is not a startup crash.
        with suppress(OSError, ValueError):
            recovery.healthy(store.folder)
    app.removeNativeEventFilter(power)
    power.close()
    controller.pool.waitForDone()
    from tripet.pet.prefetch import finish_decoding

    finish_decoding()
    return result


if __name__ == "__main__":
    sys.exit(main())

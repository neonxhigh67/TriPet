from pathlib import Path
from uuid import UUID

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication


def bounded_position(rect, areas):
    """Qt logical pixels. Mixed-DPI desktops may have gaps and negative origins."""
    valid = [area for area in areas if not area.isEmpty()]
    if not valid:
        return None
    center = rect.center()

    def priority(area):
        overlap = rect.intersected(area)
        return area.contains(center), overlap.width() * overlap.height()

    # Qt lists the primary screen first. Use it when the old screen is gone.
    area = max(valid, key=priority)
    x = max(area.left(), min(rect.x(), area.x() + area.width() - rect.width()))
    y = max(area.top(), min(rect.y(), area.y() + area.height() - rect.height()))
    return x, y


def clamp_window(window):
    position = bounded_position(
        window.geometry(), [screen.availableGeometry() for screen in QGuiApplication.screens()]
    )
    if position and position != (window.x(), window.y()):
        window.move(*position)


def _valid_uuid(sid: str) -> str | None:
    try:
        return str(UUID(str(sid)))
    except (ValueError, TypeError, AttributeError):
        return None


def _task_project(t) -> str:
    if isinstance(t, (str, Path)):
        return str(t)
    return str(getattr(t, "cwd", "") or getattr(t, "project", "") or "")


def open_thread(t):
    platform = getattr(t, "platform", "Codex")
    if platform != "Codex":
        return False
    uid = _valid_uuid(getattr(t, "sid", ""))
    if not uid:
        return False
    return QDesktopServices.openUrl(QUrl("codex://threads/" + uid))


def copy_resume(t):
    platform = getattr(t, "platform", "Codex")
    sid = str(getattr(t, "sid", "") or "")
    if platform == "Codex":
        uid = _valid_uuid(sid)
        if not uid:
            return False
        QGuiApplication.clipboard().setText("codex resume " + uid)
        return True
    if sid:
        QGuiApplication.clipboard().setText(sid)
        return True
    return False


def copy_session_id(t):
    sid = str(getattr(t, "sid", "") or "")
    if not sid:
        return False
    QGuiApplication.clipboard().setText(sid)
    return True


def open_project(t):
    folder = _task_project(t)
    if folder and Path(folder).is_dir():
        return QDesktopServices.openUrl(QUrl.fromLocalFile(folder))
    return False


def available_task_actions(t, *, check_folder=True) -> dict[str, bool]:
    platform = getattr(t, "platform", "Codex")
    sid = str(getattr(t, "sid", "") or "")
    folder = _task_project(t)
    codex_uid = _valid_uuid(sid) if platform == "Codex" else None
    return {
        "open_client": bool(codex_uid),
        "copy_resume": bool(codex_uid),
        "copy_sid": bool(sid),
        "open_project": bool(folder and (not check_folder or Path(folder).is_dir())),
        "has_project": bool(folder),
    }


def foreground_covers(hwnd):
    """Compare physical window and monitor coordinates, including mixed-DPI layouts."""
    import os

    import pywintypes
    import win32api
    import win32con
    import win32gui
    import win32process

    try:
        fg = win32gui.GetForegroundWindow()
        if (
            not fg
            or win32process.GetWindowThreadProcessId(fg)[1] == os.getpid()
            or win32gui.GetClassName(fg) in {"Progman", "WorkerW", "Shell_TrayWnd"}
            or win32gui.IsIconic(fg)
        ):
            return False
        monitor = win32api.MonitorFromWindow(hwnd, win32con.MONITOR_DEFAULTTONEAREST)
        x, y, right, bottom = win32api.GetMonitorInfo(monitor)["Monitor"]
        # Exclude maximized window borders and title bars.
        _, _, w, h = win32gui.GetClientRect(fg)
        left, top = win32gui.ClientToScreen(fg, (0, 0))
        return left <= x and top <= y and left + w >= right and top + h >= bottom
    except pywintypes.error:
        return False


def mouse_passthrough(hwnd, enabled):
    import win32con as wc
    import win32gui

    flags = win32gui.GetWindowLong(hwnd, wc.GWL_EXSTYLE)
    if enabled:
        flags |= wc.WS_EX_LAYERED | wc.WS_EX_TRANSPARENT
    else:
        flags &= ~wc.WS_EX_TRANSPARENT
    win32gui.SetWindowLong(hwnd, wc.GWL_EXSTYLE, flags)
    return bool(win32gui.GetWindowLong(hwnd, wc.GWL_EXSTYLE) & wc.WS_EX_TRANSPARENT)

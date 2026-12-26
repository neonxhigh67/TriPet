import ctypes
import time
from collections import deque
from ctypes import wintypes

from PySide6.QtCore import QAbstractNativeEventFilter, QTimer


class PowerMonitor(QAbstractNativeEventFilter):
    def __init__(self, window, callback):
        super().__init__()
        self.callback = callback
        self.hwnd = wintypes.HWND(int(window.winId()))
        self.locked = False
        self.suspended = False
        self._pending = False
        self._closed = False
        self.events = None
        self.window = window
        self.taskbar_created = ctypes.windll.user32.RegisterWindowMessageW("TaskbarCreated")
        self._shell_timer = QTimer(window, singleShot=True)
        self._shell_timer.timeout.connect(self._restore_tray)
        self._shell_attempts = 0
        self._burst = None
        ctypes.windll.wtsapi32.WTSRegisterSessionNotification(self.hwnd, 0)

    @property
    def reason(self):
        if self.suspended:
            return "suspended"
        if self.locked:
            return "locked"
        return ""

    def close(self):
        self._closed = True
        self._shell_timer.stop()
        ctypes.windll.wtsapi32.WTSUnRegisterSessionNotification(self.hwnd)

    def trace(self, origin):
        self.origin = origin
        self.events = deque(maxlen=128)

    def _emit(self):
        self._pending = False
        if self._closed:
            return
        paused = self.locked or self.suspended
        try:
            self.callback(paused, self.reason)
        except TypeError:
            self.callback(paused)

    def _restore_tray(self):
        tray = getattr(self.window, "tray", None)
        if self._closed or tray is None or self.window.closing or not tray.isVisible():
            return
        if tray.isSystemTrayAvailable():
            # Reuse the same object, menu and connections after Explorer restarts.
            tray.hide()
            tray.show()
        elif self._shell_attempts < 5:
            self._shell_attempts += 1
            self._shell_timer.start(1000)

    def _settled(self):
        burst, self._burst = self._burst, None
        if self._closed:
            return
        if burst:
            event, start, cpu = burst
            # Upper bound to the next Qt turn, not time in DWM alone.
            event["dispatch_ms"] = round(1000 * (time.perf_counter() - start), 2)
            event["thread_ms"] = round(1000 * (time.thread_time() - cpu), 2)
        manager = getattr(self.window, "multipet", None)
        if manager is not None:
            manager.schedule_relocation()

    def nativeEventFilter(self, typ, ptr):
        msg = wintypes.MSG.from_address(int(ptr))
        if msg.hWnd == self.hwnd.value:
            if self._closed:
                return False, 0
            display = msg.message in (0x007E, 0x02E0) or (msg.message == 0x001A and msg.wParam == 47)
            shell = self.taskbar_created and msg.message == self.taskbar_created
            if self.events is not None and (display or shell or msg.message in (0x02B1, 0x0218, 0x031E, 0x001E)):
                # Do not record native handles, user/session IDs or pointer arguments.
                self.events.append({
                    "at_s": round(time.perf_counter() - self.origin, 3),
                    "message": msg.message,
                    "state": msg.wParam if msg.message in (0x02B1, 0x0218) else None,
                })
            if shell:
                self._shell_attempts = 0
                self._shell_timer.start(500)
            if display and self._burst is None:
                self._burst = (self.events[-1], time.perf_counter(), time.thread_time()) if self.events else ()
                QTimer.singleShot(0, self._settled)
            previous = self.reason
            if msg.message == 0x02B1 and msg.wParam in (7, 8):
                self.locked = msg.wParam == 7
            elif msg.message == 0x0218 and msg.wParam in (4, 7, 18):
                self.suspended = msg.wParam == 4
            else:
                return False, 0
            if not self._pending and previous != self.reason:
                self._pending = True
                QTimer.singleShot(0, self._emit)
        return False, 0

"""Lightweight Windows SMTC (System Media Transport Controls) reader via pure ctypes WinRT."""

import ctypes
import sys
import time
import uuid
from ctypes import wintypes
from dataclasses import dataclass

PLAYING_STATUS = 4  # GlobalSystemMediaTransportControlsSessionPlaybackStatus.Playing


@dataclass(frozen=True)
class NowPlaying:
    playing: bool = False
    title: str = ""
    artist: str = ""
    app: str = ""

    @property
    def label(self):
        if not self.playing:
            return ""
        if self.title and self.artist:
            return f"{self.title} - {self.artist}"
        return self.title or self.artist or "音乐播放中"


if sys.platform == "win32":
    _combase = ctypes.WinDLL("combase.dll")

    class _GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    def _guid(text):
        return _GUID.from_buffer_copy(uuid.UUID(text).bytes_le)

    _IID_IASYNC_INFO = _guid("00000036-0000-0000-C000-000000000046")
    _IID_SMTC_STATICS = _guid("2050C4EE-11A0-57DE-AED7-C97C70338245")

    _combase.RoInitialize.argtypes = [ctypes.c_int]
    _combase.RoInitialize.restype = ctypes.c_long
    _combase.WindowsCreateString.argtypes = [
        wintypes.LPCWSTR,
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    _combase.WindowsCreateString.restype = ctypes.c_long
    _combase.WindowsDeleteString.argtypes = [ctypes.c_void_p]
    _combase.WindowsDeleteString.restype = ctypes.c_long
    _combase.WindowsGetStringRawBuffer.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.UINT),
    ]
    _combase.WindowsGetStringRawBuffer.restype = wintypes.LPCWSTR
    _combase.RoGetActivationFactory.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    _combase.RoGetActivationFactory.restype = ctypes.c_long

    def _vcall(ptr, slot, restype, *argtypes):
        vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtbl[slot])

    def _release(ptr):
        if ptr and ptr.value:
            _vcall(ptr, 2, wintypes.ULONG)(ptr)

    def _hstr_to_py(h):
        if not h or not h.value:
            return ""
        length = wintypes.UINT(0)
        buf = _combase.WindowsGetStringRawBuffer(h, ctypes.byref(length))
        text = buf or ""
        _combase.WindowsDeleteString(h)
        return text

    def _await_op(op_ptr, timeout=0.6):
        if not op_ptr or not op_ptr.value:
            return None
        ai = ctypes.c_void_p()
        hr = _vcall(
            op_ptr, 0, ctypes.c_long, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)
        )(op_ptr, ctypes.byref(_IID_IASYNC_INFO), ctypes.byref(ai))
        if hr < 0 or not ai.value:
            return None
        try:
            status = ctypes.c_int(0)
            deadline = time.monotonic() + timeout
            get_status = _vcall(ai, 7, ctypes.c_long, ctypes.POINTER(ctypes.c_int))
            while time.monotonic() < deadline:
                hr = get_status(ai, ctypes.byref(status))
                if hr < 0 or status.value != 0:
                    break
                time.sleep(0.004)
            if status.value != 1:
                return None
            res = ctypes.c_void_p()
            hr = _vcall(op_ptr, 8, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(
                op_ptr, ctypes.byref(res)
            )
            return res if hr >= 0 and res.value else None
        finally:
            _release(ai)

    def _session_playing(sess):
        pinfo = ctypes.c_void_p()
        hr = _vcall(sess, 9, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(
            sess, ctypes.byref(pinfo)
        )
        if hr < 0 or not pinfo.value:
            return False
        try:
            pstatus = ctypes.c_int(-1)
            hr = _vcall(pinfo, 7, ctypes.c_long, ctypes.POINTER(ctypes.c_int))(
                pinfo, ctypes.byref(pstatus)
            )
            return hr >= 0 and pstatus.value == PLAYING_STATUS
        finally:
            _release(pinfo)

    def _read_session(sess):
        happ = ctypes.c_void_p()
        _vcall(sess, 6, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(sess, ctypes.byref(happ))
        app = _hstr_to_py(happ)
        title = artist = ""
        pop = ctypes.c_void_p()
        hr = _vcall(sess, 7, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(sess, ctypes.byref(pop))
        if hr >= 0 and pop.value:
            try:
                props = _await_op(pop, timeout=0.4)
                if props and props.value:
                    try:
                        ht = ctypes.c_void_p()
                        ha = ctypes.c_void_p()
                        _vcall(props, 6, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(
                            props, ctypes.byref(ht)
                        )
                        _vcall(props, 9, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(
                            props, ctypes.byref(ha)
                        )
                        title = _hstr_to_py(ht).strip()
                        artist = _hstr_to_py(ha).strip()
                    finally:
                        _release(props)
            finally:
                _release(pop)
        return NowPlaying(True, title, artist, app)


def current_media():
    """Return active playing Windows SMTC session, or NowPlaying(False) if idle/unavailable."""
    if sys.platform != "win32":
        return NowPlaying()
    initialized = _combase.RoInitialize(1) >= 0
    try:
        cls = "Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager"
        hcls = ctypes.c_void_p()
        if _combase.WindowsCreateString(cls, len(cls), ctypes.byref(hcls)) < 0:
            return NowPlaying()
        factory = ctypes.c_void_p()
        try:
            hr = _combase.RoGetActivationFactory(
                hcls, ctypes.byref(_IID_SMTC_STATICS), ctypes.byref(factory)
            )
        finally:
            _combase.WindowsDeleteString(hcls)
        if hr < 0 or not factory.value:
            return NowPlaying()
        op = ctypes.c_void_p()
        try:
            hr = _vcall(factory, 6, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(
                factory, ctypes.byref(op)
            )
        finally:
            _release(factory)
        if hr < 0 or not op.value:
            return NowPlaying()
        try:
            mgr = _await_op(op, timeout=0.6)
        finally:
            _release(op)
        if not mgr or not mgr.value:
            return NowPlaying()
        try:
            # First check current session (fast path)
            cur = ctypes.c_void_p()
            if (
                _vcall(mgr, 6, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(
                    mgr, ctypes.byref(cur)
                )
                >= 0
                and cur.value
            ):
                try:
                    if _session_playing(cur):
                        return _read_session(cur)
                finally:
                    _release(cur)
            # Fall back to scanning all sessions in case another app is actively playing
            vec = ctypes.c_void_p()
            if (
                _vcall(mgr, 7, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(
                    mgr, ctypes.byref(vec)
                )
                >= 0
                and vec.value
            ):
                try:
                    size = wintypes.UINT(0)
                    if (
                        _vcall(vec, 7, ctypes.c_long, ctypes.POINTER(wintypes.UINT))(
                            vec, ctypes.byref(size)
                        )
                        >= 0
                    ):
                        for i in range(min(size.value, 16)):
                            item = ctypes.c_void_p()
                            if (
                                _vcall(
                                    vec,
                                    6,
                                    ctypes.c_long,
                                    wintypes.UINT,
                                    ctypes.POINTER(ctypes.c_void_p),
                                )(vec, i, ctypes.byref(item))
                                >= 0
                                and item.value
                            ):
                                try:
                                    if _session_playing(item):
                                        return _read_session(item)
                                finally:
                                    _release(item)
                finally:
                    _release(vec)
        finally:
            _release(mgr)
    except OSError:
        return NowPlaying()
    finally:
        if initialized:
            _combase.RoUninitialize()
    return NowPlaying()

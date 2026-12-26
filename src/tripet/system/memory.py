"""Release unused Windows heap segments after closing resource-heavy views."""

import ctypes
import sys


def compact_heaps():
    if sys.platform != "win32":
        return False
    # HEAP_OPTIMIZE_RESOURCES_INFORMATION {Version, Flags}, HeapOptimizeResources.
    info = (ctypes.c_ulong * 2)(1, 0)
    try:
        return bool(
            ctypes.windll.kernel32.HeapSetInformation(None, 3, ctypes.byref(info), ctypes.sizeof(info))
        )
    except (AttributeError, OSError):
        return False


def release_working_set():
    """Allow eviction once after the UI settles. Live pages fault back on demand."""
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.kernel32.K32EmptyWorkingSet(ctypes.c_void_p(-1)))
    except (AttributeError, OSError):
        return False

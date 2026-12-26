"""Per-user opt-in. Never take over a live portable copy without confirmation."""

import os
import re
import sys
import winreg
from pathlib import Path

RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
NAME = "TriPet"
AUTOSTART_RE = re.compile(r'"([^"]+\\TriPet\.exe)" --autostart', re.IGNORECASE)


def executable():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve()
    return None


def command(exe):
    return f'"{exe}" --autostart'


def same_command(a, b):
    """Compare two Windows Run values case-insensitively with normalized executable paths."""
    if not isinstance(a, str) or not isinstance(b, str) or not a or not b:
        return False
    ma = AUTOSTART_RE.fullmatch(a.strip())
    mb = AUTOSTART_RE.fullmatch(b.strip())
    if ma and mb:
        return os.path.normcase(os.path.normpath(ma[1])) == os.path.normcase(os.path.normpath(mb[1]))
    return a.strip().casefold() == b.strip().casefold()


def read():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN) as key:
            value, kind = winreg.QueryValueEx(key, NAME)
    except FileNotFoundError:
        return ""
    return value if kind == winreg.REG_SZ and value else "<unknown>"


def configure(exe, enabled, previous):
    if not exe or exe.name.lower() != "tripet.exe" or not exe.is_file():
        raise ValueError("请从已安装或解压的 TriPet.exe 设置自启。")
    value = command(exe)
    if enabled and len(value) >= 260:
        raise ValueError("路径过长，请移至较短的目录后重试。")
    if read() != previous or (not enabled and not same_command(previous, value)):
        raise ValueError("自启项已变化，请重新打开设置。")
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, value)
        else:
            winreg.DeleteValue(key, NAME)


def repair_moved(exe):
    if not exe:
        return
    previous = read()
    match = AUTOSTART_RE.fullmatch(previous)
    if not match or same_command(previous, command(exe)):
        return
    old = Path(match[1])
    if not old.is_absolute() or str(old).startswith("\\\\"):
        return
    try:
        old.stat()
    except FileNotFoundError:
        configure(exe, True, previous)

"""On-demand checks. Only the local dialog may see paths or raw CLI output."""

import ctypes
import os
import re
import shutil
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pywintypes
from PySide6.QtGui import QImageReader

from tripet.pet.character import BUILTINS
from tripet.system import credentials, process_runner
from tripet.system.diagnostics import working_set_mib

TOOLS = {"Codex": "codex", "Antigravity": "agy"}
PLATFORMS = (*TOOLS, "DeepSeek")


def discover(store):
    found = {}
    for name, tool in TOOLS.items():
        try:
            argv = process_runner.resolve(tool)
            path = Path(argv[-1])
            found[name] = (argv, str(path), bool(shutil.which(tool) or shutil.which(tool + ".cmd")))
        except (OSError, ValueError, KeyError):
            found[name] = ([], "", False)
    try:
        key = bool(credentials.api_key(store))
    except (pywintypes.error, OSError, ValueError):
        key = False
    return found, key


def check_cli(tool, argv):
    if not argv:
        return "missing"
    try:
        raw = process_runner.run([*argv, "--version"], timeout=5)
    except (OSError, ValueError):
        return "unreadable"
    match = re.search(rb"(?<!\d)(\d{1,4})\.(\d{1,4})\.(\d{1,4})(?!\d)", raw[:4096])
    if not match:
        return "unreadable"
    return match.group().decode("ascii")


def check_database(path, expected):
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            ok = db.execute("PRAGMA quick_check(1)").fetchone() == ("ok",)
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return version, ok and version == expected and {"kv", "tasks", "dialogue"} <= tables
    except (sqlite3.Error, OSError):
        return 0, False


def inspect_assets(packs):
    missing = 0
    count = 0
    for path in BUILTINS.values():
        missing += int(not QImageReader(str(path)).canRead())
    for pack in packs:
        for clip in pack.clips.values():
            count += 1
            try:
                # Enumerate a sequence once, never decode a whole clip just for diagnostics.
                if clip.count:
                    entries = {item.name for item in clip.path.iterdir() if item.is_file()}
                    missing += sum(clip.file(i).name not in entries for i in range(clip.count))
                else:
                    missing += int(not QImageReader(str(clip.path)).canRead())
                for path in (clip.enter, clip.leave):
                    if path and not QImageReader(str(path)).canRead():
                        missing += 1
            except OSError:
                missing += 1
    return count, missing


def local_checks(store, packs):
    start, cpu = time.monotonic(), time.process_time()
    found, key = discover(store)
    tools = {}
    for name, (argv, path, on_path) in found.items():
        version = check_cli(TOOLS[name], argv)
        tools[name] = {"version": version, "on_path": on_path}
    schema, healthy = check_database(store.path, store.schema_version)
    count, missing = inspect_assets(packs)
    time.sleep(max(0, 0.75 - (time.monotonic() - start)))
    elapsed = time.monotonic() - start
    pct = 100 * (time.process_time() - cpu) / elapsed / (os.cpu_count() or 1)
    handles = ctypes.c_ulong()
    kernel = ctypes.windll.kernel32
    kernel.GetProcessHandleCount(ctypes.c_void_p(-1), ctypes.byref(handles))
    safe = {
        "tools": tools,
        "credential_present": key,
        "schema": schema,
        "quick_check": healthy,
        "clips": count,
        "unreadable_assets": missing,
        "cpu_pct": round(pct, 3),
        "sample_s": round(elapsed, 2),
        "handles": handles.value,
        "rss_mib": round(working_set_mib()[0], 2),
    }
    return safe, {name: item[1] for name, item in found.items()}

"""Measure one portable run, without replacing previous measurements."""

import argparse
import ctypes
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import psutil

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "src"))
from tripet import __version__

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
SLEEP_GAP_SECONDS = 30.0
TIMEOUT_GRACE_SECONDS = 120.0


@contextmanager
def keep_system_awake(enabled: bool):
    if not enabled or sys.platform != "win32":
        yield
        return
    k32 = ctypes.windll.kernel32
    k32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
    try:
        yield
    finally:
        k32.SetThreadExecutionState(ES_CONTINUOUS)


class SleepAwareClock:
    """Exclude OS suspend jumps from soak deadlines and grant post-wake exit grace."""

    def __init__(self, start: float, grace: float = TIMEOUT_GRACE_SECONDS):
        self.start = start
        self.last = start
        self.sleep_offset = 0.0
        self.grace_until = 0.0
        self.grace = grace

    def tick(self, now: float) -> float:
        step = now - self.last
        self.last = now
        if step > SLEEP_GAP_SECONDS:
            self.sleep_offset += max(0.0, step - 2.0)
            self.grace_until = max(self.grace_until, now + self.grace)
            return step
        return 0.0

    def awake(self, now: float) -> float:
        return max(0.0, (now - self.start) - self.sleep_offset)

    def timed_out(self, now: float, duration: float) -> bool:
        return self.awake(now) > duration + self.grace and now > self.grace_until


def _diagnostics_finished(run_id: str) -> bool:
    qa = Path(os.environ.get("LOCALAPPDATA", "")) / "TriPet"
    for path in qa.glob(f"check-{run_id}-*/diagnostics.jsonl"):
        try:
            with path.open("rb") as f:
                f.seek(0, os.SEEK_END)
                size = f.tell()
                f.seek(max(0, size - 4096))
                tail = f.read().decode("utf8", errors="ignore")
            for line in reversed(tail.splitlines()):
                if line.strip():
                    return bool(json.loads(line).get("finished"))
        except (OSError, ValueError):
            return False
    return False


def main():
    parser = argparse.ArgumentParser()
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--check", action="store_true")
    modes.add_argument("--soak", type=int, nargs="?", const=7200, default=7200)
    parser.add_argument("--working-150", action="store_true", help="Hold Codex work with triple HD pets at 150%")
    parser.add_argument("--versioned", action="store_true", help="Use the build in dist/TriPet-vX.Y.Z")
    parser.add_argument("--tag", default="", help="Select a versioned candidate, e.g. rc4")
    parser.add_argument(
        "--prevent-sleep",
        action="store_true",
        help="Request Windows to stay awake (display may still sleep) during this run",
    )
    packs = parser.add_mutually_exclusive_group()
    packs.add_argument("--bundled-packs", action="store_true", help="Require all three packaged animations")
    packs.add_argument(
        "--starcat-pack",
        type=Path,
        default=None,
        help="Optional local Gemini/StarCat animation pack folder for isolated soak tests",
    )
    parser.add_argument(
        "--idle-rotation", help="Comma-separated Gemini clip IDs for continuous idle playback"
    )
    parser.add_argument(
        "--multipet",
        choices=("single", "dual", "triple"),
        default="single",
        help="Multi-pet mode for real online soak/preflight runs (default: single)",
    )
    parser.add_argument(
        "--no-fullscreen-yield",
        action="store_true",
        help="Disable foreground fullscreen detection only for the isolated test profile",
    )
    args = parser.parse_args()
    rotation = []
    if args.idle_rotation is not None:
        rotation = [key.strip() for key in args.idle_rotation.split(",")]
        if len(set(rotation)) < 2 or len(rotation) != len(set(rotation)) or not all(rotation):
            parser.error("Specify two or more distinct, non-empty rotation keys")
    if args.bundled_packs and not args.working_150:
        parser.error("--bundled-packs requires --working-150 for verified three-pet playback")
    if args.working_150 and (args.multipet != "triple" or rotation
                             or not (args.starcat_pack or args.bundled_packs)):
        parser.error("--working-150 needs triple pets, --bundled-packs or --starcat-pack and no idle rotation")
    duration = 15 if args.check else args.soak
    if duration < 10:
        parser.error("Duration must be at least 10 seconds")
    mode = "--check" if args.check else f"--soak={duration}"
    dist = root / "dist"
    if args.tag and not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", args.tag):
        parser.error("Invalid build tag")
    if args.tag:
        args.versioned = True
    stem = f"TriPet-v{__version__}" + (f"-{args.tag}" if args.tag else "")
    versioned = dist / stem
    archive = dist / f"{stem}-Windows-x64.zip"
    exe = (versioned if args.versioned else dist) / "TriPet" / "TriPet.exe"
    if not args.versioned and archive.is_file() and (versioned / "TriPet" / "TriPet.exe").is_file():
        with zipfile.ZipFile(archive) as z, z.open("TriPet/TriPet.exe") as member:
            expected = hashlib.file_digest(member, "sha256").hexdigest()
        if not exe.exists() or hashlib.sha256(exe.read_bytes()).hexdigest() != expected:
            exe = versioned / "TriPet" / "TriPet.exe"
    with exe.open("rb") as binary:
        digest = hashlib.file_digest(binary, "sha256").hexdigest()
    run_id = uuid4().hex
    out = root / ".local" / "runs" / run_id
    out.mkdir(parents=True)
    print(f"run_id={run_id}  {exe}", flush=True)
    env = {**os.environ, "TRIPET_RUN_ID": run_id}
    env["TRIPET_IDLE_ROTATION"] = json.dumps(rotation)
    env["TRIPET_CHECK_WORKING_150"] = "1" if args.working_150 else "0"
    if args.working_150:
        env["QT_SCALE_FACTOR"] = "1"
        env["QT_SCREEN_SCALE_FACTORS"] = ";".join(["1.5"] * 16)
        env["QT_QPA_PLATFORM"] = "windows:fontengine=gdi"
    env["TRIPET_MULTIPET_MODE"] = args.multipet
    env["TRIPET_CHECK_NO_FULLSCREEN"] = "1" if args.no_fullscreen_yield else "0"
    env["TRIPET_CHECK_BUNDLED"] = "1" if args.bundled_packs else "0"
    env.pop("TRIPET_STARCAT_PACK", None)
    starcat_mode = "bundled"
    if args.starcat_pack is not None:
        pack_dir = args.starcat_pack.expanduser().resolve()
        if not pack_dir.is_dir():
            parser.error(f"StarCat pack directory not found: {pack_dir}")
        env["TRIPET_STARCAT_PACK"] = str(pack_dir)
        starcat_mode = "local"
    with keep_system_awake(args.prevent_sleep), (out / "samples.jsonl").open("x", encoding="utf8") as f:
        app = subprocess.Popen(
            [str(exe), mode],
            creationflags=subprocess.CREATE_NO_WINDOW,
            env=env,
        )
        start = time.monotonic()
        clock = SleepAwareClock(start)
        finished_grace = 0.0
        proc = psutil.Process(app.pid)
        proc.cpu_percent()

        def log(**fields):
            print(
                json.dumps(dict(elapsed=round(time.monotonic() - start, 2), **fields)),
                file=f,
                flush=True,
            )

        log(
            run_id=run_id,
            version=__version__,
            mode=mode,
            target_duration=duration,
            working_150=args.working_150,
            bundled_packs=args.bundled_packs,
            pid=proc.pid,
            cores=psutil.cpu_count(),
            binary=digest,
            tag=args.tag,
            starcat_pack=starcat_mode,
            rotation=rotation,
            multipet=args.multipet,
            fullscreen_yield=not args.no_fullscreen_yield,
        )
        while app.poll() is None:
            now = time.monotonic()
            gap = clock.tick(now)
            if gap:
                log(sleep_gap=round(gap, 2))
            if clock.timed_out(now, duration):
                if _diagnostics_finished(run_id) and not finished_grace:
                    finished_grace = now + 30.0
                if not finished_grace or now > finished_grace:
                    # Terminate only the isolated test instance started above.
                    app.kill()
                    log(exit_code=app.wait(), run_id=run_id, timeout=True)
                    raise SystemExit("Test instance did not exit within two minutes of its deadline.")
            try:
                cpu = proc.cpu_percent(interval=2)
                if app.poll() is not None:
                    break
                children = []
                child_rss = 0
                for ch in proc.children(recursive=True):
                    try:
                        name = ch.name()
                        child_rss += ch.memory_info().rss
                        children.append(name)
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        continue
                mem = proc.memory_info()
                log(
                    cpu=round(cpu, 3),
                    rss=round(mem.rss / 1048576, 2),
                    peak_rss=round(mem.peak_wset / 1048576, 2),
                    private_mib=round(mem.private / 1048576, 2),
                    handles=proc.num_handles(),
                    threads=proc.num_threads(),
                    children=children,
                    children_rss=round(child_rss / 1048576, 2),
                )
            except psutil.NoSuchProcess:
                continue
        end_fields = {"exit_code": app.wait(), "run_id": run_id}
        if clock.sleep_offset > 0:
            end_fields["awake_elapsed"] = round(clock.awake(time.monotonic()), 2)
        log(**end_fields)
    qa = Path(os.environ["LOCALAPPDATA"]) / "TriPet"
    files = list(qa.glob(f"check-{run_id}-*/diagnostics.jsonl"))
    if len(files) != 1:
        raise SystemExit("Missing run diagnostics. Check the selected executable version.")
    with files[0].open(encoding="utf8") as stream:
        header = json.loads(stream.readline())
    if (
        header.get("run_id") != run_id
        or header.get("pid") != app.pid
        or header.get("version") != __version__
    ):
        raise SystemExit("The running build does not match this monitor.")
    shutil.copyfile(files[0], out / "diagnostics.jsonl")
    print(out)
    return app.returncode


if __name__ == "__main__":
    sys.exit(main())

"""Run one isolated packaged Windows workload. Publish aggregate measurements only."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from itertools import pairwise
from pathlib import Path
from statistics import mean
from zipfile import ZipFile

if __package__:
    from .audit_release import audit_zip
    from .report import __version__, load_run, metrics, root, verify_archive
else:
    from audit_release import audit_zip
    from report import __version__, load_run, metrics, root, verify_archive


def resource_checks(cpu, rss, peak):
    return {"cpu_le_0_15": cpu <= .15, "rss_le_100": rss <= 100, "sample_peak_le_150": peak <= 150}


def enforce(summary, mode):
    if (summary["version"] != __version__ or summary["mode"] != mode
            or summary["target_s"] != 7200 or not summary["measured_s"] >= 7200
            or summary["issues"] or summary["errors"] or summary["pauses"]):
        raise ValueError("Missing or invalid two-hour measurement")
    # Use the full-precision decision as well as the published values near a rounding boundary.
    checks = resource_checks(summary["cpu_pct"], summary["rss_mib"], summary["sample_peak_mib"])
    failures = [k for k, ok in checks.items() if not ok or summary["resource_checks"].get(k) is not True]
    if failures:
        raise ValueError("Resource gate failed: " + ", ".join(failures))


def measure(mode, seconds, binary):
    triple = mode == "triple"
    # Allow single mode to finish startup exercises before timing two full idle hours.
    duration = seconds if triple else seconds + 30
    args = [sys.executable, "scripts/monitor.py", "--versioned", f"--soak={duration}",
            "--multipet", mode, "--no-fullscreen-yield"]
    if triple:
        args.extend(["--working-150", "--bundled-packs"])
    with tempfile.TemporaryDirectory(prefix="tripet-ci-") as folder:
        env = {k: os.environ[k] for k in (
            "SYSTEMROOT", "WINDIR", "COMSPEC", "SYSTEMDRIVE", "NUMBER_OF_PROCESSORS",
            "PROCESSOR_ARCHITECTURE", "OS", "USERNAME",
        ) if k in os.environ}
        for name in ("LOCALAPPDATA", "APPDATA", "USERPROFILE", "TEMP", "TMP", "HOME"):
            env[name] = folder
        env.update(PATH=str(Path(env["SYSTEMROOT"]) / "System32"), PYTHONUTF8="1",
                   CODEX_HOME=str(Path(folder) / ".codex"), TRIPET_CHECK_CENTER="0")
        print(f"Starting {mode} {__version__}, target {seconds}s, no live accounts", flush=True)
        result = subprocess.run(args, env=env, cwd=root, text=True, encoding="utf8",
                                stdout=subprocess.PIPE, check=True)
    match = re.search(r"^run_id=([0-9a-f]{32})\s", result.stdout, re.MULTILINE)
    if not match:
        raise ValueError("Missing run ID")
    m, d = load_run(root / ".local/runs" / match[1], duration)
    if (m[0]["binary"] != binary or m[0]["version"] != __version__ or m[0]["multipet"] != mode
            or m[0]["bundled_packs"] != triple or m[0]["working_150"] != triple):
        raise ValueError("Workload or binary mismatch")
    return m, d


def summarize(mode, seconds, m, d):
    info = metrics(m, d)
    beats, steady = info["beats"], info["steady"]
    ready = next(r for r in d if "local_clips" in r)
    start = ready["elapsed"]
    timed = [b for b in beats if b["elapsed"] >= start]
    elapsed = timed[-1]["working_s"] if mode == "triple" else timed[-1]["elapsed"] - start
    issues = []
    # A 10-second Qt timer can drift. Check actual coverage and missed beats.
    times = [start, *(b["elapsed"] for b in timed)]
    longest = max(b - a for a, b in pairwise(times))
    if elapsed < seconds or longest > 15:
        issues.append("incomplete duration or heartbeat gap over 15s")
    if not all(d[0]["codecs"].values()) or any(r.get("starcat_failed") for r in d):
        issues.append("decoder or playback errors")
    if ready["local_clips"] != dict.fromkeys(("GPT", "Gemini", "DeepSeek"), 24):
        issues.append("unexpected animation inventory")
    if d[-1]["error_events"] or d[-1]["pause_events"] or any(
        not b["animation"] or b["pause_reason"] for b in timed
    ) or any(b["paint"] <= a["paint"] for a, b in pairwise(timed)):
        issues.append("exception, pause or stalled paint")
    if any(b["connected"] or b["active"] != (["Codex"] if mode == "triple" else [])
           or b["pet_count"] != (3 if mode == "triple" else 1) for b in timed):
        issues.append("unexpected account, activity or pet count")
    if any(s["children"] for s in info["samples"]):
        issues.append("unexpected child process in offline profile")
    if mode == "single":
        gaps = d[-1]["paint_gaps"].get("primary", {})
        frames = [r.get("autonomous_frames") for r in timed]
        if (not gaps.get("intervals") or not gaps.get("mode_seconds")
                or any(n is None or n <= 0 for n in frames)
                or any(b <= a for a, b in pairwise(frames))):
            issues.append("missing autonomous frame progression")
    if not steady:
        raise ValueError("No steady-state samples")
    series = []
    for minute in sorted({int(r["elapsed"] // 60) for r in steady}):
        block = [r for r in steady if int(r["elapsed"] // 60) == minute]
        series.append({"minute": minute, "samples": len(block),
                       "cpu_pct": round(mean(r["cpu"] for r in block) / m[0]["cores"], 5),
                       **{k: round(mean(r[k] for r in block), 3) for k in ("rss", "private_mib", "handles")}})
    return {
        "version": __version__, "run": m[0]["run_id"], "mode": mode, "target_s": seconds,
        "measured_s": round(elapsed, 3), "heartbeats": len(timed), "cores": m[0]["cores"],
        "cpu_pct": round(info["cpu"], 5), "rss_mib": round(info["memory"], 2),
        "sample_peak_mib": info["sampled"], "system_peak_mib": info["peak"],
        "errors": d[-1]["error_events"], "pauses": d[-1]["pause_events"],
        "longest_beat_gap_s": round(longest, 3),
        "mode_seconds": d[-1]["paint_gaps"].get("primary", {}).get("mode_seconds", {}),
        "paint_gaps": {role: {k: g[k] for k in ("intervals", "p95_ms", "max_ms", "over_499_ms")}
                       for role, g in d[-1]["paint_gaps"].items()},
        "resource_checks": {**resource_checks(info["cpu"], info["memory"], info["sampled"]),
                            "system_peak_le_150": info["peak"] <= 150},
        "issues": issues, "minutes": series,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("single", "triple"))
    parser.add_argument("--seconds", type=int, default=7200)
    parser.add_argument("--check-resources", action="store_true")
    args = parser.parse_args()
    if args.check_resources:
        path = root / "dist" / f"cloud-{args.mode}-7200.json"
        enforce(json.loads(path.read_text(encoding="utf8")), args.mode)
        print("PASS two-hour CPU, working set and sampled peak")
        return
    if not 30 <= args.seconds <= 7200:
        parser.error("Use 30 to 7200 seconds")
    stem = f"TriPet-v{__version__}"
    archive = root / "dist" / (stem + "-Windows-x64.zip")
    expected = archive.with_suffix(".sha256").read_text().split()[0]
    with archive.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != expected:
            raise ValueError("Archive checksum mismatch")
    audit_zip(archive)
    target = root / "dist" / stem
    with ZipFile(archive) as z:
        if not target.exists():
            z.extractall(target)
        for name in z.namelist():
            if (target / name).read_bytes() != z.read(name):
                raise ValueError("Unpacked file mismatch")
    exe = target / "TriPet/TriPet.exe"
    binary = hashlib.sha256(exe.read_bytes()).hexdigest()
    m, d = measure(args.mode, args.seconds, binary)
    summary = summarize(args.mode, args.seconds, m, d)
    if verify_archive(archive, binary) != expected:
        raise ValueError("Archive changed during soak")
    summary.update(archive_sha256=expected, exe_sha256=binary)
    out = root / "dist" / f"cloud-{args.mode}-{args.seconds}.json"
    out.write_text(json.dumps(summary, indent=2), encoding="utf8")
    print(json.dumps({k: v for k, v in summary.items() if k != "minutes"}), flush=True)
    if summary["issues"]:
        raise SystemExit("Workload validation failed")


if __name__ == "__main__":
    main()

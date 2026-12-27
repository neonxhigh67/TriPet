"""Verify a run's identity before building its local, aggregate-only acceptance report."""

import argparse
import hashlib
import itertools
import json
import re
import sys
import zipfile
from collections import Counter
from pathlib import Path
from statistics import mean

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "src"))

from tripet import __version__
from tripet.system.diagnostics import PAUSE_LABELS

PROVIDERS = ("Codex", "Antigravity", "DeepSeek")


def load_rows(path):
    rows = [json.loads(s) for s in path.read_text(encoding="utf8").splitlines() if s.strip()]
    if len(rows) < 3 or any(a["elapsed"] > b["elapsed"] for a, b in itertools.pairwise(rows)):
        raise ValueError("Incomplete or unordered measurements")
    return rows


def load_run(folder, minimum):
    m = load_rows(folder / "samples.jsonl")
    d = load_rows(folder / "diagnostics.jsonl")
    run_id = folder.name
    if not re.fullmatch("[0-9a-f]{32}", run_id) or any(
        r.get("run_id") != run_id for r in (m[0], d[0], m[-1], d[-1])
    ):
        raise ValueError("Run ID mismatch")
    if any(m[0][k] != d[0][k] for k in ("pid", "version", "target_duration")):
        raise ValueError("Mismatched build, PID or target duration")
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:(?:b|rc)\d+)?", d[0]["version"], re.ASCII):
        raise ValueError("Invalid measured version")
    if (
        m[-1].get("exit_code") != 0
        or not d[-1].get("finished")
        or min(
            m[-1].get("awake_elapsed", m[-1]["elapsed"]),
            d[-1].get("awake_elapsed", d[-1]["elapsed"]),
            m[-1]["elapsed"],
            d[-1]["elapsed"],
        )
        < max(minimum, d[0]["target_duration"])
    ):
        raise ValueError("Test did not finish normally or is too short")
    rotation = m[0].get("rotation", [])
    if rotation != d[0].get("rotation", []):
        raise ValueError("Rotation list mismatch")
    if rotation:
        validate_rotation(d, rotation, max(minimum, d[0]["target_duration"]))
    multipet = m[0].get("multipet", "single")
    if multipet != d[0].get("multipet", "single"):
        raise ValueError("Multipet mode mismatch")
    validate_fullscreen(m[0], d)
    validate_workload(m[0], d)
    return m, d


def validate_workload(header, diagnostics):
    enabled = header.get("working_150", False)
    if enabled != diagnostics[0].get("working_150", False):
        raise ValueError("Working replay flag mismatch")
    bundled = header.get("bundled_packs", False)
    if bundled != diagnostics[0].get("bundled_packs", False) or (bundled and not enabled):
        raise ValueError("Bundled playback mode mismatch")
    if not enabled:
        return
    expected_clips = [24, 24, 24] if bundled else [25, 48, 106]
    expected_packs = {role: [role, "bundled", "2.0.0", 24, 0] for role in ("GPT", "Gemini", "DeepSeek")}
    if bundled and any(row.get("starcat_failed") for row in diagnostics):
        raise ValueError("Bundled animation playback failed")
    beats = [row for row in diagnostics if row.get("heartbeat") and "working_s" in row]
    if not beats or beats[-1]["working_s"] < header["target_duration"]:
        raise ValueError("Incomplete working replay duration")
    previous = [0, 0, 0]
    for row in beats:
        paints = row.get("paint_counts", [])
        if not (
            row.get("replay_working")
            and "Codex" in row["active"]
            and row.get("targets_match")
            and row.get("dprs") == [1.5, 1.5, 1.5]
            and sorted(row.get("clip_counts", [])) == expected_clips
            and (not bundled or row.get("packs") == expected_packs)
            and row.get("animation")
            and not row.get("pause_reason")
            and multipet_beat_ok(row, "triple")
            and len(paints) == 3
            and all(a > b for a, b in zip(paints, previous, strict=True))
        ):
            raise ValueError(f"Missing triple 150% working replay at {row['elapsed']}s")
        previous = paints
    gaps = diagnostics[-1].get("paint_gaps", {})
    if len(gaps) != 3 or any(
        g.get("bad_scale") != 0 or g.get("bad_work") != 0 for g in gaps.values()
    ):
        raise ValueError("Replay changed DPI or primary work animation")


def validate_fullscreen(header, diagnostics):
    if header.get("fullscreen_yield", True) != diagnostics[0].get("fullscreen_yield", True):
        raise ValueError("Fullscreen policy mismatch")
    if not header.get("fullscreen_yield", True):
        for row in diagnostics:
            if (
                (row.get("heartbeat") and row.get("fullscreen_yield") is not False)
                or row.get("pause_reason") == "fullscreen"
                or row.get("animation_event", {}).get("reason") == "fullscreen"
            ):
                raise ValueError("Unexpected fullscreen yield during isolated test")


def paint_details(d):
    gaps = d[-1].get("paint_gaps", {})
    if not gaps:
        return []
    lines = [
        "",
        "页面遍历后 Qt 重绘间隔（毫秒）。含自检抓图，未测量桌面合成。P95 和 P99 上限为 500 毫秒。",
        "",
        "| 角色 | 间隔数 | P50 | P95 | P99 | 最长 | ≥500 ms |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for role, g in gaps.items():
        lines.append(
            f"| {role} | {g['intervals']} | {g['p50_ms']} | {g['p95_ms']} | {g['p99_ms']} | {g['max_ms']} | {g['over_499_ms']} |"
        )
    lines.append("")
    if "ui_stalls" in d[-1]:
        samples = d[-1]["ui_stalls"]
        lines.append(f"- UI 定时器距上次触发 ≥300 ms 的采样 {len(samples)} 条（上限 64，连续采样可能属于同一次延迟）。")
        for sample in samples[:5]:
            stack = " ← ".join(sample["stack"]) or "无应用 Python 栈"
            lines.append(f"  - {sample['at_s']}s · {sample['pulse_age_ms']} ms · {stack}")
    for role, g in gaps.items():
        times = [f"{x['end_s']:.3f}s / {x['gap_ms']}ms" for x in g.get("slow", []) if x["gap_ms"] >= 500]
        if times:
            lines.append(f"- {role} 前 10 个长间隔的结束时间与时长　" + "、".join(times[:10]))
        if g.get("omitted"):
            lines.append(f"- {role} 另有 {g['omitted']} 个 ≥250 ms 间隔只计入直方图。")
    for row in d:
        if row.get("ui_work") in {
            "panel_gc",
            "panel_release",
            "working_set",
            "center_open",
            "center_release",
        }:
            status = "完成" if row.get("ok") else "未成功"
            lines.append(
                f"- 第 {row['elapsed']:.2f} 秒 {row['ui_work']} {status}，用时 {row['duration_ms']:.2f} ms。"
            )
    lines.append("")
    return lines


def validate_rotation(d, keys, minimum):
    starts = [e for e in d if e.get("rotation_start")]
    events = [e for e in d if "rotation_key" in e]
    end = d[-1]
    if (
        len(starts) != 1
        or len(keys) < 2
        or len(set(keys)) != len(keys)
        or end.get("rotation_elapsed", 0) < minimum
        or not events
        or end.get("rotation_completed") != len(events) - 1
        or end.get("rotation_errors") != 0
        or (minimum >= 7200 and len(events) <= len(keys))
    ):
        raise ValueError("Incomplete or interrupted rotation")
    for i, event in enumerate(events):
        if (
            event["rotation_key"] != keys[i % len(keys)]
            or event.get("completed") != i
            or (i and event.get("previous_frames", 0) < 1)
        ):
            raise ValueError("Missing or out-of-order rotation event")


def verify_archive(archive, expected):
    with zipfile.ZipFile(archive) as z, z.open("TriPet/TriPet.exe") as binary:
        if hashlib.file_digest(binary, "sha256").hexdigest() != expected:
            raise ValueError("Packaged executable differs from test build")
    with archive.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


EXPECTED_SECONDARIES = {
    "single": (),
    "dual": ("Gemini",),
    "triple": ("Gemini", "DeepSeek"),
}


def multipet_beat_ok(beat, mp_mode):
    if mp_mode == "single" or beat.get("pause_reason"):
        return True
    expected = EXPECTED_SECONDARIES.get(mp_mode)
    if expected is None:
        return False
    expected_set = set(expected)
    count = len(expected)
    if beat.get("pet_count") != 1 + count:
        return False
    if set(beat.get("secondary_roles", [])) != expected_set:
        return False
    if beat.get("secondary_timers", 0) < count:
        return False
    return not ("secondary_visible" in beat and beat["secondary_visible"] != count)


def metrics(m, d):
    samples = [s for s in m if "rss" in s]
    steady = [s for s in samples if s["elapsed"] >= 15 and not s["children"]]
    beats = [e for e in d if e.get("heartbeat")]
    if not beats or not samples:
        raise ValueError("Missing heartbeats or memory samples")
    mp_mode = d[0].get("multipet", "single")

    def cpu(rows):
        return mean(x["cpu"] for x in rows) / m[0]["cores"] if rows else None

    return {
        "samples": samples,
        "steady": steady,
        "beats": beats,
        "healthy": sum(
            (r["animation"] or bool(r.get("pause_reason")))
            and not r["errors"]
            and r["connected"] == 3
            and multipet_beat_ok(r, mp_mode)
            for r in beats
        ),
        "cpu": cpu(steady),
        "all_cpu": cpu(samples),
        "memory": mean(x["rss"] for x in steady) if steady else None,
        "sampled": max(x["rss"] for x in samples),
        "peak": max(
            [s.get("peak_rss", 0) for s in samples]
            + [s.get("peak_mib", 0) for s in d]
            + [s["rss"] for s in samples]
        ),
    }


def report_kind(header, duration):
    # Only an explicitly requested one-hour run can use the shorter acceptance window.
    if header.get("target_duration") == 3600 and duration >= 3600:
        return "1h-test"
    return "test" if duration >= 7200 else "preflight"


def render(m, d, digest):
    info = metrics(m, d)
    samples, steady, beats = (info[k] for k in ("samples", "steady", "beats"))
    duration = d[-1]["elapsed"]
    kind = report_kind(d[0], duration)
    short = kind == "preflight"
    mp_mode = d[0].get("multipet", "single")
    mp_label = {"single": "", "dual": " · 双宠联机", "triple": " · 三宠联机"}.get(mp_mode, "")
    scope, summary = {
        "preflight": ("短时预检", "本次为短时预检，仅供短时比较。"),
        "1h-test": ("一小时稳定性复测", "本轮验收时长为一小时，已达到 3,600 秒运行目标。"),
        "test": ("稳定性复测", "已达到两小时运行时长。"),
    }[kind]
    elapsed = lambda x: f"{x['elapsed']:.1f} 秒"

    def check(value, limit):
        if value is None:
            return "样本不足"
        return ("预检" if short else "") + ("达标" if value <= limit else "超标")

    cpu, mem = info["cpu"], info["memory"]
    cpu_text = f"{cpu:.3f}%" if cpu is not None else "—"
    mem_text = f"{mem:.1f} MiB" if mem is not None else "—"
    lines = [
        f"# TriPet v{d[0]['version']}{'-' + m[0]['tag'] if m[0].get('tag') else ''} · Windows x64 便携版{mp_label}{scope}",
        "",
        f"运行编号 `{m[0]['run_id']}`，后台运行 {duration:.1f} 秒，退出码 0。",
        summary,
        "",
        *(
            ["已关闭测试实例的全屏让位，逐次心跳与暂停事件核验通过。", ""]
            if d[0].get("fullscreen_yield") is False
            else []
        ),
        *(
            [
                (f"持续工作回放 {beats[-1]['working_s']:.2f} 秒。主宠固定 Codex 工作信号，副宠跟随实际状态，额度真实查询。"
                "逐帧核对三宠 Qt 缩放 150% 和主宠工作模式，心跳核对显示尺寸、动作包和重绘增长。"),
                "",
            ] if m[0].get("working_150") else []
        ),
        *(
            ["三宠均使用内置包 v2.0.0（GPT、Gemini、DeepSeek 各 24 动作）。逐次核验播放器角色、来源、版本、动作数和失败记录。", ""]
            if m[0].get("bundled_packs") else []
        ),
        "## 验收指标",
        "",
        "| 指标 | 实测 | 目标 | 结果 |",
        "| --- | ---: | ---: | --- |",
        f"| 常驻主进程 CPU（整机折算） | {cpu_text} | ≤ 0.15% | {check(cpu, 0.15)} |",
        f"| 常驻工作集均值 | {mem_text} | ≤ 100 MiB | {check(mem, 100)} |",
        f"| 每两秒采样峰值 | {info['sampled']:.1f} MiB | ≤ 150 MiB | {check(info['sampled'], 150)} |",
        f"| 系统记录的进程峰值 | {info['peak']:.1f} MiB | 单列观察 | — |",
        "",
        f"共 {len(samples)} 个样本。剔除启动前 15 秒及存在子进程的样本后保留 {len(steady)} 个。全时段主进程平均 CPU 为 {info['all_cpu']:.3f}%，按 {m[0]['cores']} 个逻辑核心折算。CPU 不含其他进程。",
        "",
        "## 连接和恢复",
        "",
        f"共 {len(beats)} 次心跳，{info['healthy']} 次三平台均有数据、无错误且动画正常或按预期暂停。动画计时器运行 {sum(r['animation'] for r in beats)} 次。",
        "",
        "| 平台 | 成功 | 失败 | 平均耗时 |",
        "| --- | ---: | ---: | ---: |",
    ]
    for name in PROVIDERS:
        entries = [r for r in d if r.get("provider") == name]
        ok = sum(r["ok"] for r in entries)
        lat = [r["latency_ms"] for r in entries if r.get("latency_ms") is not None]
        text = f"{mean(lat):.0f} ms" if lat else "—"
        lines.append(f"| {name} | {ok} | {len(entries) - ok} | {text} |")
    lines.append("")
    times = [0, *(b["elapsed"] for b in beats), duration]
    gap = max(b - a for a, b in itertools.pairwise(times))
    lines.append(f"UI 心跳目标间隔 10 秒，最长间隔 {gap:.2f} 秒（含启动和结束）。")
    if gap > 15:
        lines.append("存在心跳延迟，需检查界面阻塞或系统休眠。")
    incidents = set()
    for e in d:
        name = e.get("provider")
        if name in PROVIDERS:
            if not e["ok"]:
                incidents.add(name)
                lines.append(
                    f"- 第 {elapsed(e)} {name} 查询失败，类别 `{e.get('category', 'unknown')}`。"
                )
            elif "recovery_s" in e:
                incidents.discard(name)
                lines.append(f"- 第 {elapsed(e)} {name} 恢复，从首次失败起 {e['recovery_s']:.2f} 秒。")
    for name in sorted(incidents):
        lines.append(f"- {name} 截至结束未观测到成功重试。")
    events = [e["animation_event"] for e in d if "animation_event" in e]
    lines.extend(
        [
            "",
            "## 动画与界面",
            "",
            f"记录动画事件 {len(events)} 条，未处理异常 {d[-1]['error_events']} 条。",
        ]
    )
    lines.extend(paint_details(d))
    for e in events:
        state = e["event"]
        label = PAUSE_LABELS.get(e["reason"], "其他")
        action = {"pause": "暂停", "resume": "恢复", "unexpected_stop": "异常停播"}.get(state, state)
        more = f"，持续 {e['duration_s']:.1f} 秒" if "duration_s" in e else ""
        if state == "unexpected_stop":
            more = "，重启成功" if e.get("recovered") else "，重启失败"
        lines.append(f"- 第 {elapsed(e)} {action}，{label}{more}。")
    for e in d:
        if "pages" in e:
            lines.append(
                f"覆盖 {e['pages']} 个页面、{e['settings_sections']} 个设置分类、{e['capsule_modes']} 种胶囊及 {e['characters']} 个角色。"
            )
        if "starcat_failed" in e:
            lines.append(f"星猫娘点播失败 {len(e['starcat_failed'])} 项。")
    codecs = d[0]["codecs"]
    lines.append(
        "PNG、GIF、静态及动态 WebP 解码"
        + ("全部通过。" if len(codecs) == 4 and all(codecs.values()) else "存在异常。")
    )
    lines.append(
        f"角色重绘 {beats[-1]['paint']} 次，胶囊完整绘制 {beats[-1]['capsule_draws']} 次，心跳采样中的循环帧缓存最高 {max(b['cache_kib'] for b in beats) / 1024:.1f} MiB。"
    )
    if "temp_frame_bytes" in beats[-1]:
        disk = max(b.get("temp_frame_bytes", 0) for b in beats)
        index = max(b.get("frame_index_bytes", 0) for b in beats)
        lines.append(
            f"全部角色的帧临时文件合计峰值 {disk / 2**20:.2f} MiB，"
            f"帧索引记录峰值 {index / 1024:.1f} KiB（不含容器开销）。"
            "两项按心跳采样，与内存循环帧分开统计。"
        )
    if mp_mode != "single":
        max_pets = max(b.get("pet_count", 1) for b in beats)
        sec_paints = beats[-1].get("secondary_paint", 0)
        sec_cache = max(b.get("secondary_cache_kib", 0) for b in beats) / 1024
        sec_timers = min(b.get("secondary_timers", 0) for b in beats)
        roles = "、".join(beats[-1].get("secondary_roles", [])) or "无"
        lines.append(
            f"多宠模式 `{mp_mode}`：最高同屏 {max_pets} 宠（副宠：{roles}），副宠重绘 {sec_paints} 次，副宠帧缓存最高 {sec_cache:.1f} MiB，心跳期副宠活动计时器下限 {sec_timers} 个。"
        )
    lines.extend(
        ["", "## 资源变化", "", "| 时段 | 常驻样本 | CPU | 平均工作集 |", "| --- | ---: | ---: | ---: |"]
    )
    interval = {"test": 1800, "1h-test": 900}.get(kind, max(15, round(duration / 3)))
    for a in range(0, int(duration) + 1, interval):
        part = [r for r in steady if a <= r["elapsed"] < min(a + interval, duration)]
        if part:
            lines.append(
                f"| {a}–{min(a + interval, duration):g} 秒 | {len(part)} | {mean(r['cpu'] for r in part) / m[0]['cores']:.3f}% | {mean(r['rss'] for r in part):.1f} MiB |"
            )
    tail = [r for r in steady if r["elapsed"] >= duration]
    if tail:
        lines.append(
            f"| {duration:g} 秒至进程退出 | {len(tail)} | {mean(r['cpu'] for r in tail) / m[0]['cores']:.3f}% | {mean(r['rss'] for r in tail):.1f} MiB |"
        )
    lines.append("")
    lines.append(
        "外部采样从启动进程计时，应用内心跳从界面初始化后计时。分段采用外部时钟，包括超出心跳时长的尾段。"
    )
    lines.append("")
    if steady and all("private_mib" in s for s in steady):
        overlap = sum({"codex.exe", "agy.exe"} <= {n.lower() for n in s["children"]} for s in samples)
        lines.append(
            f"常驻私有提交均值 {mean(s['private_mib'] for s in steady):.2f} MiB。"
            f"同时观测到 Codex 和 agy 的样本有 {overlap} 个，短于采样间隔的重叠可能漏记。"
        )
        lines.append("")
    lines.append("按距离样本最近的心跳区分活动，仅用于排查。心跳间隔内的任务切换可能未被记录。")
    lines.append("")
    by_activity = {}
    cursor = 0
    for r in steady:
        while (
            cursor + 1 < len(beats)
            and r["elapsed"] > (beats[cursor]["elapsed"] + beats[cursor + 1]["elapsed"]) / 2
        ):
            cursor += 1
        beat = beats[cursor]
        if abs(beat["elapsed"] - r["elapsed"]) > 6 or "active" not in beat:
            key = "未知"
        elif beat.get("pause_reason"):
            key = "暂停"
        else:
            key = "、".join(sorted(beat["active"])) or "空闲"
        by_activity.setdefault(key, []).append(r["cpu"])
    for label, values in by_activity.items():
        lines.append(
            f"- {label}共 {len(values)} 个常驻样本，整机 CPU 均值 {mean(values) / m[0]['cores']:.3f}%。"
        )
    lines.append("")
    children = [r for r in samples if r["children"]]
    if children:
        counts = Counter(n for r in children for n in r["children"])
        listing = "、".join(f"{name} × {count}" for name, count in counts.most_common(5))
        lines.append(
            f"有子进程的采样共 {len(children)} 次，子进程工作集均值 {mean(r['children_rss'] for r in children):.1f} MiB，峰值 {max(r['children_rss'] for r in children):.1f} MiB。各进程出现次数按样本累加，{listing}。"
        )
    lines.extend(["", "| 阶段 | 工作集 | 截至此时的进程峰值 |", "| --- | ---: | ---: |"])
    for e in d:
        if "phase" in e:
            lines.append(f"| {e['phase']} | {e['rss_mib']:.1f} MiB | {e['peak_mib']:.1f} MiB |")
    lines.extend(
        [
            "",
            "各后台作业从排队到返回的总用时包含等待和 I/O。",
            "",
            "| 作业 | 次数 | 平均 | 最长 |",
            "| --- | ---: | ---: | ---: |",
        ]
    )
    for key, job in beats[-1].get("jobs", {}).items():
        lines.append(
            f"| {key} | {job['count']} | {job['total_ms'] / job['count']:.1f} ms | {job['maximum_ms']:.1f} ms |"
        )
    lines.extend(
        [
            "",
            "采用 Qt 后台渲染，包含真实查询和本机活动监测。测试未覆盖所有前台合成开销，计时器心跳不能证明每一帧均按时显示。",
            "",
            f"ZIP SHA-256 `{digest}`",
            "",
        ]
    )
    if keys := d[0].get("rotation"):
        end = d[-1]
        count = end["rotation_completed"]
        lines.extend(
            [
                "## 自定义待机轮播",
                "",
                (
                    "使用隔离配置保持清醒待机，保留真实额度请求和日志监测，隔离任务、音乐与提醒对角色动作的抢占。"
                    "从面板及全动作检查完成后单独计时。"
                ),
                "",
                (
                    f"- 轮播 {end['rotation_elapsed']:.2f} 秒，{len(keys)} 个动作，完整播放 {count} 项，"
                    f"其中完整循环 {count // len(keys)} 轮。逐项顺序及帧序校验通过。"
                ),
                (
                    f"- 最长帧推进间隔 {end['rotation_max_gap_s']:.3f} 秒。"
                    f"临时文件缓存 {end['rotation_cache_bytes'] / 1048576:.2f} MiB，累计命中 {end['rotation_cache_hits']} 帧。"
                ),
                "- 顺序为 " + " → ".join(f"`{key}`" for key in keys),
                "",
            ]
        )
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("minimum", type=int, nargs="?", default=7200)
    parser.add_argument("--run-id")
    args = parser.parse_args()
    base = root / ".local" / "runs"
    if args.run_id:
        if not re.fullmatch("[0-9a-f]{32}", args.run_id):
            parser.error("Invalid run ID")
        folders = [base / args.run_id]
    else:
        folders = [
            p.parent
            for p in sorted(
                base.glob("*/diagnostics.jsonl"), key=lambda f: f.stat().st_mtime, reverse=True
            )
        ]
    for folder in folders:
        try:
            m, d = load_run(folder, args.minimum)
        except (ValueError, OSError, KeyError):
            if args.run_id:
                raise
            continue
        version = d[0]["version"]
        if args.run_id or version == __version__:
            break
    else:
        raise SystemExit("No matching completed run. Specify the minimum duration and run ID.")
    stem = f"TriPet-v{version}"
    if tag := m[0].get("tag"):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", tag):
            parser.error("Invalid build tag")
        stem += "-" + tag
    archive = root / "dist" / f"{stem}-Windows-x64.zip"
    digest = verify_archive(archive, m[0]["binary"])
    text = render(m, d, digest)
    (folder / "report.md").write_text(text, encoding="utf8")
    kind = report_kind(d[0], d[-1]["elapsed"])
    if d[0].get("rotation"):
        kind = "rotation-" + kind
    elif d[0].get("multipet", "single") != "single":
        kind = f"{d[0]['multipet']}-{kind}"
    output = root / "dist" / f"{stem}-{kind}-report.md"
    output.write_text(text, encoding="utf8")
    print(output)


if __name__ == "__main__":
    main()

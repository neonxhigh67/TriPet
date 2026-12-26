"""Convert I2V videos (.mp4/.webm/.mov/.webp/.gif) into a 24fps transparent TriPet StarCat pack.

Usage (no global ffmpeg required):
    uv run --with pillow --with numpy --with imageio --with imageio-ffmpeg ^
        python scripts/video_to_pack.py

Drop your generated clips into `i2v_pipeline/videos/` named like:
    idle.mp4, thinking.mp4, working.mp4, happy.mp4, touch.mp4, drag.mp4,
    warning.mp4, sleep.mp4, quota.mp4, drink.mp4, cheer.mp4, wink.mp4
(Numeric prefixes like `01_idle.mp4` are also recognized automatically.)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
from collections import deque
from pathlib import Path
from uuid import uuid4

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_INPUT = ROOT / "i2v_pipeline" / "videos"
BUNDLED_STARCAT = ROOT / "src" / "tripet" / "assets" / "starcat_pack"
DEFAULT_OUTPUT = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "TriPet" / "packs" / "starcat"

VIDEO_EXTS = {".mp4", ".webm", ".mov", ".mkv", ".avi", ".gif", ".webp"}

ACTION_META: dict[str, tuple[str, str]] = {
    "idle": ("双星日常待机", "待机与互动"),
    "idle2": ("双星闲逛待机", "待机与互动"),
    "touch": ("害羞摸头回应", "表情与卖萌"),
    "wink": ("双星眨眼卖萌", "表情与卖萌"),
    "drag": ("被拎起晃脚", "待机与互动"),
    "landing": ("轻盈落地", "待机与互动"),
    "thinking": ("托腮好奇思考", "任务"),
    "working": ("专注敲猫猫电脑", "任务"),
    "happy": ("闪耀舞台开唱", "表演与日常"),
    "cheer": ("挥舞应援荧光棒", "表演与日常"),
    "drink": ("开心喝星空饮品", "表演与日常"),
    "warning": ("低额度鼓脸提醒", "任务"),
    "sleep": ("抱小黑猫充电小憩", "待机与互动"),
    "quota": ("看星星手机查额度", "额度"),
}

ALIASES: dict[str, str] = {
    "待机": "idle",
    "思考": "thinking",
    "工作": "working",
    "敲代码": "working",
    "开心": "happy",
    "唱歌": "happy",
    "摸头": "touch",
    "害羞": "touch",
    "拖拽": "drag",
    "拎起": "drag",
    "警告": "warning",
    "生气": "warning",
    "睡觉": "sleep",
    "小憩": "sleep",
    "额度": "quota",
    "手机": "quota",
    "饮品": "drink",
    "奶茶": "drink",
    "应援": "cheer",
    "荧光棒": "cheer",
    "眨眼": "wink",
    "卖萌": "wink",
}


def resolve_action_id(stem: str) -> str:
    cleaned = re.sub(r"^\d+[a-z]?[_\-\s]+", "", stem.strip(), flags=re.IGNORECASE)
    low = cleaned.lower().replace("-", "_").replace(" ", "_")
    if low in ACTION_META:
        return low
    if cleaned in ALIASES:
        return ALIASES[cleaned]
    for alias, key in ALIASES.items():
        if alias in cleaned:
            return key
    return low or "custom"


def detect_bg_mode(frame_rgb: np.ndarray) -> str:
    _h, _w, _ = frame_rgb.shape
    patch = np.concatenate(
        [
            frame_rgb[:12, :12].reshape(-1, 3),
            frame_rgb[:12, -12:].reshape(-1, 3),
            frame_rgb[-12:, :12].reshape(-1, 3),
            frame_rgb[-12:, -12:].reshape(-1, 3),
        ],
        axis=0,
    )
    med = np.median(patch, axis=0)
    r, g, b = float(med[0]), float(med[1]), float(med[2])
    if g > r + 35 and g > b + 35 and g > 110:
        return "green"
    if b > r + 35 and b > g + 35 and b > 110:
        return "blue"
    if min(r, g, b) >= 220 and (max(r, g, b) - min(r, g, b)) <= 24:
        return "white"
    return "white"


def flood_fill_exterior(candidate: np.ndarray) -> np.ndarray:
    h, w = candidate.shape
    visited = np.zeros((h, w), dtype=bool)
    bg = np.zeros((h, w), dtype=bool)
    q: deque[tuple[int, int]] = deque()
    for x in range(w):
        for y in (0, h - 1):
            if candidate[y, x] and not visited[y, x]:
                visited[y, x] = True
                bg[y, x] = True
                q.append((y, x))
    for y in range(h):
        for x in (0, w - 1):
            if candidate[y, x] and not visited[y, x]:
                visited[y, x] = True
                bg[y, x] = True
                q.append((y, x))
    while q:
        cy, cx = q.popleft()
        for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
            if 0 <= ny < h and 0 <= nx < w and not visited[ny, nx] and candidate[ny, nx]:
                visited[ny, nx] = True
                bg[ny, nx] = True
                q.append((ny, nx))
    return bg


def matte_frame(rgba: np.ndarray, bg_mode: str) -> np.ndarray:
    """Remove solid white or chroma green/blue exterior background with soft anti-aliased edge cleanup."""
    if bg_mode == "none":
        return rgba
    rgb = rgba[:, :, :3].astype(np.float32)
    h, w, _ = rgb.shape

    if bg_mode == "green":
        r, g, b = rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2]
        excess = g - np.maximum(r, b)
        cand = (excess > 26.0) & (g > 95.0)
        bg = flood_fill_exterior(cand)
        alpha = np.where(bg, 0.0, 1.0).astype(np.float32)
        # Soft chroma edge + green spill suppression
        soft = (~bg) & (excess > 8.0) & (g > 85.0)
        alpha[soft] = np.clip(1.0 - (excess[soft] - 8.0) / 36.0, 0.0, 1.0)
        rgb_out = rgb.copy()
        spill = excess > 4.0
        rgb_out[spill, 1] = np.minimum(rgb_out[spill, 1], np.maximum(r[spill], b[spill]) + 4.0)
        rgb_out[alpha <= 0.02] = 0.0
    elif bg_mode == "blue":
        r, g, b = rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2]
        excess = b - np.maximum(r, g)
        cand = (excess > 32.0) & (b > 110.0)
        bg = flood_fill_exterior(cand)
        alpha = np.where(bg, 0.0, 1.0).astype(np.float32)
        rgb_out = rgb.copy()
        rgb_out[alpha <= 0.02] = 0.0
    else:
        min_c = rgb.min(axis=2)
        max_c = rgb.max(axis=2)
        chroma = max_c - min_c
        cand = (min_c >= 228.0) & (chroma <= 24.0)
        bg = flood_fill_exterior(cand)
        alpha = np.where(bg, 0.0, 1.0).astype(np.float32)

        bg_dil1 = np.zeros_like(bg)
        bg_dil1[1:, :] |= bg[:-1, :]
        bg_dil1[:-1, :] |= bg[1:, :]
        bg_dil1[:, 1:] |= bg[:, :-1]
        bg_dil1[:, :-1] |= bg[:, 1:]
        rim = bg_dil1 & (~bg)
        luma = 0.299 * rgb[:, :, 0] + 0.587 * rgb[:, :, 1] + 0.114 * rgb[:, :, 2]
        rim_soft = rim & (luma > 180.0)
        alpha[rim_soft] = np.clip((252.0 - luma[rim_soft]) / 72.0, 0.0, 1.0)

        semi = (alpha > 0.02) & (alpha < 0.99)
        a_safe = np.maximum(alpha[semi, None], 0.12)
        rgb_out = rgb.copy()
        rgb_out[semi] = np.clip((rgb[semi] - (1.0 - alpha[semi, None]) * 255.0) / a_safe, 0.0, 255.0)
        rgb_out[alpha <= 0.02] = 0.0

    out = np.zeros((h, w, 4), dtype=np.uint8)
    out[:, :, :3] = np.round(rgb_out).astype(np.uint8)
    out[:, :, 3] = np.round(alpha * 255.0).astype(np.uint8)
    return out


def load_source_frames(path: Path, target_fps: float, max_frames: int) -> tuple[list[np.ndarray], float]:
    suffix = path.suffix.lower()
    if suffix in (".gif", ".webp"):
        im = Image.open(path)
        frames = []
        delays = []
        n = getattr(im, "n_frames", 1)
        for i in range(min(n, max_frames)):
            im.seek(i)
            frames.append(np.array(im.convert("RGBA"), dtype=np.uint8))
            delays.append(max(20, int(im.info.get("duration", round(1000 / target_fps)))))
        fps = round(1000.0 / (sum(delays) / len(delays)), 2) if delays else target_fps
        return frames, min(max(fps, 1.0), 60.0)

    try:
        import imageio.v3 as iio
    except ImportError as exc:
        raise RuntimeError(
            "读取视频需要 imageio 与 imageio-ffmpeg，请使用:\n"
            "  uv run --with pillow --with numpy --with imageio --with imageio-ffmpeg "
            "python scripts/video_to_pack.py"
        ) from exc

    meta = iio.immeta(path)
    src_fps = float(meta.get("fps") or target_fps)
    # Bound source decoding by the requested output duration.
    sampled = []
    for index, frame in enumerate(iio.imiter(path)):
        if len(sampled) >= max_frames:
            break
        if round(len(sampled) * src_fps / target_fps) > index:
            continue
        arr = np.asarray(frame)
        if arr.ndim == 2:
            arr = np.stack([arr, arr, arr], axis=-1)
        if arr.shape[2] == 3:
            alpha = np.full((arr.shape[0], arr.shape[1], 1), 255, dtype=np.uint8)
            arr = np.concatenate([arr, alpha], axis=-1)
        rgba = arr[:, :, :4].astype(np.uint8)
        if rgba.nbytes * (len(sampled) + 1) > 512 * 1024**2:
            raise ValueError("视频过大，请缩短视频或降低分辨率")
        while len(sampled) < max_frames and round(len(sampled) * src_fps / target_fps) <= index:
            sampled.append(rgba)
    if not sampled:
        raise ValueError("未读到视频帧")
    return sampled, target_fps


def convert_clip(
    src: Path,
    out_dir: Path,
    action_id: str,
    *,
    fps: float,
    size: int,
    max_frames: int,
    bg_mode: str,
    fmt: str,
    quality: int,
) -> dict:
    frames_rgba, actual_fps = load_source_frames(src, fps, max_frames)
    has_existing_alpha = any(int(f[:, :, 3].min()) < 16 for f in frames_rgba[:3])
    mode = (
        "none"
        if (bg_mode == "auto" and has_existing_alpha)
        else (detect_bg_mode(frames_rgba[0][:, :, :3]) if bg_mode == "auto" else bg_mode)
    )

    matted = [matte_frame(f, mode) for f in frames_rgba]

    # Compute stable clip-wide union bounding box so there is zero frame-to-frame jitter
    x0, y0, x1, y1 = 10**9, 10**9, -1, -1
    for f in matted:
        ys, xs = np.nonzero(f[:, :, 3] > 20)
        if ys.size:
            x0 = min(x0, int(xs.min()))
            y0 = min(y0, int(ys.min()))
            x1 = max(x1, int(xs.max()) + 1)
            y1 = max(y1, int(ys.max()) + 1)
    if x1 <= x0 or y1 <= y0:
        raise ValueError(f"抠图后内容为空，请改用 --bg white 或 --bg green 重试: {src.name}")

    cw, ch = x1 - x0, y1 - y0
    target_h = int(size * 0.86)
    scale = min((size - 40) / cw, target_h / ch)
    nw, nh = max(1, round(cw * scale)), max(1, round(ch * scale))
    ox = (size - nw) // 2
    oy = int(size * 0.95) - nh

    aligned: list[Image.Image] = []
    for f in matted:
        crop = Image.fromarray(f[y0:y1, x0:x1], "RGBA").resize((nw, nh), Image.Resampling.LANCZOS)
        canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        canvas.alpha_composite(crop, (ox, oy))
        aligned.append(canvas)

    title, category = ACTION_META.get(action_id, (action_id, "表演与日常"))

    if fmt == "seq":
        seq_dir = out_dir / action_id
        seq_dir.mkdir(parents=True, exist_ok=False)
        for i, frame in enumerate(aligned, start=1):
            frame.save(seq_dir / f"f_{i:04d}.webp", format="WEBP", quality=quality, method=4)
        return {
            "id": action_id,
            "name": title,
            "category": category,
            "dir": action_id,
            "frames": len(aligned),
            "fps": actual_fps,
        }

    filename = f"{action_id}.webp"
    duration_ms = max(16, round(1000 / actual_fps))
    aligned[0].save(
        out_dir / filename,
        format="WEBP",
        save_all=True,
        append_images=aligned[1:],
        duration=duration_ms,
        loop=0,
        lossless=False,
        quality=quality,
        method=4,
    )
    return {
        "id": action_id,
        "name": title,
        "category": category,
        "file": filename,
        "frames": len(aligned),
        "fps": actual_fps,
    }


def build_actions_map(clip_ids: set[str]) -> dict[str, list[str]]:
    def pick(*names: str) -> list[str]:
        return [n for n in names if n in clip_ids]

    actions = {
        "idle": pick("idle", "idle2"),
        "touch": pick("touch", "wink"),
        "drag": pick("drag"),
        "landing": pick("landing"),
        "thinking": pick("thinking"),
        "working": pick("working"),
        "happy": pick("happy", "cheer"),
        "warning": pick("warning", "drag"),
        "sleep": pick("sleep"),
        "quota": pick("quota", "thinking"),
        "balance": pick("quota"),
        "random": pick("wink", "drink", "cheer", "happy", "touch", "idle2"),
    }
    return {k: v for k, v in actions.items() if v}


def main() -> None:
    parser = argparse.ArgumentParser(description="将图生视频批量转为 TriPet 24fps 透明 WebP 动作包")
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT, help="视频输入目录")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="输出动作包目录")
    parser.add_argument("--fps", type=float, default=24.0, help="目标帧率 (默认 24)")
    parser.add_argument("--size", type=int, default=512, help="输出画布尺寸 (默认 512)")
    parser.add_argument("--max-frames", type=int, default=240, help="单个动作最大帧数 (默认 240)")
    parser.add_argument(
        "--bg",
        choices=("auto", "white", "green", "blue", "none"),
        default="auto",
        help="背景抠图模式 (默认 auto 自动识别白底/绿幕/透明)",
    )
    parser.add_argument(
        "--format",
        choices=("webp", "seq"),
        default="webp",
        help="输出格式: webp (单文件动图) 或 seq (编号序列帧)",
    )
    parser.add_argument("--quality", type=int, default=84, help="WebP 质量 (默认 84)")
    parser.add_argument(
        "--no-merge-bundled",
        action="store_true",
        help="不从内置星猫娘动画包补齐尚未制作视频的动作",
    )
    args = parser.parse_args()

    if not (
        1 <= args.fps <= 30
        and 128 <= args.size <= 1024
        and 1 <= args.max_frames <= 600
        and args.size**2 * args.max_frames <= 160_000_000
        and 1 <= args.quality <= 100
    ):
        parser.error("请检查帧率、尺寸、帧数、质量或降低总像素数")
    sources = sorted(p for p in args.input.glob("*") if p.is_file() and p.suffix.lower() in VIDEO_EXTS)
    if not sources:
        print("输入目录暂无视频，原动作包保持不变。")
        return
    if args.output.resolve().is_relative_to(BUNDLED_STARCAT.resolve()):
        parser.error("请指定内置素材目录以外的输出位置")
    targets = {}
    for source in sources:
        key = resolve_action_id(source.stem)
        if not re.fullmatch(r"[\w-]{1,60}", key) or Path(key).is_reserved() or key in targets:
            parser.error(f"动作名无效或重复，请检查文件名 {source.name}")
        targets[key] = source
    args.output.mkdir(parents=True, exist_ok=True)
    manifest_file = args.output / "manifest.json"
    entries = {}
    actions = {}
    if manifest_file.exists() and not args.no_merge_bundled:
        previous = json.loads(manifest_file.read_text(encoding="utf-8-sig"))
        if previous.get("schema") != "tripet.pack.v1":
            raise ValueError("目标目录已有其他格式的清单")
        entries = {item["id"]: item for item in previous["clips"]}
        actions = previous.get("actions", {})
    # Write to unique paths so the live player can keep reading the preceding revision.
    revision = args.output / ("batch-" + uuid4().hex)
    revision.mkdir()
    if not args.no_merge_bundled:
        bundled = json.loads((BUNDLED_STARCAT / "manifest.json").read_text(encoding="utf-8"))
        for item in bundled["clips"]:
            if item["id"] not in entries and item["id"] not in targets:
                record = dict(item)
                for field in ("file", "enter", "leave"):
                    if field in item:
                        filename = Path(item[field]).name
                        shutil.copyfile(BUNDLED_STARCAT / filename, revision / filename)
                        record[field] = f"{revision.name}/{filename}"
                entries[item["id"]] = record
    for key, source in targets.items():
        print(f"转换中 {source.name} → {key}")
        item = convert_clip(
            source,
            revision,
            key,
            fps=args.fps,
            size=args.size,
            max_frames=args.max_frames,
            bg_mode=args.bg,
            fmt=args.format,
            quality=args.quality,
        )
        field = "dir" if "dir" in item else "file"
        item[field] = f"{revision.name}/{item[field]}"
        entries[key] = item
    if "idle" not in entries:
        raise SystemExit("动作包至少需要一个 idle 动作。")
    mapped = build_actions_map(set(entries))
    for mode, keys in actions.items():
        if isinstance(keys, list):
            mapped[mode] = list(dict.fromkeys([k for k in keys if k in entries] + mapped.get(mode, [])))
    manifest = {
        "schema": "tripet.pack.v1",
        "name": "星猫娘",
        "clips": list(entries.values()),
        "actions": mapped,
    }
    pending = revision / "pending.json"
    pending.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    pending.replace(manifest_file)
    print(f"已更新 {len(targets)} 个动作，共 {len(entries)} 个。右键选择「重新加载动作包」即可生效。")


if __name__ == "__main__":
    main()

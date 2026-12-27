"""Build CC BY-NC-SA 4.0 compliant TriPet bundled packs from pinned CrossPet artwork.

Upstream source (pinned commit 43eaeffad8463bcdb19f186603ac87cd35975e2a):
  https://github.com/lokicorvus/crosspet

Outputs:
  - src/tripet/assets/dragon_pack/  (GPT)
  - src/tripet/assets/starcat_pack/ (Gemini)
  - src/tripet/assets/whale_pack/   (DeepSeek)
  - src/tripet/assets/{dragon,whale,cat,cat-working,cat-happy,cat-sleep}.png
  - third_party/CrossPet/LICENSE.md
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import re
import shutil
import struct
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import httpx
from PIL import Image
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QImage, QPainter

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "src" / "tripet" / "assets"
CACHE = ROOT / ".local" / "crosspet-src"
COMMIT = "43eaeffad8463bcdb19f186603ac87cd35975e2a"
RAW_BASE = f"https://raw.githubusercontent.com/lokicorvus/crosspet/{COMMIT}"
TREE_BASE = f"https://github.com/lokicorvus/crosspet/tree/{COMMIT}/characters"
PACK_VERSION = "2.0.0"
CANVAS = 360
DRAW_H = 310
FPS = 24
QUALITY = 80

PERIODS = {
    "bob": 3.2,
    "hop": 0.8,
    "jump": 0.7,
    "quick": 0.45,
    "rock": 3.0,
    "sway": 1.8,
    "slow": 4.5,
    "float": 4.2,
    "shake": 1.4,
    "angry": 0.14,
    "dizzy": 1.1,
    "squish": 1.6,
    "gift": 1.75,
    "jolt": 3.75,
}

# (clip_id, upstream_stem, display_name, category)
CLIPS = [
    ("idle", "idle", "日常待机", "待机与日常"),
    ("idle-2", "idle-2", "悠闲时光", "待机与日常"),
    ("idle-3", "idle-3", "放空一下", "待机与日常"),
    ("drink", "drink", "喝口水", "待机与日常"),
    ("stretch", "stretch", "伸懒腰", "待机与日常"),
    ("yawn", "yawn", "打哈欠", "待机与日常"),
    ("hum", "hum", "哼歌应援", "待机与日常"),
    ("sleep", "sleeping", "安睡", "待机与日常"),
    ("thinking", "thinking", "思考中", "任务"),
    ("reading", "reading", "翻阅代码", "任务"),
    ("writing", "writing", "专注编写", "任务"),
    ("working", "running", "执行任务", "任务"),
    ("searching", "searching", "检索资料", "任务"),
    ("delegating", "delegating", "分身协作", "任务"),
    ("compact", "compact", "整理上下文", "任务"),
    ("listening", "listening", "倾听指令", "任务"),
    ("asking", "asking", "等待确认", "任务"),
    ("happy", "happy", "任务完成", "任务"),
    ("warning", "tired", "额度告急", "任务"),
    ("oops", "oops", "遇到异常", "任务"),
    ("quota", "update", "额度更新", "任务"),
    ("touch", "pat", "摸头开心", "互动"),
    ("drag", "surprised", "拎起惊讶", "互动"),
    ("landing", "dizzy", "落地晕乎", "互动"),
]

ACTIONS = {
    "idle": ["idle"],
    "started": ["listening"],
    "thinking": ["thinking"],
    "reading": ["reading"],
    "editing": ["writing"],
    "replying": ["writing"],
    "working": ["working"],
    "searching": ["searching"],
    "delegating": ["delegating"],
    "compacting": ["compact"],
    "waiting": ["asking"],
    "happy": ["happy"],
    "warning": ["warning"],
    "error": ["oops"],
    "quota": ["quota"],
    "touch": ["touch"],
    "drag": ["drag"],
    "landing": ["landing"],
    "sleep": ["sleep"],
    "music": ["hum"],
    "random": ["idle-2", "idle-3", "drink", "stretch", "yawn", "hum"],
}

ROLES = [
    {
        "upstream": "gpt",
        "name": "GPT",
        "pack_dir": ASSETS / "dragon_pack",
        "static_png": ASSETS / "dragon.png",
        "author": "CrossPet (lokicorvus & contributors) / ZipZipPipe",
        "credits": (
            "CrossPet (lokicorvus & contributors) / 「御姐白龙」设定：B站 ZipZipPipe。"
            "离线适配 CrossPet 网页动作时序为 TriPet 透明 WebP 动作包，按 CC BY-NC-SA 4.0 共享。"
        ),
    },
    {
        "upstream": "gemini",
        "name": "Gemini",
        "pack_dir": ASSETS / "starcat_pack",
        "static_png": ASSETS / "cat.png",
        "extra_pngs": {
            "cat-working.png": "running",
            "cat-happy.png": "happy",
            "cat-sleep.png": "sleeping",
        },
        "author": "CrossPet (lokicorvus & contributors)",
        "credits": (
            "CrossPet (lokicorvus & contributors) / Gemini 娘社区设定。"
            "离线适配 CrossPet 网页动作时序为 TriPet 透明 WebP 动作包，按 CC BY-NC-SA 4.0 共享。"
        ),
    },
    {
        "upstream": "deepseek",
        "name": "DeepSeek",
        "pack_dir": ASSETS / "whale_pack",
        "static_png": ASSETS / "whale.png",
        "author": "CrossPet (lokicorvus & contributors) / 上善无形 / ZipZipPipe",
        "credits": (
            "CrossPet (lokicorvus & contributors) / 原型「溟月」上善无形 (CC BY-NC-SA 4.0) / "
            "深蓝女仆鲸鱼娘设定：B站 ZipZipPipe。"
            "离线适配 CrossPet 网页动作时序为 TriPet 透明 WebP 动作包，按 CC BY-NC-SA 4.0 共享。"
        ),
    },
]


def _chunk(tag: bytes, data: bytes) -> bytes:
    return tag + struct.pack("<I", len(data)) + data + (b"\0" * (len(data) % 2))


def _u24(val: int) -> bytes:
    return int(val).to_bytes(3, "little")


def _ease(t: float) -> float:
    return (1.0 - math.cos(t * math.pi)) / 2.0


def _lerp(t: float, vals: list[float]) -> float:
    i = min(len(vals) - 2, int(t * (len(vals) - 1)))
    return vals[i] + (vals[i + 1] - vals[i]) * _ease(t * (len(vals) - 1) - i)


def _pose(motion_kind: str, t: float) -> tuple[float, float, float, float, float]:
    x = y = angle = 0.0
    sx = sy = 1.0
    p = _ease(t * 2.0)
    if motion_kind in ("bob", "hop", "quick"):
        y = -p * {"bob": 0.025, "hop": 0.05, "quick": 0.018}[motion_kind]
    if motion_kind in ("rock", "sway", "dizzy"):
        angle = (p * 2.0 - 1.0) * (6.0 if motion_kind == "dizzy" else 2.5)
    if motion_kind == "slow":
        y = -0.008 * p
        sx = 1.0 + 0.01 * p
        sy = 1.0 + 0.015 * p
    if motion_kind == "jump":
        y = -0.09 * p
        sx = 1.02 - 0.04 * p
        sy = 0.98 + 0.04 * p
    if motion_kind == "float":
        y = -0.04 - 0.06 * p
        angle = 3.0 * p - 1.5
    if motion_kind == "shake":
        x = _lerp(min(1.0, 2.0 * t), [0.0, -0.03, 0.03, -0.02, 0.02, 0.0])
    if motion_kind == "angry":
        x = _lerp(t, [0.0, -0.012, 0.012, -0.008, 0.0])
        y = _lerp(t, [0.0, 0.004, -0.004, -0.003, 0.0])
    if motion_kind == "squish":
        sx = 1.0 - 0.04 * p
        sy = 1.0 + 0.05 * p
    if motion_kind == "gift":
        a = t * PERIODS[motion_kind]
        if a > 0.65:
            return _pose("hop", (a - 0.65) / 1.1)
        y = _lerp(a / 0.65, [0.03, -0.09, 0.0])
        sx = _lerp(a / 0.65, [1.05, 0.97, 1.0])
        sy = _lerp(a / 0.65, [0.93, 1.04, 1.0])
    if motion_kind == "jolt":
        a = t * PERIODS[motion_kind]
        if a > 0.55:
            return _pose("bob", (a - 0.55) / 3.2)
        x = _lerp(a / 0.55, [0.0, -0.03, 0.01, 0.0])
        y = _lerp(a / 0.55, [0.0, -0.04, 0.0, 0.0])
        angle = _lerp(a / 0.55, [0.0, -4.0, 1.5, 0.0])
    return x, y, angle, sx, sy


def _encode_frame(img: QImage, quality: int) -> bytes:
    buf = io.BytesIO()
    pil = Image.frombytes("RGBA", (CANVAS, CANVAS), bytes(img.bits()))
    pil.save(buf, "WEBP", quality=quality, method=4)
    data = buf.getvalue()[12:]
    if data[:4] == b"VP8X":
        data = data[18:]
    if data[:4] not in (b"ALPH", b"VP8L", b"VP8 "):
        raise ValueError(f"Unexpected WebP payload chunk: {data[:4]!r}")
    return data


def _draw_canvas(src: QImage, x: float, y: float, ang: float, sx: float, sy: float) -> QImage:
    w = DRAW_H * src.width() / src.height()
    img = QImage(CANVAS, CANVAS, QImage.Format.Format_RGBA8888)
    img.fill(Qt.GlobalColor.transparent)
    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    painter.translate(CANVAS / 2.0 + x * w, CANVAS - 6.0 + y * DRAW_H)
    painter.rotate(ang)
    painter.scale(sx, sy)
    painter.drawImage(QRectF(-w / 2.0, -DRAW_H, w, DRAW_H), src)
    painter.end()
    return img


def _render_clip(task: tuple[str, str, str, int]) -> tuple[str, int]:
    src_path, out_path, motion_kind, quality = task
    src = QImage(src_path)
    if src.isNull() or not src.hasAlphaChannel():
        raise ValueError(f"Invalid transparent source image: {src_path}")
    cycle = PERIODS[motion_kind]
    n = max(4, round(cycle * FPS))
    dims = _u24(CANVAS - 1) * 2
    parts = [b"WEBP", _chunk(b"VP8X", b"\x12\0\0\0" + dims), _chunk(b"ANIM", bytes(6))]
    cache: dict[tuple[float, ...], bytes] = {}
    for i in range(n):
        v = _pose(motion_kind, i / n)
        tag = tuple(round(r, 6) for r in v)
        if tag not in cache:
            img = _draw_canvas(src, *v)
            cache[tag] = _encode_frame(img, quality)
        ms = round((i + 1) * cycle * 1000 / n) - round(i * cycle * 1000 / n)
        parts.append(_chunk(b"ANMF", bytes(6) + dims + _u24(ms) + b"\x03" + cache[tag]))
    raw = _chunk(b"RIFF", b"".join(parts))
    Path(out_path).write_bytes(raw)
    return Path(out_path).name, len(raw)


def _render_bridge(
    src_a: Path,
    src_b: Path,
    out_path: Path,
    *,
    frames: int = 5,
    lift_px: float = 0.0,
    quality: int = QUALITY,
) -> tuple[str, int]:
    img_a = QImage(str(src_a))
    img_b = QImage(str(src_b))
    w_a = DRAW_H * img_a.width() / img_a.height()
    w_b = DRAW_H * img_b.width() / img_b.height()
    dims = _u24(CANVAS - 1) * 2
    parts = [b"WEBP", _chunk(b"VP8X", b"\x12\0\0\0" + dims), _chunk(b"ANIM", bytes(6))]
    ms = round(1000 / FPS)
    for i in range(frames):
        t = (i + 1) / (frames + 1)
        e = _ease(t)
        canvas = QImage(CANVAS, CANVAS, QImage.Format.Format_RGBA8888)
        canvas.fill(Qt.GlobalColor.transparent)
        painter = QPainter(canvas)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        dy = -lift_px * math.sin(t * math.pi)
        painter.setOpacity(1.0 - e)
        painter.save()
        painter.translate(CANVAS / 2.0, CANVAS - 6.0 + dy)
        painter.drawImage(QRectF(-w_a / 2.0, -DRAW_H, w_a, DRAW_H), img_a)
        painter.restore()
        painter.setOpacity(e)
        painter.save()
        painter.translate(CANVAS / 2.0, CANVAS - 6.0 + dy)
        painter.drawImage(QRectF(-w_b / 2.0, -DRAW_H, w_b, DRAW_H), img_b)
        painter.restore()
        painter.end()
        payload = _encode_frame(canvas, quality)
        parts.append(_chunk(b"ANMF", bytes(6) + dims + _u24(ms) + b"\x03" + payload))
    raw = _chunk(b"RIFF", b"".join(parts))
    out_path.write_bytes(raw)
    return out_path.name, len(raw)


def _save_static_png(src_webp: Path, dest_png: Path) -> None:
    src = QImage(str(src_webp))
    if src.isNull():
        raise ValueError(f"Cannot load {src_webp}")
    canvas = _draw_canvas(src, 0.0, 0.0, 0.0, 1.0, 1.0)
    pil = Image.frombytes("RGBA", (CANVAS, CANVAS), bytes(canvas.bits()))
    pil.save(dest_png, "PNG", optimize=True)


def _sha256(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def ensure_sources() -> tuple[Path, dict[str, str]]:
    root = CACHE / COMMIT
    root.mkdir(parents=True, exist_ok=True)
    html_path = root / "index.html"
    local_html = ROOT / ".local" / "ref074" / "crosspet.html"
    if not html_path.is_file():
        if local_html.is_file():
            shutil.copyfile(local_html, html_path)
        else:
            r = httpx.get(f"{RAW_BASE}/app/web/index.html", timeout=30)
            r.raise_for_status()
            html_path.write_bytes(r.content)

    license_path = root / "LICENSE.md"
    local_lic = ROOT / ".local" / "ref074" / "verified" / "characters" / "LICENSE.md"
    if not license_path.is_file():
        if local_lic.is_file():
            shutil.copyfile(local_lic, license_path)
        else:
            r = httpx.get(f"{RAW_BASE}/characters/LICENSE.md", timeout=30)
            r.raise_for_status()
            license_path.write_bytes(r.content)

    stems = sorted({stem for _, stem, _, _ in CLIPS})
    local_gemini = ROOT / ".local" / "ref074" / "verified" / "characters" / "gemini"
    with httpx.Client(timeout=30) as client:
        for role in ROLES:
            up = role["upstream"]
            folder = root / "characters" / up
            folder.mkdir(parents=True, exist_ok=True)
            for stem in stems:
                target = folder / f"{stem}.webp"
                if target.is_file() and target.stat().st_size > 1024:
                    continue
                if up == "gemini" and (local_gemini / f"{stem}.webp").is_file():
                    shutil.copyfile(local_gemini / f"{stem}.webp", target)
                    continue
                url = f"{RAW_BASE}/characters/{up}/{stem}.webp"
                res = client.get(url)
                res.raise_for_status()
                target.write_bytes(res.content)
            print(f"Sources ready: {up} ({len(stems)} files)")

    motion_block = html_path.read_text(encoding="utf8").split("const MOTION = {")[1].split("}")[0]
    motion = dict(re.findall(r"(\w+): 'm-([a-z]+)'", motion_block))
    return root, motion


def build_all(quality: int = QUALITY) -> None:
    src_root, motion = ensure_sources()

    # Preserve upstream CC BY-NC-SA 4.0 license under third_party/CrossPet/
    tp = ROOT / "third_party" / "CrossPet"
    tp.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src_root / "LICENSE.md", tp / "LICENSE.md")

    total_bytes = 0
    for role in ROLES:
        up = role["upstream"]
        art_dir = src_root / "characters" / up
        pack_dir: Path = role["pack_dir"]
        pack_dir.mkdir(parents=True, exist_ok=True)
        for old in pack_dir.glob("*.webp"):
            old.unlink()

        tasks = []
        for clip_id, stem, _title, _cat in CLIPS:
            m_kind = motion.get(stem, "bob")
            if m_kind not in PERIODS:
                m_kind = "bob"
            tasks.append((str(art_dir / f"{stem}.webp"), str(pack_dir / f"{clip_id}.webp"), m_kind, quality))

        with ProcessPoolExecutor(max_workers=4) as pool:
            rendered = list(pool.map(_render_clip, tasks))

        # Smooth enter/leave bridges for working and drag
        _render_bridge(
            art_dir / "idle.webp", art_dir / "running.webp", pack_dir / "working-in.webp", frames=5, lift_px=4.0, quality=quality
        )
        _render_bridge(
            art_dir / "running.webp", art_dir / "idle.webp", pack_dir / "working-out.webp", frames=5, lift_px=2.0, quality=quality
        )
        _render_bridge(
            art_dir / "idle.webp", art_dir / "surprised.webp", pack_dir / "drag-in.webp", frames=4, lift_px=8.0, quality=quality
        )

        # Static fallback PNGs
        _save_static_png(art_dir / "idle.webp", role["static_png"])
        for png_name, stem in role.get("extra_pngs", {}).items():
            _save_static_png(art_dir / f"{stem}.webp", ASSETS / png_name)

        clip_entries = []
        for clip_id, _stem, title, cat in CLIPS:
            entry: dict[str, object] = {
                "id": clip_id,
                "name": title,
                "category": cat,
                "file": f"{clip_id}.webp",
                "fps": FPS,
            }
            if clip_id == "working":
                entry["enter"] = "working-in.webp"
                entry["leave"] = "working-out.webp"
            elif clip_id == "drag":
                entry["enter"] = "drag-in.webp"
            clip_entries.append(entry)

        checksums = {p.name: _sha256(p) for p in sorted(pack_dir.glob("*.webp"))}
        manifest = {
            "schema": "tripet.pack.v1",
            "version": PACK_VERSION,
            "name": role["name"],
            "author": role["author"],
            "license": "CC BY-NC-SA 4.0",
            "source": f"{TREE_BASE}/{up}",
            "credits": role["credits"],
            "clips": clip_entries,
            "actions": ACTIONS,
            "checksums": checksums,
        }
        (pack_dir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
        )
        pack_bytes = sum(p.stat().st_size for p in pack_dir.glob("*.webp"))
        total_bytes += pack_bytes
        print(
            f"Built {role['name']} -> {pack_dir.name}: {len(clip_entries)} clips, "
            f"{len(checksums)} webps ({pack_bytes / 1048576:.2f} MiB), rendered={len(rendered)}"
        )

    print(f"Total bundled 3-pack WebP size: {total_bytes / 1048576:.2f} MiB")


def main() -> int:
    parser = argparse.ArgumentParser(description="Build 3 bundled CrossPet-adapted TriPet packs.")
    parser.add_argument("--quality", type=int, default=QUALITY, help="WebP quality (default 82).")
    args = parser.parse_args()
    build_all(quality=args.quality)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Resolve installed animation packs read-only. No external code or video player is run."""

import json
import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QStandardPaths

DRAGON = "GPT"
STARCAT = "Gemini"
WHALE = "DeepSeek"
LEGACY_NAMES = {"白龙娘": DRAGON, "星猫娘": STARCAT, "鲸鱼女仆": WHALE}
LEGACY_REVERSE = {v: k for k, v in LEGACY_NAMES.items()}
FOLDER = "dsh-pet-standalone-webm-chat"
BUNDLED_DRAGON = Path(__file__).resolve().parents[1] / "assets" / "dragon_pack"
BUNDLED_STARCAT = Path(__file__).resolve().parents[1] / "assets" / "starcat_pack"
BUNDLED_WHALE = Path(__file__).resolve().parents[1] / "assets" / "whale_pack"
BUNDLED_PACKS = {
    DRAGON: BUNDLED_DRAGON,
    STARCAT: BUNDLED_STARCAT,
    WHALE: BUNDLED_WHALE,
}


@dataclass(frozen=True)
class Clip:
    title: str
    path: Path
    category: str
    count: int = 0
    fps: float = 24
    enter: Path | None = None
    leave: Path | None = None

    def file(self, index=0):
        return self.path / f"f_{index + 1:04d}.webp" if self.count else self.path


# Explicit fallback chain when a custom/minimal character pack omits fine-grained task modes.
ACTION_FALLBACKS = {
    "reading": ("thinking", "working", "idle"),
    "searching": ("working", "thinking", "idle"),
    "delegating": ("working", "thinking", "idle"),
    "compacting": ("thinking", "working", "idle"),
    "started": ("working", "happy", "idle"),
    "editing": ("working", "thinking", "idle"),
    "replying": ("thinking", "working", "idle"),
    "waiting": ("warning", "thinking", "idle"),
    "error": ("warning", "idle"),
    "music": ("happy", "idle"),
}


@dataclass
class Pack:
    name: str
    clips: dict[str, Clip]
    actions: dict[str, tuple[str, ...]]
    origin: str = "local"
    schema: str = ""
    version: str = ""
    root: Path | None = None
    license: str = ""
    author: str = ""
    checksums: dict[str, str] = field(default_factory=dict)

    @property
    def idle(self):
        return self.clips["idle"]

    def choices(self, mode):
        for candidate in (mode, *ACTION_FALLBACKS.get(mode, ())):
            choices = [key for key in self.actions.get(candidate, ()) if key in self.clips]
            if choices:
                return choices
            if candidate in self.clips:
                return [candidate]
        return []


def read_meta(path):
    if path.stat().st_size > 1024 * 1024:
        raise ValueError("清单过大")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except RecursionError as exc:
        raise ValueError("清单嵌套过深") from exc
    if not isinstance(data, dict):
        raise TypeError("无效清单")
    return data


@lru_cache(maxsize=6)
def dragon_pack(path):
    manifest = read_meta(path)
    clips = {}
    for group, entries in [
        ("待机与互动", [manifest["idle"], *manifest.get("additionalIdleAnimations", [])]),
        ("任务", manifest.get("workAnimations", [])),
        ("表情与互动", manifest.get("variants", [])),
        (
            "待机与互动",
            [manifest.get(k) for k in ("dragAnimation", "landingAnimation", "quotaAnimation")],
        ),
    ]:
        for item in entries:
            if not isinstance(item, dict):
                continue
            rel = item.get("playbackFile") or item.get("file")
            if not isinstance(rel, str) or not item.get("id"):
                continue
            target = (path.parent / rel).resolve()
            if (
                target.suffix.lower() != ".webp"
                or not target.is_relative_to(path.parent.resolve())
                or not target.is_file()
            ):
                continue
            key = str(item["id"])
            title = item.get("name") or {
                "idle": "日常待机",
                "drag": "拖拽",
                "landing": "落地",
                "quota": "查阅额度",
            }.get(key, key)
            clips[key] = Clip(str(title), target, group)
    if "idle" not in clips:
        raise ValueError("缺少白龙待机动画")
    return Pack(
        DRAGON,
        clips,
        {
            # 互动与物理反馈
            "touch": ("01", "08", "09", "20", "05", "13", "04"),
            "drag": ("drag",),
            "landing": ("landing",),
            # 任务全生命周期（收到任务 → 思考 → 执行/编辑 → 回复 → 等待确认/异常/完成）
            "started": ("work01",),
            "thinking": ("work04", "work05", "04"),
            "working": ("work02",),
            "editing": ("work03", "work02"),
            "replying": ("04", "work03", "01"),
            "waiting": ("work05", "01"),
            "error": ("13", "09"),
            "warning": ("13", "work05"),
            "happy": ("18", "05"),
            # 额度、音乐与日常
            "sleep": ("14",),
            "quota": ("quota",),
            "balance": ("quota",),
            "music": ("18", "05", "01", "idle2"),
            "random": ("idle2", "17", "22", "24", "25", "26", "21"),
        },
        root=path.parent.resolve(),
    )


@lru_cache(maxsize=6)
def whale_pack(root):
    clips = {}
    groups = {
        "idle": "待机",
        "click": "点击",
        "drag": "拖拽",
        "random": "日常",
        "move": "移动",
        "turn": "转身",
        "events": "余额",
    }
    for category, group in groups.items():
        part = root / category
        if category == "events":
            part = part / "balance"
        for path in sorted(part.glob("*/meta.json")):
            try:
                meta = read_meta(path)
                count = int(meta["frames"])
                fps = float(meta["fps"])
                if not 1 <= count <= 600 or not 1 <= fps <= 60:
                    continue
                title = Path(meta["source"]).stem
                key = "idle" if category == "idle" else "drag" if category == "drag" else title
                section = whale_category(title) if category == "random" else group
                clip = Clip(title, path.parent, section, count, fps)
                if clip.file().is_file() and clip.file(count - 1).is_file():
                    clips[key] = clip
            except (KeyError, OSError, TypeError, ValueError, OverflowError):
                continue
    if "idle" not in clips:
        raise ValueError("缺少鲸鱼待机序列")
    return Pack(
        WHALE,
        clips,
        {
            # 互动与物理反馈
            "touch": tuple(k for k, v in clips.items() if v.category == "点击"),
            "drag": ("drag",),
            # 任务全生命周期（收到任务 → 思考 → 执行/编辑 → 回复 → 等待确认/异常/完成）
            "started": ("点击回应-元气挥手",),
            "thinking": ("工作状态-思考冒泡", "深度思考碎碎念", "碎碎念-对屏碎碎念"),
            "working": ("工作状态-忙碌点按", "工作状态-清点归档"),
            "editing": ("写代码", "轻快记录"),
            "replying": ("轻快记录", "碎碎念-对屏碎碎念"),
            "waiting": ("工作状态-原地踱步张望",),
            "error": ("工作状态-垂头叹气冒汗",),
            "warning": ("工作状态-垂头叹气冒汗", "余额-数金皱眉"),
            "happy": ("工作状态-雀跃庆祝", "点击回应-开心跃动"),
            # 额度、音乐与日常
            "sleep": ("原地小憩沉眠", "哈欠连天", "打瞌睡被惊醒"),
            "balance": ("余额-数金皱眉",),
            "music": (
                "悠闲哼歌",
                "轻快摇摆舞",
                "可爱宅舞",
                "优雅女仆舞",
                "小提琴演奏",
                "吹笛子",
            ),
            "random": (
                "超大伸懒腰",
                "吃白饭",
                "女仆屈膝礼仪",
                "鲸鱼吐泡泡特效",
                "撸猫",
                "轻快摇摆舞",
                "优雅女仆舞",
                "照镜子",
                "偷吃零食被抓住",
            ),
        },
        root=root.resolve(),
    )


def whale_category(title):
    if title.startswith(("工作状态", "写代码", "轻快记录", "深度思考")):
        return "工作"
    if title.startswith(("吃", "偷吃", "大口吃", "涮火锅")):
        return "美食"
    if any(t in title for t in ("舞", "演奏", "吉他", "魔术", "哼歌", "吹笛", "抛接")):
        return "才艺"
    if any(
        t in title
        for t in (
            "重阳",
            "烟花",
            "茱萸",
            "福字",
            "雪人",
            "红包",
            "中秋",
            "圣诞",
            "孔明灯",
            "河灯",
            "乞巧",
            "南瓜",
            "舞狮",
        )
    ):
        return "节日"
    if any(t in title for t in ("玩", "棋", "秋千", "陀螺", "毽子", "木马", "风筝", "吹气球", "撸猫")):
        return "玩耍"
    if any(
        t in title
        for t in ("困", "哈欠", "瞌睡", "眠", "碎碎念", "刷牙", "懒腰", "镜子", "发呆", "摇扇")
    ):
        return "休息"
    return "日常"


@lru_cache(maxsize=6)
def tripet_pack(path, expected_name=STARCAT, origin="local", *, revision=None):
    manifest = read_meta(path)
    if manifest.get("schema") != "tripet.pack.v1":
        raise ValueError("不支持的动作包清单版本")
    root = path.parent.resolve()
    clips = {}
    entries = manifest.get("clips")
    if not isinstance(entries, list) or len(entries) > 256:
        raise ValueError("动作清单无效或超过 256 项")
    for item in entries:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        key = str(item["id"])
        title = str(item.get("name") or key)
        category = str(item.get("category") or "待机与互动")
        if isinstance(item.get("dir"), str):
            folder = (path.parent / item["dir"]).resolve()
            try:
                count = int(item.get("frames", 0))
                fps = float(item.get("fps", 24))
            except (TypeError, ValueError, OverflowError):
                continue
            if (
                not folder.is_relative_to(root)
                or not folder.is_dir()
                or not 1 <= count <= 600
                or not 1 <= fps <= 60
            ):
                continue
            clip = Clip(title, folder, category, count, fps)
            if clip.file().is_file() and clip.file(count - 1).is_file():
                clips[key] = clip
        elif isinstance(item.get("file"), str):
            target = (path.parent / item["file"]).resolve()
            if (
                target.suffix.lower() != ".webp"
                or not target.is_relative_to(root)
                or not target.is_file()
            ):
                continue
            # WebP timing is encoded in the file. Ignore inaccurate manifest timing.
            bridges = {}
            for bridge_key in ("enter", "leave"):
                rel = item.get(bridge_key)
                if isinstance(rel, str):
                    bridge = (root / rel).resolve()
                    if (
                        bridge.is_relative_to(root)
                        and bridge.suffix.lower() == ".webp"
                        and bridge.is_file()
                    ):
                        bridges[bridge_key] = bridge
            clips[key] = Clip(title, target, category, **bridges)
    if "idle" not in clips:
        raise ValueError("缺少待机动画 idle")
    raw_actions = manifest.get("actions", {})
    actions = {}
    if isinstance(raw_actions, dict):
        for mode, keys in raw_actions.items():
            if isinstance(keys, list):
                actions[str(mode)] = tuple(str(k) for k in keys if str(k) in clips)
    raw_checksums = manifest.get("checksums", {})
    checksums = (
        {
            str(k): str(v).lower()
            for k, v in raw_checksums.items()
            if isinstance(k, str) and isinstance(v, str) and v.strip()
        }
        if isinstance(raw_checksums, dict)
        else {}
    )
    version = str(manifest.get("version") or "").strip()[:32]
    license_name = str(manifest.get("license") or "").strip()[:120]
    author = str(manifest.get("author") or "").strip()[:64]
    return Pack(
        str(manifest.get("name") or expected_name),
        clips,
        actions,
        origin=origin,
        schema=manifest["schema"],
        version=version,
        root=root,
        license=license_name,
        author=author,
        checksums=checksums,
    )


def declared_role(name):
    """Recognize canonical and legacy character names without reserving generic pack names."""
    key = name.strip().casefold()
    for role, legacy in LEGACY_REVERSE.items():
        if key in (role.casefold(), legacy.casefold()):
            return role
    return None


def _find_tripet_pack(name, base, extra_subs):
    bundled = BUNDLED_PACKS.get(name)
    candidates = [base / "manifest.json", *(base / sub / "manifest.json" for sub in extra_subs)]
    for path in candidates:
        if path.is_file():
            try:
                origin = (
                    "bundled"
                    if bundled is not None and path.parent.resolve() == bundled.resolve()
                    else "local"
                )
                pack = tripet_pack(path, name, origin=origin)
                if declared_role(pack.name) in (None, name):
                    return pack
            except (ValueError, KeyError, TypeError, OSError):
                continue
    return None


def find_pack(name, base):
    if name == DRAGON:
        choices = [base / "素材清单.json", base / "outputs/白龙桌宠素材/素材清单.json"]
        choices.extend(
            sorted(
                base.glob("versions/*/outputs/白龙桌宠素材/素材清单.json"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
        )
        for path in choices:
            if path.is_file():
                try:
                    return dragon_pack(path)
                except (ValueError, KeyError, TypeError, OSError):
                    continue
        found = _find_tripet_pack(DRAGON, base, ("dragon", "packs/dragon", "dragon_pack"))
        if found is not None:
            return found
    if name == WHALE:
        for root in (base / "_internal/assets/characters/shenshen/frameseq", base / "frameseq", base):
            if (root / "idle").is_dir():
                try:
                    return whale_pack(root)
                except (ValueError, KeyError, TypeError, OSError):
                    continue
        found = _find_tripet_pack(WHALE, base, ("whale", "packs/whale", "whale_pack"))
        if found is not None:
            return found
    if name == STARCAT:
        found = _find_tripet_pack(STARCAT, base, ("starcat", "packs/starcat", "starcat_pack"))
        if found is not None:
            return found
    raise ValueError("未找到匹配的角色素材，请检查目录。")


def installed(store):
    if store.get("local_packs", True) is False:
        return {}
    docs = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
    external_defaults = {
        DRAGON: Path(os.environ["LOCALAPPDATA"]) / "Programs/BailongEnhanced",
        WHALE: Path(docs or Path.home() / "Documents") / FOLDER,
        STARCAT: store.folder / "packs" / "starcat",
    }
    result = {}
    for name in (DRAGON, WHALE, STARCAT):
        custom = store.get("pack/" + name) or store.get("pack/" + LEGACY_REVERSE[name])
        if custom == ":builtin:":
            continue
        candidates = []
        if custom == ":bundled:":
            candidates.append(BUNDLED_PACKS[name])
        else:
            if isinstance(custom, str) and custom:
                candidates.append(Path(custom))
            candidates.append(external_defaults[name])
            candidates.append(BUNDLED_PACKS[name])
        for base in candidates:
            try:
                result[name] = find_pack(name, base)
                break
            except (OSError, ValueError, KeyError, TypeError):
                continue
    return result

"""Character pack validation, SHA-256 integrity, smart detection, lifecycle and cache maintenance."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from PySide6.QtGui import QImageReader, QPixmapCache

from .arrangement import Arrangement
from .frame_cache import FrameCache
from .local_packs import (
    ACTION_FALLBACKS,
    BUNDLED_STARCAT,
    DRAGON,
    LEGACY_REVERSE,
    STARCAT,
    WHALE,
    Pack,
    dragon_pack,
    find_pack,
    installed,
    read_meta,
    tripet_pack,
    whale_pack,
)

INSTALL_META = ".tripet_install.json"
STAGING_PREFIX = "tripet-import-"
MAX_ZIP_BYTES = 256 * 1024**2
MAX_UNPACKED_BYTES = 512 * 1024**2
MAX_FILE_BYTES = 80 * 1024**2
MAX_FILES = 6000
MAX_CLIPS = 256
MAX_DECODE_PIXELS = 1_200_000_000
MAX_BRIDGE_FRAMES = 30
CORE_ACTIONS = ("idle", "thinking", "working", "happy", "warning", "touch", "drag", "sleep")
SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
FOLDER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SIZE_CACHE: dict[tuple, int] = {}
FAST_FILE_LIMIT = 64


@dataclass(frozen=True)
class ValidationIssue:
    severity: str  # "error" | "warning"
    code: str
    message: str
    path: str = ""


@dataclass
class ValidationReport:
    ok: bool
    schema: str = ""
    name: str = ""
    version: str = ""
    license: str = ""
    clip_count: int = 0
    file_count: int = 0
    total_bytes: int = 0
    decode_pixels: int = 0
    source_sha256: str = ""
    files_sha256: dict[str, str] = field(default_factory=dict)
    fallbacks: dict[str, str] = field(default_factory=dict)
    issues: list[ValidationIssue] = field(default_factory=list)

    @property
    def errors(self) -> list[ValidationIssue]:
        return [i for i in self.issues if i.severity == "error"]

    @property
    def warnings(self) -> list[ValidationIssue]:
        return [i for i in self.issues if i.severity == "warning"]

    def first_error(self) -> str:
        return self.errors[0].message if self.errors else ""


@dataclass
class IntegrityReport:
    ok: bool
    summary: str
    checked_files: int = 0
    checksum_verified: int = 0
    total_bytes: int = 0
    fingerprint: str = ""
    issues: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class DetectedPack:
    kind: str  # "dragon" | "whale" | "tripet"
    role: str | None  # DRAGON | WHALE | STARCAT | None (custom importable)
    root: Path
    manifest: Path | None
    name: str
    clip_count: int
    version: str = ""
    disk_bytes: int = 0


@dataclass
class PackRecord:
    uid: str
    name: str
    kind: str  # "builtin" | "import_pack" | "import_image"
    source_label: str
    clip_count: int
    version: str
    disk_bytes: int
    source: Pack | Path
    folder_id: str = ""
    saved_path: str = ""
    fingerprint: str = ""
    missing_arrange: list[str] = field(default_factory=list)
    can_restore_default: bool = False
    can_update: bool = False
    can_uninstall: bool = False


@dataclass(frozen=True)
class QuarantinedPack:
    folder_id: str
    name: str
    reason: str
    disk_bytes: int


def file_sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def format_bytes(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024**2:
        return f"{size / 1024:.1f} KiB"
    return f"{size / 1048576:.1f} MiB"


def _is_link(path: Path) -> bool:
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def _safe_rel(raw: str) -> PurePosixPath | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    if ":" in raw or "\\" in raw or any(ord(c) < 32 for c in raw):
        return None
    p = PurePosixPath(raw)
    if p.is_absolute() or not p.parts or ".." in p.parts or len(p.parts) > 6:
        return None
    if any(PureWindowsPath(seg).is_reserved() or seg.endswith((" ", ".")) for seg in p.parts):
        return None
    return p


def _dir_bytes(root: Path) -> int:
    total = 0
    if not root.exists() or _is_link(root):
        return 0
    if root.is_file():
        with suppress(OSError):
            return root.stat().st_size
        return 0
    for dirpath, dirnames, filenames in os.walk(root):
        dp = Path(dirpath)
        dirnames[:] = [d for d in dirnames if not _is_link(dp / d)]
        for fn in filenames:
            fp = dp / fn
            if _is_link(fp):
                continue
            with suppress(OSError):
                total += fp.stat().st_size
    return total


def _pack_size_key(source: Pack | Path) -> tuple:
    if isinstance(source, Path):
        return ("path", str(source))
    return ("pack", source.origin, str(source.root or ""), len(source.clips), sum(c.count or 1 for c in source.clips.values()))


def _pack_file_count(source: Pack) -> int:
    return sum((c.count or 1) + int(c.enter is not None) + int(c.leave is not None) for c in source.clips.values())


def pack_disk_bytes(source: Pack | Path, *, fast: bool = False) -> int:
    """Return byte size of a pack/image. When fast=True, returns -1 for uncached large sequence packs."""
    key = _pack_size_key(source)
    cached = _SIZE_CACHE.get(key)
    if cached is not None:
        return cached
    if isinstance(source, Path):
        if _is_link(source):
            return 0
        with suppress(OSError):
            size = source.stat().st_size if source.is_file() else _dir_bytes(source)
            _SIZE_CACHE[key] = size
            return size
        return 0
    if fast and _pack_file_count(source) > FAST_FILE_LIMIT:
        return -1
    seen: set[Path] = set()
    total = 0
    if source.root is not None:
        for meta_name in ("manifest.json", "素材清单.json", INSTALL_META):
            mp = source.root / meta_name
            if mp.is_file() and not _is_link(mp):
                seen.add(mp)
                with suppress(OSError):
                    total += mp.stat().st_size
    for clip in source.clips.values():
        if clip.count:
            if clip.path in seen:
                continue
            seen.add(clip.path)
            if clip.path.is_dir() and not _is_link(clip.path):
                with suppress(OSError):
                    for entry in os.scandir(clip.path):
                        if entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
        else:
            for f in (clip.path, clip.enter, clip.leave):
                if f is None or f in seen or _is_link(f):
                    continue
                seen.add(f)
                with suppress(OSError):
                    total += f.stat().st_size
    _SIZE_CACHE[key] = total
    return total


def warm_pack_sizes(sources: list[Pack | Path]) -> dict[tuple, int]:
    """Compute disk sizes in a background worker and populate the in-memory cache."""
    result = {}
    for src in sources:
        result[_pack_size_key(src)] = pack_disk_bytes(src, fast=False)
    return result


def compute_pack_checksums(manifest_path: Path) -> dict[str, str]:
    root = manifest_path.parent.resolve()
    data = read_meta(manifest_path)
    clips = data.get("clips")
    if not isinstance(clips, list):
        return {}
    result: dict[str, str] = {}
    for item in clips:
        if not isinstance(item, dict):
            continue
        for field_name in ("file", "enter", "leave"):
            rel = item.get(field_name)
            if isinstance(rel, str):
                target = (root / rel).resolve()
                if target.is_relative_to(root) and target.is_file() and not _is_link(target):
                    key = target.relative_to(root).as_posix()
                    if key not in result:
                        result[key] = file_sha256(target)
        if isinstance(item.get("dir"), str):
            count = item.get("frames", 0)
            if type(count) is int and 1 <= count <= 600:
                for i in range(1, count + 1):
                    target = (root / item["dir"] / f"f_{i:04d}.webp").resolve()
                    if target.is_relative_to(root) and target.is_file() and not _is_link(target):
                        key = target.relative_to(root).as_posix()
                        if key not in result:
                            result[key] = file_sha256(target)
    return dict(sorted(result.items()))


def write_install_meta(
    folder: Path,
    *,
    kind: str,
    version: str = "",
    source_sha256: str = "",
    files_sha256: dict[str, str] | None = None,
) -> Path:
    meta = {
        "kind": kind,
        "version": version,
        "installed_at": int(time.time()),
        "source_sha256": source_sha256,
        "files_sha256": dict(sorted((files_sha256 or {}).items())),
    }
    target = folder / INSTALL_META
    target.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf8")
    return target


def read_install_meta(folder: Path) -> dict:
    path = folder / INSTALL_META
    if not path.is_file() or _is_link(path):
        return {}
    try:
        return read_meta(path)
    except (OSError, TypeError, ValueError):
        return {}


def _fingerprint_from_files(files_sha256: dict[str, str]) -> str:
    h = hashlib.sha256()
    for k, v in sorted(files_sha256.items()):
        h.update(f"{k}:{v}\n".encode())
    return h.hexdigest()


def validate_manifest_data(
    data: dict,
    root: Path,
    *,
    verify_frames: bool = True,
    verify_checksums: bool = True,
    source_sha256: str = "",
) -> ValidationReport:
    report = ValidationReport(ok=False, source_sha256=source_sha256)
    root = root.resolve()

    if not isinstance(data, dict):
        report.issues.append(ValidationIssue("error", "manifest_type", "manifest.json 顶层必须为 JSON 对象"))
        return report

    schema = data.get("schema")
    report.schema = str(schema or "")
    if schema != "tripet.pack.v1":
        report.issues.append(
            ValidationIssue(
                "error",
                "schema_unsupported",
                f"不支持的动作包清单版本：{schema!r}（需要 tripet.pack.v1）",
                "manifest.json",
            )
        )
        return report

    raw_name = data.get("name")
    report.name = " ".join(str(raw_name or "").split())[:24] if isinstance(raw_name, str) else ""
    if not report.name:
        report.issues.append(
            ValidationIssue("warning", "missing_name", "未提供角色名称，导入时将使用默认名称", "manifest.json")
        )
    report.version = str(data.get("version") or "").strip()[:32]
    report.license = str(data.get("license") or "").strip()[:120]

    clips_raw = data.get("clips")
    if not isinstance(clips_raw, list) or not clips_raw:
        report.issues.append(ValidationIssue("error", "missing_clips", "缺少动作清单 clips", "manifest.json"))
        return report
    if len(clips_raw) > MAX_CLIPS:
        report.issues.append(
            ValidationIssue(
                "error", "too_many_clips", f"动作数量超过上限（{len(clips_raw)} > {MAX_CLIPS}）", "manifest.json"
            )
        )
        return report

    identifiers: set[str] = set()
    referenced_files: list[tuple[str, Path, bool, bool]] = []  # (rel_posix, abs_path, is_seq, is_bridge)

    for idx, item in enumerate(clips_raw):
        if not isinstance(item, dict):
            report.issues.append(
                ValidationIssue("error", "invalid_clip", f"manifest.json：第 {idx + 1} 项不是有效的动作对象")
            )
            continue
        key = item.get("id")
        if not isinstance(key, str) or not key.strip():
            report.issues.append(
                ValidationIssue("error", "empty_clip_id", f"manifest.json：第 {idx + 1} 项动作 ID 为空")
            )
            continue
        if key in identifiers:
            report.issues.append(
                ValidationIssue("error", "duplicate_clip_id", f"manifest.json：动作 ID 重复（{key}）")
            )
            continue
        identifiers.add(key)

        has_file = "file" in item
        has_dir = "dir" in item
        if not has_file and not has_dir:
            report.issues.append(
                ValidationIssue("error", "missing_source", f"manifest.json · {key}：缺少 file 或 dir 字段")
            )
            continue
        if has_file and has_dir:
            report.issues.append(
                ValidationIssue("error", "ambiguous_source", f"manifest.json · {key}：不能同时指定 file 与 dir")
            )
            continue

        for field_name in ("file", "dir", "enter", "leave"):
            if field_name not in item:
                continue
            rel = item[field_name]
            safe = _safe_rel(rel) if isinstance(rel, str) else None
            if safe is None:
                report.issues.append(
                    ValidationIssue(
                        "error",
                        "unsafe_path",
                        f"manifest.json · {key}：动作路径必须位于包内且不含非法字符（{rel!r}）",
                        str(rel),
                    )
                )
                continue
            target = (root / safe.as_posix()).resolve()
            if not target.is_relative_to(root) or _is_link(target):
                report.issues.append(
                    ValidationIssue(
                        "error",
                        "path_escape",
                        f"manifest.json · {key}：动作路径越界或包含符号链接（{rel}）",
                        rel,
                    )
                )
                continue
            if field_name != "dir":
                if target.suffix.lower() != ".webp":
                    report.issues.append(
                        ValidationIssue(
                            "error",
                            "bad_extension",
                            f"{rel}：仅支持 .webp 动作文件",
                            rel,
                        )
                    )
                    continue
                if not target.is_file():
                    report.issues.append(
                        ValidationIssue("error", "missing_file", f"{rel}：找不到动作文件", rel)
                    )
                    continue
                referenced_files.append(
                    (target.relative_to(root).as_posix(), target, False, field_name in ("enter", "leave"))
                )
            else:
                if not target.is_dir():
                    report.issues.append(
                        ValidationIssue("error", "missing_dir", f"{rel}：找不到序列帧目录", rel)
                    )
                    continue
                count = item.get("frames")
                if type(count) is not int or not 1 <= count <= 600:
                    report.issues.append(
                        ValidationIssue(
                            "error", "invalid_frames", f"manifest.json · {key}：帧数须为 1–600", rel
                        )
                    )
                    continue
                fps_raw = item.get("fps", 24)
                try:
                    fps = float(fps_raw)
                except (TypeError, ValueError, OverflowError):
                    fps = 0.0
                if not 1 <= fps <= 60:
                    report.issues.append(
                        ValidationIssue("error", "invalid_fps", f"manifest.json · {key}：帧率须为 1–60", rel)
                    )
                    continue
                for frame_idx in range(1, count + 1):
                    frame_rel = f"{safe.as_posix()}/f_{frame_idx:04d}.webp"
                    frame_path = (root / frame_rel).resolve()
                    if (
                        not frame_path.is_relative_to(root)
                        or _is_link(frame_path)
                        or not frame_path.is_file()
                    ):
                        report.issues.append(
                            ValidationIssue("error", "missing_frame", f"{frame_rel}：缺少序列帧", frame_rel)
                        )
                        break
                    referenced_files.append((frame_path.relative_to(root).as_posix(), frame_path, True, False))

    if "idle" not in identifiers:
        report.issues.append(
            ValidationIssue("error", "missing_idle", "manifest.json：缺少 idle 待机动作", "manifest.json")
        )

    if len({entry[1] for entry in referenced_files}) >= MAX_FILES:
        report.issues.append(ValidationIssue("error", "too_many_files", "文件数含清单不得超过 6000"))
    # Verify optional checksums declared in manifest.json
    declared_checksums = data.get("checksums")
    if declared_checksums is not None and not isinstance(declared_checksums, dict):
        report.issues.append(
            ValidationIssue("error", "invalid_checksums", "manifest.json：checksums 必须为键值对象", "manifest.json")
        )
        declared_checksums = {}

    if report.errors:
        return report

    # Unique files check: size, SHA-256 and optional frame decoding
    seen: dict[Path, str] = {}
    total_bytes = 0
    decode_pixels = 0
    # Check the strictest use of a shared file before deduplicating it.
    referenced_files.sort(key=lambda entry: (not entry[2], not entry[3]))
    for rel_posix, abs_path, is_seq, is_bridge in referenced_files:
        if abs_path in seen:
            continue
        try:
            fsize = abs_path.stat().st_size
        except OSError as exc:
            report.issues.append(ValidationIssue("error", "stat_failed", f"{rel_posix}：{exc}", rel_posix))
            continue
        if fsize > MAX_FILE_BYTES:
            report.issues.append(
                ValidationIssue("error", "file_too_large", f"{rel_posix}：单文件超过 80 MB", rel_posix)
            )
            continue
        total_bytes += fsize
        if total_bytes > MAX_UNPACKED_BYTES:
            report.issues.append(
                ValidationIssue("error", "pack_too_large", "动作包总大小超过 512 MB", rel_posix)
            )
            break
        digest = file_sha256(abs_path)
        seen[abs_path] = digest
        report.files_sha256[rel_posix] = digest

        if verify_frames:
            frame = None
            try:
                frame = FrameCache(abs_path, local_animation=True)
                if frame.kind != "webp":
                    raise ValueError("帧格式必须为 WebP")
                if is_seq and frame.count > 1:
                    raise ValueError("序列帧单文件不能为多帧动图")
                if is_bridge and frame.count > MAX_BRIDGE_FRAMES:
                    raise ValueError(f"过渡片段帧数超过上限（{frame.count} > {MAX_BRIDGE_FRAMES}）")
                decode_pixels += frame.size.width() * frame.size.height() * frame.count
                if decode_pixels > MAX_DECODE_PIXELS:
                    raise ValueError("动作包解码量过大")
                for _ in range(frame.count - 1):
                    frame.advance()
            except (OSError, ValueError) as exc:
                report.issues.append(
                    ValidationIssue("error", "frame_decode", f"{rel_posix}：{exc}", rel_posix)
                )
            finally:
                if frame is not None:
                    frame.close()

    if verify_checksums and isinstance(declared_checksums, dict):
        for rel_raw, expected in declared_checksums.items():
            safe = _safe_rel(rel_raw) if isinstance(rel_raw, str) else None
            if safe is None or not isinstance(expected, str) or not SHA256_RE.match(expected.strip()):
                report.issues.append(
                    ValidationIssue(
                        "error",
                        "bad_checksum_entry",
                        f"manifest.json：checksums 条目无效（{rel_raw!r}）",
                        str(rel_raw),
                    )
                )
                continue
            rel_key = safe.as_posix()
            target = (root / rel_key).resolve()
            if not target.is_relative_to(root) or _is_link(target) or not target.is_file():
                report.issues.append(
                    ValidationIssue("error", "checksum_missing_file", f"{rel_key}：校验清单中的文件缺失", rel_key)
                )
                continue
            actual = report.files_sha256.get(rel_key)
            if actual is None:
                report.issues.append(ValidationIssue(
                    "error", "unused_checksum", f"{rel_key}：校验文件未被动作引用", rel_key
                ))
                continue
            if actual.lower() != expected.strip().lower():
                report.issues.append(
                    ValidationIssue(
                        "error",
                        "checksum_mismatch",
                        f"{rel_key}：SHA-256 校验不匹配，文件可能已损坏或被篡改",
                        rel_key,
                    )
                )

    report.clip_count = len(identifiers)
    report.file_count = len(seen)
    report.total_bytes = total_bytes
    report.decode_pixels = decode_pixels

    # Check action mapping and fallback resolution (advisory warnings only)
    raw_actions = data.get("actions", {})
    actions_map: dict[str, tuple[str, ...]] = {}
    if isinstance(raw_actions, dict):
        for mode, keys in raw_actions.items():
            if isinstance(keys, list):
                valid = tuple(str(k) for k in keys if str(k) in identifiers)
                invalid = [str(k) for k in keys if str(k) not in identifiers]
                if invalid:
                    report.issues.append(
                        ValidationIssue(
                            "warning",
                            "unknown_action_clip",
                            f"actions.{mode} 引用了未定义的动作：{', '.join(invalid)}",
                            "manifest.json",
                        )
                    )
                actions_map[str(mode)] = valid

    for mode in CORE_ACTIONS:
        if actions_map.get(mode):
            report.fallbacks[mode] = actions_map[mode][0]
        elif mode in identifiers:
            report.fallbacks[mode] = mode
        else:
            target = "idle"
            for cand in ACTION_FALLBACKS.get(mode, ()):
                if actions_map.get(cand):
                    target = actions_map[cand][0]
                    break
                if cand in identifiers:
                    target = cand
                    break
            report.fallbacks[mode] = target
            if mode != "idle":
                report.issues.append(
                    ValidationIssue(
                        "warning",
                        "action_fallback",
                        f"未配置 {mode} 动作，运行时将自动回退至 {target}",
                        "manifest.json",
                    )
                )

    report.ok = not report.errors
    return report


def validate_pack_dir(
    path: Path, *, verify_frames: bool = True, verify_checksums: bool = True
) -> ValidationReport:
    folder = Path(path)
    if not folder.is_dir() or _is_link(folder):
        return ValidationReport(
            ok=False,
            issues=[ValidationIssue("error", "not_dir", "请选择有效的本地动作包目录")],
        )
    manifest = folder / "manifest.json"
    if not manifest.is_file():
        candidates = [p for p in folder.glob("*/manifest.json") if p.is_file() and not _is_link(p)]
        if len(candidates) == 1:
            manifest = candidates[0]
        elif len(candidates) > 1:
            return ValidationReport(
                ok=False,
                issues=[ValidationIssue("error", "multi_manifest", "目录下发现多个 manifest.json，请选中具体子目录")],
            )
        else:
            return ValidationReport(
                ok=False,
                issues=[ValidationIssue("error", "no_manifest", "未在目录中找到 manifest.json")],
            )
    try:
        if _is_link(manifest) or _is_link(manifest.parent):
            raise ValueError("清单及其目录不能是链接")
        data = read_meta(manifest)
    except (OSError, ValueError, TypeError) as exc:
        return ValidationReport(
            ok=False,
            issues=[ValidationIssue("error", "manifest_parse", f"manifest.json：{exc}", "manifest.json")],
        )
    return validate_manifest_data(
        data,
        manifest.parent,
        verify_frames=verify_frames,
        verify_checksums=verify_checksums,
        source_sha256=file_sha256(manifest),
    )


def unpack_zip(path: Path, stage: Path) -> Path:
    path = Path(path)
    if path.stat().st_size > MAX_ZIP_BYTES:
        raise ValueError("压缩包超过 256 MB")
    with ZipFile(path) as z:
        files = z.infolist()
        if len(files) > MAX_FILES or sum(f.file_size for f in files) > MAX_UNPACKED_BYTES:
            raise ValueError("文件过多或解压后超过 512 MB")
        for entry in files:
            if entry.is_dir():
                continue
            name = _safe_rel(entry.filename)
            if (
                name is None
                or (name.name != "manifest.json" and name.suffix.lower() != ".webp")
                or entry.file_size > MAX_FILE_BYTES
            ):
                raise ValueError(
                    f"{entry.filename[:100]}：仅支持包内 manifest.json 和 WebP 文件，单文件不得超过 80 MB"
                )
            dest = stage.joinpath(*name.parts)
            dest.parent.mkdir(parents=True, exist_ok=True)
            with z.open(entry) as src, dest.open("xb") as out:
                shutil.copyfileobj(src, out)
    manifests = list(stage.rglob("manifest.json"))
    if len(manifests) != 1:
        raise ValueError("动作包需要唯一的 manifest.json")
    return manifests[0]


def validate_pack_zip(
    path: Path, *, verify_frames: bool = True, verify_checksums: bool = True
) -> ValidationReport:
    zip_path = Path(path)
    if not zip_path.is_file() or _is_link(zip_path):
        return ValidationReport(
            ok=False,
            issues=[ValidationIssue("error", "not_file", "找不到指定的 ZIP 动作包文件")],
        )
    try:
        if zip_path.stat().st_size > MAX_ZIP_BYTES:
            raise OSError("压缩包超过 256 MB")
        zip_sha = file_sha256(zip_path)
    except OSError as exc:
        return ValidationReport(
            ok=False,
            issues=[ValidationIssue("error", "read_failed", f"无法读取压缩包：{exc}")],
        )
    with TemporaryDirectory(prefix=STAGING_PREFIX) as tmp:
        stage = Path(tmp) / "pack"
        try:
            manifest = unpack_zip(zip_path, stage)
        except (BadZipFile, RuntimeError, FileExistsError):
            return ValidationReport(
                ok=False,
                source_sha256=zip_sha,
                issues=[ValidationIssue("error", "bad_zip", "动作包已损坏、加密或包含重复文件")],
            )
        except ValueError as exc:
            return ValidationReport(
                ok=False,
                source_sha256=zip_sha,
                issues=[ValidationIssue("error", "zip_rejected", str(exc))],
            )
        try:
            data = read_meta(manifest)
        except (OSError, ValueError, TypeError) as exc:
            return ValidationReport(
                ok=False,
                source_sha256=zip_sha,
                issues=[ValidationIssue("error", "manifest_parse", f"manifest.json：{exc}", "manifest.json")],
            )
        return validate_manifest_data(
            data,
            manifest.parent,
            verify_frames=verify_frames,
            verify_checksums=verify_checksums,
            source_sha256=zip_sha,
        )


def verify_pack_integrity(source: Pack | Path, *, install_dir: Path | None = None) -> IntegrityReport:
    """Verify file existence, header readability, and SHA-256 integrity for any pack or image pet."""
    issues: list[str] = []
    checked = 0
    checksum_ok = 0
    files_sha: dict[str, str] = {}

    folder = install_dir or (source.parent if isinstance(source, Path) else source.root)
    snapshot = {}
    if folder and (folder / INSTALL_META).exists():
        recorded = read_install_meta(folder).get("files_sha256")
        if not isinstance(recorded, dict) or not recorded or not all(
            _safe_rel(k) and isinstance(v, str) and SHA256_RE.fullmatch(v) for k, v in recorded.items()
        ):
            issues.append("安装校验记录已损坏")
        else:
            snapshot = {k: v.lower() for k, v in recorded.items()}

    if isinstance(source, Path):
        if not source.is_file() or _is_link(source):
            return IntegrityReport(False, "图像文件缺失或无效", issues=["找不到图像文件"])
        checked = 1
        total_bytes = pack_disk_bytes(source)
        digest = file_sha256(source)
        files_sha[source.name] = digest
        if not QImageReader(str(source)).canRead():
            issues.append(f"{source.name}：无法读取图像数据")
        expected = snapshot.get(source.name)
        if snapshot and not expected:
            issues.append("立绘与安装文件清单不一致")
        if expected:
            if expected.lower() == digest.lower():
                checksum_ok += 1
            else:
                issues.append(f"{source.name}：SHA-256 与安装记录不一致")
        ok = not issues
        summary = (
            f"校验通过（{checked} 个文件，SHA-256 {digest[:12]}）"
            if ok
            else f"发现 {len(issues)} 项异常：{issues[0]}"
        )
        return IntegrityReport(ok, summary, checked, checksum_ok, total_bytes, digest, issues)

    root = source.root
    expected_hashes: dict[str, str] = {}
    if source.checksums:
        expected_hashes.update({k: v.lower() for k, v in source.checksums.items()})
    for k, v in snapshot.items():
        if k in expected_hashes and expected_hashes[k] != v:
            issues.append(f"{k}：清单与安装记录不一致")
        expected_hashes[k] = v

    seen: set[Path] = set()
    for clip_id, clip in source.clips.items():
        if clip.count:
            for idx in range(clip.count):
                fp = clip.file(idx)
                if fp in seen:
                    continue
                seen.add(fp)
                checked += 1
                if not fp.is_file() or _is_link(fp):
                    issues.append(f"{clip_id}：缺少帧 {fp.name}")
                    continue
                rel = fp.resolve().relative_to(root).as_posix() if root and fp.resolve().is_relative_to(root) else fp.name
                if rel in expected_hashes:
                    digest = file_sha256(fp)
                    files_sha[rel] = digest
                    if digest.lower() == expected_hashes[rel]:
                        checksum_ok += 1
                    else:
                        issues.append(f"{rel}：SHA-256 不匹配")
                elif idx in (0, clip.count - 1) and not QImageReader(str(fp)).canRead():
                    issues.append(f"{clip_id}：{fp.name} 无法读取")
        else:
            for fp in (clip.path, clip.enter, clip.leave):
                if fp is None or fp in seen:
                    continue
                seen.add(fp)
                checked += 1
                if not fp.is_file() or _is_link(fp):
                    issues.append(f"{clip_id}：缺少文件 {fp.name}")
                    continue
                if not QImageReader(str(fp)).canRead():
                    issues.append(f"{clip_id}：{fp.name} 无法解码")
                rel = fp.resolve().relative_to(root).as_posix() if root and fp.resolve().is_relative_to(root) else fp.name
                digest = file_sha256(fp)
                files_sha[rel] = digest
                if rel in expected_hashes:
                    if digest.lower() == expected_hashes[rel]:
                        checksum_ok += 1
                    else:
                        issues.append(f"{rel}：SHA-256 不匹配")

    # Verify any checksum entry that wasn't referenced by clips
    if root:
        for rel, expected in expected_hashes.items():
            if rel in files_sha:
                continue
            if not _safe_rel(rel):
                issues.append("校验文件路径无效")
                continue
            target = (root / rel).resolve()
            if not target.is_relative_to(root) or not target.is_file():
                issues.append(f"{rel}：校验清单文件缺失")
            else:
                digest = file_sha256(target)
                files_sha[rel] = digest
                if digest.lower() == expected:
                    checksum_ok += 1
                else:
                    issues.append(f"{rel}：SHA-256 不匹配")

    total_bytes = pack_disk_bytes(source)
    fingerprint = _fingerprint_from_files(files_sha) if files_sha else ""
    ok = not issues
    if ok:
        if checksum_ok:
            summary = f"校验通过 · {checked} 个文件（SHA-256 核验 {checksum_ok} 项）"
        else:
            summary = f"结构完整 · {checked} 个文件可读（无内置校验清单）"
    else:
        summary = f"发现 {len(issues)} 项异常：{issues[0]}"
    return IntegrityReport(ok, summary, checked, checksum_ok, total_bytes, fingerprint, issues)


def detect_local_directory(path: Path) -> DetectedPack:
    """Smartly recognize a local directory as GPT/Bailong, DeepSeek/Whale, Gemini/StarCat, or custom tripet.pack.v1."""
    base = Path(path)
    if not base.is_dir() or _is_link(base):
        raise ValueError("请选择有效的本地文件夹")

    # 1. Dragon (external Bailong manifest only; tripet.pack.v1 handled in step 3)
    try:
        pack = find_pack(DRAGON, base)
        if pack.schema != "tripet.pack.v1":
            return DetectedPack(
                kind="dragon",
                role=DRAGON,
                root=pack.root or base,
                manifest=(pack.root / "素材清单.json") if pack.root else None,
                name=DRAGON,
                clip_count=len(pack.clips),
                disk_bytes=pack_disk_bytes(pack),
            )
    except (ValueError, KeyError, TypeError, OSError):
        pass

    # 2. Whale (external DeepSeek frameseq only; tripet.pack.v1 handled in step 3)
    try:
        pack = find_pack(WHALE, base)
        if pack.schema != "tripet.pack.v1":
            return DetectedPack(
                kind="whale",
                role=WHALE,
                root=pack.root or base,
                manifest=None,
                name=WHALE,
                clip_count=len(pack.clips),
                disk_bytes=pack_disk_bytes(pack),
            )
    except (ValueError, KeyError, TypeError, OSError):
        pass

    # 3. TriPet v1 pack (built-in role packs or generic custom pack)
    manifest_candidates = [
        base / "manifest.json",
        base / "dragon_pack" / "manifest.json",
        base / "starcat" / "manifest.json",
        base / "packs" / "starcat" / "manifest.json",
        base / "starcat_pack" / "manifest.json",
        base / "whale_pack" / "manifest.json",
    ]
    for sub in sorted(base.glob("*/manifest.json")):
        if sub not in manifest_candidates:
            manifest_candidates.append(sub)
    for manifest in manifest_candidates:
        if not manifest.is_file() or _is_link(manifest):
            continue
        try:
            pack = tripet_pack(manifest, expected_name=manifest.parent.name, origin="local")
        except (ValueError, KeyError, TypeError, OSError):
            continue
        folder_low = manifest.parent.name.lower()
        if pack.name in (DRAGON, "白龙娘") or folder_low in ("dragon", "dragon_pack"):
            detected_role = DRAGON
        elif pack.name in (WHALE, "鲸鱼女仆") or folder_low in ("whale", "whale_pack"):
            detected_role = WHALE
        elif pack.name in (STARCAT, "星猫娘") or folder_low in ("starcat", "starcat_pack"):
            detected_role = STARCAT
        else:
            detected_role = None
        return DetectedPack(
            kind="tripet",
            role=detected_role,
            root=manifest.parent.resolve(),
            manifest=manifest.resolve(),
            name=pack.name,
            clip_count=len(pack.clips),
            version=pack.version,
            disk_bytes=pack_disk_bytes(pack),
        )

    raise ValueError("未在所选目录中识别到兼容的角色动作包（支持白龙、鲸鱼女仆或 tripet.pack.v1 目录）。")


def _stage_directory_pack(source_dir: Path, stage_dir: Path) -> tuple[Path, ValidationReport]:
    report = validate_pack_dir(source_dir, verify_frames=True, verify_checksums=True)
    if not report.ok:
        raise ValueError(report.first_error() or "动作包校验未通过")
    manifest_src = source_dir / "manifest.json"
    if not manifest_src.is_file():
        manifest_src = next(source_dir.glob("*/manifest.json"))
    src_root = manifest_src.parent.resolve()
    stage_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(manifest_src, stage_dir / "manifest.json")
    for rel_posix in report.files_sha256:
        src_file = (src_root / rel_posix).resolve()
        dest_file = stage_dir / rel_posix
        dest_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src_file, dest_file)
    # Recheck the actual copy in case the source changed during decoding.
    if (file_sha256(stage_dir / "manifest.json") != report.source_sha256
            or any(file_sha256(stage_dir / rel) != sha for rel, sha in report.files_sha256.items())):
        raise ValueError("复制期间动作包发生变化，请重新导入")
    return stage_dir / "manifest.json", report


def _stage_zip_pack(zip_path: Path, stage_dir: Path) -> tuple[Path, ValidationReport]:
    if zip_path.stat().st_size > MAX_ZIP_BYTES:
        raise ValueError("压缩包超过 256 MB")
    try:
        zip_sha = file_sha256(zip_path)
    except OSError as exc:
        raise ValueError(f"无法读取压缩包：{exc}") from exc
    try:
        manifest = unpack_zip(zip_path, stage_dir)
    except (BadZipFile, RuntimeError, FileExistsError) as exc:
        raise ValueError("动作包已损坏、加密或包含重复文件") from exc
    try:
        data = read_meta(manifest)
    except (OSError, ValueError, TypeError) as exc:
        raise ValueError(f"manifest.json：{exc}") from exc
    report = validate_manifest_data(
        data, manifest.parent, verify_frames=True, verify_checksums=True, source_sha256=zip_sha
    )
    if not report.ok:
        raise ValueError(report.first_error() or "动作包校验未通过")
    return manifest, report


def _unique_name(base_name: str, existing_names: set[str]) -> str:
    name = " ".join(base_name.split())[:24] or "我的宠物"
    while name in existing_names or name in LEGACY_REVERSE.values():
        name += " ✦"
    return name


def import_pack_dir(store, folder: Path, existing: dict | None = None) -> str:
    """Validate and copy a local tripet.pack.v1 directory into store/characters/<uuid>."""
    from .character import characters

    parent = store.folder / "characters"
    parent.mkdir(exist_ok=True)
    names = set(existing) if existing is not None else set(characters(store))
    with TemporaryDirectory(dir=store.folder, prefix=STAGING_PREFIX) as tmp:
        stage = Path(tmp) / "pack"
        manifest, report = _stage_directory_pack(Path(folder), stage)
        data = read_meta(manifest)
        name = _unique_name(report.name or Path(folder).name, names)
        data["name"] = name
        manifest.write_text(json.dumps(data, ensure_ascii=False), encoding="utf8")
        write_install_meta(
            manifest.parent,
            kind="pack",
            version=report.version,
            source_sha256=report.source_sha256,
            files_sha256=report.files_sha256,
        )
        manifest.parent.rename(parent / uuid4().hex)
    tripet_pack.cache_clear()
    _SIZE_CACHE.clear()
    return name


def _safe_character_folder(store, folder_id: str) -> Path:
    if not isinstance(folder_id, str) or not FOLDER_ID_RE.fullmatch(folder_id):
        raise ValueError("无效的角色包标识")
    root = store.folder / "characters"
    target = root / folder_id
    if (_is_link(root) or _is_link(target) or not target.is_dir()
            or target.resolve().parent != root.resolve()):
        raise ValueError("找不到对应的已导入角色目录")
    return target


def _folder_display_name(folder: Path) -> str:
    for meta_name in ("manifest.json", "character.json"):
        p = folder / meta_name
        if p.is_file() and not _is_link(p):
            try:
                data = read_meta(p)
                if isinstance(data, dict) and isinstance(data.get("name"), str) and data["name"].strip():
                    return data["name"].strip()
            except (OSError, ValueError, TypeError):
                pass
    return folder.name[:16]


def update_imported_pack(store, folder_id: str, source_path: Path) -> tuple[str, str]:
    """Atomically replace an imported character pack while preserving its folder_id and arrangement."""
    from .character import characters

    target = _safe_character_folder(store, folder_id)
    old_name = _folder_display_name(target)
    source_path = Path(source_path)

    # Collect existing names excluding the character currently being replaced
    existing = set()
    for name, src in characters(store).items():
        src_root = src.root if isinstance(src, Pack) else Path(src).parent
        if src_root and src_root.resolve() == target.resolve():
            old_name = name
            continue
        existing.add(name)

    with TemporaryDirectory(dir=store.folder, prefix=STAGING_PREFIX) as tmp:
        tmp_root = Path(tmp)
        stage = tmp_root / "new"
        if source_path.is_dir():
            manifest, report = _stage_directory_pack(source_path, stage)
            staged_root = manifest.parent
            data = read_meta(manifest)
            new_name = _unique_name(report.name or old_name, existing)
            data["name"] = new_name
            manifest.write_text(json.dumps(data, ensure_ascii=False), encoding="utf8")
            write_install_meta(
                staged_root,
                kind="pack",
                version=report.version,
                source_sha256=report.source_sha256,
                files_sha256=report.files_sha256,
            )
        elif source_path.suffix.lower() == ".zip":
            manifest, report = _stage_zip_pack(source_path, stage)
            staged_root = manifest.parent
            data = read_meta(manifest)
            new_name = _unique_name(report.name or old_name, existing)
            data["name"] = new_name
            manifest.write_text(json.dumps(data, ensure_ascii=False), encoding="utf8")
            write_install_meta(
                staged_root,
                kind="pack",
                version=report.version,
                source_sha256=report.source_sha256,
                files_sha256=report.files_sha256,
            )
        else:
            # Single image replacement
            frame = None
            try:
                frame = FrameCache(source_path, verify=True)
                suffix = frame.kind
            except (ValueError, OSError) as exc:
                raise ValueError(f"{source_path.name}：{exc}") from exc
            finally:
                if frame is not None:
                    frame.close()
            stage.mkdir(parents=True, exist_ok=True)
            img_dest = stage / ("idle." + suffix)
            shutil.copyfile(source_path, img_dest)
            new_name = _unique_name(old_name or source_path.stem, existing)
            (stage / "character.json").write_text(
                json.dumps({"name": new_name, "idle": img_dest.name}, ensure_ascii=False), encoding="utf8"
            )
            digest = file_sha256(img_dest)
            write_install_meta(
                stage,
                kind="image",
                source_sha256=digest,
                files_sha256={img_dest.name: digest},
            )
            staged_root = stage

        # Keep the previous install outside staging. Neither TemporaryDirectory
        # nor cache cleanup may delete the only copy after an interrupted swap.
        backup = store.folder / f"tripet-recovery-{folder_id}-{uuid4().hex}"
        target.rename(backup)
        try:
            staged_root.rename(target)
        except OSError as exc:
            try:
                backup.rename(target)
            except OSError:
                raise OSError(f"更新和还原失败，请保留数据目录中的旧包 {backup.name}") from exc
            raise
        with suppress(OSError):
            shutil.rmtree(backup)
    tripet_pack.cache_clear()
    _SIZE_CACHE.clear()
    return new_name, old_name


def uninstall_imported_pack(store, folder_id: str) -> str:
    """Safely remove an imported character folder and clean up its ordering/arrangement keys."""
    target = _safe_character_folder(store, folder_id)
    name = _folder_display_name(target)
    shutil.rmtree(target)
    uid = "import/" + folder_id
    store.set("arrange/" + uid, {})
    order = store.get("pets/order", [])
    if isinstance(order, list) and uid in order:
        store.set("pets/order", [x for x in order if x != uid])
    tripet_pack.cache_clear()
    _SIZE_CACHE.clear()
    return name


def scan_quarantined(store) -> list[QuarantinedPack]:
    """Find broken or unreadable imported character folders without disrupting normal loading."""
    from .character import imported_characters

    broken = []
    list(imported_characters(store, broken=broken))
    return [
        QuarantinedPack(folder.name, _folder_display_name(folder), reason, _dir_bytes(folder))
        for folder, reason in broken
    ]


def remove_quarantined(store, folder_id: str) -> str:
    _safe_character_folder(store, folder_id)
    if not any(q.folder_id == folder_id for q in scan_quarantined(store)):
        raise ValueError("该角色已恢复，请刷新列表")
    return uninstall_imported_pack(store, folder_id)


def list_pack_records(store, *, fast_sizes: bool = False) -> list[PackRecord]:
    """Return structured inventory for the 3 built-in roles and all valid imported characters."""
    from .character import BUILTINS

    records: list[PackRecord] = []
    local_enabled = store.get("local_packs", True) is not False
    active_packs = installed(store) if local_enabled else {}

    for role, legacy in LEGACY_REVERSE.items():
        saved = str(store.get("pack/" + role) or store.get("pack/" + legacy) or "")
        pack = active_packs.get(role)
        if pack is not None:
            source_label = "内置动作包" if pack.origin == "bundled" else "本地目录"
            disk_bytes = pack_disk_bytes(pack, fast=fast_sizes)
            missing = Arrangement.read(store, "builtin/" + role).missing(pack)
            version = pack.version or ("内置" if pack.origin == "bundled" else "")
            fingerprint = _fingerprint_from_files(pack.checksums)[:12] if pack.checksums else ""
            source: Pack | Path = pack
            clip_count = len(pack.clips)
        else:
            source_label = "内置 · 4 姿势" if role == STARCAT else "内置立绘"
            disk_bytes = pack_disk_bytes(BUILTINS[role], fast=fast_sizes)
            missing = []
            version = "内置"
            fingerprint = ""
            source = BUILTINS[role]
            clip_count = 4 if role == STARCAT else 1
        records.append(
            PackRecord(
                uid="builtin/" + role,
                name=role,
                kind="builtin",
                source_label=source_label,
                clip_count=clip_count,
                version=version,
                disk_bytes=disk_bytes,
                source=source,
                saved_path="" if saved in ("", ":bundled:", ":builtin:") else saved,
                fingerprint=fingerprint,
                missing_arrange=missing,
                can_restore_default=True,
                can_update=False,
                can_uninstall=False,
            )
        )

    from .character import imported_characters

    for name, source in imported_characters(store):
        is_pack = isinstance(source, Pack)
        folder = source.root if is_pack else source.parent
        uid = "import/" + folder.name
        meta = read_install_meta(folder)
        fp = str(meta.get("source_sha256") or "")[:12]
        if is_pack and not fp and source.checksums:
            fp = _fingerprint_from_files(source.checksums)[:12]
        records.append(
            PackRecord(
                uid=uid,
                name=name,
                kind="import_pack" if is_pack else "import_image",
                source_label="已导入 · 动作包" if is_pack else "已导入 · 单图/动图",
                clip_count=len(source.clips) if is_pack else 1,
                version=(source.version or str(meta.get("version") or "")) if is_pack else "",
                disk_bytes=pack_disk_bytes(source, fast=fast_sizes),
                source=source,
                folder_id=folder.name,
                fingerprint=fp,
                missing_arrange=Arrangement.read(store, uid).missing(source) if is_pack else [],
                can_restore_default=False,
                can_update=True,
                can_uninstall=True,
            )
        )
    return records


def _iter_sprites(pet_window):
    if pet_window is None:
        return
    if getattr(pet_window, "sprite", None) is not None:
        yield pet_window.sprite
    mp = getattr(pet_window, "multipet", None)
    if mp is not None:
        for win in getattr(mp, "companions", {}).values():
            if getattr(win, "sprite", None) is not None:
                yield win.sprite


def _orphan_staging_dirs(store) -> list[Path]:
    result: list[Path] = []
    if not store.folder.is_dir():
        return result
    for item in store.folder.iterdir():
        if item.is_dir() and not _is_link(item) and item.name.startswith(STAGING_PREFIX):
            result.append(item)
    return result


def cache_stats(pet_window, store) -> dict[str, int]:
    """Report current temporary frame cache bytes, retained loop RAM bytes, and orphaned staging bytes."""
    temp_bytes = 0
    memory_bytes = 0
    for sprite in _iter_sprites(pet_window):
        memory_bytes += sprite.cache_bytes()
        player = getattr(sprite, "player", None)
        if player is not None and getattr(player, "loop_store", None) is not None:
            temp_bytes += int(player.loop_store.size)
    orphan_bytes = sum(_dir_bytes(p) for p in _orphan_staging_dirs(store))
    return {
        "temp_bytes": temp_bytes,
        "memory_bytes": memory_bytes,
        "orphan_bytes": orphan_bytes,
        "total_bytes": temp_bytes + memory_bytes + orphan_bytes,
    }


def clear_all_caches(pet_window, store, *, allow_orphan_cleanup: bool = True) -> dict[str, int]:
    """Clear temporary frame caches, in-memory loop/thumb caches, loader LRU, and stale staging dirs."""
    before = cache_stats(pet_window, store)
    for sprite in _iter_sprites(pet_window):
        player = getattr(sprite, "player", None)
        if player is not None:
            player.clear_rotation_cache()
            player.drop_warm()
            player.drop_idle_cache()
    for loader in (dragon_pack, whale_pack, tripet_pack):
        loader.cache_clear()
    _SIZE_CACHE.clear()
    panel = getattr(pet_window, "panel", None)
    if panel is not None and hasattr(panel, "_pet_thumbs"):
        panel._pet_thumbs.clear()
    QPixmapCache.clear()

    orphan_removed = 0
    if allow_orphan_cleanup:
        for stale in _orphan_staging_dirs(store):
            size = _dir_bytes(stale)
            with suppress(OSError):
                shutil.rmtree(stale)
                orphan_removed += size
    after = cache_stats(pet_window, store)
    return {
        "temp_freed": max(0, before["temp_bytes"] - after["temp_bytes"]),
        "memory_freed": max(0, before["memory_bytes"] - after["memory_bytes"]),
        "orphan_freed": orphan_removed,
        "total_freed": max(0, before["temp_bytes"] - after["temp_bytes"])
        + max(0, before["memory_bytes"] - after["memory_bytes"])
        + orphan_removed,
    }


def bundled_starcat_root() -> Path:
    return BUNDLED_STARCAT

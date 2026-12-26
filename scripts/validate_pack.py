"""CLI validator, checksum generator, packager, and template scaffolder for tripet.pack.v1 packs."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from dataclasses import asdict
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from PySide6.QtGui import QGuiApplication

from tripet.pet.local_packs import read_meta
from tripet.pet.pack_manager import (
    compute_pack_checksums,
    format_bytes,
    validate_pack_dir,
    validate_pack_zip,
)

TEMPLATE_MANIFEST = {
    "schema": "tripet.pack.v1",
    "version": "1.0.0",
    "name": "示例伙伴",
    "author": "Your Name",
    "license": "CC-BY-4.0",
    "clips": [
        {
            "id": "idle",
            "name": "日常待机",
            "category": "待机与互动",
            "file": "idle.webp",
            "fps": 24,
        },
        {
            "id": "working",
            "name": "专注工作",
            "category": "任务",
            "file": "working.webp",
            "fps": 24,
        },
        {
            "id": "happy",
            "name": "任务完成",
            "category": "表演与日常",
            "file": "happy.webp",
            "fps": 24,
        },
    ],
    "actions": {
        "idle": ["idle"],
        "thinking": ["working"],
        "working": ["working"],
        "editing": ["working"],
        "replying": ["working"],
        "happy": ["happy"],
        "touch": ["happy"],
        "warning": ["idle"],
        "drag": ["idle"],
        "sleep": ["idle"],
        "random": ["happy"],
    },
}


def init_template(target: Path, name: str) -> int:
    target = target.resolve()
    target.mkdir(parents=True, exist_ok=True)
    manifest = dict(TEMPLATE_MANIFEST)
    manifest["name"] = name.strip()[:24] or "示例伙伴"
    manifest_path = target / "manifest.json"
    if manifest_path.exists():
        print(f"目标目录已存在 manifest.json：{manifest_path}", file=sys.stderr)
        return 2
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    readme = target / "README.md"
    if not readme.exists():
        readme.write_text(
            "# 自定义 TriPet 动作包模板\n\n"
            "1. 将透明 WebP 动作放入本目录（至少提供 `idle.webp`，建议 512×512、24 fps、RGBA）。\n"
            "2. 按需编辑 `manifest.json` 的 `clips` 和 `actions` 映射。\n"
            "3. 运行 `python scripts/validate_pack.py <目录> --write-checksums` 校验并写入 SHA-256。\n"
            "4. 运行 `python scripts/validate_pack.py <目录> --pack MyPet.zip` 生成可导入 ZIP 包。\n",
            encoding="utf8",
        )
    print(f"已创建模板：{manifest_path}")
    return 0


def write_checksums(folder: Path) -> int:
    manifest_path = folder / "manifest.json"
    if not manifest_path.is_file():
        print("目录中找不到 manifest.json", file=sys.stderr)
        return 2
    data = read_meta(manifest_path)
    checksums = compute_pack_checksums(manifest_path)
    if not checksums:
        print("未找到任何可校验的动作文件", file=sys.stderr)
        return 2
    data["checksums"] = checksums
    manifest_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print(f"已写入 {len(checksums)} 项 SHA-256 校验值：{manifest_path}", file=sys.stderr)
    return 0


def package_dir(folder: Path, output_zip: Path, report) -> int:
    manifest_path = folder / "manifest.json"
    if not manifest_path.is_file():
        manifest_path = next(folder.glob("*/manifest.json"))
    root = manifest_path.parent.resolve()
    output_zip = output_zip.resolve()
    output_zip.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(output_zip, "w", ZIP_DEFLATED, compresslevel=6) as z:
        z.write(manifest_path, "manifest.json")
        for rel_posix in sorted(report.files_sha256):
            z.write(root / rel_posix, rel_posix)
    with output_zip.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    output_zip.with_suffix(".sha256").write_text(f"{digest}  {output_zip.name}\n", encoding="utf8")
    print(f"已打包：{output_zip} ({format_bytes(output_zip.stat().st_size)}, SHA-256 {digest})", file=sys.stderr)
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="校验、生成校验值或打包 tripet.pack.v1 角色动作包")
    parser.add_argument("target", nargs="?", type=Path, help="动作包目录或 .zip 文件路径")
    parser.add_argument("--init", type=Path, help="在指定目录生成最小可用角色包模板")
    parser.add_argument("--name", default="示例伙伴", help="配合 --init 使用的初始角色名称")
    parser.add_argument("--write-checksums", action="store_true", help="计算并写入 manifest.json 的 checksums")
    parser.add_argument("--pack", type=Path, help="校验通过后打包为指定 .zip 及 .sha256")
    parser.add_argument("--no-decode", action="store_true", help="仅检查清单与哈希，跳过逐帧解码")
    parser.add_argument("--json", action="store_true", help="以 JSON 格式输出校验报告")
    args = parser.parse_args(argv)

    if args.init is not None:
        return init_template(args.init, args.name)
    if args.target is None:
        parser.error("请提供动作包目录或 .zip 路径，或使用 --init 生成模板")

    target: Path = args.target
    if args.pack and args.pack.suffix.lower() != ".zip":
        parser.error("--pack 的目标文件必须以 .zip 结尾")
    if args.write_checksums:
        if not target.is_dir():
            print("--write-checksums 仅支持本地动作包目录", file=sys.stderr)
            return 2
        rc = write_checksums(target)
        if rc != 0:
            return rc

    app = QGuiApplication.instance()
    if app is None and not args.no_decode:
        app = QGuiApplication([])

    verify_frames = not args.no_decode
    if target.is_dir():
        report = validate_pack_dir(target, verify_frames=verify_frames, verify_checksums=True)
    elif target.suffix.lower() == ".zip":
        report = validate_pack_zip(target, verify_frames=verify_frames, verify_checksums=True)
    else:
        print(f"不支持的路径：{target}（请传入目录或 .zip 文件）", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    else:
        status = "通过" if report.ok else "未通过"
        print(f"校验结果：{status}")
        if report.name:
            ver = f" v{report.version}" if report.version else ""
            print(f"角色：{report.name}{ver}（{report.schema}）")
        print(
            f"动作：{report.clip_count} 个 · 文件：{report.file_count} 个 · 体积：{format_bytes(report.total_bytes)}"
        )
        if report.source_sha256:
            print(f"SHA-256：{report.source_sha256}")
        if report.errors:
            print(f"错误（{len(report.errors)}）：")
            for issue in report.errors:
                print(f"  [ERROR] {issue.code}: {issue.message}")
        if report.warnings:
            print(f"提示（{len(report.warnings)}）：")
            for issue in report.warnings:
                print(f"  [WARN]  {issue.code}: {issue.message}")

    if not report.ok:
        return 1
    if args.pack is not None:
        if not target.is_dir():
            print("--pack 仅支持从本地动作包目录打包", file=sys.stderr)
            return 2
        return package_dir(target, args.pack, report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

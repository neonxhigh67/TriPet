import json
import shutil
from pathlib import Path
from uuid import uuid4

from PySide6.QtGui import QImageReader

from .arrangement import ordered
from .frame_cache import FrameCache
from .local_packs import DRAGON, LEGACY_NAMES, STARCAT, WHALE, installed, read_meta, tripet_pack

ASSETS = Path(__file__).resolve().parents[1] / "assets"
CAT_POSES = {
    "idle": "双星问候",
    "working": "专注工作",
    "happy": "闪耀开唱",
    "sleep": "抱猫小憩",
}
BUILTINS = {
    DRAGON: ASSETS / "dragon.png",
    STARCAT: ASSETS / "cat.png",
    WHALE: ASSETS / "whale.png",
}


def cat_poses(idle):
    """Keep only scaled display frames, and tolerate missing optional poses."""
    poses = {"idle": idle}
    for mode in CAT_POSES:
        if mode != "idle":
            try:
                poses[mode] = FrameCache(ASSETS / f"cat-{mode}.png").frame
            except (OSError, ValueError):
                continue
    return poses


def _import_source(folder):
    manifest = folder / "manifest.json"
    if manifest.exists():
        if manifest.is_symlink():
            raise ValueError("清单不能是链接")
        st = manifest.stat()
        source = tripet_pack(manifest, origin="import", revision=(st.st_mtime_ns, st.st_size))
        name = source.name
        image = source.idle.file()
    else:
        path = folder / "character.json"
        if not path.is_file() or path.is_symlink():
            raise ValueError("缺少有效的 manifest.json 或 character.json")
        data = read_meta(path)
        name = data.get("name")
        idle = data.get("idle")
        if not isinstance(idle, str) or not idle or Path(idle).name != idle or ":" in idle:
            raise ValueError("角色立绘路径无效")
        image = source = folder / idle
    if not isinstance(name, str) or not name.strip():
        raise ValueError("角色名称无效")
    if (image.is_symlink() or not image.is_file() or not image.resolve().is_relative_to(folder.resolve())
            or not QImageReader(str(image)).canRead()):
        raise ValueError("待机图缺失或已损坏")
    return name, source


def imported_characters(store, *, broken=None):
    """One inventory for the pet picker, resource manager and quarantine."""
    root = store.folder / "characters"
    if not root.is_dir() or root.is_symlink() or root.is_junction():
        return
    seen = set(BUILTINS) | set(LEGACY_NAMES)
    folders = sorted(root.iterdir(), key=lambda f: (not (f / "manifest.json").is_file(), f))
    for folder in folders:
        if not folder.is_dir() or folder.is_symlink() or folder.is_junction():
            continue
        try:
            name, source = _import_source(folder)
        except (KeyError, ValueError, TypeError, OSError, RuntimeError) as exc:
            if broken is not None:
                broken.append((folder, str(exc)))
            continue
        while name in seen:
            name += " ✦"
        seen.add(name)
        yield name, source


def characters(store):
    result = dict(BUILTINS)
    result.update(installed(store))
    result.update(imported_characters(store))
    return ordered(store, result)


def import_pet(store, path):
    path = Path(path)
    if path.is_dir():
        from .pack_manager import import_pack_dir

        return import_pack_dir(store, path, characters(store))
    if path.suffix.lower() == ".zip":
        from .archive import import_pack

        return import_pack(store, path, characters(store))
    frame = None
    try:
        frame = FrameCache(path, verify=True)
        suffix = frame.kind
    except (ValueError, OSError) as exc:
        raise ValueError(f"{path.name}：{exc}") from exc
    finally:
        if frame is not None:
            frame.close()
    folder = store.folder / "characters" / uuid4().hex
    folder.mkdir(parents=True)
    name = path.stem.strip()[:24] or "我的宠物"
    names = characters(store)
    while name in names or name in LEGACY_NAMES:
        name += " ✦"
    target = folder / ("idle." + suffix)
    shutil.copyfile(path, target)
    (folder / "character.json").write_text(
        json.dumps({"name": name, "idle": target.name}, ensure_ascii=False), encoding="utf8"
    )
    from .pack_manager import file_sha256, write_install_meta

    digest = file_sha256(target)
    write_install_meta(folder, kind="image", source_sha256=digest, files_sha256={target.name: digest})
    return name

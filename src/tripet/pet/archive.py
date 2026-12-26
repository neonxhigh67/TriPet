"""Install a self-contained TriPet pack in a fresh private directory."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from .local_packs import read_meta, tripet_pack
from .pack_manager import (
    _SIZE_CACHE,
    STAGING_PREFIX,
    _stage_zip_pack,
    _unique_name,
    unpack_zip,
    write_install_meta,
)


def unpack(path, stage):
    return unpack_zip(Path(path), Path(stage))


def import_pack(store, path, existing):
    parent = store.folder / "characters"
    parent.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=store.folder, prefix=STAGING_PREFIX) as tmp:
        stage = Path(tmp) / "pack"
        manifest, report = _stage_zip_pack(Path(path), stage)
        pack = tripet_pack(manifest, origin="import")
        data = read_meta(manifest)
        if len(pack.clips) != len(data["clips"]):
            raise ValueError("动作文件缺失、重复或清单格式错误")
        name = _unique_name(pack.name, set(existing))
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

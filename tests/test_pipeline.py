"""Exercise incremental publishing with isolated sample files."""

import importlib.util
import json
import shutil
import sys
from pathlib import Path

import pytest

from tripet.pet.character import ASSETS
from tripet.pet.local_packs import STARCAT, find_pack


def test_incremental_converter(tmp_path, monkeypatch):
    pytest.importorskip("numpy")
    script = Path(__file__).parents[1] / "scripts/video_to_pack.py"
    spec = importlib.util.spec_from_file_location("converter", script)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    target = tmp_path / "output"
    source = tmp_path / "input"
    source.mkdir()
    mock = tmp_path / "base"
    mock.mkdir()
    (mock / "manifest.json").write_text(json.dumps({"clips": [{"id": "idle", "file": "idle.webp"}]}))
    shutil.copyfile(ASSETS / "sample.webp", mock / "idle.webp")
    monkeypatch.setattr(mod, "BUNDLED_STARCAT", mock)
    monkeypatch.setattr(sys, "argv", [str(script), "--input", str(source), "--output", str(target)])
    mod.main()
    assert not target.exists()

    def transfer(src, folder, key, **kwargs):
        if key == "broken":
            raise ValueError("conversion interrupted")
        shutil.copyfile(src, folder / (key + ".webp"))
        return {"id": key, "file": key + ".webp"}

    monkeypatch.setattr(mod, "convert_clip", transfer)
    original = source / "03_working.webp"
    shutil.copyfile(ASSETS / "sample.webp", original)
    mod.main()
    manifest = target / "manifest.json"
    first = json.loads(manifest.read_text(encoding="utf8"))
    original.rename(source / "04_happy.webp")
    mod.main()
    before = manifest.read_bytes()
    updated = json.loads(before)
    assert len(updated["clips"]) == 3
    assert updated["clips"][:2] == first["clips"]
    assert find_pack(STARCAT, target).choices("working") == ["working"]
    (source / "broken.mp4").touch()
    with pytest.raises(ValueError):
        mod.main()
    assert manifest.read_bytes() == before

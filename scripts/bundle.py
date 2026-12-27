"""Package the built directory with notices and a SHA-256 checksum."""

import hashlib
import json
import shutil
import sys
import tomllib
from importlib.metadata import distribution
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from audit_release import audit_zip, check_entry
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "src"))
from tripet import __version__

# An isolated build can be packaged while the previous release is being monitored.
tag = ""
if "--tag" in sys.argv:
    idx = sys.argv.index("--tag")
    if idx + 1 >= len(sys.argv) or not sys.argv[idx + 1].strip():
        raise SystemExit("Provide a non-empty value after --tag")
    tag = "-" + sys.argv[idx + 1].strip()
stem = f"TriPet-v{__version__}{tag}"
parent = root / "dist"
if "--versioned" in sys.argv or tag:
    parent = parent / stem
build = parent / "TriPet"
if not (build / "TriPet.exe").is_file():
    raise SystemExit("Run scripts/build.ps1 first")
# Fail closed on stale documentation or new artwork. The build is a clean onedir.
notices = build / "third_party"
assets = build / "_internal/tripet/assets"
allowed = {
    "cat.png",
    "cat-working.png",
    "cat-sleep.png",
    "cat-happy.png",
    "dragon.png",
    "whale.png",
    "sample.gif",
    "sample.png",
    "sample.webp",
    "static.webp",
}
for pack_name in ("dragon_pack", "starcat_pack", "whale_pack"):
    pack_dir = assets / pack_name
    manifest = json.loads((pack_dir / "manifest.json").read_text("utf8"))
    allowed.add(f"{pack_name}/manifest.json")
    for clip in manifest["clips"]:
        for key in ("file", "enter", "leave"):
            if key in clip:
                filename = clip[key]
                if Path(filename).name != filename or not filename.endswith(".webp"):
                    raise ValueError("Unexpected asset name")
                allowed.add(f"{pack_name}/{filename}")
if {p.relative_to(assets).as_posix() for p in assets.rglob("*") if p.is_file()} != allowed:
    raise ValueError("Asset set differs from reviewed manifest")
for lib in (
    "PySide6/Qt6Core.dll",
    "PySide6/Qt6Gui.dll",
    "PySide6/Qt6Widgets.dll",
    "shiboken6/shiboken6.abi3.dll",
):
    if not (build / "_internal" / lib).is_file():
        raise ValueError(f"Missing external Qt runtime: {lib}")
docs = {
    "LICENSE": "LICENSE",
    "NOTICE.md": "NOTICE.md",
    "ASSETS.md": "ASSETS.md",
    "README.md": "docs/portable.md",
    "Recovery.txt": "installer/Recovery.txt",
    "PRIVACY.md": "PRIVACY.md",
}
for path in (build / "_internal").rglob("*"):
    if not path.is_file() or path.is_relative_to(assets):
        continue
    rel = path.relative_to(build / "_internal").as_posix()
    if rel in {"base_library.zip", "certifi/cacert.pem", "certifi/py.typed"}:
        continue
    if rel.startswith("lz4-" + distribution("lz4").version + ".dist-info/") and rel.split("/", 1)[1] in {
        "INSTALLER",
        "METADATA",
        "RECORD",
        "REQUESTED",
        "WHEEL",
        "top_level.txt",
        "licenses/LICENSE",
    }:
        continue
    if path.suffix.lower() not in {".pyd", ".dll", ".qm"}:
        raise ValueError("Unexpected file in runtime: " + path.name)
for path in build.iterdir():
    if path.name not in {*docs, "_internal", "TriPet.exe", "third_party"}:
        raise ValueError("Unexpected top-level file. Use a fresh build directory.")
for dest, source in docs.items():
    shutil.copyfile(root / source, build / dest)
notices.mkdir(exist_ok=True)
for name in ("GPL-3.0-only.txt", "LGPL-3.0-only.txt"):
    (notices / "Qt").mkdir(exist_ok=True)
    shutil.copyfile(root / "third_party" / "Qt" / name, notices / "Qt" / name)
(notices / "CrossPet").mkdir(exist_ok=True)
shutil.copyfile(root / "third_party" / "CrossPet" / "LICENSE.md", notices / "CrossPet" / "LICENSE.md")
shutil.copyfile(Path(sys.base_prefix) / "LICENSE.txt", notices / "Python.txt")
licenses = {
    "python": {"version": sys.version.split()[0], "files": ["Python.txt"]},
    "crosspet-artwork": {
        "version": "43eaeffa (CC BY-NC-SA 4.0)",
        "files": ["CrossPet/LICENSE.md"],
    },
}
# Traverse installed runtime dependencies with markers. Include only the PyInstaller
# bootloader license, not the build environment or unrelated dev dependencies.
pending = [
    Requirement(x)
    for x in tomllib.loads((root / "pyproject.toml").read_text("utf8"))["project"]["dependencies"]
]
pending.append(Requirement("pyinstaller"))
while pending:
    req = pending.pop()
    if req.marker and not req.marker.evaluate():
        continue
    package = canonicalize_name(req.name)
    dist = distribution(req.name)
    if not req.specifier.contains(dist.version, prereleases=True):
        raise ValueError(f"Unsatisfied dependency: {package}")
    if package in licenses:
        continue
    if package != "pyinstaller":
        pending.extend(Requirement(x) for x in dist.requires or [])
    names = []
    if package in {"pyside6-essentials", "shiboken6"}:
        names = ["Qt/GPL-3.0-only.txt", "Qt/LGPL-3.0-only.txt"]
    else:
        for path in dist.files or []:
            if ".dist-info/licenses/" not in str(path):
                continue
            rel = Path(str(path).split(".dist-info/licenses/", 1)[1])
            if rel.is_absolute() or ".." in rel.parts:
                raise ValueError("Invalid license path")
            target = notices / f"{package}-{dist.version}" / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(dist.locate_file(path), target)
            names.append(target.relative_to(notices).as_posix())
    if not names or any(not (notices / n).stat().st_size for n in names):
        raise ValueError(f"Missing license for {package}")
    licenses[package] = {"version": dist.version, "files": sorted(names)}
index = notices / "inventory.json"
index.write_text(json.dumps(licenses, indent=2, sort_keys=True), encoding="utf8")
expected = {f for info in licenses.values() for f in info["files"]} | {"inventory.json"}
if {p.relative_to(notices).as_posix() for p in notices.rglob("*") if p.is_file()} != expected:
    raise ValueError("Unexpected notice files. Use a fresh build directory.")
print("Verified license inventory", len(licenses))
archive = root / "dist" / f"{stem}-Windows-x64.zip"
temp = archive.with_suffix(".zip.tmp")
with ZipFile(temp, "w", ZIP_DEFLATED, compresslevel=6) as z:
    for p in sorted(build.rglob("*")):
        if p.is_symlink() or p.is_junction():
            raise ValueError("Links are not allowed")
        if p.is_file():
            rel = p.relative_to(build.parent).as_posix()
            check_entry(rel, p.read_bytes())
            z.write(p, rel)
print("Verified ZIP files", audit_zip(temp))
temp.replace(archive)
with archive.open("rb") as f:
    digest = hashlib.file_digest(f, "sha256").hexdigest()
archive.with_suffix(".sha256").write_text(digest + "  " + archive.name + "\n", encoding="ascii")
print(archive.name, archive.stat().st_size, digest)

# Ship a portable, importable copy of the exact StarCat content used in this build.
pack = build / "_internal" / "tripet" / "assets" / "starcat_pack"
export = root / "dist" / f"{stem}-StarCat.zip"
with ZipFile(export, "w", ZIP_DEFLATED) as z:
    for p in [pack / "manifest.json", *sorted(pack.glob("*.webp"))]:
        z.write(p, p.name)
audit_zip(export)
print(export.name, export.stat().st_size)

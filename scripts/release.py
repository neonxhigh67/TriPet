"""Create reviewed, unsigned Windows deliverables. No network or publishing step."""

import argparse
import hashlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZipFile

from audit_release import audit_zip

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from tripet import __version__

STEM = "TriPet-v" + __version__
DIST = ROOT / "dist"
PAYLOAD = DIST / STEM / "TriPet"
OUTPUT = DIST / ("Release-v" + __version__)


def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def check_payload():
    archive = DIST / (STEM + "-Windows-x64.zip")
    if digest(archive) != archive.with_suffix(".sha256").read_text().split()[0]:
        raise ValueError("Portable checksum mismatch")
    audit_zip(archive)
    with ZipFile(archive) as zipfile:
        files = {f.relative_to(PAYLOAD.parent).as_posix(): f for f in PAYLOAD.rglob("*") if f.is_file()}
        if set(files) != set(zipfile.namelist()):
            raise ValueError("Payload inventory mismatch")
        for name, file in files.items():
            if file.is_symlink() or file.resolve() != file or digest(file) != hashlib.sha256(
                zipfile.read(name)
            ).hexdigest():
                raise ValueError("Staged content changed")
    starcat = DIST / (STEM + "-StarCat.zip")
    audit_zip(starcat)
    with ZipFile(starcat) as zipfile:
        source = PAYLOAD / "_internal/tripet/assets/starcat_pack"
        if set(zipfile.namelist()) != {f.name for f in source.iterdir()} or any(
            zipfile.read(n) != (source / n).read_bytes() for n in zipfile.namelist()
        ):
            raise ValueError("StarCat archive mismatch")
    return archive, starcat


def compile_setup(compiler, out, fixture_id=None):
    flags = [f"/DPayload={PAYLOAD}", f"/DOutDir={out}", f"/DAppVersion={__version__}",
             "/DMutexId=" + (fixture_id or "Desktop")]
    if fixture_id:
        flags.extend([f"/DFixture={out}", f"/DFixtureId={fixture_id}"])
    # Save only packaged files, never take ownership of files found on the destination.
    with tempfile.TemporaryDirectory(prefix="tripet-list-") as folder:
        manifest = Path(folder) / "tripet-files.sha256"
        files = sorted(path for path in PAYLOAD.rglob("*") if path.is_file())
        manifest.write_text(
            "".join(f"{digest(path)}  {path.relative_to(PAYLOAD)}\n" for path in files),
            encoding="utf-8-sig",
        )
        flags.extend([f"/DFileList={manifest}", f"/DListHash={digest(manifest)}"])
        subprocess.run([str(compiler), "/Q", *flags, str(ROOT / "installer/TriPet.iss")],
                       check=True, timeout=300)
    return out / "TriPet-Setup.exe"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--iscc", required=True, type=Path)
    args = parser.parse_args()
    archive, starcat = check_payload()
    OUTPUT.mkdir(exist_ok=False)
    setup = compile_setup(args.iscc.resolve(strict=True), OUTPUT)
    for path in (setup, Path(shutil.copyfile(archive, OUTPUT / "TriPet-Windows-x64.zip")),
                 Path(shutil.copyfile(starcat, OUTPUT / "TriPet-StarCat.zip"))):
        line = digest(path) + "  " + path.name
        path.with_suffix(".sha256").write_text(line + "\n", encoding="ascii")
        print(line)
    shutil.copyfile(ROOT / "docs/release-checks.md", OUTPUT / "Read-before-install.md")


if __name__ == "__main__":
    main()

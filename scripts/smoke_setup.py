"""Test the Windows onedir package from its ZIP, without global CLI or Python paths."""

import argparse
import hashlib
import os
import subprocess
import tempfile
from pathlib import Path
from zipfile import ZipFile

from audit_release import audit_zip


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--deepseek", action="store_true", help="Also test the real environment key")
    args = parser.parse_args()
    archive = args.archive.resolve()
    if not archive.is_file() or archive.suffix != ".zip":
        parser.error("Specify a local TriPet portable ZIP")
    with archive.open("rb") as f:
        if (
            hashlib.file_digest(f, "sha256").hexdigest()
            != archive.with_suffix(".sha256").read_text().split()[0]
        ):
            parser.error("Unexpected ZIP digest")
    audit_zip(archive)
    tests = ["local", "skip"]
    if args.deepseek:
        if not os.environ.get("DEEPSEEK_API_KEY"):
            parser.error("DEEPSEEK_API_KEY unavailable")
        tests.append("deepseek")
    with tempfile.TemporaryDirectory(prefix="tripet-smoke-") as temp:
        root = Path(temp)
        with ZipFile(archive) as z:
            z.extractall(root)
        exe = root / "TriPet/TriPet.exe"
        for case in tests:
            folder = root / case
            folder.mkdir()
            env = {
                k: os.environ[k]
                for k in (
                    "SYSTEMROOT",
                    "WINDIR",
                    "COMSPEC",
                    "SYSTEMDRIVE",
                    "NUMBER_OF_PROCESSORS",
                    "PROCESSOR_ARCHITECTURE",
                    "OS",
                    "LANG",
                    "USERNAME",
                )
                if k in os.environ
            }
            for name in ("LOCALAPPDATA", "APPDATA", "USERPROFILE", "TEMP", "TMP", "HOME"):
                env[name] = str(folder)
            env.update(
                PATH=str(Path(os.environ["SYSTEMROOT"]) / "System32"),
                QT_QPA_PLATFORM="offscreen",
                TRIPET_CHECK_SETUP=case,
            )
            if case == "deepseek":
                env["DEEPSEEK_API_KEY"] = os.environ["DEEPSEEK_API_KEY"]
            result = subprocess.run(
                [str(exe), "--check"],
                cwd=folder,
                env=env,
                creationflags=subprocess.CREATE_NO_WINDOW,
                timeout=65,
                check=False,
            )
            print(case, result.returncode, flush=True)
            if result.returncode:
                raise SystemExit("Setup check failed")


if __name__ == "__main__":
    main()

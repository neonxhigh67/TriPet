"""Export a clean, zero-history-flag public Git repository from the current working tree.

Keeps the local development repository and its full history untouched while producing
a standalone public-ready snapshot with only user-facing code, tests, scripts, and docs.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from tripet import __version__

EXCLUDED_EXACT = {
    "AGENTS.md",
    "docs/artwork.md",
    "docs/pet-references.md",
    "docs/starcat_i2v_prompts.md",
}
EXCLUDED_PATTERNS = (
    re.compile(r"^docs/development-plan-.*\.md$"),
    re.compile(r"^docs/v0\.[789]\..*\.md$"),
)
PERSONAL_EMAIL_RE = re.compile(r"(?i)@(?:gmail|outlook|qq|163)\.com$")
MD_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)#]+)")


def is_excluded(rel_posix: str) -> bool:
    if rel_posix in EXCLUDED_EXACT:
        return True
    return any(pattern.match(rel_posix) for pattern in EXCLUDED_PATTERNS)


def candidate_files(root: Path) -> list[str]:
    raw = subprocess.check_output(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=root,
    )
    items = []
    for entry in raw.split(b"\0"):
        if not entry:
            continue
        rel = entry.decode("utf8")
        path = root / rel
        if not path.is_file() or path.is_symlink():
            continue
        if is_excluded(rel):
            continue
        items.append(rel)
    return sorted(items)


def check_markdown_links(repo_root: Path) -> list[tuple[str, str]]:
    broken: list[tuple[str, str]] = []
    for md in sorted(repo_root.rglob("*.md")):
        if ".git" in md.parts:
            continue
        text = md.read_text(encoding="utf8")
        for match in MD_LINK_RE.finditer(text):
            target = match.group(1).strip()
            if not target or target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            resolved = (md.parent / target).resolve()
            if not resolved.exists() or not resolved.is_relative_to(repo_root.resolve()):
                broken.append((md.relative_to(repo_root).as_posix(), target))
    return broken


def _force_remove_readonly(func, path, _exc):
    os.chmod(path, stat.S_IWRITE)
    func(path)


def export_public(
    out_dir: Path,
    *,
    author_name: str,
    author_email: str,
    branch: str = "main",
    force: bool = False,
) -> Path:
    if PERSONAL_EMAIL_RE.search(author_email):
        raise ValueError("Refusing to embed a personal email in public commits; use a noreply email.")

    out_dir = out_dir.resolve()
    if out_dir == ROOT.resolve():
        raise ValueError("Output directory must be separate from the working repository.")
    if out_dir.exists():
        if not force:
            raise FileExistsError(f"Output directory already exists: {out_dir} (pass --force to replace)")
        shutil.rmtree(out_dir, onexc=_force_remove_readonly)
    out_dir.mkdir(parents=True)

    files = candidate_files(ROOT)
    for rel in files:
        dest = out_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / rel, dest)

    broken = check_markdown_links(out_dir)
    if broken:
        details = "; ".join(f"{src} -> {dst}" for src, dst in broken[:10])
        raise ValueError(f"Broken relative links in exported docs: {details}")

    def run_git(*args: str) -> str:
        proc = subprocess.run(
            ["git", *args],
            cwd=out_dir,
            capture_output=True,
            text=True,
            check=True,
        )
        return proc.stdout.strip()

    run_git("init", "-b", branch)
    run_git("config", "user.name", author_name)
    run_git("config", "user.email", author_email)
    run_git("add", "-A")
    run_git("commit", "-m", f"TriPet v{__version__}: clean public release snapshot")
    commit = run_git("rev-parse", "--short", "HEAD")

    # Verify zero sensitive hits on both working tree and full commit history
    for flag in ([], ["--history"]):
        audit = subprocess.run(
            [sys.executable, str(out_dir / "scripts" / "audit_release.py"), *flag],
            cwd=out_dir,
            capture_output=True,
            text=True,
            check=False,
        )
        if audit.returncode != 0:
            raise RuntimeError(
                f"Public repo audit failed ({'history' if flag else 'tree'}):\n{audit.stdout}\n{audit.stderr}"
            )
        print(audit.stdout.strip())

    # Verify ruff lint inside exported repo
    ruff = Path(sys.executable).parent / "ruff.exe"
    if ruff.is_file():
        lint = subprocess.run(
            [str(ruff), "check", "src", "tests", "scripts"],
            cwd=out_dir,
            capture_output=True,
            text=True,
            check=False,
        )
        if lint.returncode != 0:
            raise RuntimeError(f"Ruff failed in exported repo:\n{lint.stdout}\n{lint.stderr}")
        print("ruff:", lint.stdout.strip())

    print(f"Exported {len(files)} files to {out_dir} (branch {branch} @ {commit}, author {author_name} <{author_email}>)")
    return out_dir


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Export a zero-history-flag public Git repository.")
    parser.add_argument(
        "--out",
        type=Path,
        default=ROOT / ".local" / "public-repo",
        help="Destination directory for the clean public Git repository.",
    )
    parser.add_argument("--author-name", default="neonxhigh67", help="Public Git commit author name.")
    parser.add_argument(
        "--author-email",
        default="363105965+neonxhigh67@users.noreply.github.com",
        help="Public Git commit author email (must be noreply / non-personal).",
    )
    parser.add_argument("--branch", default="main", help="Initial branch name.")
    parser.add_argument("--force", action="store_true", help="Overwrite destination directory if it exists.")
    args = parser.parse_args(argv)
    export_public(
        args.out,
        author_name=args.author_name,
        author_email=args.author_email,
        branch=args.branch,
        force=args.force,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

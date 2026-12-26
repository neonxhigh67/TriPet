"""Local, redacted release gate. History is read-only, including all refs."""

import argparse
import re
import subprocess
from pathlib import Path
from zipfile import ZipFile

BAD_SUFFIXES = {
    ".sqlite",
    ".db",
    ".sqlite3",
    ".env",
    ".log",
    ".jsonl",
    ".lock",
    ".pem",
    ".key",
    ".pfx",
    ".bak",
    ".dmp",
    ".pyc",
    ".pdb",
    ".ini",
}
RULES = {
    "secret": rb"(?i)(?:sk-(?:proj-)?[a-z0-9_-]{20,}|gh[pousr]_[a-z0-9]{30,}|AIza[\w-]{34,}|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|(?:api[_-]?key|access_token|refresh_token|authorization)[\"']?\s*[:=]\s*[\"'](?:Bearer )?[a-z0-9._-]{20,}[\"']|Bearer\s+[a-z0-9._-]{32,})",
    "user-path": rb"(?i)[a-z]:[\\/]+users[\\/]+(?!public\b|default\b|example\b|test\b)[a-z0-9_.-]+[\\/]",
    "workspace": rb"(?i)[d]:[\\/]+pet\b",
    "personal-email": rb"(?i)[a-z0-9._%+-]+@(?:gmail|outlook|qq|163)\.com\b",
}
PATTERNS = {name: re.compile(pattern) for name, pattern in RULES.items()}


def findings(data):
    return [key for key, rule in PATTERNS.items() if rule.search(data)]


def check_entry(path, data):
    p = Path(path)
    if path == "TriPet/_internal/certifi/cacert.pem":
        # Only the actual certifi trust bundle may use this otherwise blocked extension.
        import certifi

        if data != Path(certifi.where()).read_bytes():
            raise ValueError("Unrecognized certificate bundle")
        return
    if (
        p.is_absolute()
        or ".." in p.parts
        or "\\" in path
        or ":" in path
        or bool(findings(path.encode()))
        or p.suffix.lower() in BAD_SUFFIXES
        or p.name.lower().startswith(".env")
        or p.name.lower() in {"auth.json", "agents.md", "credentials.json"}
    ):
        raise ValueError("Blocked release entry: " + p.suffix)
    if b"\0" not in data[:4096]:
        if p.name == "METADATA" and path.startswith("TriPet/_internal/lz4-"):
            from importlib.metadata import distribution

            lz4 = distribution("lz4")
            original = next((f for f in lz4.files or () if str(f).endswith(".dist-info/METADATA")), None)
            if (
                original
                and path == "TriPet/_internal/" + str(original)
                and lz4.locate_file(original).read_bytes() == data
            ):
                # Keep upstream attribution in the bundle. Only exempt the original author header.
                data = re.sub(rb"(?m)^Author-email:[^\n]*", b"", data)
        issues = findings(data)
        if issues:
            raise ValueError(f"Blocked data in {p.suffix}: {issues}")


def audit_zip(file):
    with ZipFile(file) as z:
        keys = set()
        for item in z.infolist():
            key = item.filename.casefold()
            if key in keys:
                raise ValueError("Duplicate entry")
            keys.add(key)
            check_entry(item.filename, z.read(item))
        return len(keys)


def git(*args):
    return subprocess.check_output(["git", *args])


def scan(history):
    issues = 0
    count = 0
    if history:
        objects = git("rev-list", "--all", "--objects").splitlines()
        proc = subprocess.Popen(
            ["git", "cat-file", "--batch"], stdin=subprocess.PIPE, stdout=subprocess.PIPE
        )
        try:
            for line in objects:
                oid = line.split(b" ", 1)[0]
                proc.stdin.write(oid + b"\n")
                proc.stdin.flush()
                _, kind, size = proc.stdout.readline().split()
                data = proc.stdout.read(int(size))
                assert proc.stdout.read(1) == b"\n"
                if kind in (b"commit", b"tag"):
                    data = data.partition(b"\n\n")[2]
                elif kind != b"blob":
                    continue
                count += 1
                issues += review(oid[:10].decode(), line, data)
        finally:
            proc.stdin.close()
            proc.stdout.close()
            if proc.wait():
                raise RuntimeError("Git history not fully read")
    else:
        for raw in git("ls-files", "--cached", "--others", "--exclude-standard", "-z").split(b"\0"):
            if raw and (p := Path(raw.decode())).is_file():
                count += 1
                issues += review(str(p), raw, p.read_bytes())
    print("history" if history else "tree", count, "objects, flagged", issues)
    return issues


def review(label, path, data):
    flags = findings(path + b"\n" + (data if b"\0" not in data[:4096] else b""))
    if flags:
        print(label if not findings(label.encode()) else "[redacted]", ",".join(flags))
    return bool(flags)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--history", action="store_true")
    parser.add_argument("--zip", type=Path)
    args = parser.parse_args()
    if args.zip:
        print("checked", audit_zip(args.zip))
    else:
        raise SystemExit(int(bool(scan(args.history))))

"""Manual public GitHub Releases checks. No API tokens, cookies or platform sessions."""

import hashlib
import json
import os
import re
import subprocess
import time
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from urllib.request import getproxies
from uuid import uuid4

import httpx

from tripet import __version__
from tripet.storage.safety import check_space

SETUP = "TriPet-Setup.exe"
SUM = "TriPet-Setup.sha256"
MAX_SIZE = 350 * 1024**2
CDNS = {"release-assets.githubusercontent.com", "objects.githubusercontent.com",
        "github-releases.githubusercontent.com"}


class UpdateError(ValueError):
    pass


def repository(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"[a-zA-Z0-9][a-zA-Z0-9-]{0,38}/[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,99}", value
    ):
        raise UpdateError("请填写已核实的 GitHub 仓库，格式为 owner/repo。")
    return value


def version(tag):
    match = re.fullmatch(r"v?(\d{1,5})\.(\d{1,5})\.(\d{1,5})(?:(b|-beta\.|rc|-rc\.)(\d{1,4}))?",
                         tag if isinstance(tag, str) else "", flags=re.ASCII)
    if match:
        phase = {None: 2, "b": 0, "-beta.": 0, "rc": 1, "-rc.": 1}[match[4]]
        return int(match[1]), int(match[2]), int(match[3]), phase, int(match[5] or 0)
    return None


@dataclass(frozen=True)
class Release:
    repo: str
    tag: str
    notes: str
    size: int
    digest: str

    def url(self, filename):
        return f"https://github.com/{repository(self.repo)}/releases/download/{self.tag}/{filename}"


def latest(rows, repo, *, beta=False, current=__version__):
    repository(repo)
    if not isinstance(rows, list):
        raise UpdateError("GitHub 返回格式异常。")
    best, chosen = version(current), None
    for row in rows:
        if not isinstance(row, dict) or row.get("draft"):
            continue
        number = version(row.get("tag_name"))
        if not number or number <= best or (not beta and (row.get("prerelease") or number[3] < 2)):
            continue
        best, chosen = number, row
    if not chosen:
        return None
    assets = chosen.get("assets")
    if not isinstance(assets, list):
        raise UpdateError("新版本缺少发布文件。")
    files = {item.get("name"): item for item in assets if isinstance(item, dict)
             and item.get("name") in (SETUP, SUM) and item.get("state") == "uploaded"}
    size = files.get(SETUP, {}).get("size")
    if SUM not in files or type(size) is not int or not 0 < size <= MAX_SIZE:
        raise UpdateError(f"新版本 {chosen['tag_name']} 的安装包或校验文件不完整。")
    digest = files[SETUP].get("digest") or ""
    if digest and (not isinstance(digest, str) or not re.fullmatch("sha256:[0-9a-fA-F]{64}", digest)):
        raise UpdateError("GitHub 安装包摘要无效。")
    return Release(repo, chosen["tag_name"], str(chosen.get("body") or "无版本说明")[:4000],
                   size, digest[7:].lower())


def _blocks(client, url, limit, *, asset=False, cancel=None):
    deadline = time.monotonic() + (180 if asset else 25)
    for _ in range(4):
        if cancel is not None and cancel.is_set():
            raise UpdateError("已取消下载。")
        with client.stream("GET", url, follow_redirects=False) as res:
            if res.is_redirect and asset:
                url = urljoin(url, res.headers.get("location", ""))
                target = urlsplit(url)
                if target.scheme != "https" or target.netloc not in CDNS:
                    raise UpdateError("下载地址不在 GitHub 允许范围内。")
                continue
            res.raise_for_status()
            encoding = res.headers.get("content-encoding", "identity").strip().lower()
            if asset and encoding not in ("", "identity"):
                raise UpdateError("服务器返回了非预期的文件编码。")
            used = 0
            for chunk in res.iter_bytes(128 * 1024):
                if cancel is not None and cancel.is_set():
                    raise UpdateError("已取消下载。")
                used += len(chunk)
                if time.monotonic() > deadline or used > limit:
                    raise UpdateError("响应超时或文件超过限制。")
                yield chunk
            return
    raise UpdateError("发布文件重定向次数过多。")


def _system_proxy():
    """Read HTTP(S) proxy from Windows Internet Settings / env without enabling .netrc."""
    proxies = getproxies()
    for scheme in ("https", "http"):
        raw = proxies.get(scheme)
        if not isinstance(raw, str) or not raw.strip():
            continue
        candidate = raw.strip()
        if "://" not in candidate:
            candidate = "http://" + candidate
        parsed = urlsplit(candidate)
        if parsed.scheme in ("http", "https") and parsed.netloc:
            return candidate
    return None


def _client(transport):
    proxy = None if transport is not None else _system_proxy()
    kwargs = {"timeout": 15, "trust_env": False, "transport": transport,
              "headers": {"User-Agent": "TriPet/" + __version__, "Accept-Encoding": "identity"}}
    if proxy:
        kwargs["proxy"] = proxy
    try:
        return httpx.Client(**kwargs)
    except ValueError:
        kwargs.pop("proxy", None)
        return httpx.Client(**kwargs)


def check(repo, beta=False, *, transport=None):
    url = f"https://api.github.com/repos/{repository(repo)}/releases?per_page=30"
    with _client(transport) as client:
        data = b"".join(_blocks(client, url, 2 * 1024**2))
    return latest(json.loads(data), repo, beta=beta)


def download(release, profile, *, transport=None, cancel=None):
    if not version(release.tag) or version(release.tag) <= version(__version__):
        raise UpdateError("版本已过期，请重新检查。")
    if not 0 < release.size <= MAX_SIZE:
        raise UpdateError("文件大小无效。")
    folder = Path(profile) / "updates"
    folder.mkdir(exist_ok=True)
    if folder.is_symlink() or folder.is_junction():
        raise UpdateError("下载目录不能是链接。")
    check_space(folder, release.size)
    with _client(transport) as client:
        data = b"".join(_blocks(client, release.url(SUM), 512, asset=True, cancel=cancel))
        match = re.fullmatch(rb"([a-fA-F0-9]{64}) +\*?TriPet-Setup\.exe", data.strip())
        if not match:
            raise UpdateError("无法核实安装包校验文件。")
        expected = match[1].decode("ascii").lower()
        if release.digest and expected != release.digest:
            raise UpdateError("GitHub 与发布文件的校验值不一致。")
        path = folder / (uuid4().hex + ".part")
        dest = folder / ("TriPet-Setup-" + expected + ".exe")
        sha = hashlib.sha256()
        try:
            with path.open("xb") as f:
                for block in _blocks(client, release.url(SETUP), release.size, asset=True, cancel=cancel):
                    sha.update(block)
                    f.write(block)
                if f.tell() != release.size or sha.hexdigest() != expected:
                    raise UpdateError("安装包长度或 SHA-256 不匹配，已取消更新。")
            os.replace(path, dest)
        finally:
            path.unlink(missing_ok=True)
    # Keep only the latest verified installer so repeated upgrades do not accumulate ~90 MiB files.
    for old in folder.glob("TriPet-Setup-*.exe"):
        if old != dest and not old.is_symlink():
            with suppress(OSError):
                old.unlink()
    return dest, expected


def launch(path, digest):
    # Run only the previously selected artifact, after workers and the database close.
    if path.name != f"TriPet-Setup-{digest}.exe" or path.is_symlink() or path.parent.is_junction():
        raise UpdateError("安装包路径已改变。")
    with path.open("rb") as file:
        if hashlib.file_digest(file, "sha256").hexdigest() != digest:
            raise UpdateError("安装包发生变化。")
    # Strip unrelated shell tokens while preserving DEEPSEEK_API_KEY so the post-install
    # relaunch of TriPet does not lose environment-based DeepSeek auth.
    safe_env = {
        k: v for k, v in os.environ.items()
        if k.upper() == "DEEPSEEK_API_KEY" or not k.upper().endswith(("_KEY", "_TOKEN", "_SECRET"))
    }
    subprocess.Popen([str(path)], cwd=path.parent, env=safe_env, creationflags=subprocess.CREATE_NO_WINDOW)

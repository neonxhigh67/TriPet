import json
import math
import os
import re
import tempfile
import time
import tomllib
from datetime import datetime
from email.utils import parsedate_to_datetime
from pathlib import Path

import httpx

from tripet.core.models import BalanceItem, Snapshot, WindowBucket
from tripet.system.credentials import api_key, balance_scope
from tripet.system.process_runner import CliExitError, cli_phase, resolve, run

from . import codex
from .identity import (
    UNKNOWN,
    AuthIssue,
    Identity,
    account_scope,
    agy_identity,
    credits_label,
    mask_email,
)


def retry_delay(error, failures):
    backoff = min(30 * 2 ** (failures - 1), 900)
    if not isinstance(error, httpx.HTTPStatusError) or error.response.status_code not in (429, 503):
        return backoff
    raw = error.response.headers.get("Retry-After", "").strip()
    if not raw or len(raw) > 100:
        return backoff
    try:
        delay = int(raw) if raw.isdecimal() else parsedate_to_datetime(raw).timestamp() - time.time()
        return max(backoff, min(3600, math.ceil(delay)))
    except (TypeError, ValueError, OverflowError, OSError, IndexError):
        return backoff


def _rows(value):
    if isinstance(value, list):
        yield from (row for row in value if isinstance(row, dict))


def number(v):
    if type(v) in (int, float) and abs(v) < 1e100 and math.isfinite(v):
        return v


def epoch(v):
    if isinstance(v, str):
        try:
            return (
                datetime.fromisoformat(v).timestamp() if not v.startswith("1970-01-01T00:00:00") else 0
            )
        except (ValueError, OSError, OverflowError):
            return None
    value = number(v)
    return value if value is not None and 0 <= value < 253402214400 else None


def login_stamp(home=None):
    # Metadata only. A changed login file invalidates the association with log samples.
    home = home or Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    try:
        stat = (home / "auth.json").stat()
        return stat.st_mtime_ns, stat.st_size, stat.st_ino
    except OSError:
        return None


class Codex:
    def __init__(self, home=None):
        self.home = Path(home) if home else None
        self._binding = None

    def fetch(self):
        home = self.home or Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        self._binding = None
        if self.home and not home.is_dir():
            raise AuthIssue("profile_missing", "Codex 配置目录不存在，请重新选择")
        try:
            with (home / "config.toml").open("rb") as f:
                cfg = tomllib.load(f)
            profile = cfg.get("profiles", {}).get(cfg.get("profile"), {})
            provider = profile.get("model_provider", cfg.get("model_provider", "openai"))
            if provider != "openai":
                raise AuthIssue(
                    "custom_api", "第三方服务不提供 ChatGPT 订阅额度，任务与用量仍可查看", "自定义接口"
                )
        except (FileNotFoundError, tomllib.TOMLDecodeError, AttributeError, TypeError):
            pass
        before = login_stamp(home)
        try:
            snap = self.parse(codex.request(home) if self.home else codex.request())
        except codex.RpcIssue:
            if before != login_stamp(home):
                raise AuthIssue("account_changed", "查询期间 Codex 登录发生变化，请重新检测") from None
            raise
        if before != login_stamp(home):
            raise AuthIssue("account_changed", "查询期间 Codex 登录发生变化，请重新检测")
        elif before and snap.account != "unverified":
            self._binding = before, snap.account, snap.auth_method, snap.hint, snap.plan, snap.credits
        return snap

    def bind_log(self, snap):
        binding = getattr(self, "_binding", None)
        if (
            snap.account == "unverified"
            and binding
            and binding[0] == login_stamp()
            and snap.timestamp >= binding[0][0] / 1e9
        ):
            snap.account, snap.auth_method, snap.hint, snap.plan, snap.credits = binding[1:]

    @classmethod
    def from_log(cls, limits, stamp):
        if not isinstance(limits, dict) or limits.get("limit_id") != "codex":
            raise ValueError("未知额度组")
        group = {}
        for name in ("primary", "secondary"):
            w = limits.get(name)
            if not isinstance(w, dict):
                continue
            mins = number(w.get("window_minutes"))
            if mins and mins > 0:
                group[name] = {
                    "usedPercent": w.get("used_percent"),
                    "windowDurationMins": mins,
                    "resetsAt": w.get("resets_at"),
                }
        snapshot = cls.parse({"rateLimits": group})
        snapshot.account = account_scope("Codex", limits)
        if not group.get("primary") or len(snapshot.windows) != len(group):
            raise ValueError("额度记录不完整")
        snapshot.timestamp = stamp
        return snapshot

    @staticmethod
    def parse(data):
        group = (data.get("rateLimitsByLimitId") or {}).get("codex") or data.get("rateLimits") or {}
        result = []
        for name in ("primary", "secondary"):
            limit = group.get(name) or {}
            if not isinstance(limit, dict):
                continue
            used = number(limit.get("usedPercent"))
            if used is None or not 0 <= used <= 100:
                continue
            mins = number(limit.get("windowDurationMins"))
            period = {300: "5 小时", 10080: "每周"}.get(mins, f"{mins} 分钟" if mins else "当前周期")
            result.append(WindowBucket("Codex", period, 100 - used, reset=epoch(limit.get("resetsAt"))))
        identity = data.get("account") or {}
        plan = str(identity.get("planType") or group.get("planType") or "")
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,32}", plan):
            plan = ""
        return Snapshot(
            result,
            account=account_scope("Codex", data),
            auth_method="ChatGPT" if identity.get("type") in ("chatgpt", "chatgptAuthTokens") else "",
            hint=mask_email(identity.get("email")),
            plan=plan,
            credits=credits_label(group) or credits_label(data.get("rateLimits") or {}),
        )


class UnsupportedCLI(ValueError):
    pass


AGY_ENV_OVERRIDES = {"AGY_CLI_DISABLE_AUTO_UPDATE": "true"}


def _agy_cwd() -> Path:
    """Avoid inheriting project settings. The CLI may still discover user-level MCPs."""
    folder = Path(tempfile.gettempdir()) / "tripet-agy-cwd"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


class Antigravity:
    verified = None

    def fetch(self):
        argv = resolve("agy")
        fingerprint = (argv[0], Path(argv[0]).stat().st_mtime_ns)
        cwd = _agy_cwd()
        deadline = time.monotonic() + 20

        def query(*args, limit=20):
            cli_phase("agy." + args[0])
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("查询超时")
            value = run(
                [*argv, *args],
                timeout=min(limit, remaining),
                env_overrides=AGY_ENV_OVERRIDES,
                cwd=cwd,
                single_process=(
                    args[0] == "usage" and len(argv) == 1 and Path(argv[0]).name.lower() == "agy.exe"
                ),
            )
            # Process startup/cleanup also consumes the shared budget.
            if time.monotonic() >= deadline:
                raise TimeoutError("查询超时")
            return value

        def identify():
            for attempt in range(2):
                try:
                    return agy_identity(query("login", "--status", limit=8))
                except AuthIssue:
                    raise
                except TimeoutError:
                    raise
                except CliExitError as exc:
                    parsed_id = agy_identity(exc.output)
                    if parsed_id.scope != UNKNOWN:
                        return parsed_id
                    if attempt == 0 and deadline - time.monotonic() > 2:
                        time.sleep(0.35)
                        continue
                    # Ambiguous exit code without signed-out text is transient; do not clear account.
                    raise
                except ChildProcessError as exc:
                    if exc.args == (1,):
                        return Identity(method="signed_out")
                    return Identity()
                except OSError:
                    return Identity()
            return Identity()

        before = identify()
        if before.method == "signed_out":
            raise AuthIssue("signed_out", "未登录或授权失效，请运行 agy login")
        try:
            parsed = self.parse(json.loads(query("usage", "--json")))
        except (ValueError, ChildProcessError, OSError) as exc:
            if before.scope != UNKNOWN:
                # Do not leave a previous account visible after a failed switch.
                exc.verified_scope = before.scope
            # Timeouts already consume the query budget. Never replace them with
            # an unrelated version probe or lose a changed-account marker.
            if self.verified != fingerprint and isinstance(exc, (ChildProcessError, ValueError)):
                version = re.search(
                    rb"(\d+)\.(\d+)\.(\d+)",
                    query("--version"),
                )
                if not version or tuple(map(int, version.groups())) < (1, 5, 22):
                    raise UnsupportedCLI("请升级 agy") from None
                self.verified = fingerprint
            raise
        self.verified = fingerprint
        if before.scope != UNKNOWN:
            after = identify()
            if after.method == "signed_out":
                raise AuthIssue("signed_out", "未登录或授权失效，请运行 agy login")
            if after.scope == UNKNOWN:
                raise ChildProcessError("status_unavailable")
            if after.scope != before.scope:
                raise AuthIssue("account_changed", "查询期间登录状态变化，请重新检测")
            parsed.account = before.scope
            parsed.auth_method = before.method
            parsed.hint = before.hint
        else:
            parsed.account = UNKNOWN
        return parsed

    @staticmethod
    def parse(data):
        groups = data.get("command", {}).get("data", {}).get("groups", [])
        result = {}
        for g in _rows(groups):
            raw_name = str(g.get("name") or "Gemini")
            low_name = raw_name.lower()
            if "claude" in low_name or "gpt" in low_name or "3p" in low_name:
                continue
            name = "Gemini" if "gemini" in low_name else raw_name
            for b in _rows(g.get("buckets")):
                if b.get("disabled"):
                    continue
                bid = str(b.get("id") or "")
                if bid.lower().startswith("3p"):
                    continue
                f = number(b.get("remaining_fraction"))
                count = number(b.get("remaining_amount"))
                if f is not None and not 0 <= f <= 1:
                    continue
                if f is None and (count is None or count < 0):
                    continue
                period = str(b.get("window") or b.get("name") or "当前周期")
                identity = bid or raw_name
                result[identity, period] = WindowBucket(
                    name,
                    {"weekly": "每周", "5h": "5 小时"}.get(period, period),
                    f * 100 if f is not None else None,
                    count,
                    epoch(b.get("reset_time")),
                    bucket_id=identity,
                )
        info = data.get("command", {}).get("data", {})
        scope = account_scope("Antigravity", info)
        if scope == "unverified":
            scope = account_scope("Antigravity", data)
        return Snapshot(
            sorted(result.values(), key=lambda w: (w.group, w.period != "5 小时")), account=scope
        )


class DeepSeek:
    def fetch(self):
        return self.fetch_key(api_key())

    def fetch_key(self, key):
        if not key:
            raise AuthIssue("missing_key", "请在账号中心配置 DeepSeek API Key", "DeepSeek API Key")
        if key.startswith(("sk-or-", "sk-proj-", "sk-svcacct-", "AIza")):
            raise AuthIssue("wrong_key", "请使用 DeepSeek 开放平台密钥", "DeepSeek API Key")
        r = httpx.get(
            "https://api.deepseek.com/user/balance",
            headers={"Authorization": "Bearer " + key},
            timeout=12,
        )
        r.raise_for_status()
        result = self.parse(r.json())
        result.account = balance_scope(key)
        result.auth_method = "DeepSeek API Key"
        return result

    @staticmethod
    def parse(data):
        result = []
        available = data.get("is_available", True)
        if not isinstance(available, bool):
            raise TypeError("invalid availability")
        for item in _rows(data.get("balance_infos")):
            if item.get("currency") not in ("CNY", "USD"):
                continue
            amounts = [str(item.get(k)) for k in ("total_balance", "topped_up_balance", "granted_balance")]
            if not all(re.fullmatch(r"-?[0-9]{1,15}(?:\.[0-9]{1,30})?(?:[eE]-[0-9]{1,2})?", n) for n in amounts):
                continue
            result.append(BalanceItem(item["currency"], *amounts))
        return Snapshot(balances=result, available=available)


PROVIDERS = {"Codex": Codex(), "Antigravity": Antigravity(), "DeepSeek": DeepSeek()}


def error_code(e):
    """Stable, privacy-safe classification. Never include raw CLI output or URLs."""
    if isinstance(e, AuthIssue):
        return e.code
    if isinstance(e, codex.RpcIssue):
        return "codex_rpc"
    if isinstance(e, FileNotFoundError):
        return "cli_missing"
    if isinstance(e, UnsupportedCLI):
        return "cli_version"
    if isinstance(e, (TimeoutError, httpx.TimeoutException)):
        return "timeout"
    if isinstance(e, httpx.HTTPStatusError):
        return f"http_{e.response.status_code}"
    if isinstance(e, httpx.HTTPError):
        return "network"
    if isinstance(e, ChildProcessError):
        return "cli_exit"
    if isinstance(e, PermissionError):
        return "permission"
    if isinstance(e, json.JSONDecodeError):
        return "invalid_json"
    if isinstance(e, (ValueError, TypeError, AttributeError, KeyError)):
        return "invalid_response"
    if isinstance(e, OSError):
        return "io"
    return "unknown"


def diagnostic(name, e):
    if isinstance(e, codex.RpcIssue):
        return str(e)
    if isinstance(e, AuthIssue):
        return str(e)
    if isinstance(e, FileNotFoundError):
        tool = "agy" if name == "Antigravity" else "Codex CLI"
        return f"未找到 {tool}，请安装或更新 PATH 后重启 TriPet"
    if isinstance(e, (TimeoutError, httpx.TimeoutException)):
        return "连接超时，请检查网络或代理，将自动重试"
    if isinstance(e, httpx.HTTPStatusError):
        if e.response.status_code >= 500:
            return f"服务暂时不可用（HTTP {e.response.status_code}），将自动重试"
        return {401: "API Key 无效", 403: "密钥权限不足或服务受限", 429: "查询过于频繁"}.get(
            e.response.status_code, f"HTTP {e.response.status_code}"
        )
    if isinstance(e, httpx.HTTPError):
        return "网络连接失败，请检查代理或 VPN，将自动重试"
    if name == "DeepSeek" and error_code(e) in ("invalid_json", "invalid_response"):
        return "余额格式异常，等待重新同步"
    if name == "Antigravity":
        return {
            "cli_version": "请升级至 agy 1.5.22 或更高版本",
            "cli_exit": "agy 查询退出异常，请检查 Google 登录和 CLI 状态",
            "invalid_json": "agy 未返回有效 JSON",
            "invalid_response": "agy 未返回可识别的 Gemini 额度",
            "permission": "无权运行 agy，请检查本机权限",
            "io": "无法读取 agy 查询结果",
        }.get(error_code(e), "检查 agy ≥ 1.5.22 和 Google 登录")
    if name == "Codex":
        return "请检查 Codex 登录与额度权限"
    return "请检查 API Key 和网络连接"

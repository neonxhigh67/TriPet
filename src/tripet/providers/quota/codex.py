import json

from tripet import __version__
from tripet.system.process_runner import cli_phase, resolve, run

from .identity import UNKNOWN, AuthIssue, account_scope


class RpcIssue(RuntimeError):
    """A failed RPC carries no raw server message and proves no login status."""

    def __init__(self, denied=False):
        super().__init__("Codex 服务暂未返回额度，将自动重试")
        self.denied = denied
        self.verified_scope = ""


def _denied(error):
    if not isinstance(error, dict):
        return False
    data = error.get("data")
    if not isinstance(data, dict):
        data = {}
    return any(
        str(value).lower() in {"401", "403", "unauthorized", "forbidden", "permission_denied"}
        for value in (error.get("code"), data.get("status"), data.get("statusCode"), data.get("code"))
    )


def exchange(p, *, identify=False):
    def send(method, params, idx=None):
        cli_phase(method)
        req = {"method": method, "params": params}
        if idx is not None:
            req["id"] = idx
        p.stdin.write((json.dumps(req) + "\n").encode())
        p.stdin.flush()
        if idx is None:
            return
        for line in p.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if isinstance(msg, dict) and msg.get("id") == idx and "method" not in msg:
                if "error" in msg:
                    raise RpcIssue(_denied(msg["error"]))
                return msg["result"]
        raise ChildProcessError("Codex 服务已退出")

    send("initialize", {"clientInfo": {"name": "tripet", "title": "TriPet", "version": __version__}}, 1)
    send("initialized", {})
    failure = None
    try:
        limits = send("account/rateLimits/read", {}, 2)
    except RpcIssue as issue:
        if not identify:
            raise
        failure = issue
        limits = None
    if identify:
        try:
            identity = send("account/read", {"refreshToken": False}, 3)
        except (RpcIssue, ChildProcessError):
            if limits is None:
                if failure and failure.denied:
                    raise AuthIssue("auth_failed", "Codex 授权失效或没有额度权限，请重新登录") from None
                raise RpcIssue() from None
            return limits
        account = identity.get("account") if isinstance(identity, dict) else None
        if isinstance(account, dict):
            kind = str(account.get("type", "")).lower()
            if kind == "apikey":
                raise AuthIssue(
                    "api_billing", "API Key 按用量计费，不提供 ChatGPT 订阅额度", "OpenAI API Key"
                )
            if kind == "amazonbedrock":
                raise AuthIssue("api_billing", "请通过 AWS 查看用量和费用", "Amazon Bedrock")
            if limits is None:
                if failure and failure.denied:
                    raise AuthIssue("auth_failed", "已登录，额度授权失效或受限，请检查工作区权限", "ChatGPT")
                failed = RpcIssue()
                scope = account_scope("Codex", {"account": account})
                if scope != UNKNOWN:
                    failed.verified_scope = scope
                raise failed
            limits["account"] = account
        elif isinstance(identity, dict) and "account" in identity and account is None:
            raise AuthIssue("signed_out", "Codex 未登录，请运行 codex login")
        elif limits is None or (isinstance(identity, dict) and "account" in identity):
            raise RpcIssue()
    return limits


def request(home=None):
    # A quota-only handshake must not start the user's project tools.
    options = ["-c", "mcp_servers={}", "-c", "plugins={}"]
    env = {"CODEX_HOME": str(home)} if home else None
    return run(
        [*resolve("codex"), "app-server", *options],
        lambda p: exchange(p, identify=True),
        env_overrides=env,
    )

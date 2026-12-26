"""CLI authentication signals. Raw responses and identifiers never leave the worker."""

import hashlib
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

UNKNOWN = "unverified"


class AuthIssue(PermissionError):
    def __init__(self, code, message, method=""):
        super().__init__(message)
        self.code = code
        self.method = method


def account_scope(platform, data):
    nested = data.get("account")
    # A team workspace may return one accountId for several different members.
    if platform == "Codex" and isinstance(nested, dict):
        workspace = (
            data.get("accountId")
            or data.get("account_id")
            or nested.get("accountId")
            or nested.get("account_id")
        )
        member = nested.get("userId") or nested.get("user_id") or nested.get("email")
        if (
            isinstance(workspace, str)
            and workspace.strip()
            and isinstance(member, str)
            and member.strip()
        ):
            key = f"Codex|workspace|{workspace.strip()}|member|{member.strip().casefold()}"
            return hashlib.sha256(key.encode()).hexdigest()[:32]
    for obj in (data, nested):
        if not isinstance(obj, dict):
            continue
        for field in ("account_id", "accountId", "user_id", "userId", "email"):
            value = obj.get(field)
            if isinstance(value, str) and value.strip():
                value = value.strip()
                if field == "email":
                    value = value.casefold()
                key = f"{platform}|{field.replace('_', '').lower()}|{value}"
                return hashlib.sha256(key.encode()).hexdigest()[:32]
    return UNKNOWN


def mask_email(value):
    if not isinstance(value, str) or not re.fullmatch(r"[^\s@]+@[^\s@]+", value.strip()):
        return ""
    user, domain = value.strip().split("@")
    return f"{user[:1]}***@{domain[:1]}***"


@dataclass(frozen=True)
class Identity:
    scope: str = UNKNOWN
    method: str = ""
    hint: str = ""


def agy_identity(raw):
    text = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", raw[:8192].decode("utf8", "replace"))
    if re.search(r"\b(?:gemini )?api[ _-]?key\b", text, re.IGNORECASE):
        raise AuthIssue(
            "api_billing", "Gemini API Key 不提供订阅额度，请到 AI Studio 查看用量", "Gemini API Key"
        )
    if re.search(r"not (?:signed|logged) in|signed out|unauthenticated", text, re.IGNORECASE):
        raise AuthIssue("signed_out", "未登录，请运行 agy login")
    # Match only the login record, never unrelated email addresses in a warning.
    matches = re.findall(
        r"(?im)^\s*(?:signed in as|logged in as|authenticated as|account:)\s*"
        r"([^\s<>()@]+@[^\s<>()@]+)\s*(?:\(([^)\r\n]+)\))?\.?\s*$",
        text,
    )
    if len(matches) != 1:
        return Identity()
    email, mode = matches[0]
    email = email.rstrip(".")
    method = "Google OAuth" if "oauth" in mode.lower() else "Google 账号"
    return Identity(account_scope("Antigravity", {"email": email}), method, mask_email(email))


def credits_label(group):
    info = group.get("credits")
    if not isinstance(info, dict):
        return ""
    if info.get("unlimited") is True:
        return "不限量"
    try:
        amount = Decimal(str(info.get("balance")))
        if amount.is_finite() and abs(amount) < 10**15:
            return f"{amount:.2f}"
    except InvalidOperation:
        pass
    if info.get("hasCredits") is False:
        return "无可用点数"
    return ""

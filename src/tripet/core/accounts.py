"""Local account preferences, separate from the CLI's own login sessions."""

import hashlib
from pathlib import Path

from tripet.providers.quota.identity import UNKNOWN, AuthIssue


def home_id(path):
    return "cx-" + hashlib.sha256(str(path).casefold().encode()).hexdigest()[:24]


def clean_alias(value):
    value = " ".join(value.split())[:32]
    if "@" in value or any(token in value.lower() for token in ("sk-", "aiza", "bearer ")):
        raise ValueError("备注不能使用邮箱或密钥")
    return value


def quota_summary(snap):
    if not snap:
        return ""
    if snap.balances:
        return "  ·  ".join(b.money(b.total) for b in snap.balances)
    return "  ·  ".join(f"{w.period} {w.value}" for w in snap.windows[:3])


class AccountBook:
    """Only store pseudonyms and the latest observed reading, never raw CLI responses."""

    def __init__(self, store):
        self.store = store
        self.people = store.get("accounts/known", {})
        self.pins = store.get("accounts/pins", {})
        self.homes = store.get("accounts/codex_homes", [])
        self.home = store.get("accounts/codex_home", "")
        self.methods = {}

    def select_home(self, path):
        if path:
            home = Path(path).resolve()
            if not home.is_dir() or not any((home / f).is_file() for f in ("auth.json", "config.toml")):
                raise ValueError("请选择已登录的 Codex 配置目录，需包含 auth.json 或 config.toml")
            path = str(home)
            if path not in self.homes:
                self.homes.append(path)
                self.store.set("accounts/codex_homes", self.homes)
        self.home = path
        self.store.set("accounts/codex_home", path)
        self.pin("Codex", "")

    def forget_home(self, path):
        if path and path != self.home and path in self.homes:
            self.homes.remove(path)
            self.store.set("accounts/codex_homes", self.homes)

    def pin(self, platform, scope):
        if scope and scope not in self.people.get(platform, {}):
            raise ValueError("请选择已识别的账号")
        self.pins[platform] = scope
        self.store.set("accounts/pins", self.pins)

    def conflict(self, name, snap):
        expected = self.pins.get(name)
        if expected and snap.account != expected:
            return AuthIssue(
                "wrong_account", "当前 CLI 与锁定账号不符，请切换登录或解除锁定", snap.auth_method
            )
        return None

    def remember(self, name, snap, *, persist=True):
        if name not in ("Codex", "Antigravity"):
            return
        self.methods[name] = snap.auth_method
        if snap.account in ("", UNKNOWN):
            return
        group = self.people.setdefault(name, {})
        entry = group.setdefault(snap.account, {})
        entry.update(
            hint=snap.hint,
            method=snap.auth_method,
            plan=snap.plan,
            stamp=snap.timestamp,
            summary=quota_summary(snap),
        )
        if persist:
            self.store.set("accounts/known", self.people)
        return True

    def description(self, name, scope):
        entry = self.people.get(name, {}).get(scope, {})
        title = entry.get("alias") or entry.get("hint") or name
        return f"{title} · {scope[:6]}" if scope and scope != UNKNOWN else "未核实身份"

    def rename(self, name, scope, alias):
        entry = self.people[name][scope]
        entry["alias"] = clean_alias(alias)
        self.store.set("accounts/known", self.people)

    def forget(self, name, scope):
        if scope == self.pins.get(name):
            self.pin(name, "")
        self.people.get(name, {}).pop(scope, None)
        self.store.set("accounts/known", self.people)

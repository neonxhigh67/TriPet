"""Opt-in read-only balances. Each service has a fixed origin and credential slot."""

import os
import time
from decimal import Decimal
from pathlib import Path

import httpx

from tripet.core.accounts import home_id, quota_summary
from tripet.system import credentials

from . import Codex, DeepSeek, diagnostic

ROUTER = "OpenRouter"


def router_balance(key, *, transport=None):
    if not key:
        raise ValueError("未设置 OpenRouter 密钥")
    with httpx.Client(timeout=12, follow_redirects=False, transport=transport) as client:
        response = client.get(
            "https://openrouter.ai/api/v1/credits", headers={"Authorization": "Bearer " + key}
        )
        response.raise_for_status()
        data = response.json()["data"]
        total, used = (Decimal(str(data[k])) for k in ("total_credits", "total_usage"))
        if not all(x.is_finite() and abs(x) < 10**15 for x in (total, used)):
            raise ValueError("无效额度")
        return f"${total - used:,.4f}"


class SecondaryBalances:
    """Explicitly enabled additional sources. Never switch the main billing profile."""

    def __init__(self, controller):
        self.c = controller
        self.watch = set(controller.store.get("balance_watch", []))
        self.due = {}
        self.results = {}
        self.levels = {}
        self.cancelled = set()
        self.last_start = {}
        self.next_cli = 0
        self.default_home = str(Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").resolve())
        self.current_home = home_id(self.c.accounts.home or self.default_home)
        self.current_ds = credentials.active_deepseek_id(self.c.store)
        self.profiles = {}
        self.reload_profiles()

    def reload_profiles(self):
        self.profiles = {p["id"]: p["scope"] for p in credentials.list_deepseek_profiles(self.c.store)}
        self.profiles["env"] = credentials.balance_scope(credentials.profile_key("env"))

    def invalidate(self, pid):
        if not pid:
            return
        if "balance/" + pid in self.c.busy:
            self.cancelled.add(pid)
        self.results.pop(pid, None)
        self.levels.pop(pid, None)
        self.due.pop(pid, None)

    def changed_main(self, name):
        if name == "Codex":
            old = self.current_home
            self.current_home = new = home_id(self.c.accounts.home or self.default_home)
        else:
            self.reload_profiles()
            old = self.current_ds
            self.current_ds = new = credentials.active_deepseek_id(self.c.store)
        for pid in {old, new}:
            self.invalidate(pid)

    def set_watch(self, pid, enable):
        if enable:
            self.watch.add(pid)
        else:
            self.watch.discard(pid)
        self.c.store.set("balance_watch", sorted(self.watch))
        self.invalidate(pid)
        self.reload_profiles()
        self.refresh()
        self.c.changed.emit()

    def refresh(self, force=False, *, only=None):
        if not self.watch or self.c.paused:
            return
        now = time.monotonic()
        for pid in sorted(self.watch):
            is_cli = pid.startswith("cx-")
            service = "Codex" if is_cli else ROUTER if pid == ROUTER else "DeepSeek"
            if only and service != only:
                continue
            name = "balance/" + pid
            if name in self.c.busy or pid in (self.current_ds, self.current_home):
                continue
            if force and now - self.last_start.get(pid, float("-inf")) >= 15:
                self.due.pop(pid, None)
            if self.due.get(pid, 0) > now:
                continue
            if is_cli:
                if now < max(self.next_cli, self.c.cli_resume_at) or any(
                    k in ("Codex", "Antigravity", "self_check") or k.startswith("balance/cx-") for k in self.c.busy
                ):
                    continue
                home = next((h for h in self.c.accounts.homes if home_id(h) == pid), None)
                if not home:
                    self.due[pid] = now + 300
                    continue
                job = Codex(home).fetch
                self.next_cli = now + 15
            else:
                scope = self.profiles.get(pid)
                if pid != ROUTER and scope and scope == self.c.usage.account:
                    self.results[pid] = (time.time(), "与主密钥相同，已跳过", False)
                    self.due[pid] = now + 300
                    continue

                def job(p=pid, expected=scope):
                    return self.query(p, expected)

            self.due[pid] = now + 300
            self.last_start[pid] = now
            self.c.submit(name, job)

    def query(self, pid, scope):
        if pid == ROUTER:
            return router_balance(credentials.router_key())
        key = credentials.profile_key(pid) if scope else ""
        if not key or credentials.balance_scope(key) != scope:
            raise ValueError("凭据已变更")
        return DeepSeek().fetch_key(key)

    def receive(self, pid, value):
        if pid in self.cancelled:
            self.cancelled.discard(pid)
            return
        if pid not in self.watch or pid in (self.current_ds, self.current_home):
            return
        codex = pid.startswith("cx-")
        if (
            not codex
            and pid != ROUTER
            and not isinstance(value, Exception)
            and (value.account != self.profiles.get(pid) or value.account == self.c.usage.account)
        ):
            return
        if isinstance(value, Exception):
            msg = diagnostic("Codex" if codex else "DeepSeek", value)
            if pid == ROUTER:
                msg = (
                    "密钥没有余额权限"
                    if isinstance(value, httpx.HTTPStatusError) and value.response.status_code == 403
                    else "请检查 OpenRouter 密钥或连接"
                )
            self.results[pid] = (time.time(), msg, False)
        elif pid == ROUTER:
            self.results[pid] = (time.time(), value, True)
        else:
            if codex:
                if value.account in ("", "unverified"):
                    self.results[pid] = (time.time(), "身份未核实，请切为主账号检测", False)
                    self.c.changed.emit()
                    return
                self.c.accounts.remember("Codex", value)
                title = "Codex " + self.c.accounts.description("Codex", value.account)
                text = title + "   " + quota_summary(value)
            else:
                self.c.usage.balances(value.timestamp, value.balances, scope=value.account)
                profiles = credentials.list_deepseek_profiles(self.c.store)
                title = "DeepSeek " + next((p["name"] for p in profiles if p["id"] == pid), "环境变量")
                text = quota_summary(value)
            old_account, previous = self.levels.get(pid, ("", 0))
            if old_account != value.account:
                previous = 0
            level = value.alert(self.c.limits)
            self.levels[pid] = (value.account, level)
            if level > previous:
                self.c.alert.emit("warning", title + " · 额度偏低")
            elif previous and not level:
                self.c.alert.emit("happy", title + " · 额度已恢复")
            self.results[pid] = (value.timestamp, text, True)
        self.c.changed.emit()

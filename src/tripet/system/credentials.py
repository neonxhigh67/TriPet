import hashlib
import os
from contextlib import suppress
from uuid import uuid4

import pywintypes
import win32cred

TARGET = "TriPet/DeepSeek"
DS_PREFIX = "TriPet/DeepSeek/"
CHAT_PREFIX = "TriPet/Chat/"
ENV_PROFILE_ID = "env"

_BOUND_STORE = None


def _read_target(target):
    try:
        data = win32cred.CredRead(target, win32cred.CRED_TYPE_GENERIC)
        return data["CredentialBlob"].decode("utf-16-le").strip()
    except pywintypes.error as exc:
        if exc.winerror == 1168:
            return ""
        raise


def _write_target(target, key):
    if not key:
        try:
            win32cred.CredDelete(target, win32cred.CRED_TYPE_GENERIC)
        except pywintypes.error as exc:
            if exc.winerror != 1168:
                raise
        return
    win32cred.CredWrite(
        {
            "Type": win32cred.CRED_TYPE_GENERIC,
            "TargetName": target,
            "UserName": "TriPet",
            "CredentialBlob": key,
            "Persist": win32cred.CRED_PERSIST_LOCAL_MACHINE,
        }
    )


def mask_key(key: str) -> str:
    raw = (key or "").strip()
    if len(raw) <= 6:
        return "••••" if raw else ""
    prefix = raw[:3] if raw.startswith("sk-") else ""
    return f"{prefix}…{raw[-4:]}"


def balance_scope(key):
    """Separate balance series by credential without storing any key material."""
    if not key:
        return ""
    return hashlib.sha256(b"TriPet/balance/v1\0" + key.encode()).hexdigest()


def bind_store(store, *, migrate=True):
    """Bind active DeepSeek profile lookup to a Store and migrate legacy single key if present."""
    global _BOUND_STORE
    _BOUND_STORE = store
    if store is None or not migrate:
        return
    profiles = list_deepseek_profiles(store)
    if not profiles:
        legacy = ""
        with suppress(pywintypes.error, OSError):
            legacy = _read_target(TARGET)
        if legacy:
            pid = "ds-default-" + balance_scope(legacy)[:12]
            try:
                if not _read_target(DS_PREFIX + pid):
                    _write_target(DS_PREFIX + pid, legacy)
            except (pywintypes.error, OSError):
                return
            store.set(
                "deepseek_profiles",
                [
                    {
                        "id": pid,
                        "name": "默认密钥",
                        "hint": mask_key(legacy),
                        "scope": balance_scope(legacy),
                    }
                ],
            )
            if not store.get("deepseek_active"):
                env_present = bool(os.environ.get("DEEPSEEK_API_KEY", "").strip())
                store.set("deepseek_active", ENV_PROFILE_ID if env_present else pid)


def list_deepseek_profiles(store) -> list[dict]:
    if store is None:
        return []
    raw = store.get("deepseek_profiles", [])
    if not isinstance(raw, list):
        return []
    items = []
    seen = set()
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        pid = str(entry.get("id") or "").strip()
        name = str(entry.get("name") or "").strip()
        if not pid or not name or pid == ENV_PROFILE_ID or pid in seen:
            continue
        seen.add(pid)
        items.append(
            {
                "id": pid,
                "name": name[:32],
                "hint": str(entry.get("hint") or "")[:16],
                "scope": str(entry.get("scope") or ""),
            }
        )
    return items


def active_deepseek_id(store=None) -> str:
    store = store or _BOUND_STORE
    env_present = bool(os.environ.get("DEEPSEEK_API_KEY", "").strip())
    if store is None:
        return ENV_PROFILE_ID if env_present else ""
    active = str(store.get("deepseek_active", "") or "").strip()
    profiles = list_deepseek_profiles(store)
    if active:
        return active
    if env_present:
        return ENV_PROFILE_ID
    return profiles[0]["id"] if profiles else ""


def add_deepseek_profile(store, name: str, raw_key: str, *, activate: bool = True) -> dict:
    clean_name = (name or "").strip()[:32] or "DeepSeek 密钥"
    clean_key = (raw_key or "").strip()
    if not clean_key:
        raise ValueError("请输入有效的 API Key")
    if clean_key.startswith(("sk-or-", "sk-proj-", "sk-svcacct-", "AIza")):
        raise ValueError("请使用 DeepSeek 开放平台密钥")
    if clean_key in clean_name or clean_name.lower().startswith(("sk-", "bearer ")):
        raise ValueError("请勿用密钥作为备注")
    fingerprint = balance_scope(clean_key)
    if fingerprint == balance_scope(os.environ.get("DEEPSEEK_API_KEY", "").strip()):
        raise ValueError("此密钥已由环境变量提供，请选择环境变量")
    if any(p["scope"] == fingerprint for p in list_deepseek_profiles(store)):
        raise ValueError("此密钥已保存，请选择对应账号")
    pid = "ds-" + uuid4().hex[:8]
    _write_target(DS_PREFIX + pid, clean_key)
    entry = {
        "id": pid,
        "name": clean_name,
        "hint": mask_key(clean_key),
        "scope": balance_scope(clean_key),
    }
    profiles = list_deepseek_profiles(store)
    profiles.append(entry)
    store.set("deepseek_profiles", profiles)
    if activate:
        store.set("deepseek_active", pid)
        with suppress(pywintypes.error, OSError):
            _write_target(TARGET, clean_key)
    return entry


def select_deepseek_profile(store, profile_id: str) -> str:
    env_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if profile_id == ENV_PROFILE_ID:
        if not env_key:
            raise ValueError("环境变量 DEEPSEEK_API_KEY 未设置")
        store.set("deepseek_active", ENV_PROFILE_ID)
        return balance_scope(env_key)
    profiles = list_deepseek_profiles(store)
    chosen = next((p for p in profiles if p["id"] == profile_id), None)
    if not chosen:
        raise ValueError("未找到指定的 DeepSeek 密钥")
    secret = _read_target(DS_PREFIX + profile_id)
    if not secret:
        raise ValueError("凭据管理器中未找到该密钥，请重新添加")
    store.set("deepseek_active", profile_id)
    with suppress(pywintypes.error, OSError):
        _write_target(TARGET, secret)
    return balance_scope(secret)


def delete_deepseek_profile(store, profile_id: str) -> str:
    profiles = [p for p in list_deepseek_profiles(store) if p["id"] != profile_id]
    if _read_target(TARGET) == _read_target(DS_PREFIX + profile_id):
        _write_target(TARGET, "")
    _write_target(DS_PREFIX + profile_id, "")
    store.set("deepseek_profiles", profiles)
    if store.get("deepseek_active") == profile_id:
        env_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
        if env_key:
            store.set("deepseek_active", ENV_PROFILE_ID)
            _write_target(TARGET, "")
            return balance_scope(env_key)
        if profiles:
            next_id = profiles[0]["id"]
            store.set("deepseek_active", next_id)
            secret = _read_target(DS_PREFIX + next_id)
            with suppress(pywintypes.error, OSError):
                _write_target(TARGET, secret)
            return balance_scope(secret)
        store.set("deepseek_active", "")
        with suppress(pywintypes.error, OSError):
            _write_target(TARGET, "")
        return ""
    return balance_scope(api_key(store))


def api_key(store=None):
    store = store or _BOUND_STORE
    env_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if store is not None:
        active = str(store.get("deepseek_active", "") or "").strip()
        if active:
            # Never silently bill another account when a selected credential goes missing.
            return env_key if active == ENV_PROFILE_ID else _read_target(DS_PREFIX + active)
    if env_key:
        return env_key
    if store is not None:
        for profile in list_deepseek_profiles(store):
            secret = _read_target(DS_PREFIX + profile["id"])
            if secret:
                return secret
    return _read_target(TARGET)


def rename_deepseek_profile(store, profile_id, name):
    profiles = list_deepseek_profiles(store)
    item = next((p for p in profiles if p["id"] == profile_id), None)
    if item is None or not name:
        raise ValueError("请选择已保存的密钥并填写备注")
    item["name"] = name[:32]
    store.set("deepseek_profiles", profiles)


def key_for_scope(store, expected):
    """Never send a queued request with a newly selected or replaced credential."""
    value = api_key(store)
    if (
        not value
        or balance_scope(value) != expected
        or value.startswith(("sk-or-", "sk-proj-", "sk-svcacct-", "AIza"))
    ):
        return ""
    return value


def profile_key(pid):
    if pid == ENV_PROFILE_ID:
        return os.environ.get("DEEPSEEK_API_KEY", "").strip()
    return _read_target(DS_PREFIX + pid)


def store_key(key):
    _write_target(TARGET, key)
    if _BOUND_STORE is not None and not key:
        _BOUND_STORE.set("deepseek_active", "")


def router_key():
    return _read_target("TriPet/Balance/OpenRouter")


def save_router_key(key):
    _write_target("TriPet/Balance/OpenRouter", key)


def get_secret(slot):
    if not slot:
        return ""
    return _read_target(CHAT_PREFIX + str(slot))


def set_secret(slot, key):
    if not slot:
        return
    _write_target(CHAT_PREFIX + str(slot), key)

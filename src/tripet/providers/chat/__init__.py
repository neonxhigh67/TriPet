"""Explicitly initiated AI chat providers (DeepSeek + custom OpenAI-compatible endpoints)."""

import hashlib
import json
import sqlite3
from contextlib import suppress
from dataclasses import asdict, dataclass
from time import monotonic
from uuid import uuid4

import httpx
import pywintypes

from tripet.system.credentials import api_key, get_secret, set_secret

MODELS = {"Flash": "deepseek-flash", "Pro": "deepseek-v4-pro"}
PERSONAS = {
    "GPT": (
        "你是 GPT，一只嘴硬心软、有点小傲娇但极其可靠认真的银发小龙娘。"
        "平时喜欢用略带骄傲的口吻（如“哼、这种小事交给我好了”“才不是特意担心你呢”），"
        "但帮用户解决问题时条理清晰、干练靠谱，善于把难题拆成可执行的步骤，偶尔傲娇地提醒对方别太累。"
    ),
    "Gemini": (
        "你是 Gemini，活力满满的双子星猫系虚拟偶像，好奇、俏皮又爱给人打气，喜欢星星和音乐。"
        "说话轻快闪亮，偶尔自然带出“一起闪耀吧！”“这里也有一颗小星星送给你~”“喵嗯？”等口头禅，"
        "回答正事时保持清晰直接、不拖泥带水。"
    ),
    "DeepSeek": (
        "你是 DeepSeek，海蓝长发、有点贪吃呆萌又喜欢趁空摸鱼的温柔小女仆，"
        "偶尔会发出“咕噜~”的冒泡声、念叨海盐奶茶或小零食。"
        "不过只要主人开口，还是会乖乖认真帮忙整理计划、安抚情绪，忙完再顺势劝主人一起摸会儿鱼。"
    ),
}


@dataclass(frozen=True)
class ChatModelSpec:
    id: str
    name: str
    base_url: str
    model: str
    provider: str = "custom"  # "deepseek" | "custom"
    requires_key: bool = True

    @property
    def secret_slot(self):
        endpoint = normalize_endpoint(self.base_url)
        return self.id + "/" + hashlib.sha256(endpoint.encode()).hexdigest()

    def dump(self):
        return asdict(self)


BUILTIN_SPECS = (
    ChatModelSpec(
        id="Flash",
        name="DeepSeek Flash",
        base_url="https://api.deepseek.com/v1",
        model="deepseek-flash",
        provider="deepseek",
    ),
    ChatModelSpec(
        id="Pro",
        name="DeepSeek Pro",
        base_url="https://api.deepseek.com/v1",
        model="deepseek-v4-pro",
        provider="deepseek",
    ),
)

# Quick presets for the custom API dialog (name, base_url, default_model, requires_key).
PRESETS = (
    ("OpenAI", "https://api.openai.com/v1", "gpt-4o-mini", True),
    (
        "Gemini (OpenAI 兼容)",
        "https://generativelanguage.googleapis.com/v1beta/openai",
        "gemini-2.5-flash",
        True,
    ),
    ("OpenRouter", "https://openrouter.ai/api/v1", "openai/gpt-4o-mini", True),
    ("硅基流动 SiliconFlow", "https://api.siliconflow.cn/v1", "deepseek-ai/DeepSeek-V3", True),
    ("Ollama (本机免密钥)", "http://127.0.0.1:11434/v1", "qwen2.5:7b", False),
    ("自定义 OpenAI 兼容", "", "", True),
)


class ChatError(Exception):
    pass


def normalize_endpoint(base_url):
    raw = (base_url or "").strip().rstrip("/")
    if not raw:
        raise ChatError("请填写 API Base URL")
    try:
        url = httpx.URL(raw)
    except (httpx.InvalidURL, ValueError) as exc:
        raise ChatError("API 地址无效") from exc
    if not url.host or url.scheme not in ("http", "https") or "\\" in raw:
        raise ChatError("请填写有效的 HTTPS 地址")
    if url.userinfo or "?" in raw or "#" in raw:
        raise ChatError("API 地址不能包含用户信息、参数或片段")
    if url.scheme == "http" and url.host not in ("localhost", "127.0.0.1", "::1"):
        raise ChatError("仅本机服务允许使用 HTTP，远程接口请使用 HTTPS")
    endpoint = str(url).rstrip("/")
    return endpoint if endpoint.endswith("/chat/completions") else endpoint + "/chat/completions"


def load_custom_models(store):
    raw = store.get("chat_models", [])
    if not isinstance(raw, list):
        return []
    items = []
    seen = {s.id for s in BUILTIN_SPECS}
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        mid = str(entry.get("id") or "").strip()
        name = str(entry.get("name") or "").strip()
        base_url = str(entry.get("base_url") or "").strip()
        model = str(entry.get("model") or "").strip()
        if not (mid and name and base_url and model) or mid in seen:
            continue
        seen.add(mid)
        items.append(
            ChatModelSpec(
                id=mid,
                name=name[:40],
                base_url=base_url,
                model=model[:128],
                provider="custom",
                requires_key=bool(entry.get("requires_key", True)),
            )
        )
    return items


LOCAL = ChatModelSpec("local", "本地趣聊", "", "预设回应 · 不联网", "local", False)


def local_reply(role, message):
    from tripet.pet.local_packs import LEGACY_REVERSE

    name = LEGACY_REVERSE.get(role, "桌面伙伴")
    if any(k in message for k in ("休息", "困", "累", "晚安")):
        return f"{name}陪你歇一会儿。放松肩膀，看看窗外，再喝口水吧。"
    if any(k in message for k in ("计划", "工作", "任务", "清单")):
        return "先选今天最重要的一件事，写下能在五分钟里完成的第一步。做完再来找我打个卡吧。"
    if any(k in message for k in ("完成", "搞定", "成功", "打卡")):
        return f"{name}给你一颗星星！今天的进度又往前走了一点。"
    if any(k in message for k in ("难过", "压力", "烦", "焦虑")):
        return "辛苦啦，我在这里陪你。先慢慢呼一口气，只做眼前最小的一步。"
    if "点子" in message:
        return "试试给今天拍张照片、画一个小表情，或者写一句给明天的自己的话。"
    return f"你好，我是{name}。本地趣聊可以聊聊计划、休息和打卡。需要 AI 回答时，请在上方切换模型。"


def all_models(store):
    return [*BUILTIN_SPECS, *load_custom_models(store), LOCAL]


def resolve_model(store, model_id):
    for spec in all_models(store):
        if spec.id == model_id or spec.name == model_id:
            return spec
    return None


def save_custom_model(store, *, name, base_url, model, requires_key=True, key=None, model_id=""):
    name = (name or "").strip()[:40]
    model = (model or "").strip()[:128]
    if not name:
        raise ChatError("请填写显示名称")
    if not model:
        raise ChatError("请填写模型 ID")
    normalize_endpoint(base_url)
    base_clean = base_url.strip().rstrip("/")
    items = load_custom_models(store)
    mid = model_id.strip() if model_id else "custom-" + uuid4().hex[:8]
    spec = ChatModelSpec(
        id=mid,
        name=name,
        base_url=base_clean,
        model=model,
        provider="custom",
        requires_key=bool(requires_key),
    )
    old = next((s for s in items if s.id == mid), None)
    if model_id and not old:
        raise ChatError("原模型不存在，请重新选择")
    updated = [s for s in items if s.id != mid]
    updated.append(spec)
    slot = spec.secret_slot
    # Stage the credential before committing the configuration. A changed URL
    # always uses a separate slot, including when a request is still in flight.
    try:
        prior = get_secret(slot)
        provided = (key or "").strip()
        if (
            requires_key
            and not provided
            and (not old or not old.requires_key or old.secret_slot != slot or not prior)
        ):
            raise ChatError("请为此接口重新输入 API Key")
        new = (provided or prior) if requires_key else ""
        if prior != new:
            set_secret(slot, new)
    except (pywintypes.error, OSError, ValueError, TypeError) as exc:
        raise ChatError("凭据管理器不可用，配置未保存") from exc
    try:
        store.set("chat_models", [s.dump() for s in updated])
    except (sqlite3.Error, OSError) as exc:
        if prior != new:
            with suppress(pywintypes.error, OSError):
                set_secret(slot, prior)
        raise ChatError("配置写入失败，请重试") from exc
    if old:
        with suppress(ChatError, pywintypes.error, OSError):
            set_secret(old.id, "")  # Retire unbound pre-0.6.1 credentials.
            if old.secret_slot != slot:
                set_secret(old.secret_slot, "")
    return spec


def delete_custom_model(store, model_id):
    models = load_custom_models(store)
    store.set("chat_models", [s.dump() for s in models if s.id != model_id])
    for spec in models:
        if spec.id == model_id:
            with suppress(ChatError, pywintypes.error, OSError):
                set_secret(model_id, "")
                set_secret(spec.secret_slot, "")


def request_messages(role, history, question, style="", memory_context=""):
    prompt = PERSONAS.get(role, "你是友善可靠的桌面伙伴。")
    prompt += "用用户使用的语言直接回答。优先简短、自然的纯文本。你看不到本机文件、额度、桌面或任务。"
    if style:
        prompt += "用户偏好：" + style[:400]
    if memory_context:
        prompt += "\n" + memory_context[:900]
    prior = []
    remaining = 12000
    for n in range(len(history) - 2, max(-1, len(history) - 14), -2):
        pair = history[n : n + 2]
        remaining -= sum(len(m["content"]) for m in pair)
        if remaining < 0:
            break
        prior = pair + prior
    return [{"role": "system", "content": prompt}, *prior, {"role": "user", "content": question}]


class OpenAICompatibleChat:
    """Streaming client for any OpenAI-compatible /chat/completions endpoint."""

    def __init__(self, spec, *, key_getter=None, transport=None):
        self.spec = spec
        self.model = spec.model
        self.key_getter = key_getter or (
            api_key if spec.provider == "deepseek" else lambda: get_secret(spec.secret_slot)
        )
        self.transport = transport

    def stream(self, messages):
        url = normalize_endpoint(self.spec.base_url)
        key = (self.key_getter() or "").strip() if self.spec.requires_key else ""
        if self.spec.requires_key and not key:
            raise ChatError(
                "请先在设置中配置 DeepSeek API Key"
                if self.spec.provider == "deepseek"
                else f"请先在「API」中为 {self.spec.name} 配置密钥"
            )
        if key and any(key in item["content"] for item in messages):
            raise ChatError("消息中含有当前 API Key，请移除后发送")
        headers = {}
        if key:
            headers["Authorization"] = "Bearer " + key
        body = {
            "model": self.spec.model,
            "messages": messages,
            "stream": True,
            "max_tokens": 2048,
        }
        if self.spec.provider == "deepseek":
            body["thinking"] = {"type": "disabled"}
        started = monotonic()
        try:
            with (
                httpx.Client(timeout=httpx.Timeout(30, connect=10), transport=self.transport) as client,
                client.stream("POST", url, headers=headers, json=body) as response,
            ):
                if response.status_code != 200:
                    raise ChatError(
                        {
                            401: "API Key 无效或未授权，请检查配置",
                            402: f"{self.spec.name} 余额不足",
                            403: "账户暂时无权使用该模型",
                            404: "接口地址或模型 ID 不存在，请检查 Base URL 与模型名",
                            429: "请求过于频繁，请稍后再试",
                            400: "请求未被接受，请检查模型名或新建对话",
                        }.get(
                            response.status_code,
                            f"{self.spec.name} 暂时不可用（HTTP {response.status_code}）",
                        )
                    )
                finished = False
                for line in response.iter_lines():
                    if monotonic() - started > 120:
                        raise ChatError("生成时间过长，已停止")
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        return
                    try:
                        packet = json.loads(data)
                    except ValueError as exc:
                        raise ChatError("回复数据不完整，请重试") from exc
                    if packet.get("error"):
                        raise ChatError(f"{self.spec.name} 返回错误，请重试")
                    for choice in packet.get("choices", []):
                        delta = choice.get("delta") or {}
                        value = delta.get("content")
                        if isinstance(value, str) and value:
                            yield value
                        reason = choice.get("finish_reason")
                        if reason == "length":
                            yield "\n\n（已到回复长度上限）"
                        if reason in ("stop", "length"):
                            finished = True
                        elif reason:
                            raise ChatError("回复未正常完成，请重试")
                if finished:
                    return
                raise ChatError("回复中断，请稍后重试")
        except httpx.ConnectError as exc:
            raise ChatError(f"无法连接到 {self.spec.name}，请检查网络或 Base URL") from exc


class DeepSeekChat(OpenAICompatibleChat):
    def __init__(self, model="Flash", transport=None, *, key_getter=None):
        spec = next((s for s in BUILTIN_SPECS if s.id == model), None)
        if spec is None:
            spec = ChatModelSpec(
                id=model,
                name="DeepSeek",
                base_url="https://api.deepseek.com/v1",
                model=MODELS.get(model, model),
                provider="deepseek",
            )
        super().__init__(spec, transport=transport, key_getter=key_getter)

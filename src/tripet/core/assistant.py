"""Cross-platform quota synergy hints and user-driven task/budget model recommendations.

Safety invariant: advisory only. Never auto-switch active platforms or forward
project code, chat messages, or task context across platforms.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime

from tripet.core.burn import DEFAULT_STALE_SEC
from tripet.core.companion import DiscountStatus, deepseek_discount

TASK_TYPES: tuple[tuple[str, str], ...] = (
    ("coding", "复杂编程 / 重构"),
    ("quick", "快速问答 / 轻量脚本"),
    ("reasoning", "深度推理 / 架构设计"),
    ("creative", "创意讨论 / 方案整理"),
    ("batch", "批量文本 / 低成本处理"),
)

BUDGET_MODES: tuple[tuple[str, str], ...] = (
    ("low", "省钱优先"),
    ("balanced", "均衡"),
    ("quality", "效果优先"),
)

ADVISORY_NOTICE = (
    "仅提供参考建议，是否切换由你决定；TriPet 不会自动切换平台，也不会跨平台转发代码、聊天或任务上下文。"
)


@dataclass(frozen=True)
class SynergyHint:
    kind: str  # "codex_low" | "deepseek_offpeak"
    title: str
    message: str
    target_platform: str
    detail: str = ADVISORY_NOTICE


@dataclass(frozen=True)
class ModelRecommendation:
    platform: str
    model_name: str
    role: str
    score: int
    reason: str
    caution: str = ""
    available: bool = True


def _hhmm(ts: float) -> str:
    try:
        return datetime.fromtimestamp(ts).strftime("%H:%M")
    except (OSError, OverflowError, ValueError):
        return "--:--"


def _pick_primary_window(platform: str, snap):
    if not snap or not snap.windows:
        return None
    windows = snap.windows
    if platform == "Antigravity":
        gemini = [
            w
            for w in windows
            if not any(x in w.group.lower() for x in ("claude", "gpt", "3p"))
        ]
        if gemini:
            windows = gemini
    for w in windows:
        if w.period == "5 小时":
            return w
    return windows[0]


def _ttl(policy, platform):
    if isinstance(policy, dict):
        return policy.get(platform, DEFAULT_STALE_SEC)
    return policy


def evaluate_synergy(
    snapshots: dict,
    burn,
    errors: dict | None = None,
    *,
    discount: DiscountStatus | None = None,
    now: float | None = None,
    stale_after: float | dict[str, float] = DEFAULT_STALE_SEC,
) -> list[SynergyHint]:
    """Produce advisory cross-platform hints when Codex quota is low or DeepSeek is off-peak."""
    ref_now = time.time() if now is None else float(now)
    errs = errors or {}
    hints: list[SynergyHint] = []

    codex = snapshots.get("Codex")
    codex_fresh = bool(
        codex and "Codex" not in errs and (ref_now - float(codex.timestamp)) <= _ttl(stale_after, "Codex")
    )
    if codex_fresh:
        cw = _pick_primary_window("Codex", codex)
        if cw is not None:
            fc = burn.window_forecast(
                "Codex",
                cw,
                account=codex.account,
                stale=False,
                stale_after=_ttl(stale_after, "Codex"),
                now=ref_now,
            )
            codex_low = (cw.percent is not None and cw.percent <= 20) or fc.status in (
                "depleting",
                "exhausted",
            )
            if codex_low:
                agy = snapshots.get("Antigravity")
                agy_fresh = bool(
                    agy
                    and "Antigravity" not in errs
                    and agy.available
                    and (ref_now - float(agy.timestamp)) <= _ttl(stale_after, "Antigravity")
                )
                aw = _pick_primary_window("Antigravity", agy) if agy_fresh else None
                if aw is not None and (aw.percent is None or aw.percent > 20):
                    group = aw.group.removesuffix(" Models")
                    msg = (
                        f"Codex {cw.period}剩余 {cw.value}"
                        + ("（按当前速度可能早于重置耗尽）" if fc.status == "depleting" else "")
                        + f"；Antigravity {group} {aw.period}仍余 {aw.value}（数据截至 {_hhmm(agy.timestamp)}），"
                        + "可按需自行切换。"
                    )
                    hints.append(
                        SynergyHint(
                            kind="codex_low",
                            title="Codex 偏低 · Antigravity 余量充足",
                            message=msg,
                            target_platform="Antigravity",
                        )
                    )

    disc = discount or deepseek_discount()
    if disc.off_peak:
        ds = snapshots.get("DeepSeek")
        ds_bal = ""
        if ds and ds.balances and "DeepSeek" not in errs and (ref_now - float(ds.timestamp)) <= _ttl(stale_after, "DeepSeek"):
            b = ds.balances[0]
            ds_bal = f"（当前余额 {b.money(b.total)}）"
        hints.append(
            SynergyHint(
                kind="deepseek_offpeak",
                title="DeepSeek 空闲 5 折时段",
                message=f"DeepSeek 当前处于空闲 5 折优惠时段（{disc.countdown}）{ds_bal}，适合低成本问答或批量整理。",
                target_platform="DeepSeek",
            )
        )
    return hints


# Base fit score (0..100) per (task_type, budget) for each platform option.
_CANDIDATES: tuple[tuple[str, str, str, dict[str, int], dict[str, int], str], ...] = (
    (
        "Codex",
        "Codex（GPT 编程模型）",
        "GPT",
        {"coding": 95, "quick": 74, "reasoning": 92, "creative": 76, "batch": 68},
        {"low": -12, "balanced": 4, "quality": 10},
        "代码修改、工具执行与工程重构稳定",
    ),
    (
        "Antigravity",
        "Antigravity（Gemini 模型组）",
        "Gemini",
        {"coding": 88, "quick": 84, "reasoning": 90, "creative": 93, "batch": 80},
        {"low": 0, "balanced": 6, "quality": 8},
        "长上下文理解、创意方案与多模态协作强",
    ),
    (
        "DeepSeek",
        "DeepSeek（Flash / Pro 按量）",
        "DeepSeek",
        {"coding": 78, "quick": 90, "reasoning": 86, "creative": 82, "batch": 95},
        {"low": 16, "balanced": 6, "quality": -2},
        "按量计费透明，轻量问答与批量文本性价比高",
    ),
)


def recommend_models(
    task_type: str,
    budget: str,
    *,
    snapshots: dict | None = None,
    errors: dict | None = None,
    discount: DiscountStatus | None = None,
    now: float | None = None,
    stale_after: float | dict[str, float] = DEFAULT_STALE_SEC,
) -> list[ModelRecommendation]:
    """Recommend platforms/models based on user-selected task & budget plus live quota health."""
    t_key = task_type if task_type in {k for k, _ in TASK_TYPES} else "coding"
    b_key = budget if budget in {k for k, _ in BUDGET_MODES} else "balanced"
    snaps = snapshots or {}
    errs = errors or {}
    disc = discount or deepseek_discount()
    ref_now = time.time() if now is None else float(now)

    results: list[ModelRecommendation] = []
    for plat, model_name, role, task_scores, budget_bias, base_reason in _CANDIDATES:
        score = task_scores[t_key] + budget_bias[b_key]
        reasons = [base_reason]
        cautions = []
        available = True

        snap = snaps.get(plat)
        if plat in errs:
            score -= 35
            available = False
            cautions.append(f"当前连接异常（{errs[plat]}）")
        elif snap is None:
            score -= 15
            cautions.append("尚无实时额度数据")
        elif ref_now - float(snap.timestamp) > _ttl(stale_after, plat):
            available = False
            score -= 20
            cautions.append(f"额度数据截至 {_hhmm(snap.timestamp)} 已过期")
        elif not snap.available:
            score -= 45
            available = False
            cautions.append("当前账户余额或额度不可用")
        else:
            if snap.windows:
                w = _pick_primary_window(plat, snap)
                if w and w.percent is not None:
                    reasons.append(f"{w.period}剩余 {w.value}")
                    if w.percent <= 5:
                        score -= 35
                        available = False
                        cautions.append("剩余额度告急")
                    elif w.percent <= 20:
                        score -= 18
                        cautions.append("剩余额度偏低")
                    elif w.percent >= 60:
                        score += 5
            if snap.balances:
                b = snap.balances[0]
                reasons.append(f"余额 {b.money(b.total)}")

        if plat == "DeepSeek":
            if disc.off_peak:
                score += 10 if b_key != "quality" else 4
                reasons.append(f"当前空闲 5 折（{disc.countdown}）")
            elif b_key == "low":
                reasons.append(f"高峰标准价（{disc.countdown}）")

        results.append(
            ModelRecommendation(
                platform=plat,
                model_name=model_name,
                role=role,
                score=max(0, min(100, score)),
                reason=" · ".join(reasons),
                caution="；".join(cautions),
                available=available,
            )
        )
    results.sort(key=lambda r: (not r.available, -r.score, r.platform))
    return results

"""Real-time quota burn-rate & cycle-isolated exhaustion forecast tracker."""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation

MAX_SAMPLES = 36
WINDOW_SEC = 3600.0
MIN_SPAN_SEC = 20.0
DEFAULT_STALE_SEC = 600.0


def _span_text(seconds: float) -> str:
    mins = max(1, round(seconds / 60))
    if mins < 60:
        return f"{mins} 分钟"
    hours, rem = divmod(mins, 60)
    return f"{hours} 小时 {rem} 分钟" if rem else f"{hours} 小时"


def _dur_text(seconds: float) -> str:
    total = max(0, round(seconds))
    if total < 60:
        return "不到 1 分钟"
    mins = round(total / 60)
    if mins < 60:
        return f"{mins} 分钟"
    hours, rem = divmod(mins, 60)
    if hours >= 48:
        days = round(hours / 24)
        return f"{days} 天"
    return f"{hours} 小时 {rem} 分钟" if rem else f"{hours} 小时"


def _hhmm(ts: float) -> str:
    try:
        return datetime.fromtimestamp(ts).strftime("%H:%M")
    except (OSError, OverflowError, ValueError):
        return "--:--"


def _eta_text(hours: float, reset: float | None, now: float) -> str:
    if reset and reset > now and (reset - now) < hours * 3600:
        return "重置前充裕"
    if hours < 1.0:
        mins = max(1, round(hours * 60))
        return f"约 {mins} 分钟后耗尽"
    if hours < 48.0:
        return f"约 {hours:.1f} 小时后耗尽"
    days = round(hours / 24.0)
    return f"约 {days} 天后耗尽"


@dataclass(frozen=True)
class QuotaForecast:
    platform: str
    group: str
    period: str
    account: str
    remaining_pct: float | None
    status: str  # "depleting" | "sufficient" | "exhausted" | "insufficient" | "zero" | "stale"
    rate_per_hour: float | None = None
    estimated_seconds: float | None = None
    reset_seconds: float | None = None
    sample_count: int = 0
    span_seconds: float = 0.0
    data_timestamp: float = 0.0
    summary: str = ""
    detail: str = ""


@dataclass(frozen=True)
class BalanceForecast:
    platform: str
    account: str
    currency: str
    status: str  # "ok" | "insufficient" | "zero" | "stale"
    rate_per_hour: float | None = None
    sample_count: int = 0
    span_seconds: float = 0.0
    data_timestamp: float = 0.0
    summary: str = ""
    detail: str = ""


class BurnTracker:
    """Track recent quota/balance samples isolated by account and reset cycle."""

    def __init__(self):
        # Keyed by (platform, account, normalized_group, period) -> deque[(ts, pct, reset_ts)]
        self.windows: dict[tuple[str, str, str, str], deque[tuple[float, float, float]]] = {}
        # Keyed by (platform, account, currency) -> deque[(ts, paid_decimal)]
        self.balances: dict[tuple[str, str, str], deque[tuple[float, Decimal]]] = {}
        self.active_accounts: dict[str, str] = {}

    def _account_for(self, name: str, account: str | None) -> str:
        if account is not None:
            return str(account)
        return self.active_accounts.get(name, "")

    def clear_platform(self, name):
        self.windows = {k: v for k, v in self.windows.items() if k[0] != name}
        self.balances = {k: v for k, v in self.balances.items() if k[0] != name}
        self.active_accounts.pop(name, None)

    def record(self, name: str, snapshot) -> None:
        now = float(snapshot.timestamp)
        account = str(getattr(snapshot, "account", "") or "")
        if self.active_accounts.get(name) != account:
            self.clear_platform(name)
        self.active_accounts[name] = account
        if account == "unverified":
            return
        for w in snapshot.windows:
            if w.percent is None:
                continue
            reset_ts = float(w.reset or 0.0)
            key = (name, account, w.series_key, w.period)
            series = self.windows.setdefault(key, deque(maxlen=MAX_SAMPLES))
            if series:
                last_t, last_p, last_reset = series[-1]
                if now <= last_t:
                    continue
                # Quota reset or reset-cycle shift detected -> keep only current cycle samples.
                cycle_changed = (
                    reset_ts > 0 and last_reset > 0 and abs(reset_ts - last_reset) > 60.0
                )
                if w.percent > last_p + 1.0 or cycle_changed:
                    series.clear()
            series.append((now, float(w.percent), reset_ts))
            while len(series) > 1 and now - series[0][0] > WINDOW_SEC:
                series.popleft()

        for b in snapshot.balances:
            try:
                amount = Decimal(b.paid)
            except InvalidOperation:
                continue
            key = (name, account, b.currency)
            series = self.balances.setdefault(key, deque(maxlen=MAX_SAMPLES))
            if series:
                last_t, last_a = series[-1]
                if now <= last_t:
                    continue
                # Top-up detected -> start fresh series for current paid balance.
                if amount > last_a:
                    series.clear()
            series.append((now, amount))
            while len(series) > 1 and now - series[0][0] > WINDOW_SEC:
                series.popleft()

    def window_forecast(
        self,
        name: str,
        window,
        *,
        account: str | None = None,
        stale: bool = False,
        stale_after: float | None = DEFAULT_STALE_SEC,
        now: float | None = None,
        min_span: float = MIN_SPAN_SEC,
    ) -> QuotaForecast:
        acc = self._account_for(name, account)
        group = window.group.removesuffix(" Models")
        ref_now = time.time() if now is None else float(now)
        key = (name, acc, window.series_key, window.period)
        series = self.windows.get(key)
        if window.percent is None:
            return QuotaForecast(
                platform=name,
                group=group,
                period=window.period,
                account=acc,
                remaining_pct=None,
                status="insufficient",
                summary=f"{name} · 数据不足",
                detail="按次额度暂不支持速率预测",
            )
        if stale:
            return QuotaForecast(
                platform=name,
                group=group,
                period=window.period,
                account=acc,
                remaining_pct=float(window.percent),
                status="stale",
                sample_count=len(series) if series else 0,
                data_timestamp=series[-1][0] if series else 0.0,
                summary="",
                detail="数据已过期或离线，已停止展示旧预测",
            )
        if not series:
            return QuotaForecast(
                platform=name,
                group=group,
                period=window.period,
                account=acc,
                remaining_pct=float(window.percent),
                status="insufficient",
                summary=f"{name} 剩余 {window.value} · 数据不足",
                detail="同一账户与周期内尚无连续采样",
            )
        t0, p0, _ = series[0]
        t1, p1, last_reset = series[-1]
        if stale_after is not None and ref_now - t1 > stale_after:
            return QuotaForecast(
                platform=name,
                group=group,
                period=window.period,
                account=acc,
                remaining_pct=float(window.percent),
                status="stale",
                sample_count=len(series),
                span_seconds=max(0.0, t1 - t0),
                data_timestamp=t1,
                summary="",
                detail=f"数据截至 {_hhmm(t1)} 已过期，已停止展示旧预测",
            )
        cur_reset = float(window.reset or 0.0)
        if cur_reset > 0 and last_reset > 0 and abs(cur_reset - last_reset) > 60.0:
            return QuotaForecast(
                platform=name,
                group=group,
                period=window.period,
                account=acc,
                remaining_pct=float(window.percent),
                status="insufficient",
                sample_count=1,
                data_timestamp=t1,
                summary=f"{name} 剩余 {window.value} · 数据不足",
                detail="已进入新重置周期，等待本周期连续采样",
            )
        dt = t1 - t0
        if len(series) < 2 or dt < min_span:
            return QuotaForecast(
                platform=name,
                group=group,
                period=window.period,
                account=acc,
                remaining_pct=float(window.percent),
                status="insufficient",
                sample_count=len(series),
                span_seconds=max(0.0, dt),
                data_timestamp=t1,
                summary=f"{name} 剩余 {window.value} · 数据不足",
                detail=f"截至 {_hhmm(t1)}，样本不足（当前 {len(series)} 次采样）",
            )
        drop = p0 - p1
        if drop < 0.2:
            return QuotaForecast(
                platform=name,
                group=group,
                period=window.period,
                account=acc,
                remaining_pct=float(window.percent),
                status="zero",
                sample_count=len(series),
                span_seconds=dt,
                data_timestamp=t1,
                summary=f"{name} 剩余 {window.value} · 数据不足",
                detail=f"近 {_span_text(dt)}（{len(series)} 次采样，截至 {_hhmm(t1)}）暂无明显消耗",
            )
        rate_per_hour = drop / (dt / 3600.0)
        if rate_per_hour <= 0.01:
            return QuotaForecast(
                platform=name,
                group=group,
                period=window.period,
                account=acc,
                remaining_pct=float(window.percent),
                status="zero",
                sample_count=len(series),
                span_seconds=dt,
                data_timestamp=t1,
                summary=f"{name} 剩余 {window.value} · 数据不足",
                detail=f"近 {_span_text(dt)}消耗极低（截至 {_hhmm(t1)}）",
            )
        reset_left = (cur_reset - ref_now) if cur_reset > ref_now else None
        detail = f"基于近 {_span_text(dt)}（{len(series)} 次同周期采样，数据截至 {_hhmm(t1)}）估算"
        if p1 <= 0:
            summary = f"{name} 剩余 0%，当前周期额度已耗尽。"
            if reset_left is not None:
                summary += f"距离重置还有 {_dur_text(reset_left)}。"
            return QuotaForecast(
                platform=name,
                group=group,
                period=window.period,
                account=acc,
                remaining_pct=0.0,
                status="exhausted",
                rate_per_hour=rate_per_hour,
                estimated_seconds=0.0,
                reset_seconds=reset_left,
                sample_count=len(series),
                span_seconds=dt,
                data_timestamp=t1,
                summary=summary,
                detail=detail,
            )
        est_seconds = (p1 / rate_per_hour) * 3600.0
        if reset_left is not None and est_seconds >= reset_left:
            summary = (
                f"{name} 剩余 {window.value}。按最近 {_span_text(dt)}的消耗速度，"
                f"预计可用约 {_dur_text(est_seconds)}，距离重置还有 {_dur_text(reset_left)}，重置前充裕。"
            )
            status = "sufficient"
        elif reset_left is not None:
            summary = (
                f"{name} 剩余 {window.value}。按最近 {_span_text(dt)}的消耗速度，"
                f"预计还可使用 {_dur_text(est_seconds)}，距离重置还有 {_dur_text(reset_left)}。"
            )
            status = "depleting"
        else:
            summary = (
                f"{name} 剩余 {window.value}。按最近 {_span_text(dt)}的消耗速度，"
                f"预计还可使用 {_dur_text(est_seconds)}。"
            )
            status = "depleting"
        return QuotaForecast(
            platform=name,
            group=group,
            period=window.period,
            account=acc,
            remaining_pct=float(p1),
            status=status,
            rate_per_hour=rate_per_hour,
            estimated_seconds=est_seconds,
            reset_seconds=reset_left,
            sample_count=len(series),
            span_seconds=dt,
            data_timestamp=t1,
            summary=summary,
            detail=detail,
        )

    def window_rate(
        self,
        name: str,
        window,
        *,
        account: str | None = None,
        stale: bool = False,
        stale_after: float | None = None,
        now: float | None = None,
    ) -> float | None:
        fc = self.window_forecast(
            name,
            window,
            account=account,
            stale=stale,
            stale_after=stale_after,
            now=now,
        )
        if fc.status in ("depleting", "sufficient", "exhausted") and fc.rate_per_hour is not None:
            return fc.rate_per_hour
        return None

    def window_eta(
        self,
        name: str,
        window,
        *,
        account: str | None = None,
        stale: bool = False,
        stale_after: float | None = None,
        now: float | None = None,
    ) -> str:
        fc = self.window_forecast(
            name,
            window,
            account=account,
            stale=stale,
            stale_after=stale_after,
            now=now,
        )
        if fc.status not in ("depleting", "sufficient", "exhausted") or fc.rate_per_hour is None:
            return ""
        acc = self._account_for(name, account)
        series = self.windows[(name, acc, window.series_key, window.period)]
        t0, p0, _ = series[0]
        t1, p1, _ = series[-1]
        dt, drop = t1 - t0, p0 - p1
        drop_s = f"-{drop:.1f}%" if drop < 10 else f"-{drop:.0f}%"
        if p1 <= 0:
            return f"近 {_span_text(dt)} {drop_s} · 已耗尽"
        hours_left = p1 / fc.rate_per_hour
        return f"近 {_span_text(dt)} {drop_s} · {_eta_text(hours_left, window.reset, t1)}"

    def balance_forecast(
        self,
        name: str,
        item,
        *,
        account: str | None = None,
        stale: bool = False,
        stale_after: float | None = DEFAULT_STALE_SEC,
        now: float | None = None,
    ) -> BalanceForecast:
        acc = self._account_for(name, account)
        ref_now = time.time() if now is None else float(now)
        key = (name, acc, item.currency)
        series = self.balances.get(key)
        if stale:
            return BalanceForecast(
                platform=name,
                account=acc,
                currency=item.currency,
                status="stale",
                sample_count=len(series) if series else 0,
                data_timestamp=series[-1][0] if series else 0.0,
                summary="",
                detail="余额数据已过期或离线，已停止展示旧预测",
            )
        if not series:
            return BalanceForecast(
                platform=name,
                account=acc,
                currency=item.currency,
                status="insufficient",
                summary=f"{item.currency} 数据不足",
                detail="同一账户与币种尚无连续采样",
            )
        t0, a0 = series[0]
        t1, a1 = series[-1]
        if stale_after is not None and ref_now - t1 > stale_after:
            return BalanceForecast(
                platform=name,
                account=acc,
                currency=item.currency,
                status="stale",
                sample_count=len(series),
                span_seconds=max(0.0, t1 - t0),
                data_timestamp=t1,
                summary="",
                detail=f"数据截至 {_hhmm(t1)} 已过期，已停止展示旧预测",
            )
        dt = t1 - t0
        if len(series) < 2 or dt < MIN_SPAN_SEC:
            return BalanceForecast(
                platform=name,
                account=acc,
                currency=item.currency,
                status="insufficient",
                sample_count=len(series),
                span_seconds=max(0.0, dt),
                data_timestamp=t1,
                summary=f"{item.currency} 数据不足",
                detail=f"截至 {_hhmm(t1)}，样本不足（当前 {len(series)} 次采样）",
            )
        drop = a0 - a1
        if drop < Decimal("0.001"):
            return BalanceForecast(
                platform=name,
                account=acc,
                currency=item.currency,
                status="zero",
                sample_count=len(series),
                span_seconds=dt,
                data_timestamp=t1,
                summary=f"{item.currency} 数据不足",
                detail=f"近 {_span_text(dt)}暂无明显充值余额消耗（截至 {_hhmm(t1)}）",
            )
        sym = {"CNY": "¥", "USD": "$"}.get(item.currency, item.currency + " ")
        per_hour = float(drop) / (dt / 3600.0)
        drop_s = f"{drop:.4f}" if drop < Decimal("0.01") else f"{drop:.2f}"
        rate_s = f"{per_hour:.3f}" if per_hour < 0.1 else f"{per_hour:.2f}"
        return BalanceForecast(
            platform=name,
            account=acc,
            currency=item.currency,
            status="ok",
            rate_per_hour=per_hour,
            sample_count=len(series),
            span_seconds=dt,
            data_timestamp=t1,
            summary=f"近 {_span_text(dt)} -{sym}{drop_s} · 约 {sym}{rate_s}/时",
            detail=f"仅统计同一账户 {item.currency} 充值余额（{len(series)} 次采样，截至 {_hhmm(t1)}）",
        )

    def balance_eta(
        self,
        name: str,
        item,
        *,
        account: str | None = None,
        stale: bool = False,
        stale_after: float | None = None,
        now: float | None = None,
    ) -> str:
        fc = self.balance_forecast(
            name,
            item,
            account=account,
            stale=stale,
            stale_after=stale_after,
            now=now,
        )
        return fc.summary if fc.status == "ok" else ""

    def platform_hint(
        self,
        name: str,
        snapshot,
        *,
        stale: bool = False,
        stale_after: float = DEFAULT_STALE_SEC,
        now: float | None = None,
    ) -> str:
        if not snapshot or stale:
            return ""
        acc = str(getattr(snapshot, "account", "") or "")
        for w in snapshot.windows:
            if name == "Antigravity" and (
                "claude" in w.group.lower() or "gpt" in w.group.lower() or "3p" in w.group.lower()
            ):
                continue
            hint = self.window_eta(name, w, account=acc, stale=stale, stale_after=stale_after, now=now)
            if hint:
                return hint
        for b in snapshot.balances:
            hint = self.balance_eta(name, b, account=acc, stale=stale, stale_after=stale_after, now=now)
            if hint:
                return hint
        return ""

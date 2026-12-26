import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Protocol

WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


@dataclass(frozen=True)
class WindowBucket:
    group: str
    period: str
    percent: float | None = None
    count: int | None = None
    reset: float | None = None
    bucket_id: str = ""

    @property
    def series_key(self):
        return self.bucket_id or self.group.removesuffix(" Models")

    @property
    def value(self):
        if self.percent is None:
            return f"{self.count} 次" if self.count is not None else "—"
        if 0 < self.percent < 1:
            return "<1%"
        return f"{self.percent:.0f}%"

    def countdown(self):
        if self.reset is None or self.reset <= 0:
            return "满额待触发" if self.percent == 100 else "暂无重置时间"
        left = self.reset - time.time()
        if left <= 0:
            return "等待更新"
        m = int(left / 60) + 1
        return (
            f"{m // 1440} 天 {(m // 60) % 24} 小时" if m >= 1440 else f"{m // 60} 小时 {m % 60} 分"
        ) + "后重置"

    def reset_tip(self, now=None):
        if self.reset is None or self.reset <= 0:
            return "当前满额，开始使用后计时重置" if self.percent == 100 else ""
        cur = datetime.fromtimestamp(now) if now is not None else datetime.now()
        target = datetime.fromtimestamp(self.reset)
        hm = target.strftime("%H:%M")
        if target.date() == cur.date():
            return f"将于今日 {hm} 重置"
        if target.date() == cur.date() + timedelta(days=1):
            return f"将于明日 {hm} 重置"
        wd = WEEKDAYS[target.weekday()]
        return f"将于 {target.month}月{target.day}日 {hm}（{wd}）重置"


@dataclass(frozen=True)
class BalanceItem:
    currency: str
    total: str
    paid: str
    gift: str

    def money(self, v, *, precise=False):
        symbol = {"CNY": "¥", "USD": "$"}.get(self.currency, self.currency + " ")
        d = Decimal(v)
        return symbol + (f"{d:.4f}" if precise or 0 < abs(d) < Decimal("0.01") else f"{d:.2f}")


@dataclass
class Snapshot:
    windows: list[WindowBucket] = field(default_factory=list)
    balances: list[BalanceItem] = field(default_factory=list)
    available: bool = True
    timestamp: float = field(default_factory=time.time)
    account: str = ""
    auth_method: str = ""
    hint: str = ""
    plan: str = ""
    credits: str = ""

    def __post_init__(self):
        if not self.windows and not self.balances:
            raise ValueError("无可读额度")

    @classmethod
    def load(cls, d):
        return cls(
            [WindowBucket(**w) for w in d["windows"]],
            [BalanceItem(**b) for b in d["balances"]],
            d["available"],
            d["timestamp"],
            d.get("account", ""),
            d.get("auth_method", ""),
            d.get("hint", ""),
            d.get("plan", ""),
            d.get("credits", ""),
        )

    def dump(self):
        return asdict(self)

    def alert(self, limits):
        levels = []
        if not self.available:
            return 2
        for w in self.windows:
            if w.percent is not None:
                levels.append(2 if w.percent <= 5 else int(w.percent <= 20))
            elif w.count == 0:
                levels.append(2)
        for b in self.balances:
            if b.currency in limits:
                low, critical = limits[b.currency]
                levels.append(2 if float(b.total) <= critical else int(float(b.total) <= low))
        return max(levels, default=0)


@dataclass
class Task:
    sid: str
    title: str
    cwd: str
    state: str
    turn: str
    stamp: float
    unread: bool = False


class QuotaProvider(Protocol):
    def fetch(self) -> Snapshot: ...


class ActivityProvider(Protocol):
    def scan(self) -> list[Task]: ...


class ChatProvider(Protocol):
    def stream(self, messages: list[dict]): ...

"""Historical model pricing, custom & opt-in online USD->CNY exchange rates."""

from __future__ import annotations

import time
from contextlib import closing
from dataclasses import dataclass
from datetime import date

import httpx

# Built-in default short-context USD / 1M tokens: (input, cache_read, cache_write, output).
BUILTIN_PRICES: tuple[tuple[str, str, float, float, float, float], ...] = (
    ("gpt-6.3-astra", "2025-01-01", 8.0, 0.4, 10.0, 40.0),
    ("gpt-6.2-astra", "2025-01-01", 8.0, 0.4, 10.0, 40.0),
    ("gpt-6.2-sol", "2025-01-01", 2.0, 0.1, 2.5, 10.0),
    ("gpt-6.1-sol", "2025-01-01", 2.0, 0.1, 2.5, 10.0),
    ("gpt-6.1-terra", "2025-01-01", 1.0, 0.05, 1.25, 5.0),
    ("gpt-6-luna", "2025-01-01", 0.1, 0.01, 0.125, 0.5),
    ("gpt-5.4", "2026-01-01", 2.5, 0.25, 3.125, 15.0),
    ("gpt-5.3-codex", "2025-06-01", 1.75, 0.175, 2.1875, 14.0),
    ("gpt-5.2-codex", "2025-06-01", 1.75, 0.175, 2.1875, 14.0),
    ("gpt-5.1-codex", "2025-06-01", 1.25, 0.125, 1.5625, 10.0),
    ("gpt-5-codex", "2025-01-01", 1.25, 0.125, 1.5625, 10.0),
    ("o3", "2025-01-01", 2.0, 0.5, 2.5, 8.0),
    ("o4-mini", "2025-01-01", 1.1, 0.275, 1.375, 4.4),
    ("gemini-2.5-pro", "2025-01-01", 1.25, 0.3125, 1.25, 10.0),
    ("gemini-2.5-flash", "2025-01-01", 0.15, 0.0375, 0.15, 0.6),
    ("gemini-3-pro", "2026-01-01", 2.0, 0.2, 2.0, 12.0),
    ("gemini-3-flash", "2026-01-01", 0.5, 0.05, 0.5, 3.0),
)

ONLINE_RATE_ENDPOINTS = (
    ("https://open.er-api.com/v6/latest/USD", ("rates", "CNY")),
    ("https://api.frankfurter.app/latest?from=USD&to=CNY", ("rates", "CNY")),
)


@dataclass(frozen=True)
class PriceEntry:
    model: str
    effective_from: str
    input_usd: float
    cache_read_usd: float
    cache_write_usd: float
    output_usd: float
    source: str = "builtin"

    @property
    def rates(self) -> tuple[float, float, float, float]:
        return (self.input_usd, self.cache_read_usd, self.cache_write_usd, self.output_usd)


@dataclass(frozen=True)
class ExchangeEntry:
    effective_from: str
    rate: float
    source: str = "manual"
    updated: float = 0.0


def _norm_day(day: str | date) -> str:
    if isinstance(day, date):
        return day.isoformat()
    clean = str(day or "").strip()[:10]
    date.fromisoformat(clean)  # Validate YYYY-MM-DD
    return clean


class PriceBook:
    """Resolve model prices and USD->CNY exchange rates by event date."""

    def __init__(self, store):
        self.store = store
        self._ensure_schema()

    def _ensure_schema(self):
        with closing(self.store.connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS price_history(
                    model TEXT NOT NULL,
                    effective_from TEXT NOT NULL,
                    input_usd REAL NOT NULL,
                    cache_read_usd REAL NOT NULL,
                    cache_write_usd REAL NOT NULL,
                    output_usd REAL NOT NULL,
                    source TEXT NOT NULL DEFAULT 'user',
                    PRIMARY KEY(model, effective_from, source)
                );
                CREATE INDEX IF NOT EXISTS price_history_lookup ON price_history(model, effective_from);

                CREATE TABLE IF NOT EXISTS exchange_history(
                    effective_from TEXT NOT NULL,
                    rate REAL NOT NULL,
                    source TEXT NOT NULL DEFAULT 'manual',
                    updated REAL NOT NULL DEFAULT 0,
                    PRIMARY KEY(effective_from, source)
                );
            """)

    def list_prices(self, *, include_builtin: bool = True) -> list[PriceEntry]:
        entries: list[PriceEntry] = []
        if include_builtin:
            entries.extend(PriceEntry(*row, source="builtin") for row in BUILTIN_PRICES)
        with closing(self.store.connect()) as db:
            for r in db.execute(
                "SELECT model, effective_from, input_usd, cache_read_usd, cache_write_usd, output_usd, source "
                "FROM price_history ORDER BY model, effective_from DESC"
            ):
                entries.append(
                    PriceEntry(
                        model=r[0],
                        effective_from=r[1],
                        input_usd=float(r[2]),
                        cache_read_usd=float(r[3]),
                        cache_write_usd=float(r[4]),
                        output_usd=float(r[5]),
                        source=r[6],
                    )
                )
        entries.sort(key=lambda e: (e.model, e.effective_from, 0 if e.source == "user" else 1))
        return entries

    def set_price(
        self,
        model: str,
        effective_from: str | date,
        input_usd: float,
        cache_read_usd: float,
        cache_write_usd: float,
        output_usd: float,
        *,
        source: str = "user",
    ) -> PriceEntry:
        clean_model = str(model or "").strip()[:96]
        if not clean_model:
            raise ValueError("模型名称不能为空")
        day = _norm_day(effective_from)
        vals = [float(input_usd), float(cache_read_usd), float(cache_write_usd), float(output_usd)]
        if any(v < 0 or v > 10000 for v in vals):
            raise ValueError("价格须在 0 到 10000 美元之间")
        with closing(self.store.connect()) as db, db:
            db.execute(
                "INSERT OR REPLACE INTO price_history VALUES (?,?,?,?,?,?,?)",
                (clean_model, day, vals[0], vals[1], vals[2], vals[3], source),
            )
        return PriceEntry(clean_model, day, vals[0], vals[1], vals[2], vals[3], source)

    def delete_price(self, model: str, effective_from: str | date, *, source: str = "user") -> bool:
        day = _norm_day(effective_from)
        with closing(self.store.connect()) as db, db:
            cur = db.execute(
                "DELETE FROM price_history WHERE model=? AND effective_from=? AND source=?",
                (model, day, source),
            )
            return cur.rowcount > 0

    def price_resolver(self):
        """Preload price history once for fast batch report evaluation."""
        by_model: dict[str, list[PriceEntry]] = {}
        for entry in self.list_prices(include_builtin=True):
            by_model.setdefault(entry.model, []).append(entry)
        for items in by_model.values():
            # Sort descending by effective_from, user overriding builtin on the same date.
            items.sort(key=lambda e: (e.effective_from, 1 if e.source == "user" else 0), reverse=True)

        def resolve(model: str, day: str) -> tuple[float, float, float, float] | None:
            candidates = by_model.get(model)
            if not candidates:
                return None
            for item in candidates:
                if item.effective_from <= day:
                    return item.rates
            return None

        return resolve

    def price_for(self, model: str, day: str | date) -> tuple[float, float, float, float] | None:
        return self.price_resolver()(model, _norm_day(day))

    def list_exchange_rates(self) -> list[ExchangeEntry]:
        with closing(self.store.connect()) as db:
            rows = db.execute(
                "SELECT effective_from, rate, source, updated FROM exchange_history "
                "ORDER BY effective_from DESC, CASE WHEN source='manual' THEN 0 ELSE 1 END"
            ).fetchall()
        return [ExchangeEntry(r[0], float(r[1]), r[2], float(r[3])) for r in rows]

    def set_exchange_rate(
        self, effective_from: str | date, rate: float, *, source: str = "manual"
    ) -> ExchangeEntry:
        day = _norm_day(effective_from)
        val = float(rate)
        if not 0.1 <= val <= 100.0:
            raise ValueError("汇率须在 0.1 到 100 之间")
        now = time.time()
        with closing(self.store.connect()) as db, db:
            db.execute(
                "INSERT OR REPLACE INTO exchange_history VALUES (?,?,?,?)",
                (day, val, source, now),
            )
        return ExchangeEntry(day, val, source, now)

    def delete_exchange_rate(self, effective_from: str | date, *, source: str = "manual") -> bool:
        day = _norm_day(effective_from)
        with closing(self.store.connect()) as db, db:
            cur = db.execute(
                "DELETE FROM exchange_history WHERE effective_from=? AND source=?",
                (day, source),
            )
            return cur.rowcount > 0

    def exchange_resolver(self, fallback: float = 0.0):
        """Preload dated rates. The legacy fallback argument cannot override an unknown date."""
        entries = self.list_exchange_rates()
        # Sorted descending by effective_from, manual preferred over online on same date.

        def resolve(day: str) -> float:
            for entry in entries:
                if entry.effective_from <= day:
                    return entry.rate
            # Never apply the latest display setting to an earlier transaction.
            return 0.0

        return resolve

    def rate_for(self, day: str | date, *, fallback: float = 0.0) -> float:
        return self.exchange_resolver(fallback)(_norm_day(day))


def fetch_online_usd_cny(*, transport=None, timeout: float = 8.0) -> tuple[float, str]:
    """Opt-in online USD -> CNY exchange rate lookup. Never called unless user triggers it."""
    last_err: Exception | None = None
    with httpx.Client(transport=transport, timeout=timeout, follow_redirects=True) as client:
        for url, path in ONLINE_RATE_ENDPOINTS:
            try:
                resp = client.get(url)
                resp.raise_for_status()
                obj = resp.json()
                cur = obj
                for key in path:
                    cur = cur[key]
                rate = round(float(cur), 4)
                if 1.0 < rate < 20.0:
                    return rate, url
                raise ValueError(f"在线汇率超出合理范围: {rate}")
            except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
                last_err = exc
                continue
    raise RuntimeError(f"获取在线汇率失败：{last_err or '网络不可用'}")

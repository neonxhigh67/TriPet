"""Local Codex and Antigravity usage index. Persist only counters, event times and grouping keys."""

import csv
import json
import os
import sqlite3
import time
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import unquote, urlparse
from uuid import UUID

from tripet.core.pricing import PriceBook
from tripet.providers.activity import parse

# Standard short-context USD / 1M: input, cache read, 30 min write, output.
# https://developers.openai.com/api/docs/pricing/  2026-12-15
PRICES = {
    "gpt-6.3-astra": (8, 0.4, 10, 40),
    "gpt-6.2-astra": (8, 0.4, 10, 40),
    "gpt-6.2-sol": (2, 0.1, 2.5, 10),
    "gpt-6.1-sol": (2, 0.1, 2.5, 10),
    "gpt-6.1-terra": (1, 0.05, 1.25, 5),
    "gpt-6-luna": (0.1, 0.01, 0.125, 0.5),
}
FIELDS = (
    "input_tokens",
    "cached_input_tokens",
    "cache_write_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
)
SCHEMA = """
CREATE TABLE IF NOT EXISTS usage_cursor(
 source TEXT PRIMARY KEY, inode TEXT, length INTEGER, modified INTEGER, pos INTEGER,
 project TEXT, model TEXT, counters TEXT);
CREATE TABLE IF NOT EXISTS usage_event(
 source TEXT, sid TEXT, pos INTEGER, stamp REAL, day TEXT, project TEXT, model TEXT,
 inp INTEGER, cached INTEGER, writes INTEGER, out INTEGER, reasoning INTEGER,
 platform TEXT NOT NULL DEFAULT 'Codex',
 PRIMARY KEY(source,pos));
CREATE INDEX IF NOT EXISTS daily_usage ON usage_event(day);
CREATE TABLE IF NOT EXISTS balance_sample(cur TEXT,stamp REAL,total TEXT,paid TEXT,gift TEXT,
 PRIMARY KEY(cur,stamp));
CREATE TABLE IF NOT EXISTS account_balance(account TEXT,cur TEXT,stamp REAL,total TEXT,paid TEXT,gift TEXT,
 PRIMARY KEY(account,cur,stamp));
"""


def default_agy_homes():
    root = Path.home() / ".gemini"
    return [root / "antigravity", root / "antigravity-cli"]


def uri_to_path(uri):
    if not isinstance(uri, str) or not uri.strip():
        return ""
    if not uri.startswith("file://"):
        return os.path.normpath(uri)
    parsed = urlparse(uri)
    raw = unquote(parsed.path)
    if len(raw) >= 3 and raw[0] == "/" and raw[2] == ":":
        raw = raw[1:]
    return os.path.normpath(raw) if raw else ""


def counters(data):
    if not isinstance(data, dict) or not {"input_tokens", "output_tokens"} <= data.keys():
        return None
    values = [data.get(k, 0) for k in FIELDS]
    if any(type(n) is not int or not 0 <= n < 10**15 for n in values):
        return None
    return values


def difference(info, previous):
    total = counters(info.get("total_token_usage"))
    if total is None or total == previous:
        return None, previous
    diff = [v - old for v, old in zip(total, previous or [0] * 5, strict=True)]
    if previous is None:
        diff = counters(info.get("last_token_usage")) or diff
    elif min(diff) < 0:
        # Do not bill a counter rollback as a fresh cumulative session.
        diff = counters(info.get("last_token_usage"))
    if diff is None or diff[0] + diff[3] == 0:
        return None, total
    diff[1] = min(diff[0], diff[1])
    diff[2] = min(diff[0] - diff[1], diff[2])
    diff[4] = min(diff[3], diff[4])
    return diff, total


@dataclass
class Totals:
    inp: int = 0
    cached: int = 0
    writes: int = 0
    out: int = 0
    reasoning: int = 0
    usd: float = 0
    cny: float = 0
    has_cny: bool = False
    missing_fx: bool = False
    unknown: int = 0
    sessions: set = field(default_factory=set)

    @property
    def total(self):
        return self.inp + self.out

    @property
    def cache_hit_rate(self) -> float | None:
        return (self.cached / self.inp) if self.inp > 0 else None

    @property
    def incomplete_cost(self) -> bool:
        return self.unknown > 0

    def add(self, sid, model, inp, cached, writes, out, reasoning, *, rates=None, fx_rate=None):
        self.sessions.add(sid)
        self.inp += inp
        self.cached += cached
        self.writes += writes
        self.out += out
        self.reasoning += reasoning
        resolved = PRICES.get(model) if rates is None else (None if rates is False else rates)
        if resolved:
            delta_usd = (
                (inp - cached - writes) * resolved[0]
                + cached * resolved[1]
                + writes * resolved[2]
                + out * resolved[3]
            ) / 1e6
            self.usd += delta_usd
            if fx_rate and fx_rate > 0:
                self.cny += delta_usd * float(fx_rate)
                self.has_cny = True
            elif fx_rate is not None and delta_usd:
                self.missing_fx = True
        else:
            self.unknown += inp + out

    def cost(self, exchange=0):
        if self.unknown and self.total == self.unknown:
            return "未定价"
        missing = exchange and self.missing_fx
        if missing:
            exchange = 0
        if exchange:
            amount = self.cny if self.has_cny else self.usd * exchange
        else:
            amount = self.usd
        return (
            ("¥" if exchange else "$")
            + (f"{amount:,.4f}" if 0 < amount < 0.01 else f"{amount:,.2f}")
            + ("*" if self.unknown else "")
            + ("（缺汇率）" if missing else "")
        )


@dataclass
class Report:
    start: str
    end: str
    platform: str = "all"
    total: Totals = field(default_factory=Totals)
    hours: dict = field(default_factory=lambda: defaultdict(Totals))
    days: dict = field(default_factory=lambda: defaultdict(Totals))
    weeks: dict = field(default_factory=lambda: defaultdict(Totals))
    months: dict = field(default_factory=lambda: defaultdict(Totals))
    platforms: dict = field(default_factory=lambda: defaultdict(Totals))
    projects: dict = field(default_factory=lambda: defaultdict(Totals))
    models: dict = field(default_factory=lambda: defaultdict(Totals))
    threads: dict = field(default_factory=lambda: defaultdict(Totals))
    minute: int = 0
    rate_per_min: float = 0.0

    def summary(self, exchange=0):
        a = self.total
        label = {"all": "全部平台", "Codex": "Codex", "Antigravity": "Antigravity"}.get(
            self.platform, self.platform
        )
        title = (
            f"{label} 日报 · {self.end}"
            if self.start == self.end
            else f"{label} 用量 · {self.start} 至 {self.end}"
        )
        hit = f"{a.cache_hit_rate:.1%}" if a.cache_hit_rate is not None else "—"
        lines = [
            title,
            f"合计 {a.total:,} Token，{len(a.sessions)} 个会话，{len(self.projects)} 个项目",
            f"输入 {a.inp:,}（含缓存读取 {a.cached:,}，命中率 {hit}，写入 {a.writes:,}）",
            f"输出 {a.out:,}（含推理 {a.reasoning:,}）",
            f"API 标准价估算 {a.cost(exchange)}，实际费用以账单为准。",
        ]
        if a.unknown:
            lines.append(f"未定价的 {a.unknown:,} Token 不计入金额（金额不完整）。")
        for heading, group in (("项目", self.projects), ("模型", self.models)):
            lines.append(heading)
            for key, t in sorted(group.items(), key=lambda x: (-x[1].usd, -x[1].total)):
                lines.append(f"• {Path(key).name or key}  {t.total:,} Token  {t.cost(exchange)}")
        return "\n".join(lines)


@dataclass
class SpendReport:
    currency: str
    start: str
    end: str
    total_spend: Decimal = Decimal(0)
    other: Decimal = Decimal(0)
    topup: Decimal = Decimal(0)
    paid_topup: Decimal = Decimal(0)
    gift_grant: Decimal = Decimal(0)
    gift_other: Decimal = Decimal(0)
    anomaly: Decimal = Decimal(0)
    anomaly_count: int = 0
    topup_count: int = 0
    latest: Decimal | None = None
    daily_spend: dict = field(default_factory=dict)
    daily_topup: dict = field(default_factory=dict)
    daily_other: dict = field(default_factory=dict)
    daily_end: dict = field(default_factory=dict)
    samples: int = 0

    def money(self, amount):
        sym = {"CNY": "¥", "USD": "$"}.get(self.currency, self.currency + " ")
        d = Decimal(amount)
        if 0 < abs(d) < Decimal("0.01"):
            return f"{sym}{d:.4f}"
        return f"{sym}{d:,.2f}"


def session_files(root):
    # One directory listing per folder. On Windows DirEntry.stat() can return
    # st_ino=0, so retain Path.stat for file identity and replacement detection.
    pending = [root]
    while pending:
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        if not entry.is_junction():
                            pending.append(entry.path)
                    elif entry.name.lower().endswith(".jsonl") and entry.is_file(follow_symlinks=False):
                        yield Path(entry.path)
        except OSError:
            continue


class UsageIndex:
    def __init__(self, store, home, agy_homes=(), *, pricing: PriceBook | None = None):
        self.store = store
        self.account = ""
        self.home = Path(home)
        self.agy_homes = [Path(p) for p in agy_homes]
        self.pricing = pricing or PriceBook(store)
        self._headers = {}
        self._agy_projects_cache = {}
        with closing(store.connect()) as db:
            db.executescript(SCHEMA)
            cols = {row[1] for row in db.execute("PRAGMA table_info(usage_event)")}
            if "platform" not in cols:
                db.execute("ALTER TABLE usage_event ADD COLUMN platform TEXT NOT NULL DEFAULT 'Codex'")
            db.execute("CREATE INDEX IF NOT EXISTS daily_usage_platform ON usage_event(platform, day)")
            # Match the task center's latest classified project lookup, including misses.
            db.execute(
                "CREATE INDEX IF NOT EXISTS usage_session_project ON usage_event(platform, sid, stamp DESC) "
                "WHERE project != '未归类'"
            )

    def agy_projects(self, base):
        db_path = base / "conversation_summaries.db"
        try:
            st = db_path.stat()
            stamp = (st.st_mtime_ns, st.st_size)
        except OSError:
            self._agy_projects_cache.pop(base, None)
            return {}
        cached = self._agy_projects_cache.get(base)
        if cached and cached[0] == stamp:
            return cached[1]
        projects = {}
        parents = {}
        try:
            with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
                for sid, uris_raw, parent in db.execute(
                    "SELECT conversation_id, workspace_uris, parent_conversation_id FROM conversation_summaries"
                ):
                    sid = str(sid)
                    if parent:
                        parents[sid] = str(parent)
                    if uris_raw:
                        try:
                            uris = json.loads(uris_raw)
                        except ValueError:
                            uris = []
                        if isinstance(uris, list) and uris:
                            path = uri_to_path(uris[0])
                            if path:
                                projects[sid] = path[:1024]
        except (sqlite3.Error, OSError, ValueError):
            return projects
        for sid, parent in parents.items():
            if sid not in projects and parent in projects:
                projects[sid] = projects[parent]
        self._agy_projects_cache[base] = (stamp, projects)
        return projects

    def _allowed(self, rows):
        days = self.store.retention_days
        cutoff = max(self.store.usage_after, time.time() - days * 86400 if days else 0)
        return rows if not cutoff else (r for r in rows if r[3] >= cutoff)

    def scan(self):
        candidates = {}
        agy_candidates = {}
        headers = {}
        skipped = 0
        with closing(self.store.connect()) as db:
            known = {r[0]: r for r in db.execute("SELECT * FROM usage_cursor")}
            for folder in ("archived_sessions", "sessions"):
                for path in session_files(self.home / folder):
                    try:
                        st = path.stat()
                        identity = (st.st_ino, st.st_size, st.st_mtime_ns)
                        cached = self._headers.get(path)
                        if cached and cached[0] == identity:
                            headers[path] = cached
                            _, source, cwd = cached
                            if source and (
                                source not in candidates
                                or candidates[source][0].st_mtime_ns < st.st_mtime_ns
                            ):
                                candidates[source] = (st, path, {"cwd": cwd})
                            continue
                        with path.open("rb") as f:
                            meta = parse(f.readline(4 * 1024 * 1024)).get("payload")
                        if not isinstance(meta, dict):
                            continue
                        sid = str(UUID(str(meta.get("id") or meta.get("session_id"))))
                        if (
                            meta.get("forked_from_id")
                            or meta.get("agent_path")
                            or "subagent" in str(meta.get("source", "")).lower()
                        ):
                            headers[path] = (identity, None, None)
                            continue
                        source = sid + "/" + path.name
                        cwd = str(meta.get("cwd") or "未归类")
                        headers[path] = (identity, source, cwd)
                        if (
                            source not in candidates
                            or candidates[source][0].st_mtime_ns < st.st_mtime_ns
                        ):
                            candidates[source] = (st, path, {"cwd": cwd})
                    except (ValueError, OSError):
                        skipped += 1
            self._headers = headers
            for source, (st, path, meta) in candidates.items():
                try:
                    self.index_file(db, source, known.get(source), path, st, meta)
                except (OSError, ValueError, OverflowError):
                    skipped += 1
            for base in self.agy_homes:
                brain = base / "brain"
                if not brain.is_dir():
                    continue
                projects = self.agy_projects(base)
                try:
                    entries = list(os.scandir(brain))
                except OSError:
                    continue
                for entry in entries:
                    try:
                        if not entry.is_dir(follow_symlinks=False):
                            continue
                        path = Path(entry.path) / ".system_generated" / "logs" / "transcript.jsonl"
                        st = path.stat()
                        sid = entry.name
                        source = "agy/" + sid + "/transcript.jsonl"
                        project = projects.get(sid) or "未归类"
                        if (
                            source not in agy_candidates
                            or agy_candidates[source][0].st_mtime_ns < st.st_mtime_ns
                        ):
                            agy_candidates[source] = (st, path, sid, project)
                    except (ValueError, OSError):
                        continue
            for source, (st, path, sid, project) in agy_candidates.items():
                try:
                    self.index_agy_file(db, source, known.get(source), path, st, sid, project)
                except (OSError, ValueError, OverflowError):
                    skipped += 1
            db.execute("PRAGMA shrink_memory")
        return len(candidates) + len(agy_candidates), skipped

    def index_agy_file(self, db, source, old, path, st, sid, project):
        identity = str(st.st_ino), st.st_size, st.st_mtime_ns
        if old and tuple(old[1:4]) == identity and old[5] == project:
            return
        append = bool(old and old[1] == identity[0] and st.st_size > old[2] and old[5] == project)
        if append:
            offset, _, model, _ = old[4:]
        else:
            offset, model = 0, "Antigravity"
        rows = []
        with path.open("rb") as f:
            f.seek(offset)
            while f.tell() < st.st_size:
                start = f.tell()
                line = f.readline(min(4 * 1024 * 1024, st.st_size - start))
                if not line:
                    break
                if not line.endswith(b"\n"):
                    while f.tell() < st.st_size and line and not line.endswith(b"\n"):
                        line = f.readline(min(65536, st.st_size - f.tell()))
                    if not line.endswith(b"\n"):
                        f.seek(start)
                        break
                    continue
                if b'"input_tokens"' not in line and b'"output_tokens"' not in line:
                    continue
                event = parse(line)
                fresh_in = event.get("input_tokens", 0)
                cached = event.get("cache_read_tokens", 0)
                out = event.get("output_tokens", 0)
                if (
                    any(type(n) is not int or not 0 <= n < 10**15 for n in (fresh_in, cached, out))
                    or fresh_in + cached + out == 0
                ):
                    continue
                raw_model = event.get("model")
                if isinstance(raw_model, str) and raw_model.strip():
                    model = raw_model.strip()[:96]
                try:
                    when = datetime.fromisoformat(event["created_at"]).astimezone()
                except (TypeError, ValueError, KeyError, OverflowError, OSError):
                    continue
                total_in = fresh_in + cached
                rows.append(
                    (
                        source,
                        sid,
                        start,
                        when.timestamp(),
                        when.date().isoformat(),
                        os.path.normpath(project) if project != "未归类" else project,
                        model,
                        total_in,
                        cached,
                        0,
                        out,
                        0,
                        "Antigravity",
                    )
                )
            pos = f.tell()
        with db:
            if not append:
                db.execute("DELETE FROM usage_event WHERE source=?", (source,))
            db.executemany(
                "INSERT OR REPLACE INTO usage_event VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                self._allowed(rows),
            )
            db.execute(
                "INSERT OR REPLACE INTO usage_cursor VALUES (?,?,?,?,?,?,?,?)",
                (source, *identity, pos, project, model, "null"),
            )

    def index_file(self, db, source, old, path, st, meta):
        sid = source.split("/")[0]
        identity = str(st.st_ino), st.st_size, st.st_mtime_ns
        if old and tuple(old[1:4]) == identity:
            return
        append = bool(old and old[1] == identity[0] and st.st_size > old[2])
        if append:
            offset, project, model, raw = old[4:]
            last = json.loads(raw)
        else:
            offset, project, model, last = 0, str(meta.get("cwd") or "未归类"), "未知模型", None
        rows = []
        with path.open("rb") as f:
            f.seek(offset)
            while f.tell() < st.st_size:
                start = f.tell()
                line = f.readline(min(4 * 1024 * 1024, st.st_size - start))
                if not line:
                    break
                if not line.endswith(b"\n"):
                    while f.tell() < st.st_size and line and not line.endswith(b"\n"):
                        line = f.readline(min(65536, st.st_size - f.tell()))
                    if not line.endswith(b"\n"):
                        f.seek(start)
                        break
                    continue
                if b'"turn_context"' not in line and b'"token_count"' not in line:
                    continue
                event = parse(line)
                payload = event.get("payload")
                if not isinstance(payload, dict):
                    continue
                if event.get("type") == "turn_context":
                    model = str(payload.get("model") or model)[:96]
                    project = str(payload.get("cwd") or project)[:1024]
                    continue
                info = payload.get("info")
                if (
                    event.get("type") != "event_msg"
                    or payload.get("type") != "token_count"
                    or not isinstance(info, dict)
                ):
                    continue
                try:
                    when = datetime.fromisoformat(event["timestamp"]).astimezone()
                except (TypeError, ValueError, KeyError, OverflowError, OSError):
                    continue
                delta, last = difference(info, last)
                if delta:
                    rows.append(
                        (
                            source,
                            sid,
                            start,
                            when.timestamp(),
                            when.date().isoformat(),
                            os.path.normpath(project),
                            model,
                            *delta,
                            "Codex",
                        )
                    )
            pos = f.tell()
        with db:
            if not append:
                db.execute("DELETE FROM usage_event WHERE source=?", (source,))
            db.executemany(
                "INSERT OR REPLACE INTO usage_event VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                self._allowed(rows),
            )
            db.execute(
                "INSERT OR REPLACE INTO usage_cursor VALUES (?,?,?,?,?,?,?,?)",
                (source, *identity, pos, project, model, json.dumps(last)),
            )

    def project_for_session(self, platform: str, sid: str, *, read_external: bool = True) -> str:
        """Resolve local project directory for a session from cached metadata or usage index."""
        if not sid:
            return ""
        if platform == "Antigravity" and read_external:
            for base in self.agy_homes:
                found = self.agy_projects(base).get(sid)
                if found:
                    return found
        with self.store.session_db() as db:
            row = db.execute(
                "SELECT project FROM usage_event WHERE platform=? AND sid=? AND project != '未归类' "
                "ORDER BY stamp DESC LIMIT 1",
                (platform, sid),
            ).fetchone()
        return row[0] if row and row[0] else ""

    def report(self, start, end, platform="all", *, exchange: float = 0.0):
        r = Report(str(start), str(end), platform=platform)
        where = "day BETWEEN ? AND ?"
        params = [r.start, r.end]
        now_ts = time.time()
        minute_where = "stamp BETWEEN ? AND ?"
        minute_params = [now_ts - 60, now_ts]
        rate_where = "stamp BETWEEN ? AND ?"
        rate_params = [now_ts - 900, now_ts]
        if platform != "all":
            where += " AND platform=?"
            params.append(platform)
            minute_where += " AND platform=?"
            minute_params.append(platform)
            rate_where += " AND platform=?"
            rate_params.append(platform)
        resolve_price = self.pricing.price_resolver()
        resolve_fx = self.pricing.exchange_resolver(exchange) if exchange and exchange > 0 else None
        same_day = r.start == r.end
        with closing(self.store.connect()) as db:
            for plat, day, project, model, sid, stamp, inp, cached, writes, out, reasoning in db.execute(
                f"""
                SELECT DISTINCT platform,day,project,model,sid,stamp,inp,cached,writes,out,reasoning
                FROM usage_event WHERE {where}
                """,
                params,
            ):
                rates = resolve_price(model, day)
                rate_arg = rates if rates is not None else False
                fx = resolve_fx(day) if resolve_fx else None
                try:
                    dt = datetime.fromtimestamp(float(stamp))
                    hour_key = f"{dt.hour:02d}" if same_day else dt.strftime("%Y-%m-%d %H")
                except (OSError, OverflowError, ValueError):
                    hour_key = "00" if same_day else f"{day} 00"
                try:
                    d_obj = date.fromisoformat(day)
                    iso_y, iso_w, _ = d_obj.isocalendar()
                    week_key = f"{iso_y}-W{iso_w:02d}"
                except ValueError:
                    week_key = day[:7]
                month_key = day[:7]
                for bucket in (
                    r.total,
                    r.hours[hour_key],
                    r.days[day],
                    r.weeks[week_key],
                    r.months[month_key],
                    r.platforms[plat],
                    r.projects[project],
                    r.models[model],
                    r.threads[sid],
                ):
                    bucket.add(
                        sid,
                        model,
                        inp,
                        cached,
                        writes,
                        out,
                        reasoning,
                        rates=rate_arg,
                        fx_rate=fx,
                    )
            r.minute = db.execute(
                f"SELECT coalesce(sum(inp+out),0) FROM (SELECT DISTINCT platform,sid,stamp,inp,out FROM usage_event WHERE {minute_where})",
                minute_params,
            ).fetchone()[0]
            rate15 = db.execute(
                f"SELECT coalesce(sum(inp+out),0) FROM (SELECT DISTINCT platform,sid,stamp,inp,out FROM usage_event WHERE {rate_where})",
                rate_params,
            ).fetchone()[0]
            r.rate_per_min = round(rate15 / 15.0, 1) if rate15 else float(r.minute)
        return r

    def deepseek_currencies(self) -> list[str]:
        with closing(self.store.connect()) as db:
            rows = db.execute(
                "SELECT cur FROM account_balance WHERE account=? GROUP BY cur ORDER BY MAX(stamp) DESC",
                (self.account,),
            ).fetchall()
        return [r[0] for r in rows]

    def balances(self, stamp, items, *, scope=None):
        with closing(self.store.connect()) as db, db:
            db.executemany(
                "INSERT OR IGNORE INTO account_balance VALUES (?,?,?,?,?,?)",
                [(scope or self.account, b.currency, stamp, b.total, b.paid, b.gift) for b in items],
            )

    def balance_history(self, cur):
        with closing(self.store.connect()) as db:
            return db.execute(
                "SELECT stamp,total FROM account_balance WHERE account=? AND cur=? AND stamp>=? ORDER BY stamp",
                (self.account, cur, time.time() - 7 * 86400),
            ).fetchall()

    def deepseek_spend(self, start, end, cur=None):
        """Only count drops attributable to paid balance. Grants can expire."""
        start_d = start if isinstance(start, date) else date.fromisoformat(str(start))
        end_d = end if isinstance(end, date) else date.fromisoformat(str(end))
        start_ts = datetime.combine(start_d, datetime.min.time()).timestamp()
        end_ts = datetime.combine(end_d + timedelta(days=1), datetime.min.time()).timestamp()
        with closing(self.store.connect()) as db:
            if not cur:
                row = db.execute(
                    "SELECT cur FROM account_balance WHERE account=? ORDER BY stamp DESC LIMIT 1",
                    (self.account,),
                ).fetchone()
                cur = row[0] if row else "CNY"
            prev = db.execute(
                "SELECT stamp,total,paid,gift FROM account_balance WHERE account=? AND cur=? AND stamp<? ORDER BY stamp DESC LIMIT 1",
                (self.account, cur, start_ts),
            ).fetchone()
            rows = db.execute(
                "SELECT stamp,total,paid,gift FROM account_balance WHERE account=? AND cur=? AND stamp>=? AND stamp<? ORDER BY stamp",
                (self.account, cur, start_ts, end_ts),
            ).fetchall()
            latest_row = db.execute(
                "SELECT total FROM account_balance WHERE account=? AND cur=? ORDER BY stamp DESC LIMIT 1",
                (
                    self.account,
                    cur,
                ),
            ).fetchone()
        rep = SpendReport(
            currency=cur,
            start=str(start_d),
            end=str(end_d),
            latest=Decimal(latest_row[0]) if latest_row else None,
            samples=len(rows),
        )
        last = tuple(map(Decimal, prev[1:])) if prev else None
        for stamp, raw, paid_raw, gift_raw in rows:
            val, paid, gift = map(Decimal, (raw, paid_raw, gift_raw))
            day_key = datetime.fromtimestamp(stamp).date().isoformat()
            rep.daily_end[day_key] = val
            if last:
                prev_val, prev_paid, prev_gift = last
                if val != paid + gift or prev_val != prev_paid + prev_gift:
                    diff = abs(prev_val - val)
                    rep.other += diff
                    rep.anomaly += diff
                    rep.anomaly_count += 1
                    rep.daily_other[day_key] = rep.daily_other.get(day_key, Decimal(0)) + diff
                    last = val, paid, gift
                    continue
                else:
                    spent = max(Decimal(0), prev_paid - paid)
                    gift_drop = max(Decimal(0), prev_gift - gift)
                    rep.gift_other += gift_drop
                    rep.other += gift_drop
                    rep.total_spend += spent
                    rep.daily_spend[day_key] = rep.daily_spend.get(day_key, Decimal(0)) + spent
                    if gift_drop:
                        rep.daily_other[day_key] = rep.daily_other.get(day_key, Decimal(0)) + gift_drop
                paid_inc = max(Decimal(0), paid - prev_paid)
                gift_inc = max(Decimal(0), gift - prev_gift)
                increase = paid_inc + gift_inc
                if increase:
                    rep.paid_topup += paid_inc
                    rep.gift_grant += gift_inc
                    rep.topup += increase
                    rep.topup_count += 1
                    rep.daily_topup[day_key] = rep.daily_topup.get(day_key, Decimal(0)) + increase
            last = val, paid, gift
        return rep

    def daily_tokens(self, day):
        # Keep the report's exact event de-duplication, without computing prices,
        # hourly charts and nine sets of report buckets for the desktop badge.
        with closing(self.store.connect()) as db:
            return dict(
                db.execute(
                    """SELECT platform, SUM(inp+out) FROM (
                    SELECT DISTINCT platform,day,project,model,sid,stamp,inp,cached,writes,out,reasoning
                    FROM usage_event WHERE day=?
                ) GROUP BY platform""",
                    (str(day),),
                )
            )

    def today_focus(self, day=None):
        from datetime import date

        from tripet.core.companion import compute_energy, estimate_focus_minutes

        target = str(day or date.today())
        codex_tok = 0
        agy_tok = 0
        sessions = set()
        stamps = []
        with closing(self.store.connect()) as db:
            for plat, sid, stamp, inp, out in db.execute(
                """
                SELECT DISTINCT platform,sid,stamp,inp,out
                FROM usage_event WHERE day=?
                """,
                (target,),
            ):
                tok = inp + out
                if plat == "Antigravity":
                    agy_tok += tok
                else:
                    codex_tok += tok
                sessions.add(sid)
                stamps.append(float(stamp))
        return compute_energy(
            codex_tok + agy_tok,
            codex_tok,
            agy_tok,
            len(stamps),
            len(sessions),
            estimate_focus_minutes(stamps),
        )


def export_csv(report, path, *, exchange=0):
    from tripet.core.reports import sanitize_csv_cell, sanitize_project, sanitize_session

    with Path(path).open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            [
                "开始",
                "结束",
                "维度",
                "名称",
                "会话",
                "总 Token",
                "输入",
                "缓存读取",
                "缓存命中率",
                "缓存写入",
                "输出",
                "推理",
                "API 估算 USD",
                "估算显示金额",
                "未定价 Token",
            ]
        )
        for label, group in (
            ("日期", report.days),
            ("项目", report.projects),
            ("模型", report.models),
            ("会话", report.threads),
        ):
            for key, t in group.items():
                if label == "项目":
                    name = sanitize_project(key)
                elif label == "会话":
                    name = sanitize_session(key)
                else:
                    name = key
                name = sanitize_csv_cell(name)
                hit = f"{t.cache_hit_rate:.1%}" if t.cache_hit_rate is not None else ""
                writer.writerow(
                    [
                        report.start,
                        report.end,
                        label,
                        name,
                        len(t.sessions),
                        t.total,
                        t.inp,
                        t.cached,
                        hit,
                        t.writes,
                        t.out,
                        t.reasoning,
                        round(t.usd, 6) if not t.unknown or t.unknown < t.total else "",
                        sanitize_csv_cell(t.cost(exchange)),
                        t.unknown,
                    ]
                )

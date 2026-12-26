"""Daily companion journal (local stats only) and toggleable nurture system."""

from __future__ import annotations

import json
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime

from tripet.pet.local_packs import LEGACY_NAMES

AFFECTION_LEVELS = (
    (0, 1, "初识"),
    (40, 2, "熟悉"),
    (100, 3, "默契"),
    (220, 4, "挚友"),
    (400, 5, "羁绊"),
)

FESTIVALS = {
    "01-01": ("new_year", "元旦快乐"),
    "02-14": ("valentine", "情人节快乐"),
    "05-01": ("labor", "劳动节快乐"),
    "06-01": ("children", "儿童节快乐"),
    "10-24": ("programmer", "程序员节快乐"),
    "12-25": ("christmas", "圣诞快乐"),
}

UNLOCK_MILESTONES = (
    ("spark", 30, 0, "元气互动", ("happy", "cheer", "play", "touch")),
    ("stage", 75, 0, "应援舞台", ("music", "sing", "dance", "happy")),
    ("bond", 150, 3, "默契彩蛋", ("wink", "celebrate", "gift", "happy")),
)


def _norm_role(role: str) -> str:
    clean = (role or "").strip() or "GPT"
    return LEGACY_NAMES.get(clean, clean)


def _day_str(day: date | datetime | str | None, clock) -> str:
    if day is None:
        return clock().strftime("%Y-%m-%d")
    if isinstance(day, datetime):
        return day.strftime("%Y-%m-%d")
    if isinstance(day, date):
        return day.isoformat()
    return str(day)


def format_duration(seconds: float) -> str:
    mins = int(max(0.0, seconds) // 60)
    if mins <= 0:
        return "不到 1 分钟" if seconds > 0 else "0 分钟"
    h, m = divmod(mins, 60)
    if h:
        return f"{h} 小时 {m} 分" if m else f"{h} 小时"
    return f"{m} 分钟"


def affection_tier(score: int) -> tuple[int, str]:
    level, title = 1, "初识"
    for threshold, lv, name in AFFECTION_LEVELS:
        if score >= threshold:
            level, title = lv, name
    return level, title


def journal_line(role: str, active_seconds: float, turns: int, interactions: int) -> str:
    """Build a short local-template summary sentence for a role's daily journal."""
    span = format_duration(active_seconds)
    if role == "GPT":
        if turns > 0:
            return f"哼，今天陪你稳稳推进了 {turns} 轮任务（陪伴 {span}），记得把测试也跑稳哦。"
        return f"今天一起待了 {span}，互动 {interactions} 次，有难题随时交给我。"
    if role == "Gemini":
        if turns > 0:
            return f"今天闪耀陪伴了 {span}，一起完成 {turns} 轮灵感与 {interactions} 次互动，给你一颗小星星~"
        return f"今天闪耀陪伴了 {span}，互动 {interactions} 次，明天也要一起加油呀！"
    if role == "DeepSeek":
        if turns > 0:
            return f"咕噜~ 今天陪主人度过 {span}、完成 {turns} 轮事项，忙完奖励一杯海盐奶茶吧。"
        return f"咕噜~ 今天安安静静陪了主人 {span}，互动 {interactions} 次，记得早点休息哦。"
    if turns > 0:
        return f"今天共陪伴 {span}，完成 {turns} 轮协作与 {interactions} 次互动。"
    return f"今天共陪伴 {span}，互动 {interactions} 次。"


@dataclass(frozen=True)
class JournalEntry:
    day: str
    role: str
    active_seconds: float
    turns: int
    interactions: int
    chat_turns: int
    summary: str

    @property
    def duration_text(self) -> str:
        return format_duration(self.active_seconds)


@dataclass(frozen=True)
class NurtureState:
    role: str
    affection: int
    level: int
    title: str
    mood: int
    vitality: int
    days: int
    last_day: str
    unlocked: tuple[str, ...]


@dataclass(frozen=True)
class FestivalEgg:
    key: str
    title: str
    greeting: str


def _festival_greeting(role: str, title: str, is_birthday: bool) -> str:
    if is_birthday:
        return {
            "GPT": "生日快乐！哼，今天代码和杂事都交给我，你只管开心就好。",
            "Gemini": "生日快乐呀！双子星的星光今天全部为你点亮，一起闪耀吧~",
            "DeepSeek": "咕噜~ 生日快乐主人！特意准备了海盐蛋糕和奶茶，今天准你尽情摸鱼！",
        }.get(role, "生日快乐！感谢你一直以来的陪伴！")
    return {
        "GPT": f"{title}！今天效率也要保持在线，不过别忘了给自己放个小假。",
        "Gemini": f"{title}！今天也要带着好心情一起闪耀呀~",
        "DeepSeek": f"咕噜~ {title}！忙完手头的事记得喝杯热饮放松一下哦。",
    }.get(role, f"{title}！祝你今天顺顺利利！")


class CompanionJournal:
    """Stores only minimal aggregate daily companion stats, never chat transcripts."""

    def __init__(self, store, *, clock=datetime.now):
        self.store = store
        self.clock = clock
        self.reset_at = time.monotonic()
        self._enabled = bool(store.get("journal_enabled", True))
        self.account = ""

    def change_account(self, account):
        self.account = account or ""
        self.reset_at = time.monotonic()

    @property
    def enabled(self) -> bool:
        return self._enabled

    def set_enabled(self, flag: bool):
        self.store.set("journal_enabled", bool(flag))
        self._enabled = bool(flag)
        self.reset_at = time.monotonic()

    def _claim_event(self, db, event_id: str, day: str, category: str, stamp: float) -> bool:
        cur = db.execute(
            "INSERT OR IGNORE INTO companion_events(event_id, day, category, stamp) VALUES(?,?,?,?)",
            (self.account + "/" + event_id, day, category, stamp),
        )
        return cur.rowcount > 0

    def record_presence(self, role: str, seconds: float, *, now: datetime | None = None) -> bool:
        if not self.enabled or seconds <= 0:
            return False
        # Clamp per-tick presence so system sleep/resume cannot inflate companion time.
        step = min(float(seconds), 30.0)
        dt = now or self.clock()
        day = dt.strftime("%Y-%m-%d")
        r = _norm_role(role)
        stamp = dt.timestamp()
        with closing(self.store.connect()) as db, db:
            db.execute(
                """INSERT INTO companion_daily(account, day, role, active_seconds, turns, interactions, chat_turns, updated)
                   VALUES(?, ?, ?, ?, 0, 0, 0, ?)
                   ON CONFLICT(day, role, account) DO UPDATE SET
                       active_seconds = active_seconds + excluded.active_seconds,
                       updated = excluded.updated""",
                (self.account, day, r, step, stamp),
            )
        return True

    def record_turn(self, role: str, event_id: str, *, now: datetime | None = None) -> bool:
        if not self.enabled or not event_id:
            return False
        dt = now or self.clock()
        day = dt.strftime("%Y-%m-%d")
        r = _norm_role(role)
        stamp = dt.timestamp()
        with closing(self.store.connect()) as db, db:
            if not self._claim_event(db, f"journal:turn:{event_id}", day, "journal_turn", stamp):
                return False
            db.execute(
                """INSERT INTO companion_daily(account, day, role, active_seconds, turns, interactions, chat_turns, updated)
                   VALUES(?, ?, ?, 0, 1, 0, 0, ?)
                   ON CONFLICT(day, role, account) DO UPDATE SET
                       turns = turns + 1,
                       updated = excluded.updated""",
                (self.account, day, r, stamp),
            )
        return True

    def record_interaction(
        self,
        role: str,
        *,
        kind: str = "touch",
        event_id: str | None = None,
        now: datetime | None = None,
    ) -> bool:
        if not self.enabled:
            return False
        dt = now or self.clock()
        day = dt.strftime("%Y-%m-%d")
        r = _norm_role(role)
        stamp = dt.timestamp()
        is_chat = 1 if kind == "chat" else 0
        with closing(self.store.connect()) as db, db:
            if event_id and not self._claim_event(
                db, f"journal:int:{event_id}", day, "journal_interaction", stamp
            ):
                return False
            db.execute(
                """INSERT INTO companion_daily(account, day, role, active_seconds, turns, interactions, chat_turns, updated)
                   VALUES(?, ?, ?, 0, 0, 1, ?, ?)
                   ON CONFLICT(day, role, account) DO UPDATE SET
                       interactions = interactions + 1,
                       chat_turns = chat_turns + excluded.chat_turns,
                       updated = excluded.updated""",
                (self.account, day, r, is_chat, stamp),
            )
        return True

    def daily_rows(self, day: date | datetime | str | None = None) -> list[JournalEntry]:
        if not self.enabled:
            return []
        key = _day_str(day, self.clock)
        with closing(self.store.connect()) as db:
            rows = db.execute(
                """SELECT day, role, active_seconds, turns, interactions, chat_turns
                   FROM companion_daily
                   WHERE account=? AND day=? AND (active_seconds > 0 OR turns > 0 OR interactions > 0)
                   ORDER BY active_seconds DESC, turns DESC, interactions DESC, role ASC""",
                (
                    self.account,
                    key,
                ),
            ).fetchall()
        return [
            JournalEntry(
                day=row[0],
                role=row[1],
                active_seconds=float(row[2]),
                turns=int(row[3]),
                interactions=int(row[4]),
                chat_turns=int(row[5]),
                summary=journal_line(row[1], float(row[2]), int(row[3]), int(row[4])),
            )
            for row in rows
        ]

    def daily_text(self, day: date | datetime | str | None = None) -> str:
        entries = self.daily_rows(day)
        if not entries:
            return ""
        lines = ["陪伴手账"]
        for entry in entries:
            lines.append(
                f"  {entry.role}：陪伴 {entry.duration_text} · 完成 {entry.turns} 轮 · 互动 {entry.interactions} 次"
            )
            lines.append(f"    “{entry.summary}”")
        return "\n".join(lines)

    def clear(self):
        with closing(self.store.connect()) as db, db:
            db.execute("DELETE FROM companion_daily WHERE account=?", (self.account,))
            db.execute(
                "DELETE FROM companion_events WHERE category LIKE 'journal_%' AND instr(event_id,?)=1",
                (self.account + "/",),
            )
        self.reset_at = time.monotonic()


class NurtureSystem:
    """Optional affection/mood/vitality/companion-days progression with festival & birthday eggs."""

    def __init__(self, store, *, clock=datetime.now):
        self.store = store
        self.clock = clock
        self._ensure_schema()

    def _ensure_schema(self):
        with closing(self.store.connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS companion_state(
                    role TEXT PRIMARY KEY,
                    affection INTEGER NOT NULL DEFAULT 20,
                    mood INTEGER NOT NULL DEFAULT 75,
                    vitality INTEGER NOT NULL DEFAULT 80,
                    days INTEGER NOT NULL DEFAULT 0,
                    last_day TEXT NOT NULL DEFAULT '',
                    unlocked TEXT NOT NULL DEFAULT '[]',
                    updated REAL NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS companion_events(
                    event_id TEXT PRIMARY KEY,
                    day TEXT NOT NULL,
                    category TEXT NOT NULL,
                    stamp REAL NOT NULL
                );
            """)

    @property
    def enabled(self) -> bool:
        return bool(self.store.get("nurture_enabled", True))

    def set_enabled(self, flag: bool):
        self.store.set("nurture_enabled", bool(flag))

    def state(self, role: str) -> NurtureState:
        r = _norm_role(role)
        with closing(self.store.connect()) as db:
            row = db.execute(
                "SELECT affection, mood, vitality, days, last_day, unlocked FROM companion_state WHERE role=?",
                (r,),
            ).fetchone()
        if not row:
            affection, mood, vitality, days, last_day, unlocked = 20, 75, 80, 0, "", ()
        else:
            affection, mood, vitality, days, last_day = (
                int(row[0]),
                int(row[1]),
                int(row[2]),
                int(row[3]),
                str(row[4] or ""),
            )
            try:
                unlocked = tuple(str(x) for x in json.loads(row[5] or "[]"))
            except ValueError:
                unlocked = ()
        level, title = affection_tier(affection)
        return NurtureState(
            role=r,
            affection=affection,
            level=level,
            title=title,
            mood=mood,
            vitality=vitality,
            days=days,
            last_day=last_day,
            unlocked=unlocked,
        )

    def _apply_delta(
        self,
        role: str,
        *,
        affection_delta: int = 0,
        mood_delta: int = 0,
        vitality_delta: int = 0,
        event_id: str | None = None,
        extra_unlock: str = "",
        now: datetime | None = None,
    ) -> list[str]:
        if not self.enabled:
            return []
        dt = now or self.clock()
        day = dt.strftime("%Y-%m-%d")
        r = _norm_role(role)
        stamp = dt.timestamp()
        newly_unlocked: list[str] = []
        with closing(self.store.connect()) as db, db:
            if event_id:
                cur = db.execute(
                    "INSERT OR IGNORE INTO companion_events(event_id, day, category, stamp) VALUES(?,?,?,?)",
                    (f"nurture:{event_id}", day, "nurture", stamp),
                )
                if cur.rowcount == 0:
                    return []
            row = db.execute(
                "SELECT affection, mood, vitality, days, last_day, unlocked FROM companion_state WHERE role=?",
                (r,),
            ).fetchone()
            if row:
                aff, mood, vit, days, last_day = (
                    int(row[0]),
                    int(row[1]),
                    int(row[2]),
                    int(row[3]),
                    str(row[4] or ""),
                )
                try:
                    unlocked = [str(x) for x in json.loads(row[5] or "[]")]
                except ValueError:
                    unlocked = []
            else:
                aff, mood, vit, days, last_day, unlocked = 20, 75, 80, 0, "", []

            if last_day != day:
                days += 1
                last_day = day
                # Daily gentle vitality refresh on a new companion day.
                vit = max(vit, 80)

            aff = max(0, min(1000, aff + affection_delta))
            mood = max(0, min(100, mood + mood_delta))
            vit = max(0, min(100, vit + vitality_delta))

            for tag, req_aff, req_days, title, _ in UNLOCK_MILESTONES:
                if tag not in unlocked and (aff >= req_aff or (req_days > 0 and days >= req_days)):
                    unlocked.append(tag)
                    newly_unlocked.append(title)
            if extra_unlock and extra_unlock not in unlocked:
                unlocked.append(extra_unlock)
                newly_unlocked.append(extra_unlock)

            db.execute(
                """INSERT INTO companion_state(role, affection, mood, vitality, days, last_day, unlocked, updated)
                   VALUES(?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(role) DO UPDATE SET
                       affection=excluded.affection,
                       mood=excluded.mood,
                       vitality=excluded.vitality,
                       days=excluded.days,
                       last_day=excluded.last_day,
                       unlocked=excluded.unlocked,
                       updated=excluded.updated""",
                (r, aff, mood, vit, days, last_day, json.dumps(unlocked, ensure_ascii=False), stamp),
            )
        return newly_unlocked

    def on_interaction(
        self,
        role: str,
        *,
        kind: str = "touch",
        event_id: str | None = None,
        now: datetime | None = None,
    ) -> list[str]:
        deltas = {
            "touch": (2, 4, -1),
            "chat": (4, 5, -2),
            "festival": (10, 12, 10),
            "rest": (1, 3, 12),
        }.get(kind, (1, 2, 0))
        return self._apply_delta(
            role,
            affection_delta=deltas[0],
            mood_delta=deltas[1],
            vitality_delta=deltas[2],
            event_id=event_id,
            now=now,
        )

    def on_task_done(self, role: str, event_id: str, *, now: datetime | None = None) -> list[str]:
        return self._apply_delta(
            role,
            affection_delta=3,
            mood_delta=4,
            vitality_delta=-2,
            event_id=f"task:{event_id}",
            now=now,
        )

    def festival_egg(
        self,
        role: str,
        *,
        birthday: str = "",
        now: datetime | None = None,
    ) -> FestivalEgg | None:
        dt = now or self.clock()
        md = dt.strftime("%m-%d")
        r = _norm_role(role)
        bday = (birthday or "").strip()
        if bday and bday == md:
            return FestivalEgg(
                key="birthday",
                title="生日彩蛋",
                greeting=_festival_greeting(r, "生日快乐", is_birthday=True),
            )
        if md in FESTIVALS:
            key, title = FESTIVALS[md]
            return FestivalEgg(
                key=key,
                title=title,
                greeting=_festival_greeting(r, title, is_birthday=False),
            )
        return None

    def unlocked_actions(
        self, role: str, available_clips: dict | set | tuple | None
    ) -> list[tuple[str, str]]:
        """Return (title, clip_key) pairs unlocked for quick showcase; never blocks normal actions."""
        if not self.enabled or not available_clips:
            return []
        st = self.state(role)
        clips = set(available_clips.keys() if isinstance(available_clips, dict) else available_clips)
        result = []
        for tag, _, _, title, candidates in UNLOCK_MILESTONES:
            if tag not in st.unlocked:
                continue
            pick = next((k for k in candidates if k in clips), None)
            if pick:
                result.append((title, pick))
        return result

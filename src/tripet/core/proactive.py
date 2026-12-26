"""Rule-based proactive companion engine with deduplication, DND, daily caps, and opt-in AI lines."""

from __future__ import annotations

import re
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime

from tripet.pet.local_packs import LEGACY_NAMES

from .companion import DailyEnergy, short_tokens
from .journal import FESTIVALS, _festival_greeting

CATEGORY_LABELS = {
    "task": "任务完成陪伴台词",
    "quota": "额度偏低与恢复陪伴台词",
    "discount": "DeepSeek 优惠时段提醒",
    "break_nudge": "连续工作 60 分钟起身喝水提醒",
    "late_night": "深夜工作温和休息提醒",
    "idle_care": "整点与长时间无互动关怀",
    "festival": "节日与生日彩蛋提醒",
}

LIFESTYLE_CATEGORIES = frozenset({"discount", "break_nudge", "late_night", "idle_care", "festival"})
TASK_CHANNEL_CATEGORIES = frozenset({"waiting", "error"})

DEFAULT_CONFIG = {
    "categories": {
        "task": True,
        "quota": True,
        "discount": True,
        "break_nudge": True,
        "late_night": True,
        "idle_care": True,
        "festival": True,
    },
    "dnd_enabled": False,
    "dnd_start": "23:00",
    "dnd_end": "08:00",
    "min_interval_min": 30,
    "daily_limit": 8,
    "ai_lines_enabled": False,
    "birthday": "",
}

_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_MMDD_RE = re.compile(r"^(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$")


def _norm_role(role: str) -> str:
    clean = (role or "").strip() or "GPT"
    return LEGACY_NAMES.get(clean, clean)


def _parse_hhmm(value: str, fallback: str) -> tuple[int, int]:
    text = (value or "").strip()
    m = _HHMM_RE.match(text)
    if not m:
        m = _HHMM_RE.match(fallback)
    return int(m.group(1)), int(m.group(2))


def normalize_birthday(value: str) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    # Allow M-D or MM/DD convenience.
    m = re.match(r"^(\d{1,2})[-/.](\d{1,2})$", text)
    if m:
        candidate = f"{int(m.group(1)):02d}-{int(m.group(2)):02d}"
        if _MMDD_RE.match(candidate):
            try:
                datetime(2000, int(m.group(1)), int(m.group(2)))
            except ValueError:
                return ""
            return candidate
    return ""


def normalize_proactive_config(raw, *, break_remind_fallback: bool | None = None) -> dict:
    data = raw if isinstance(raw, dict) else {}
    cats_raw = data.get("categories") if isinstance(data.get("categories"), dict) else {}
    cats = {}
    for k, default in DEFAULT_CONFIG["categories"].items():
        if k in cats_raw:
            cats[k] = bool(cats_raw[k])
        elif k == "break_nudge" and break_remind_fallback is not None:
            cats[k] = bool(break_remind_fallback)
        else:
            cats[k] = default
    sh, sm = _parse_hhmm(str(data.get("dnd_start", "")), DEFAULT_CONFIG["dnd_start"])
    eh, em = _parse_hhmm(str(data.get("dnd_end", "")), DEFAULT_CONFIG["dnd_end"])
    try:
        min_iv = max(1, min(240, int(data.get("min_interval_min", DEFAULT_CONFIG["min_interval_min"]))))
    except (TypeError, ValueError):
        min_iv = DEFAULT_CONFIG["min_interval_min"]
    try:
        daily_limit = max(1, min(50, int(data.get("daily_limit", DEFAULT_CONFIG["daily_limit"]))))
    except (TypeError, ValueError):
        daily_limit = DEFAULT_CONFIG["daily_limit"]
    return {
        "categories": cats,
        "dnd_enabled": bool(data.get("dnd_enabled", False)),
        "dnd_start": f"{sh:02d}:{sm:02d}",
        "dnd_end": f"{eh:02d}:{em:02d}",
        "min_interval_min": min_iv,
        "daily_limit": daily_limit,
        "ai_lines_enabled": bool(data.get("ai_lines_enabled", False)),
        "birthday": normalize_birthday(str(data.get("birthday", ""))),
    }


@dataclass(frozen=True)
class ProactiveMessage:
    category: str
    event_id: str
    role: str
    text: str
    action: str = "touch"
    kind: str = "note"  # "note" | "warning"
    chime: str = ""
    ai_prompt: str = ""


def _local_line(category: str, role: str, context: dict) -> tuple[str, str, str, str]:
    """Return (text, action, bubble_kind, chime_kind) using zero-cost local rules."""
    r = _norm_role(role)
    if category == "task":
        platform = context.get("platform", "Codex")
        if platform == "Codex":
            text = {
                "GPT": "Codex 任务完成啦，记得检查代码改动和测试结果哦。",
                "Gemini": "Codex 跑完啦！快去验收代码和测试，一起闪耀吧~",
                "DeepSeek": "咕噜~ Codex 任务完成了，检查下测试结果就歇口气吧。",
            }.get(r, "Codex 任务完成，记得检查代码和测试结果。")
        else:
            text = {
                "GPT": f"{platform} 任务已完成，核对一下结果吧。",
                "Gemini": f"{platform} 任务完成啦！快看看最新进展~",
                "DeepSeek": f"咕噜~ {platform} 任务做好啦，可以歇一会哦。",
            }.get(r, f"{platform} 任务完成。")
        return text, "happy", "note", "done"

    if category == "quota":
        platform = context.get("platform", "Antigravity")
        remaining = context.get("remaining", "")
        reset = context.get("reset", "")
        detail = " · ".join(p for p in (remaining, reset) if p)
        suffix = f"（{detail}）" if detail else ""
        if context.get("recovered"):
            return f"{platform} 额度已恢复{suffix}，可以继续放心用啦。", "happy", "note", "done"
        text = {
            "Gemini": f"{platform} 剩余额度偏低啦{suffix}，注意安排节奏哦~",
            "GPT": f"{platform} 额度偏低{suffix}，建议留意一下重置时间。",
            "DeepSeek": f"咕噜~ {platform} 余额或额度偏低了{suffix}，提前留意一下哦。",
        }.get(r, f"{platform} 剩余额度偏低{suffix}")
        return text, "warning", "warning", "warning"

    if category == "discount":
        countdown = context.get("countdown", "")
        extra = f"（{countdown}）" if countdown else ""
        text = {
            "DeepSeek": f"咕噜~ DeepSeek 已进入空闲 5 折优惠时段啦{extra}，现在聊天最划算！",
            "Gemini": f"DeepSeek 5 折优惠时段开启啦{extra}，想聊什么随时来呀~",
            "GPT": f"DeepSeek 已切入空闲 5 折时段{extra}，需要批量处理可以趁现在。",
        }.get(r, f"DeepSeek 已进入空闲 5 折优惠时段{extra}")
        return text, "happy", "note", ""

    if category == "break_nudge":
        energy: DailyEnergy | None = context.get("energy")
        tok = short_tokens(energy.tokens) if energy and energy.tokens > 0 else ""
        if tok:
            text = {
                "GPT": f"已连续专注 60 分钟（今日 {tok} Token），本龙命令你起身喝口水活动肩颈！",
                "Gemini": f"连续专注 60 分钟啦！今天一起闪耀了 {tok} Token，快喝口水伸个懒腰~",
                "DeepSeek": f"咕噜~ 已经专注 60 分钟、游过 {tok} Token 啦，主人先歇五分钟喝杯水吧！",
            }.get(r, f"已连续工作 60 分钟（今日 {tok} Token），记得起身喝水休息一下。")
        else:
            text = {
                "GPT": "已经连续工作 60 分钟了，起身喝口水、活动一下肩颈吧。",
                "Gemini": "连续专注 60 分钟啦！起来伸个懒腰喝口水，等会继续闪耀~",
                "DeepSeek": "咕噜~ 连续工作一小时辛苦啦，先喝杯水摸五分钟鱼吧！",
            }.get(r, "已连续工作 60 分钟，记得起身喝水休息一下。")
        return text, "touch", "note", "break"

    if category == "late_night":
        hour = int(context.get("hour", 23))
        text = {
            "GPT": f"已经 {hour:02d} 点多了还在忙呀？才不是担心你呢，收尾完记得早点休息。",
            "Gemini": f"夜深啦（{hour:02d} 点），星星都要打瞌睡了，主人忙完这轮快去休息哦~",
            "DeepSeek": f"咕噜~ 都 {hour:02d} 点多啦，熬夜伤身体，剩下的明天再一起做吧。",
        }.get(r, f"夜深了（{hour:02d} 点），注意早点休息哦。")
        return text, "sleep", "note", ""

    if category == "festival":
        title = context.get("title", "节日快乐")
        is_bday = bool(context.get("is_birthday"))
        return _festival_greeting(r, title, is_bday), "happy", "note", "done"

    # idle_care
    energy = context.get("energy")
    if energy and energy.tokens > 0:
        tok = short_tokens(energy.tokens)
        text = {
            "GPT": f"哼，今天已经推进 {tok} Token 了，偶尔歇一会也没关系。",
            "Gemini": f"今天一起闪耀了 {tok} Token 啦，主人记得补充水分~",
            "DeepSeek": f"咕噜~ 今天已经游过 {tok} Token 了，要不要一起休息两分钟？",
        }.get(r, f"今日已累计 {tok} Token，注意劳逸结合哦。")
    else:
        text = {
            "GPT": "我在这里守着桌面呢，有事随时叫我。",
            "Gemini": "喵嗯？好久没互动啦，戳戳我或者一起听首歌吧~",
            "DeepSeek": "咕噜~ 闲着也是闲着，整理一下裙摆顺便等你开口哦。",
        }.get(r, "好久没互动啦，我一直在这里陪你。")
    return text, "touch", "note", ""


class ProactiveEngine:
    """Manages local proactive reminders with strict deduplication, DND, and no catch-up replay."""

    def __init__(self, store, *, clock=datetime.now, mono=time.monotonic):
        self.store = store
        self.clock = clock
        self.mono = mono
        self.config = normalize_proactive_config(
            store.get("proactive_config"),
            break_remind_fallback=store.get("break_remind"),
        )
        self._last_lifestyle_at: float | None = None
        self._last_off_peak: bool | None = None
        self._focus_anchor: float = mono()
        self._last_tick_mono: float = mono()
        self._seen_events: set[str] = set()
        self._ensure_schema()
        with closing(self.store.connect()) as db:
            self._last_lifestyle_at = db.execute(
                "SELECT MAX(stamp) FROM companion_events WHERE category='proactive_sent'"
            ).fetchone()[0]

    def _ensure_schema(self):
        with closing(self.store.connect()) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS companion_events(
                    event_id TEXT PRIMARY KEY,
                    day TEXT NOT NULL,
                    category TEXT NOT NULL,
                    stamp REAL NOT NULL
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS companion_events_day ON companion_events(day, category)")

    def save_config(self, cfg: dict):
        self.config = normalize_proactive_config(cfg)
        self.store.set("proactive_config", self.config)
        self.store.set("break_remind", bool(self.config["categories"].get("break_nudge", True)))

    def set_category(self, category: str, enabled: bool):
        cfg = dict(self.config)
        cats = dict(cfg["categories"])
        cats[category] = bool(enabled)
        cfg["categories"] = cats
        self.save_config(cfg)

    def reset_focus_timer(self):
        now_m = self.mono()
        self._focus_anchor = now_m
        self._last_tick_mono = now_m

    def in_dnd(self, now: datetime | None = None) -> bool:
        if not self.config.get("dnd_enabled"):
            return False
        dt = now or self.clock()
        cur = dt.hour * 60 + dt.minute
        sh, sm = _parse_hhmm(self.config["dnd_start"], DEFAULT_CONFIG["dnd_start"])
        eh, em = _parse_hhmm(self.config["dnd_end"], DEFAULT_CONFIG["dnd_end"])
        start = sh * 60 + sm
        end = eh * 60 + em
        if start == end:
            return False
        if start < end:
            return start <= cur < end
        return cur >= start or cur < end

    def _remember_event(self, key: str):
        # SQLite remains authoritative for earlier events, including after a restart.
        if len(self._seen_events) >= 512:
            self._seen_events.clear()
        self._seen_events.add(key)

    def _has_event(self, event_id: str) -> bool:
        key = f"proactive:{event_id}"
        if key in self._seen_events:
            return True
        with closing(self.store.connect()) as db:
            row = db.execute(
                "SELECT 1 FROM companion_events WHERE event_id=?", (key,)
            ).fetchone()
        if row is not None:
            self._remember_event(key)
            return True
        return False

    def _record_event(self, event_id: str, day: str, category: str, stamp: float) -> bool:
        key = f"proactive:{event_id}"
        with closing(self.store.connect()) as db, db:
            cur = db.execute(
                "INSERT OR IGNORE INTO companion_events(event_id, day, category, stamp) VALUES(?,?,?,?)",
                (key, day, category, stamp),
            )
            self._remember_event(key)
            return cur.rowcount > 0

    def daily_lifestyle_count(self, now: datetime | None = None) -> int:
        day = (now or self.clock()).strftime("%Y-%m-%d")
        with closing(self.store.connect()) as db:
            row = db.execute(
                "SELECT COUNT(*) FROM companion_events WHERE day=? AND category='proactive_sent'",
                (day,),
            ).fetchone()
        return int(row[0]) if row else 0

    def can_send_lifestyle(self, *, now: datetime | None = None) -> bool:
        """Check whether a lifestyle reminder/banter is permitted under DND, daily cap, and min interval."""
        dt = now or self.clock()
        if self.in_dnd(dt):
            return False
        if self.daily_lifestyle_count(dt) >= int(self.config["daily_limit"]):
            return False
        min_gap = int(self.config["min_interval_min"]) * 60
        stamp = dt.timestamp()
        return not (self._last_lifestyle_at is not None and 0 <= stamp - self._last_lifestyle_at < min_gap)

    def record_lifestyle_sent(self, event_id: str, *, now: datetime | None = None) -> bool:
        """Record an automatically shown lifestyle event (such as idle banter) against daily cap & interval."""
        dt = now or self.clock()
        day = dt.strftime("%Y-%m-%d")
        stamp = dt.timestamp()
        if not self._record_event(event_id, day, "proactive_sent", stamp):
            return False
        self._last_lifestyle_at = stamp
        return True

    def trigger(
        self,
        category: str,
        event_id: str,
        role: str,
        *,
        context: dict | None = None,
        suppressed: bool = False,
        now: datetime | None = None,
    ) -> ProactiveMessage | None:
        """Evaluate and emit at most one proactive message per event_id."""
        if category in TASK_CHANNEL_CATEGORIES:
            # Waiting / failure remain on the dedicated task channel and are never suppressed here.
            return None
        if not self.config["categories"].get(category, True):
            return None
        dt = now or self.clock()
        day = dt.strftime("%Y-%m-%d")
        stamp = dt.timestamp()
        lifestyle = category in LIFESTYLE_CATEGORIES

        if self._has_event(event_id):
            return None

        if lifestyle and (suppressed or self.in_dnd(dt)):
            # Drop expired lifestyle reminders while silent (fullscreen/locked/sleep/DND); never replay later.
            self._record_event(event_id, day, "proactive_dropped", stamp)
            return None

        if lifestyle:
            if self.daily_lifestyle_count(dt) >= int(self.config["daily_limit"]):
                self._record_event(event_id, day, "proactive_capped", stamp)
                return None
            min_gap = int(self.config["min_interval_min"]) * 60
            if (
                category != "festival"
                and self._last_lifestyle_at is not None
                and 0 <= stamp - self._last_lifestyle_at < min_gap
            ):
                return None

        if not self._record_event(
            event_id, day, "proactive_sent" if lifestyle else f"proactive_{category}", stamp
        ):
            return None

        if lifestyle:
            self._last_lifestyle_at = stamp

        ctx = dict(context or {})
        text, action, kind, chime = _local_line(category, role, ctx)
        if category == "idle_care" and ctx.get("hourly_line"):
            text = ctx["hourly_line"]
        ai_prompt = ""
        if self.config.get("ai_lines_enabled"):
            ai_prompt = (
                f"请用你的角色口吻把下面这句桌面提醒润色成一句不超过 38 字的自然中文，不加引号和解释：{text}"
            )
        return ProactiveMessage(
            category=category,
            event_id=event_id,
            role=_norm_role(role),
            text=text,
            action=action,
            kind=kind,
            chime=chime,
            ai_prompt=ai_prompt,
        )

    def check_periodic(
        self,
        role: str,
        *,
        active_work: bool = False,
        occupied: bool = False,
        suppressed: bool = False,
        energy: DailyEnergy | None = None,
        off_peak: bool | None = None,
        countdown: str = "",
        idle_seconds: float = 0.0,
        now: datetime | None = None,
    ) -> ProactiveMessage | None:
        """Periodic check driven by existing Behavior timer; handles sleep gaps safely."""
        dt = now or self.clock()
        now_m = self.mono()
        # Detect sleep/suspend gap (> 60s jump) and reset focus timer instead of firing stale nudges.
        if now_m - self._last_tick_mono > 60.0:
            self._focus_anchor = now_m
            suppressed = True
        self._last_tick_mono = now_m

        if suppressed:
            self._focus_anchor = now_m
            if off_peak is not None:
                self._last_off_peak = off_peak
        if occupied and not suppressed:
            return None
        day = dt.strftime("%Y-%m-%d")
        r = _norm_role(role)

        # 1. Festival / birthday egg (once per day).
        md = dt.strftime("%m-%d")
        bday = self.config.get("birthday", "")
        if bday and bday == md:
            msg = self.trigger(
                "festival",
                f"festival:{day}:birthday",
                r,
                context={"title": "生日快乐", "is_birthday": True},
                suppressed=suppressed,
                now=dt,
            )
            if msg:
                return msg
        elif md in FESTIVALS:
            fkey, ftitle = FESTIVALS[md]
            msg = self.trigger(
                "festival",
                f"festival:{day}:{fkey}",
                r,
                context={"title": ftitle, "is_birthday": False},
                suppressed=suppressed,
                now=dt,
            )
            if msg:
                return msg

        # 2. DeepSeek off-peak discount window transition (peak -> off-peak).
        if off_peak is not None:
            entered_off_peak = self._last_off_peak is False and off_peak is True
            self._last_off_peak = off_peak
            if entered_off_peak:
                msg = self.trigger(
                    "discount",
                    f"discount:{day}:{dt.hour:02d}",
                    r,
                    context={"countdown": countdown},
                    suppressed=suppressed,
                    now=dt,
                )
                if msg:
                    return msg

        # 3. Continuous 60-minute work break nudge.
        if now_m - self._focus_anchor >= 3600:
            self._focus_anchor = now_m
            slot = int(dt.timestamp() // 3600)
            msg = self.trigger(
                "break_nudge",
                f"break:{day}:{slot}",
                r,
                context={"energy": energy},
                suppressed=suppressed,
                now=dt,
            )
            if msg:
                return msg

        # 4. Late-night gentle rest nudge (23:00–04:59 when active).
        if active_work and (dt.hour >= 23 or dt.hour < 5):
            msg = self.trigger(
                "late_night",
                f"late_night:{day}",
                r,
                context={"hour": dt.hour},
                suppressed=suppressed,
                now=dt,
            )
            if msg:
                return msg

        # 5. Long idle care (after 45 min without interaction).
        if not active_work and idle_seconds >= 2700:
            msg = self.trigger(
                "idle_care",
                f"idle_care:{day}:{dt.hour:02d}",
                r,
                context={"energy": energy},
                suppressed=suppressed,
                now=dt,
            )
            if msg:
                return msg

        return None

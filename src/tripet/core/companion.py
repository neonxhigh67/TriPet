"""DeepSeek off-peak pricing windows and daily companion energy/focus stats."""

import math
import random
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone

CST = timezone(timedelta(hours=8))

# DeepSeek official peak hours (Beijing time, Mon-Fri; weekends & CN holidays are off-peak 50% off).
PEAK_WINDOWS = ((time(9, 0), time(12, 0)), (time(14, 0), time(18, 0)))

# State Council holiday schedules (MMDD inclusive). Weekend workdays stay off-peak.
# https://www.beijing.gov.cn/cs/gncs/zcwj/202603/t20260327_4568275.html
# https://chinajob.mohrss.gov.cn/h5/c/2026-11-09/635850.shtml
HOLIDAYS = {
    2026: ((101, 103), (215, 223), (404, 406), (501, 505), (619, 621), (925, 927), (1001, 1007)),
    2027: ((101, 103), (205, 213), (403, 405), (501, 505), (609, 609), (915, 915), (1001, 1007)),
}


def off_day(day):
    md = day.month * 100 + day.day
    return day.weekday() >= 5 or any(start <= md <= end for start, end in HOLIDAYS.get(day.year, ()))


DISCOUNT_TOOLTIP = (
    "DeepSeek 官方峰谷计费（北京时间）：\n"
    "• 空闲 5 折：工作日 18:00–09:00、12:00–14:00 及周末/法定节假日全天\n"
    "• 高峰标准价：工作日 09:00–12:00、14:00–18:00\n"
    "2026–2027 年按公布的放假安排估算，其他年份仅判断周末。以官方账单为准。"
)


@dataclass(frozen=True)
class DiscountStatus:
    off_peak: bool
    badge: str
    summary: str
    countdown: str
    seconds_left: int
    tooltip: str = DISCOUNT_TOOLTIP


def format_span(seconds):
    total = max(0, int(seconds))
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    mins = max(1, (rem + 59) // 60) if total < 3600 else rem // 60
    if days:
        return f"{days} 天 {hours} 小时" if hours else f"{days} 天"
    if hours:
        return f"{hours} 小时 {mins} 分" if mins else f"{hours} 小时"
    return f"{mins} 分钟"


def deepseek_discount(now=None):
    """Return current DeepSeek off-peak (50% off) vs peak status and countdown to next switch."""
    if now is None:
        dt = datetime.now(CST)
    elif now.tzinfo is None:
        dt = now.replace(tzinfo=CST)
    else:
        dt = now.astimezone(CST)

    tod = dt.time()

    def next_weekday_9am(base_date):
        d = base_date + timedelta(days=1)
        while off_day(d):
            d += timedelta(days=1)
        return datetime.combine(d, time(9, 0), tzinfo=CST)

    if off_day(dt.date()):
        nxt = next_weekday_9am(dt.date())
        off_peak = True
    elif PEAK_WINDOWS[0][0] <= tod < PEAK_WINDOWS[0][1]:
        nxt = datetime.combine(dt.date(), PEAK_WINDOWS[0][1], tzinfo=CST)
        off_peak = False
    elif PEAK_WINDOWS[1][0] <= tod < PEAK_WINDOWS[1][1]:
        nxt = datetime.combine(dt.date(), PEAK_WINDOWS[1][1], tzinfo=CST)
        off_peak = False
    elif tod < PEAK_WINDOWS[0][0]:
        nxt = datetime.combine(dt.date(), PEAK_WINDOWS[0][0], tzinfo=CST)
        off_peak = True
    elif tod < PEAK_WINDOWS[1][0]:
        nxt = datetime.combine(dt.date(), PEAK_WINDOWS[1][0], tzinfo=CST)
        off_peak = True
    else:
        nxt = next_weekday_9am(dt.date())
        off_peak = True

    left = max(0, int((nxt - dt).total_seconds()))
    span = format_span(left)
    hm = nxt.strftime("%H:%M")
    if nxt.date() == dt.date():
        when = f"今日 {hm}"
    elif nxt.date() == dt.date() + timedelta(days=1):
        when = f"明日 {hm}"
    else:
        wd = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")[nxt.weekday()]
        when = f"{nxt.month}月{nxt.day}日 {hm}（{wd}）"
    if off_peak:
        tip = f"将于 {when} 切换为高峰标准时段\n{DISCOUNT_TOOLTIP}"
        return DiscountStatus(
            off_peak=True,
            badge="☾ 空闲 5 折",
            summary="空闲优惠时段 · 5 折",
            countdown=f"距高峰 {span}",
            seconds_left=left,
            tooltip=tip,
        )
    tip = f"将于 {when} 切换为空闲 5 折时段\n{DISCOUNT_TOOLTIP}"
    return DiscountStatus(
        off_peak=False,
        badge="☀ 高峰时段",
        summary="高峰标准时段",
        countdown=f"距 5 折 {span}",
        seconds_left=left,
        tooltip=tip,
    )


@dataclass(frozen=True)
class DailyEnergy:
    tokens: int = 0
    codex_tokens: int = 0
    agy_tokens: int = 0
    turns: int = 0
    sessions: int = 0
    focus_minutes: int = 0
    energy: int = 15
    tier: str = "充电预热"

    @property
    def focus_text(self):
        if self.focus_minutes <= 0:
            return "刚开工"
        h, m = divmod(self.focus_minutes, 60)
        if h:
            return f"{h} 小时 {m} 分" if m else f"{h} 小时"
        return f"{m} 分钟"


def short_tokens(value):
    for limit, unit in ((10**9, "B"), (10**6, "M"), (10**3, "K")):
        if value >= limit:
            return f"{value / limit:.2f}".rstrip("0").rstrip(".") + unit
    return str(value)


def estimate_focus_minutes(stamps, max_gap=600, min_block=120):
    """Cluster sorted event timestamps into active focus minutes."""
    if not stamps:
        return 0
    ordered = sorted(stamps)
    total_sec = 0.0
    block_start = ordered[0]
    block_end = ordered[0]
    for ts in ordered[1:]:
        if ts - block_end <= max_gap:
            block_end = ts
        else:
            total_sec += max(min_block, block_end - block_start)
            block_start = block_end = ts
    total_sec += max(min_block, block_end - block_start)
    return max(1, round(total_sec / 60))


def compute_energy(tokens, codex_tokens, agy_tokens, turns, sessions, focus_minutes):
    if tokens <= 0 and turns <= 0:
        return DailyEnergy()
    tok_score = min(45, int(15 * math.log10(1 + tokens / 100_000)))
    focus_score = min(20, focus_minutes // 5)
    turn_score = min(15, turns // 2)
    energy = max(20, min(100, 20 + tok_score + focus_score + turn_score))
    if energy >= 85:
        tier = "星光满格 ✦"
    elif energy >= 60:
        tier = "火力全开"
    elif energy >= 35:
        tier = "元气在线"
    else:
        tier = "热身充能"
    return DailyEnergy(
        tokens=tokens,
        codex_tokens=codex_tokens,
        agy_tokens=agy_tokens,
        turns=turns,
        sessions=sessions,
        focus_minutes=focus_minutes,
        energy=energy,
        tier=tier,
    )


def companion_line(pet_name, stats, *, kind="touch"):
    """Generate a data-aware line tailored to the active pet."""
    tok = short_tokens(stats.tokens)
    focus = stats.focus_text
    if kind == "break":
        templates = {
            "Gemini": f"已经连续专注啦！今天一起闪耀了 {tok} Token，主人快喝口水伸个懒腰~",
            "GPT": f"本龙提醒你：今日已消耗 {tok} Token，专注 {focus}，该起身活动一下了！",
            "DeepSeek": f"咕噜~ 今天游过 {tok} Token 啦，主人先歇五分钟喝杯水吧！",
        }
        return templates.get(pet_name, f"今天已经累计 {tok} Token（专注 {focus}），记得喝水休息一下！")

    if stats.tokens <= 0:
        return None

    pool = {
        "Gemini": (
            f"今天一起闪耀了 {tok} Token 啦，主人记得喝水！",
            f"已经专注 {focus} 了，今日累计 {tok} Token，继续冲呀！",
            f"陪你跑了 {stats.turns} 轮灵感对话，超棒的！",
        ),
        "GPT": (
            f"哼，今天已经吞下 {tok} Token 了，本龙准你歇一会。",
            f"专注 {focus}，今天进度不错嘛。",
            f"今日 {stats.sessions} 个会话都在我守护下，活动下肩颈吧。",
        ),
        "DeepSeek": (
            f"今天已经游过 {tok} Token 啦，来杯海盐奶茶补补水吧~",
            f"专注 {focus} 辛苦啦，摸鱼五分钟也可以哦。",
            f"数了数，今天跑了 {stats.turns} 轮任务呢，主人超厉害！",
        ),
    }
    choices = pool.get(
        pet_name,
        (
            f"今天累计 {tok} Token，元气值 {stats.energy}/100！",
            f"今日专注 {focus}，完成了 {stats.turns} 轮协作。",
        ),
    )
    return random.choice(choices)

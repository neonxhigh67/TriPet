"""Pet-to-pet relationship system using local templates only (never reads private chats or memories)."""

from __future__ import annotations

import random
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime

from tripet.pet.local_packs import LEGACY_NAMES

RELATION_TIERS = (
    (0, 1, "初遇"),
    (40, 2, "搭档"),
    (100, 3, "默契"),
    (220, 4, "挚友"),
    (400, 5, "最佳拍档"),
)

DEFAULT_RELATIONS_CONFIG = {
    "enabled": True,
    "greet": True,
    "celebrate": True,
    "banter": True,
}

INTERACTION_LABELS = {
    "greet": "同屏打招呼",
    "celebrate": "协作完成庆祝",
    "banter": "空闲简短对话",
}


def _norm_role(role: str) -> str:
    clean = (role or "").strip() or "GPT"
    return LEGACY_NAMES.get(clean, clean)


def pair_roles(a: str, b: str) -> tuple[str, str, str]:
    ra, rb = _norm_role(a), _norm_role(b)
    if ra == rb:
        raise ValueError("角色关系需要两个不同角色")
    first, second = sorted((ra, rb))
    return f"{first}|{second}", first, second


def relation_tier(score: int) -> tuple[int, str]:
    level, title = 1, "初遇"
    for threshold, lv, name in RELATION_TIERS:
        if score >= threshold:
            level, title = lv, name
    return level, title


def normalize_relations_config(raw) -> dict:
    data = raw if isinstance(raw, dict) else {}
    return {
        "enabled": bool(data.get("enabled", True)),
        "greet": bool(data.get("greet", True)),
        "celebrate": bool(data.get("celebrate", True)),
        "banter": bool(data.get("banter", True)),
    }


@dataclass(frozen=True)
class RelationState:
    pair_key: str
    role_a: str
    role_b: str
    affinity: int
    level: int
    title: str
    coop_count: int
    chat_count: int


@dataclass(frozen=True)
class PetInteraction:
    kind: str  # "greet" | "celebrate" | "banter"
    speaker: str
    partner: str
    speaker_line: str
    partner_line: str


_GREET_LINES: dict[tuple[str, str], tuple[tuple[str, str], ...]] = {
    ("DeepSeek", "GPT"): (
        ("咕噜~ GPT 前辈也在忙呀，我来帮忙守着另一边！", "哼，动作利索点，别趁机摸鱼。"),
        ("带来两杯海盐奶茶，一起开工吧！", "才不是想喝呢……放桌角吧，谢了。"),
    ),
    ("DeepSeek", "Gemini"): (
        ("咕噜~ 星光好亮呀，Gemini 今天也很有活力呢！", "一起闪耀吧！小鲸鱼也来舞台旁边加油~"),
        ("刚整理好清单，陪你一起看管桌面哦。", "超棒的！送你一颗小星星~"),
    ),
    ("GPT", "Gemini"): (
        ("哼，别光顾着闪耀，记得盯紧任务进度。", "安啦安啦，交给我和双子星一起护航！"),
        ("有新任务的话我来稳住节奏，你负责打气。", "收到！最强搭档上线啦~"),
    ),
}

_CELEBRATE_LINES: dict[tuple[str, str], tuple[tuple[str, str], ...]] = {
    ("DeepSeek", "GPT"): (
        ("咕噜~ 这一轮协作顺利收工啦！", "干得不错，这下可以稍微松口气了。"),
        ("配合超默契呢，奖励自己休息两分钟~", "哼，确实还算靠谱。"),
    ),
    ("DeepSeek", "Gemini"): (
        ("太棒啦，大家一起完成了任务！", "耶！今天也是星光满满的一天~"),
        ("咕噜~ 击掌庆祝一下吧！", "啪！双倍元气达成~"),
    ),
    ("GPT", "Gemini"): (
        ("任务顺利交付，这次配合满分。", "耶~ 一起闪耀就是效率加倍！"),
        ("收尾很干净，下一轮继续保持。", "没问题，随时待命！"),
    ),
}

_BANTER_LINES: dict[tuple[str, str], tuple[tuple[str, str], ...]] = {
    ("DeepSeek", "GPT"): (
        ("咕噜~ GPT，要不要一起偷偷摸三分钟鱼？", "哼，本龙才不摸鱼……不过先歇一会也行。"),
        ("今天的桌面风平浪静，真舒服呀。", "别大意，随时可能有新任务进来。"),
    ),
    ("DeepSeek", "Gemini"): (
        ("Gemini，刚才那首歌好好听呀~", "嘿嘿，等会儿空了我再给你唱一段！"),
        ("海盐奶茶配小星星，绝配呢。", "那下次演唱会请你当头排观众~"),
    ),
    ("GPT", "Gemini"): (
        ("你的发饰又在发光了，晃眼睛。", "这叫双子星特效啦，酷不酷~"),
        ("桌面左边归我巡逻，右边交给你。", "没问题，包在我身上！"),
    ),
}


def _pick_lines(kind: str, speaker: str, partner: str) -> tuple[str, str]:
    ra, rb = _norm_role(speaker), _norm_role(partner)
    first, second = sorted((ra, rb))
    table = {"greet": _GREET_LINES, "celebrate": _CELEBRATE_LINES, "banter": _BANTER_LINES}[kind]
    options = table.get((first, second))
    if options:
        line_first, line_second = random.choice(options)
        return (line_first, line_second) if ra == first else (line_second, line_first)
    if kind == "greet":
        return (f"嗨 {rb}，一起守着桌面吧！", f"收到 {ra}，随时配合你！")
    if kind == "celebrate":
        return ("太好了，这一轮协作顺利完成！", "配合默契，继续加油！")
    return (f"{rb}，现在挺安静的呢。", f"嗯，一起等下一轮任务吧，{ra}。")


class RelationSystem:
    """Tracks pet-to-pet affinity independently from user-pet affection, with local templates only."""

    def __init__(self, store, *, clock=datetime.now):
        self.store = store
        self.clock = clock
        self.config = normalize_relations_config(store.get("relations_config"))
        self._ensure_schema()

    def _ensure_schema(self):
        with closing(self.store.connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS pet_relations(
                    pair_key TEXT PRIMARY KEY,
                    role_a TEXT NOT NULL,
                    role_b TEXT NOT NULL,
                    affinity INTEGER NOT NULL DEFAULT 20,
                    coop_count INTEGER NOT NULL DEFAULT 0,
                    chat_count INTEGER NOT NULL DEFAULT 0,
                    last_event TEXT NOT NULL DEFAULT '',
                    updated REAL NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS companion_events(
                    event_id TEXT PRIMARY KEY,
                    day TEXT NOT NULL,
                    category TEXT NOT NULL,
                    stamp REAL NOT NULL
                );
            """)

    def save_config(self, cfg: dict):
        self.config = normalize_relations_config(cfg)
        self.store.set("relations_config", self.config)

    def set_option(self, key: str, value: bool):
        if key not in DEFAULT_RELATIONS_CONFIG:
            return
        cfg = dict(self.config)
        cfg[key] = bool(value)
        self.save_config(cfg)

    def state(self, role_a: str, role_b: str) -> RelationState:
        key, fa, fb = pair_roles(role_a, role_b)
        with closing(self.store.connect()) as db:
            row = db.execute(
                "SELECT affinity, coop_count, chat_count FROM pet_relations WHERE pair_key=?",
                (key,),
            ).fetchone()
        affinity = int(row[0]) if row else 20
        coop = int(row[1]) if row else 0
        chats = int(row[2]) if row else 0
        lv, title = relation_tier(affinity)
        return RelationState(
            pair_key=key,
            role_a=fa,
            role_b=fb,
            affinity=affinity,
            level=lv,
            title=title,
            coop_count=coop,
            chat_count=chats,
        )

    def all_states(self, roles: tuple[str, ...] = ("GPT", "Gemini", "DeepSeek")) -> list[RelationState]:
        result = []
        unique = list(dict.fromkeys(_norm_role(r) for r in roles))
        for i, a in enumerate(unique):
            for b in unique[i + 1 :]:
                result.append(self.state(a, b))
        return result

    def _bump(
        self,
        role_a: str,
        role_b: str,
        *,
        affinity_delta: int,
        coop_delta: int = 0,
        chat_delta: int = 0,
        event_id: str | None = None,
        label: str = "",
        now: datetime | None = None,
    ) -> bool:
        if not self.config.get("enabled", True):
            return False
        key, fa, fb = pair_roles(role_a, role_b)
        dt = now or self.clock()
        day = dt.strftime("%Y-%m-%d")
        stamp = dt.timestamp()
        with closing(self.store.connect()) as db, db:
            if event_id:
                cur = db.execute(
                    "INSERT OR IGNORE INTO companion_events(event_id, day, category, stamp) VALUES(?,?,?,?)",
                    (f"rel:{event_id}", day, "relation", stamp),
                )
                if cur.rowcount == 0:
                    return False
            row = db.execute(
                "SELECT affinity, coop_count, chat_count FROM pet_relations WHERE pair_key=?",
                (key,),
            ).fetchone()
            aff = int(row[0]) if row else 20
            coop = int(row[1]) if row else 0
            chats = int(row[2]) if row else 0
            aff = max(0, min(1000, aff + affinity_delta))
            coop += coop_delta
            chats += chat_delta
            db.execute(
                """INSERT INTO pet_relations(pair_key, role_a, role_b, affinity, coop_count, chat_count, last_event, updated)
                   VALUES(?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(pair_key) DO UPDATE SET
                       affinity=excluded.affinity,
                       coop_count=excluded.coop_count,
                       chat_count=excluded.chat_count,
                       last_event=excluded.last_event,
                       updated=excluded.updated""",
                (key, fa, fb, aff, coop, chats, label, stamp),
            )
        return True

    def record_cowork(
        self, role_a: str, role_b: str, event_id: str, *, now: datetime | None = None
    ) -> bool:
        """Record two pets working together concurrently (deduplicated by event_id)."""
        return self._bump(
            role_a,
            role_b,
            affinity_delta=2,
            coop_delta=1,
            event_id=f"cowork:{event_id}",
            label="cowork",
            now=now,
        )

    def interact(
        self,
        kind: str,
        speaker: str,
        partner: str,
        *,
        event_id: str | None = None,
        now: datetime | None = None,
    ) -> PetInteraction | None:
        """Generate a local-template interaction between two pets without reading chats or memories."""
        if kind not in INTERACTION_LABELS:
            return None
        if not self.config.get("enabled", True) or not self.config.get(kind, True):
            return None
        ra, rb = _norm_role(speaker), _norm_role(partner)
        if ra == rb:
            return None
        delta = {"greet": (1, 0, 1), "celebrate": (3, 1, 1), "banter": (1, 0, 1)}[kind]
        applied = self._bump(
            ra,
            rb,
            affinity_delta=delta[0],
            coop_delta=delta[1],
            chat_delta=delta[2],
            event_id=f"{kind}:{event_id}" if event_id else None,
            label=kind,
            now=now,
        )
        if not applied:
            return None
        s_line, p_line = _pick_lines(kind, ra, rb)
        return PetInteraction(kind=kind, speaker=ra, partner=rb, speaker_line=s_line, partner_line=p_line)

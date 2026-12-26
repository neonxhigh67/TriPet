"""Controllable local memory system with per-role, per-project, and explicit shared scopes."""

from __future__ import annotations

import ntpath
import re
import time
from contextlib import closing
from dataclasses import dataclass
from uuid import uuid4

from tripet.pet.local_packs import LEGACY_NAMES

SCOPES = {
    "role": "角色独立",
    "project": "项目记忆",
    "shared": "共同记忆",
}

KINDS = {
    "nickname": "称呼",
    "preference": "偏好",
    "habit": "习惯",
    "progress": "项目进度",
    "experience": "聊天经历",
}

SOURCES = {
    "manual": "手动添加",
    "chat_confirmed": "对话确认",
    "chat_pending": "对话候选",
}

_NICKNAME_RE = re.compile(
    r"(?:以后|请|可以|平时)?(?:叫我|称呼我(?:为)?|喊我)\s*[「“\"']?([^\s，。！？,!?「」“”\"']{1,16})[」”\"']?"
)
_PREF_RE = re.compile(
    r"(?:记住|请记住|帮我记住|我喜欢|我习惯|以后回答请|以后请用|我的偏好是)\s*[：:]?\s*(.{2,80})"
)
_PROGRESS_RE = re.compile(r"(?:项目进度|当前进度|正在开发|目前在做|里程碑)\s*[：:]\s*(.{2,100})")


def normalize_role(role: str) -> str:
    clean = (role or "").strip()
    return LEGACY_NAMES.get(clean, clean)


def normalize_project(project: str) -> str:
    raw = (project or "").strip()
    if not raw:
        return ""
    # Never merge unrelated workspaces just because their last component matches.
    return ntpath.normcase(ntpath.normpath(raw))


@dataclass(frozen=True)
class MemoryItem:
    id: str
    scope: str  # "role" | "project" | "shared"
    role: str
    project: str
    kind: str  # "nickname" | "preference" | "habit" | "progress" | "experience"
    content: str
    source: str
    approved: bool
    created: float
    updated: float

    @property
    def scope_label(self) -> str:
        if self.scope == "shared":
            return "共同记忆 · 全部角色"
        if self.scope == "project":
            proj = self.project or "未指定项目"
            if self.role:
                return f"项目 · {proj} ({self.role})"
            return f"项目 · {proj}（待指定角色）"
        return f"角色 · {self.role or '当前角色'}"

    @property
    def kind_label(self) -> str:
        return KINDS.get(self.kind, self.kind)

    @property
    def source_label(self) -> str:
        return SOURCES.get(self.source, self.source)


@dataclass(frozen=True)
class MemoryCandidate:
    kind: str
    content: str
    suggested_scope: str  # "role" | "project"
    role: str
    project: str = ""


def extract_candidate(text: str, role: str, project: str = "") -> MemoryCandidate | None:
    """Extract at most one explicit cross-session memory candidate using local rules only."""
    clean = (text or "").strip()
    if not clean or len(clean) > 400:
        return None
    role_norm = normalize_role(role)
    proj_norm = normalize_project(project)

    if m := _NICKNAME_RE.search(clean):
        nick = m.group(1).strip("。，！？.,!? ")
        if nick and nick not in ("什么", "谁", "名字", "一下"):
            return MemoryCandidate(
                kind="nickname",
                content=f"用户希望被称为「{nick}」",
                suggested_scope="role",
                role=role_norm,
                project=proj_norm,
            )

    if m := _PROGRESS_RE.search(clean):
        body = m.group(1).strip().rstrip("。！？!? ")
        if len(body) >= 2:
            return MemoryCandidate(
                kind="progress",
                content=body[:140],
                suggested_scope="project" if proj_norm else "role",
                role=role_norm,
                project=proj_norm,
            )

    if m := _PREF_RE.search(clean):
        body = m.group(1).strip().rstrip("。！？!? ")
        if len(body) >= 2:
            kind = "habit" if "习惯" in m.group(0) else "preference"
            return MemoryCandidate(
                kind=kind,
                content=body[:140],
                suggested_scope="role",
                role=role_norm,
                project=proj_norm,
            )

    return None


class MemoryStore:
    """SQLite-backed controllable memory with explicit approval, strict scoping, and cache invalidation."""

    def __init__(self, store):
        self.store = store
        self._cache: dict[tuple[str, str], tuple[MemoryItem, ...]] = {}
        self.account = ""

    def change_account(self, account):
        self.account = account or ""
        self.invalidate_cache()

    @property
    def enabled(self) -> bool:
        return bool(self.store.get("memory_enabled", True))

    def set_enabled(self, flag: bool):
        self.store.set("memory_enabled", bool(flag))
        self.invalidate_cache()

    def invalidate_cache(self):
        self._cache.clear()

    @staticmethod
    def _row_to_item(row) -> MemoryItem:
        return MemoryItem(
            id=row[0],
            scope=row[1],
            role=row[2],
            project=row[3],
            kind=row[4],
            content=row[5],
            source=row[6],
            approved=bool(row[7]),
            created=float(row[8]),
            updated=float(row[9]),
        )

    def add(
        self,
        content: str,
        *,
        scope: str = "role",
        role: str = "",
        project: str = "",
        kind: str = "preference",
        source: str = "manual",
        approved: bool = True,
    ) -> MemoryItem:
        clean = (content or "").strip()[:300]
        if not clean:
            raise ValueError("记忆内容不能为空")
        if scope not in SCOPES:
            raise ValueError(f"无效的记忆范围: {scope}")
        if kind not in KINDS:
            kind = "preference"
        role_norm = "" if scope == "shared" else normalize_role(role)
        proj_norm = normalize_project(project) if scope == "project" else ""
        if scope != "shared" and not role_norm:
            raise ValueError("请指定适用角色")
        if scope == "project" and not proj_norm:
            raise ValueError("项目记忆必须指定项目名称")
        now = time.time()
        mid = uuid4().hex[:12]
        with closing(self.store.connect()) as db, db:
            # Avoid exact duplicates within the same scope/role/project.
            existing = db.execute(
                """SELECT id FROM memories
                   WHERE account=? AND scope=? AND role=? AND project=? AND content=?""",
                (self.account, scope, role_norm, proj_norm, clean),
            ).fetchone()
            if existing:
                mid = existing[0]
                db.execute(
                    """UPDATE memories
                       SET kind=?, source=?, approved=?, updated=?
                       WHERE id=? AND account=?""",
                    (kind, source, int(bool(approved)), now, mid, self.account),
                )
            else:
                db.execute(
                    """INSERT INTO memories(
                           id, scope, role, project, kind, content, source, approved, created, updated, account
                       ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        mid,
                        scope,
                        role_norm,
                        proj_norm,
                        kind,
                        clean,
                        source,
                        int(bool(approved)),
                        now,
                        now,
                        self.account,
                    ),
                )
            row = db.execute(
                """SELECT id, scope, role, project, kind, content, source, approved, created, updated
                   FROM memories WHERE id=? AND account=?""",
                (mid, self.account),
            ).fetchone()
        self.invalidate_cache()
        return self._row_to_item(row)

    def update(
        self,
        memory_id: str,
        *,
        content: str | None = None,
        scope: str | None = None,
        role: str | None = None,
        project: str | None = None,
        kind: str | None = None,
        approved: bool | None = None,
        source: str | None = None,
    ) -> MemoryItem | None:
        item = self.get(memory_id)
        if item is None:
            return None
        new_scope = scope if scope is not None else item.scope
        if new_scope not in SCOPES:
            raise ValueError(f"无效的记忆范围: {new_scope}")
        new_content = (content if content is not None else item.content).strip()[:300]
        if not new_content:
            raise ValueError("记忆内容不能为空")
        new_role = (
            "" if new_scope == "shared" else normalize_role(role if role is not None else item.role)
        )
        new_proj = (
            normalize_project(project if project is not None else item.project)
            if new_scope == "project"
            else ""
        )
        if new_scope != "shared" and not new_role:
            raise ValueError("请指定适用角色")
        if new_scope == "project" and not new_proj:
            raise ValueError("项目记忆必须指定项目名称")
        new_kind = kind if (kind is not None and kind in KINDS) else item.kind
        new_approved = item.approved if approved is None else bool(approved)
        new_source = source if source is not None else item.source
        now = time.time()
        with closing(self.store.connect()) as db, db:
            db.execute(
                """UPDATE memories
                   SET scope=?, role=?, project=?, kind=?, content=?, source=?, approved=?, updated=?
                   WHERE id=? AND account=?""",
                (
                    new_scope,
                    new_role,
                    new_proj,
                    new_kind,
                    new_content,
                    new_source,
                    int(new_approved),
                    now,
                    memory_id,
                    self.account,
                ),
            )
            row = db.execute(
                """SELECT id, scope, role, project, kind, content, source, approved, created, updated
                   FROM memories WHERE id=? AND account=?""",
                (memory_id, self.account),
            ).fetchone()
        self.invalidate_cache()
        return self._row_to_item(row) if row else None

    def approve(
        self,
        memory_id: str,
        *,
        scope: str | None = None,
        role: str | None = None,
        project: str | None = None,
    ) -> MemoryItem | None:
        return self.update(
            memory_id,
            scope=scope,
            role=role,
            project=project,
            approved=True,
            source="chat_confirmed",
        )

    def delete(self, memory_id: str) -> bool:
        with closing(self.store.connect()) as db, db:
            cur = db.execute("DELETE FROM memories WHERE id=? AND account=?", (memory_id, self.account))
        self.invalidate_cache()
        return cur.rowcount > 0

    def clear(self, *, scope: str | None = None, role: str | None = None):
        clauses = ["account=?"]
        params = [self.account]
        if scope:
            clauses.append("scope=?")
            params.append(scope)
        if role:
            clauses.append("role=?")
            params.append(normalize_role(role))
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with closing(self.store.connect()) as db, db:
            db.execute("DELETE FROM memories" + where, params)
        self.invalidate_cache()

    def get(self, memory_id: str) -> MemoryItem | None:
        with closing(self.store.connect()) as db:
            row = db.execute(
                """SELECT id, scope, role, project, kind, content, source, approved, created, updated
                   FROM memories WHERE id=? AND account=?""",
                (memory_id, self.account),
            ).fetchone()
        return self._row_to_item(row) if row else None

    def list_items(
        self,
        *,
        scope: str | None = None,
        role: str | None = None,
        project: str | None = None,
        approved: bool | None = None,
    ) -> list[MemoryItem]:
        clauses = ["account=?"]
        params = [self.account]
        if scope:
            clauses.append("scope=?")
            params.append(scope)
        if role is not None:
            clauses.append("role=?")
            params.append(normalize_role(role))
        if project is not None:
            clauses.append("project=?")
            params.append(normalize_project(project))
        if approved is not None:
            clauses.append("approved=?")
            params.append(int(bool(approved)))
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with closing(self.store.connect()) as db:
            rows = db.execute(
                """SELECT id, scope, role, project, kind, content, source, approved, created, updated
                   FROM memories"""
                + where
                + " ORDER BY approved ASC, updated DESC",
                params,
            ).fetchall()
        return [self._row_to_item(r) for r in rows]

    def select_for_prompt(self, role: str, project: str = "") -> tuple[MemoryItem, ...]:
        """Return strictly scoped, user-approved memories visible to (role, project)."""
        if not self.enabled:
            self._cache.clear()
            return ()
        role_norm = normalize_role(role)
        proj_norm = normalize_project(project)
        key = (role_norm, proj_norm)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        with closing(self.store.connect()) as db:
            if proj_norm:
                rows = db.execute(
                    """SELECT id, scope, role, project, kind, content, source, approved, created, updated
                       FROM memories
                       WHERE account=? AND approved=1 AND (
                           scope='shared'
                           OR (scope='role' AND role=?)
                           OR (scope='project' AND project=? AND role=? AND role<>'')
                       )
                       ORDER BY CASE scope WHEN 'shared' THEN 0 WHEN 'role' THEN 1 ELSE 2 END,
                                updated DESC
                       LIMIT 24""",
                    (self.account, role_norm, proj_norm, role_norm),
                ).fetchall()
            else:
                rows = db.execute(
                    """SELECT id, scope, role, project, kind, content, source, approved, created, updated
                       FROM memories
                       WHERE account=? AND approved=1 AND (
                           scope='shared'
                           OR (scope='role' AND role=?)
                       )
                       ORDER BY CASE scope WHEN 'shared' THEN 0 ELSE 1 END,
                                updated DESC
                       LIMIT 24""",
                    (
                        self.account,
                        role_norm,
                    ),
                ).fetchall()
        items = tuple(self._row_to_item(r) for r in rows)
        self._cache[key] = items
        return items

    def build_prompt_context(self, role: str, project: str = "", max_chars: int = 800) -> str:
        """Render approved, scoped memory items into a bounded system-prompt block."""
        items = self.select_for_prompt(role, project)
        if not items:
            return ""
        lines = []
        used = 0
        for item in items:
            tag = (
                "共同"
                if item.scope == "shared"
                else ("当前项目" if item.scope == "project" else item.kind_label)
            )
            line = f"- [{tag}] {item.content}"
            if used + len(line) + 1 > max_chars:
                break
            lines.append(line)
            used += len(line) + 1
        if not lines:
            return ""
        return "已确认的本地记忆（仅在本角色授权范围内使用）：\n" + "\n".join(lines)

    def propose_from_message(self, text: str, role: str, project: str = "") -> MemoryCandidate | None:
        """Return a candidate only when memory is enabled and not already stored."""
        if not self.enabled:
            return None
        cand = extract_candidate(text, role, project)
        if cand is None:
            return None
        existing = self.select_for_prompt(cand.role, cand.project)
        if any(item.content == cand.content for item in existing):
            return None
        return cand

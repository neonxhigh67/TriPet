import json
import sqlite3
import time
from contextlib import closing
from threading import Event
from uuid import uuid4

import httpx
import pywintypes
import win32crypt
from PySide6.QtCore import QObject, Signal, Slot

from tripet.pet.local_packs import LEGACY_NAMES
from tripet.providers.chat import (
    ChatError,
    DeepSeekChat,
    OpenAICompatibleChat,
    request_messages,
    resolve_model,
)
from tripet.system import credentials

from .memory import MemoryCandidate, normalize_project


class Conversations(QObject):
    changed = Signal()
    piece = Signal(str, str)
    activity = Signal(str)
    draft_changed = Signal(str)

    def __init__(self, controller):
        super().__init__(controller)
        self.controller = controller
        self.store = controller.store
        self.role = ""
        self.tid = ""
        self.history = []
        self.question = ""
        self.reply = ""
        self.error = ""
        self.ticket = ""
        self.replying_role = ""
        self._regenerating_base: list[dict] | None = None
        self.scope = controller.usage.account
        self.persist = bool(self.store.get("privacy/chat", True))
        self._drafts_by_scope = {}
        self.drafts = self._drafts_by_scope.setdefault(self.scope, {})
        self.active_project: str = ""
        self.pending_candidate: MemoryCandidate | None = None
        self.stop_event = Event()
        self.provider = DeepSeekChat
        self.active_provider = "deepseek"
        self.piece.connect(self.append)
        with closing(self.store.connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS dialogue(
                id TEXT PRIMARY KEY,role TEXT,stamp REAL,body BLOB)""")
            for old, new in LEGACY_NAMES.items():
                db.execute("UPDATE dialogue SET role=? WHERE role=?", (new, old))
                db.execute(
                    "INSERT OR IGNORE INTO kv(k,v) SELECT ?,v FROM kv WHERE k=?",
                    ("personality/" + new, "personality/" + old),
                )

    @property
    def owner(self):
        # Keep legacy role-only rows separate until the user explicitly imports one.
        return self.role + "/" + (self.scope or "local")

    def change_scope(self, scope):
        if scope == self.scope:
            return
        if self.ticket:
            self.stop()
        self.scope = scope
        self.drafts = self._drafts_by_scope.setdefault(scope, {})
        self.select(self.role)

    def old_threads(self):
        with closing(self.store.connect()) as db:
            return db.execute(
                "SELECT id,role,stamp FROM dialogue WHERE role IN ('GPT','Gemini','DeepSeek') ORDER BY stamp DESC"
            ).fetchall()

    def old_messages(self, tid):
        with closing(self.store.connect()) as db:
            row = db.execute(
                "SELECT body FROM dialogue WHERE id=? AND role IN ('GPT','Gemini','DeepSeek')", (tid,)
            ).fetchone()
        if not row:
            return []
        return json.loads(win32crypt.CryptUnprotectData(row[0], None, None, None, 1)[1])

    def adopt_thread(self, tid, role):
        if self.ticket or role not in ("GPT", "Gemini", "DeepSeek"):
            return False
        with closing(self.store.connect()) as db, db:
            changed = db.execute(
                "UPDATE dialogue SET role=? WHERE id=? AND role=?",
                (role + "/" + (self.scope or "local"), tid, role),
            ).rowcount
        return bool(changed)

    def current_project(self) -> str:
        if self.active_project:
            return normalize_project(self.active_project)
        focus = getattr(self.controller, "focus", None)
        primary = focus.primary if focus else None
        if primary and primary.platform == "Codex" and primary.sid:
            for task in getattr(self.controller, "tasks", ()):
                if task.sid == primary.sid and task.cwd:
                    return normalize_project(task.cwd)
        return ""

    def draft(self) -> str:
        return self.drafts.get((self.role, self.tid), "")

    def set_draft(self, text: str):
        key = (self.role, self.tid)
        if self.drafts.get(key, "") != text:
            self.drafts[key] = text
            self.draft_changed.emit(text)

    def threads(self):
        if not self.persist:
            return []
        with closing(self.store.connect()) as db:
            return db.execute(
                "SELECT id,stamp FROM dialogue WHERE role=? ORDER BY stamp DESC", (self.owner,)
            ).fetchall()

    def search_history(self, owner, text):
        """Decrypt only the requested partition, one row at a time, off the UI thread."""
        query = text.casefold().strip()
        if not query:
            return []
        matches = []
        with closing(self.store.connect()) as db:
            for tid, stamp, blob in db.execute(
                "SELECT id, stamp, body FROM dialogue WHERE role=? ORDER BY stamp DESC", (owner,)
            ):
                try:
                    history = json.loads(win32crypt.CryptUnprotectData(blob, None, None, None, 1)[1])
                    for index, msg in enumerate(history):
                        content = msg["content"]
                        offset = content.casefold().find(query)
                        if offset >= 0:
                            matches.append((tid, stamp, index, content[max(0, offset-14):offset+45]))
                            if len(matches) == 80:
                                return matches
                except (pywintypes.error, ValueError, TypeError, KeyError, AttributeError):
                    continue
        return matches

    def delete_message(self, index):
        if self.ticket or not 0 <= index < len(self.history):
            return False
        old = self.history
        old_tid = self.tid
        self.history = old[:index] + old[index + 1 :]
        try:
            if self.tid:
                if self.history:
                    self.save()
                else:
                    with closing(self.store.connect()) as db, db:
                        db.execute("DELETE FROM dialogue WHERE id=? AND role=?", (self.tid, self.owner))
                    self.drafts.pop((self.role, self.tid), None)
                    self.tid = ""
        except (pywintypes.error, sqlite3.Error):
            self.history = old
            self.tid = old_tid
            self.error = "删除未保存，请重试"
            self.changed.emit()
            return False
        self.pending_candidate = None
        self.changed.emit()
        return True

    def select(self, role, tid=None):
        if self.ticket:
            return
        self.role = LEGACY_NAMES.get(role, role)
        self.history = []
        self.reply = self.question = self.error = ""
        self.pending_candidate = None
        if tid is None:
            threads = self.threads()
            tid = threads[0][0] if threads else ""
        self.tid = tid if self.persist else ""
        if self.tid:
            with closing(self.store.connect()) as db:
                record = db.execute(
                    "SELECT body FROM dialogue WHERE id=? AND role=?", (tid, self.owner)
                ).fetchone()
            if record is None:
                # A stale or foreign ID must never become the key for a new conversation.
                self.tid = ""
                self.error = "该角色下找不到此对话，已切换到新对话"
            else:
                try:
                    self.history = json.loads(
                        win32crypt.CryptUnprotectData(record[0], None, None, None, 1)[1]
                    )
                except (pywintypes.error, ValueError):
                    self.tid = ""
                    self.error = "无法解密此对话，请使用原 Windows 用户"
        self.draft_changed.emit(self.draft())
        self.changed.emit()

    def delete(self):
        if self.ticket:
            return
        self.drafts.pop((self.role, self.tid), None)
        with closing(self.store.connect()) as db, db:
            db.execute("DELETE FROM dialogue WHERE id=? AND role=?", (self.tid, self.owner))
        self.select(self.role)

    def save(self):
        if not self.persist:
            return
        raw = json.dumps(self.history, ensure_ascii=False).encode()
        blob = win32crypt.CryptProtectData(raw, "TriPet", None, None, None, 1)
        with closing(self.store.connect()) as db, db:
            cur = db.execute(
                """INSERT INTO dialogue(id,role,stamp,body) VALUES(?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET stamp=excluded.stamp, body=excluded.body
                   WHERE dialogue.role=excluded.role""",
                (self.tid, self.owner, time.time(), blob),
            )
            if not cur.rowcount:
                raise sqlite3.IntegrityError("Conversation belongs to another role")

    def confirm_candidate(self, scope: str = "role", project: str = ""):
        cand = self.pending_candidate
        memory = getattr(self.controller, "memory", None)
        saved = None
        if cand and memory and memory.enabled:
            target_project = project or cand.project
            if scope == "project" and not target_project:
                return None
            saved = memory.add(
                cand.content,
                scope=scope,
                role="" if scope == "shared" else cand.role,
                project=target_project if scope == "project" else "",
                kind=cand.kind,
                source="chat_confirmed",
                approved=True,
            )
        self.pending_candidate = None
        self.changed.emit()
        return saved

    def dismiss_candidate(self):
        if self.pending_candidate is not None:
            self.pending_candidate = None
            self.changed.emit()

    def _start_stream(self, text: str, model: str, *, history_override=None, is_regen: bool = False):
        spec = resolve_model(self.store, model)
        if self.ticket or not text.strip() or spec is None:
            return False
        if len(text) > 4000:
            self.error = "单次输入请控制在 4000 字以内"
            self.changed.emit()
            return False
        if not self.role:
            self.role = LEGACY_NAMES.get(self.store.get("pet", "GPT"), self.store.get("pet", "GPT"))
        self.ticket = token = uuid4().hex
        self.replying_role = self.role
        self.question = text.strip()
        self.reply = self.error = ""
        self._regenerating_base = history_override if is_regen else None
        self.stop_event = stopped = Event()
        self.active_provider = spec.provider
        memory = getattr(self.controller, "memory", None) if spec.provider != "local" else None
        project = self.current_project() if memory else ""
        mem_ctx = memory.build_prompt_context(self.role, project) if memory else ""
        if not is_regen:
            self.drafts.pop((self.role, self.tid), None)
            self.draft_changed.emit("")
            self.pending_candidate = (
                memory.propose_from_message(self.question, self.role, project) if memory else None
            )
        base_history = self._regenerating_base if is_regen else self.history
        # Never forward local-only turns to a subsequently selected cloud provider.
        messages = request_messages(
            self.role,
            [m for m in base_history if not m.get("local")],
            self.question,
            self.store.get("personality/" + self.role, ""),
            memory_context=mem_ctx,
        )

        expected = self.scope
        role, question = self.role, self.question

        def work():
            if stopped.is_set():
                return
            if spec.provider == "local":
                from tripet.providers.chat import local_reply

                self.piece.emit(token, local_reply(role, question))
                return
            if self.provider is DeepSeekChat:
                client = (
                    DeepSeekChat(
                        spec.id, key_getter=lambda: credentials.key_for_scope(self.store, expected)
                    )
                    if spec.provider == "deepseek"
                    else OpenAICompatibleChat(spec)
                )
            else:
                client = self.provider(spec.id)
            # Keep first-token latency while bounding queued GUI signals on bursty SSE streams.
            pending = []
            last = 0.0
            for part in client.stream(messages):
                if stopped.is_set():
                    return
                pending.append(part)
                now = time.monotonic()
                if now - last >= 0.035 or len(pending) >= 64:
                    self.piece.emit(token, "".join(pending))
                    last = now
                    pending.clear()
            if pending and not stopped.is_set():
                self.piece.emit(token, "".join(pending))

        self.controller.submit("chat/" + token, work)
        self.activity.emit("thinking")
        self.changed.emit()
        return True

    def send(self, text, model):
        return self._start_stream(text, model, is_regen=False)

    def can_regenerate(self) -> bool:
        if self.ticket:
            return False
        return (
            len(self.history) >= 2
            and self.history[-1].get("role") == "assistant"
            and self.history[-2].get("role") == "user"
        )

    def regenerate(self, model: str) -> bool:
        if not self.can_regenerate():
            return False
        if self.history[-2].get("local") and model != "local":
            self.error = "本地消息不会转发到云端，请切回本地趣聊或重新输入。"
            self.changed.emit()
            return False
        prior_question = self.history[-2]["content"]
        base = self.history[:-2]
        return self._start_stream(prior_question, model, history_override=base, is_regen=True)

    @Slot(str, str)
    def append(self, token, part):
        if self.ticket == token:
            first = not self.reply
            self.reply += part
            if first:
                self.activity.emit("replying")
            self.changed.emit()

    def stop(self):
        if self.ticket:
            self.stop_event.set()
            self.finish(self.ticket, ChatError("已停止生成"))

    def finish(self, token, result):
        if token != self.ticket:
            return
        self.ticket = ""
        role_used = self.replying_role or self.role
        self.replying_role = ""
        regen_base = self._regenerating_base
        self._regenerating_base = None
        if isinstance(result, Exception) or not self.reply:
            if isinstance(result, ChatError):
                self.error = str(result)
            elif isinstance(result, httpx.TimeoutException):
                self.error = "请求超时，请稍后重试"
            else:
                self.error = "未收到完整回复，请检查网络后再试"
            if regen_base is not None:
                # Preserve existing completed turn if regeneration failed or was cancelled.
                self.question = self.reply = ""
            elif not self.draft():
                self.set_draft(self.question)
            self.activity.emit("error" if isinstance(result, Exception) else "idle")
        else:
            if regen_base is not None:
                self.history = list(regen_base)
            self.history.extend(
                [
                    {"role": "user", "content": self.question},
                    {"role": "assistant", "content": self.reply},
                ]
            )
            if self.active_provider == "local":
                for msg in self.history[-2:]:
                    msg["local"] = True
            self.tid = self.tid or uuid4().hex
            self.question = self.reply = ""
            try:
                self.save()
            except (pywintypes.error, sqlite3.Error):
                self.error = "本轮回复未能保存到本机"
            journal = getattr(self.controller, "journal", None)
            if journal:
                journal.record_interaction(role_used, kind="chat", event_id=f"chat:{token}")
            nurture = getattr(self.controller, "nurture", None)
            if nurture:
                nurture.on_interaction(role_used, kind="chat", event_id=f"chat:{token}")
            self.activity.emit("happy")
        self.changed.emit()

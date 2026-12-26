import json
import time
import uuid
from datetime import UTC, datetime

import pytest

from tripet.providers.activity import CodexActivityProvider, status
from tripet.storage import Store


@pytest.mark.parametrize(
    "kind,typ,name,expected",
    [
        ("response_item", "function_call", "apply_patch", "editing"),
        ("response_item", "function_call", "request_user_input", "waiting"),
        ("response_item", "function_call", "exec_command", "working"),
        ("event_msg", "turn_aborted", None, "stopped"),
        ("event_msg", "task_failed", None, "error"),
        ("event_msg", "unknown", None, None),
    ],
)
def test_states(kind, typ, name, expected):
    assert status({"type": kind, "payload": {"type": typ, "name": name}}) == expected


def test_read_tracking(tmp_path):
    store = Store(tmp_path / "db")
    sid = str(uuid.uuid4())
    root = tmp_path / "sessions"
    root.mkdir()
    f = root / "log.jsonl"

    def add(typ, turn, ts=None):
        with f.open("a", encoding="utf8") as file:
            stamp = datetime.fromtimestamp(ts or time.time(), UTC).isoformat()
            file.write(
                json.dumps(
                    {"timestamp": stamp, "type": "event_msg", "payload": {"type": typ, "turn_id": turn}}
                )
                + "\n"
            )

    (tmp_path / "session_index.jsonl").write_text(json.dumps({"id": sid, "thread_name": "test"}) + "\n")
    f.write_text(json.dumps({"type": "session_meta", "payload": {"id": sid, "cwd": "x"}}) + "\n")
    add("task_complete", "old", time.time() - 20)
    a = CodexActivityProvider(store, tmp_path)
    t = a.scan()[0]
    assert t.title == "test" and not t.unread
    add("task_started", "new")
    assert a.scan()[0].state == "thinking"
    with f.open("a") as file:
        file.write('{"type":"event_msg","payload":')
    assert a.scan()[0].state == "thinking"
    with f.open("a") as file:
        file.write('{"type":"exec_approval_request"}}\ncorrupt\n')
    assert a.scan()[0].state == "waiting"
    add("task_complete", "new")
    assert a.scan()[0].unread
    b = CodexActivityProvider(store, tmp_path)
    t = b.scan()[0]
    assert t.unread
    store.read(t)
    add("task_complete", "new")
    assert not b.scan()[0].unread
    add("task_started", "next")
    add("task_complete", "next")
    assert b.scan()[0].unread
    assert CodexActivityProvider(store, tmp_path).scan()[0].unread

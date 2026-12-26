import json
from io import BytesIO
from types import SimpleNamespace

import pytest

from tripet.core.controller import DEFAULT_LIMITS
from tripet.core.models import Snapshot
from tripet.providers.quota import Antigravity, Codex, DeepSeek, diagnostic
from tripet.providers.quota.codex import exchange


def test_handshake():
    proc = SimpleNamespace(
        stdin=BytesIO(),
        stdout=BytesIO(b'{"id":1,"result":{}}\n{"method":"notice"}\n{"id":2,"result":{"ok":1}}\n'),
    )
    assert exchange(proc) == {"ok": 1}
    assert [json.loads(row)["method"] for row in proc.stdin.getvalue().splitlines()] == [
        "initialize",
        "initialized",
        "account/rateLimits/read",
    ]


def test_codex():
    w = Codex.parse(
        {
            "rateLimitsByLimitId": {
                "codex": {
                    "primary": {"usedPercent": 43, "windowDurationMins": 300},
                    "secondary": {"usedPercent": 100, "windowDurationMins": 10080},
                }
            }
        }
    )
    assert w.windows[0].value == "57%"
    assert w.windows[1].period == "每周"
    assert w.alert(DEFAULT_LIMITS) == 2
    assert Snapshot.load(w.dump()) == w
    with pytest.raises(ValueError):
        Codex.parse({"rateLimits": {}})


def test_google():
    buckets = [
        {"id": "foo", "window": "5h", "remaining_fraction": 1, "reset_time": "1970-01-01T00:00:00Z"},
        {"id": "count", "remaining_amount": 3},
        {"id": "bad", "remaining_fraction": -1},
        {"id": "disabled", "remaining_fraction": 0.1, "disabled": True},
    ]
    result = Antigravity.parse({"command": {"data": {"groups": [{"buckets": buckets}] * 2}}})
    assert len(result.windows) == 2
    assert result.windows[0].countdown() == "满额待触发"
    assert result.windows[1].value == "3 次"
    assert result.windows[1].countdown() == "暂无重置时间"
    filtered = Antigravity.parse(
        {
            "command": {
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0.9},
                                {"id": "gemini-5h", "window": "5h", "remaining_fraction": 0.75},
                            ],
                        },
                        {
                            "name": "Claude and GPT models",
                            "buckets": [
                                {"id": "3p-5h", "window": "5h", "remaining_fraction": 1},
                                {"id": "3p-weekly", "window": "weekly", "remaining_fraction": 1},
                            ],
                        },
                    ]
                }
            }
        }
    )
    assert [(w.group, w.period, w.value) for w in filtered.windows] == [
        ("Gemini", "5 小时", "75%"),
        ("Gemini", "每周", "90%"),
    ]


def test_money():
    items = [
        {"currency": curr, "total_balance": "1.50", "granted_balance": "0.50", "topped_up_balance": "1"}
        for curr in ("CNY", "USD")
    ]
    s = DeepSeek.parse({"balance_infos": items})
    assert [b.money(b.total) for b in s.balances] == ["¥1.50", "$1.50"]
    assert s.alert(DEFAULT_LIMITS) == 2
    assert DeepSeek.parse({"balance_infos": items[1:]}).alert(DEFAULT_LIMITS) == 1
    assert Snapshot.load(s.dump()) == s
    with pytest.raises(ValueError):
        DeepSeek.parse({"balance_infos": []})
    assert "secret" not in diagnostic("DeepSeek", ValueError("secret"))


def test_antigravity_fetch_disables_auto_update_and_uses_empty_cwd(tmp_path, monkeypatch):
    from tripet.providers import quota

    fake_agy = tmp_path / "agy.exe"
    fake_agy.write_bytes(b"stub")
    captured = {}

    def fake_run(argv, exchange=None, timeout=20, *, env_overrides=None, cwd=None, single_process=False):
        captured.setdefault("limits", []).append((argv[1], single_process))
        captured["argv"] = argv
        captured["env_overrides"] = env_overrides
        captured["cwd"] = cwd
        return json.dumps(
            {
                "command": {
                    "data": {
                        "groups": [
                            {
                                "name": "Gemini Models",
                                "buckets": [{"id": "g5h", "window": "5h", "remaining_fraction": 0.8}],
                            }
                        ]
                    }
                }
            }
        ).encode("utf8")

    monkeypatch.setattr(quota, "resolve", lambda tool: [str(fake_agy)])
    monkeypatch.setattr(quota, "run", fake_run)
    snap = Antigravity().fetch()
    assert len(snap.windows) == 1 and snap.windows[0].value == "80%"
    assert captured["argv"] == [str(fake_agy), "usage", "--json"]
    assert ("usage", True) in captured["limits"]
    assert all(not flag for name, flag in captured["limits"] if name != "usage")
    assert captured["env_overrides"] == {"AGY_CLI_DISABLE_AUTO_UPDATE": "true"}
    assert captured["cwd"] is not None and captured["cwd"].is_dir()
    assert captured["cwd"] != tmp_path

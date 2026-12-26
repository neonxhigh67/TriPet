"""Account and credential boundaries. All test identities and keys are synthetic."""

import json
import time
from io import BytesIO
from types import SimpleNamespace

import httpx
import pytest
from PySide6.QtCore import Qt

from tripet.core.accounts import AccountBook, clean_alias, home_id
from tripet.core.controller import Controller
from tripet.core.models import BalanceItem, Snapshot, WindowBucket
from tripet.providers import quota
from tripet.providers.quota import Antigravity, Codex, codex
from tripet.providers.quota.identity import UNKNOWN, AuthIssue, agy_identity
from tripet.providers.quota.secondary import router_balance
from tripet.storage import Store
from tripet.system import credentials as keys
from tripet.ui.accounts import AccountsDialog
from tripet.ui.window import PetWindow


@pytest.fixture
def controller(qapp, tmp_path, monkeypatch):
    vault = {}
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.setattr(keys, "_read_target", lambda key: vault.get(key, ""))
    monkeypatch.setattr(keys, "_write_target", vault.__setitem__)
    monkeypatch.setattr(keys, "_BOUND_STORE", None)
    store = Store(tmp_path)
    store.set("local_packs", False)
    c = Controller(store)
    monkeypatch.setattr(c.pool, "start", lambda worker: None)
    yield c
    c.chat.stop()
    c.diagnostics.close()


def login(who):
    return f"\x1b[35mSigned in as {who}@example.test (Google OAuth).\x1b[0m\n".encode()


def fake_agy(monkeypatch, tmp_path, *users):
    binary = tmp_path / "agy.exe"
    binary.touch()
    logins = iter(users)
    remaining = iter((0.90, 0.30, 0.28, 0.26))

    def run(argv, **kwargs):
        assert 0 < kwargs["timeout"] <= 20
        if argv[1:] == ["login", "--status"]:
            return login(next(logins))
        assert argv[1:] == ["usage", "--json"]
        bucket = {"window": "5h", "remaining_fraction": next(remaining)}
        return json.dumps({"command": {"data": {"groups": [{"buckets": [bucket]}]}}}).encode()

    monkeypatch.setattr(quota, "resolve", lambda tool: [str(binary)])
    monkeypatch.setattr(quota, "run", run)
    return Antigravity()


def test_aged_samples_are_separated_on_login_change(controller, monkeypatch, tmp_path):
    c = controller
    agy = fake_agy(
        monkeypatch, tmp_path, "PersonA", "persona", "persona", "persona", "personb", "personb"
    )
    first = agy.fetch()
    first.timestamp -= 300
    c.receive("Antigravity", first)
    second = agy.fetch()
    c.receive("Antigravity", second)
    forecast = c.burn.window_forecast("Antigravity", second.windows[0])
    assert forecast.status == "depleting" and forecast.sample_count == 2
    assert forecast.estimated_seconds == pytest.approx(150, abs=3)
    assert "example.test" not in str(c.accounts.people) + str(second.dump())
    assert second.auth_method == "Google OAuth"
    other = agy.fetch()
    c.receive("Antigravity", other)
    assert len(c.burn.windows) == 1
    assert c.burn.window_forecast("Antigravity", other.windows[0]).sample_count == 1
    assert len(c.accounts.people["Antigravity"]) == 2


def test_ambiguous_identity_or_mid_query_switch(monkeypatch, tmp_path):
    assert agy_identity(b"help at test@example.org").scope == UNKNOWN
    assert agy_identity(login("work") + login("other")).scope == UNKNOWN
    with pytest.raises(AuthIssue) as issue:
        fake_agy(monkeypatch, tmp_path, "first", "second").fetch()
    assert issue.value.code == "account_changed"
    for raw, code in [(b"Not signed in", "signed_out"), (b"Using Gemini API Key", "api_billing")]:
        with pytest.raises(AuthIssue) as issue:
            agy_identity(raw)
        assert issue.value.code == code


def window(scope, pct=75):
    return Snapshot([WindowBucket("Codex", "5 小时", pct)], account=scope, auth_method="ChatGPT")


def test_failed_query_after_account_switch_hides_previous(controller, monkeypatch, tmp_path):
    c = controller
    agy = fake_agy(monkeypatch, tmp_path, "first", "first")
    c.receive("Antigravity", agy.fetch())

    def run(argv, **kwargs):
        if "--status" in argv:
            return login("second")
        raise TimeoutError()

    monkeypatch.setattr(quota, "run", run)
    with pytest.raises(TimeoutError) as error:
        agy.fetch()
    c.receive("Antigravity", error.value)
    assert "Antigravity" not in c.data and not c.burn.windows
    assert "超时" in c.errors["Antigravity"]


def test_wrong_provider_credential_never_sent(controller, monkeypatch):
    monkeypatch.setattr(httpx, "get", lambda *a, **kw: pytest.fail("wrong origin"))
    with pytest.raises(AuthIssue):
        quota.DeepSeek().fetch_key("sk-or-sample")
    with pytest.raises(ValueError):
        keys.add_deepseek_profile(controller.store, "bad", "sk-or-sample")


def test_pin_blocks_account_and_stale_logs(controller):
    c = controller
    c.receive("Codex", window("alpha", 4))
    c.accounts.rename("Codex", "alpha", "工作")
    c.select_login("Codex", pin="alpha")
    assert "Codex" not in c.warnings and "Codex" not in c.low_since
    c.receive("Codex", window("other"))
    assert c.auth_errors["Codex"] == "wrong_account" and "Codex" not in c.data
    assert not c.accept_local(window("alpha"))
    assert not c.store.get("quota/Codex")
    assert AccountBook(c.store).description("Codex", "alpha").startswith("工作")
    c.receive("Codex", window("alpha"))
    assert "Codex" not in c.errors and c.data["Codex"].account == "alpha"
    c.receive("Codex", AuthIssue("signed_out", "未登录"))
    assert "Codex" not in c.data and not c.burn.windows
    for bad in ("name@example.test", "我的 sk-test", "bearer token"):
        with pytest.raises(ValueError):
            clean_alias(bad)


@pytest.mark.parametrize(
    "account,code",
    [
        (None, "signed_out"),
        ({"type": "apiKey"}, "api_billing"),
        ({"type": "amazonBedrock"}, "api_billing"),
        ({"type": "chatgpt"}, "auth_failed"),
    ],
)
def test_codex_unauthorized_diagnosis(account, code):
    response = b'{"id":1,"result":{}}\n{"id":2,"error":{"code":403,"message":"sensitive"}}\n'
    response += json.dumps({"id": 3, "result": {"account": account}}).encode()
    proc = SimpleNamespace(stdin=BytesIO(), stdout=BytesIO(response))
    with pytest.raises(AuthIssue) as issue:
        codex.exchange(proc, identify=True)
    assert issue.value.code == code and "sensitive" not in str(issue.value)
    assert json.loads(proc.stdin.getvalue().splitlines()[-1])["params"] == {"refreshToken": False}


def test_codex_credits_and_changed_file(monkeypatch, tmp_path):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    path = tmp_path / "auth.json"
    path.write_text("{}")
    provider = Codex()
    monkeypatch.setattr(
        codex,
        "request",
        lambda: {
            "account": {"type": "chatgpt", "planType": "plus", "email": "someone@example.test"},
            "rateLimits": {"primary": {"usedPercent": 50}, "credits": {"balance": "12.00"}},
        },
    )
    first = provider.fetch()
    assert first.credits == "12.00" and first.plan == "plus"
    assert "someone" not in str(first.dump())
    local = window(UNKNOWN)
    local.timestamp = time.time() + 2
    provider.bind_log(local)
    assert local.account == first.account
    path.write_text('{"changed":true}')
    anonymous = window(UNKNOWN)
    provider.bind_log(anonymous)
    assert anonymous.account == UNKNOWN
    (tmp_path / "config.toml").write_text('model_provider="local"')
    with pytest.raises(AuthIssue) as issue:
        provider.fetch()
    assert issue.value.code == "custom_api"


def test_parallel_profiles_wait_for_cli_and_do_not_overwrite(controller, tmp_path, monkeypatch):
    c = controller
    p = tmp_path / "profile"
    p.mkdir()
    with pytest.raises(ValueError):
        c.accounts.select_home(p)
    (p / "config.toml").touch()
    c.select_login("Codex", home=p)
    assert not c.accept_local(window("other"))
    assert c.codex_quota.home == p
    c.receive("Codex", window("second"))
    c.select_login("Codex", home="")
    c.receive("Codex", window("primary"))
    sent = []
    monkeypatch.setattr(c.pool, "start", lambda worker: sent.append(worker.key))
    pid = home_id(p)
    c.secondary.set_watch(pid, True)
    c.refresh_quotas(force=True, only="Codex")
    c.refresh_quotas(force=True, only="Antigravity")
    assert sent == ["balance/" + pid]
    c.receive(sent[0], window("second", 5))
    assert c.data["Codex"].account == "primary" and "5%" in c.secondary.results[pid][1]
    assert sent[1:] == ["Codex"]
    c.receive("Codex", window("primary"))
    assert sent[2:] == ["Antigravity"]
    c.receive("Antigravity", TimeoutError())
    assert not c.busy and not c._waiting_cli


def test_missing_key_no_fallback_or_resurrection(controller, monkeypatch):
    s = controller.store
    monkeypatch.setenv("DEEPSEEK_API_KEY", "environment-test")
    first = keys.add_deepseek_profile(s, "work", "secret-personal")
    with pytest.raises(ValueError):
        keys.add_deepseek_profile(s, "duplicate", "secret-personal")
    keys._write_target(keys.DS_PREFIX + first["id"], "")
    assert not keys.api_key(s)
    keys._write_target(keys.DS_PREFIX + first["id"], "secret-personal")
    keys.select_deepseek_profile(s, "env")
    assert keys.api_key(s) == "environment-test"
    keys.delete_deepseek_profile(s, first["id"])
    keys.bind_store(s)
    assert not keys.list_deepseek_profiles(s)


def test_secondary_key_alerts_and_history_isolated(controller):
    c = controller
    first = keys.add_deepseek_profile(c.store, "primary", "primary-test")
    c.reset_balance(first["scope"])
    pid = keys.add_deepseek_profile(c.store, "second", "other-test", activate=False)["id"]
    events = []
    c.alert.connect(lambda kind, text: events.append((kind, text)))
    c.secondary.set_watch(pid, True)

    def result(amount):
        return Snapshot(
            balances=[BalanceItem("CNY", amount, amount, "0")], account=keys.balance_scope("other-test")
        )

    for total in ("0", "0", "500"):
        c.receive("balance/" + pid, result(total))
    assert [k for k, t in events] == ["warning", "happy"]
    assert all("second" in t for k, t in events)
    assert c.usage.account == first["scope"] and keys.api_key() == "primary-test"
    assert "DeepSeek" not in c.data and not c.usage.deepseek_currencies()
    c.secondary.set_watch(pid, False)
    c.receive("balance/" + pid, result("1"))
    assert pid not in c.secondary.results


def test_openrouter_dedicated_origin_and_no_redirect():
    def check(request):
        assert str(request.url) == "https://openrouter.ai/api/v1/credits"
        assert request.headers["Authorization"] == "Bearer separate"
        return httpx.Response(200, json={"data": {"total_credits": 25, "total_usage": 12.5}})

    assert router_balance("separate", transport=httpx.MockTransport(check)) == "$12.5000"
    redirect = httpx.MockTransport(
        lambda req: httpx.Response(302, headers={"location": "https://example.test/"})
    )
    with pytest.raises(httpx.HTTPStatusError):
        router_balance("separate", transport=redirect)


def test_account_dialog_preserves_selection_and_draft(controller, qtbot):
    c = controller
    w = PetWindow(c)
    qtbot.addWidget(w)
    c.receive("Antigravity", window("a"))
    d = AccountsDialog(w.panel)
    d.setAttribute(Qt.WA_DontShowOnScreen)
    qtbot.addWidget(d)
    d.show()
    for name in d.tabs:
        d.tabs[name].click()
        assert d.page == name
    d.select("Antigravity")
    d.aliases["Antigravity"].setText("工作")
    c.receive("Antigravity", window("b"))
    assert d.aliases["Antigravity"].text() == "工作"
    assert d.people["Antigravity"].currentData() == "a"
    d._rename("Antigravity")
    assert c.accounts.people["Antigravity"]["a"]["alias"] == "工作"
    d.close()
    w.closing = True


def test_chat_threads_drafts_and_replies_follow_billing_profile(controller):
    c = controller
    a = keys.add_deepseek_profile(c.store, "A", "test-first-account")
    b = keys.add_deepseek_profile(c.store, "B", "test-second-account", activate=False)
    c.reset_balance(a["scope"])
    chat = c.chat
    chat.select("Gemini", "")
    chat.tid = "original"
    chat.history = [{"role": "user", "content": "first-only"}]
    chat.save()
    chat.set_draft("first draft")
    c.reset_balance(keys.select_deepseek_profile(c.store, b["id"]))
    assert not chat.threads() and not chat.history and not chat.draft()
    chat.select("Gemini", "original")
    assert not chat.history and not chat.tid
    chat.set_draft("second draft")
    c.reset_balance(keys.select_deepseek_profile(c.store, a["id"]))
    assert chat.history[0]["content"] == "first-only" and chat.draft() == "first draft"
    c.reset_balance(keys.select_deepseek_profile(c.store, b["id"]))
    assert chat.draft() == "second draft" and not chat.history


def test_legacy_thread_requires_explicit_association(controller):
    from contextlib import closing

    chat = controller.chat
    chat.select("GPT", "")
    chat.history = [{"role": "user", "content": "legacy"}]
    chat.tid = "prior"
    chat.save()
    with closing(controller.store.connect()) as db, db:
        db.execute("UPDATE dialogue SET role='GPT' WHERE id='prior'")
    chat.select("GPT")
    assert not chat.history and len(chat.old_threads()) == 1
    assert chat.old_messages("prior")[0]["content"] == "legacy"
    assert not chat.adopt_thread("prior", "Gemini")
    assert chat.adopt_thread("prior", "GPT")
    assert not chat.adopt_thread("prior", "GPT")
    chat.select("GPT")
    assert chat.history[0]["content"] == "legacy"


def test_queue_never_uses_replacement_key(controller, monkeypatch):
    c = controller
    a = keys.add_deepseek_profile(c.store, "A", "credential-a")
    c.reset_balance(a["scope"])
    captured = {}
    monkeypatch.setattr(c, "submit", lambda name, fn: captured.setdefault(name, fn))
    c.refresh_quotas(force=True, only="DeepSeek")
    keys.add_deepseek_profile(c.store, "B", "credential-b")
    monkeypatch.setattr(httpx, "get", lambda *args, **kwargs: pytest.fail("wrong credential"))
    assert not keys.key_for_scope(c.store, a["scope"])
    with pytest.raises(AuthIssue):
        captured["DeepSeek"]()
    c.reset_balance(keys.balance_scope("credential-b"))
    c.receive("DeepSeek", Snapshot(balances=[BalanceItem("USD", "3", "3", "0")], account=a["scope"]))
    assert "DeepSeek" not in c.data and c.usage.account != a["scope"]


def test_watch_disable_then_enable_ignores_late_results(controller):
    c = controller
    main = keys.add_deepseek_profile(c.store, "one", "fake-1")
    extra = keys.add_deepseek_profile(c.store, "two", "fake-2", activate=False)
    c.reset_balance(main["scope"])
    pid = extra["id"]
    for state in (True, False, True):
        c.secondary.set_watch(pid, state)
    c.receive(
        "balance/" + pid, Snapshot(balances=[BalanceItem("CNY", "1", "1", "0")], account=extra["scope"])
    )
    assert pid not in c.secondary.results
    c.secondary.refresh()
    assert "balance/" + pid in c.busy


def test_secondary_no_unrelated_refreshes(controller, tmp_path):
    c = controller
    d = tmp_path / "alt"
    d.mkdir()
    (d / "config.toml").touch()
    c.accounts.homes.append(str(d))
    pid = home_id(d)
    c.secondary.set_watch(pid, True)
    c.receive("balance/" + pid, window("other"))
    due = c.secondary.due[pid]
    c.secondary.last_start[pid] -= 20
    c.secondary.refresh(True, only="DeepSeek")
    c.reset_balance("ds")
    assert c.secondary.due[pid] == due and pid in c.secondary.results
    c.secondary.refresh()
    assert not c.busy


def test_secondary_coalescing_and_primary_alias(controller, tmp_path):
    c = controller
    default = c.secondary.default_home
    c.accounts.homes.append(default)
    c.secondary.set_watch(home_id(default), True)
    assert not c.busy
    for suffix in ("a", "b"):
        path = tmp_path / suffix
        path.mkdir()
        (path / "config.toml").touch()
        c.accounts.homes.append(str(path))
        c.secondary.set_watch(home_id(path), True)
    assert len(c.busy) == 1
    c.receive(next(iter(c.busy)), window("extra"))
    c.secondary.refresh(True)
    assert not c.busy
    c.secondary.next_cli = 0
    c.secondary.refresh()
    assert len(c.busy) == 1 and "balance/" + home_id(tmp_path / "b") in c.busy


def test_wrong_pin_does_not_persist_unselected_identity(controller):
    c = controller
    c.receive("Codex", window("expected"))
    c.select_login("Codex", pin="expected")
    c.receive("Codex", window("other"))
    assert "other" not in c.store.get("accounts/known")["Codex"]
    assert "Codex" not in c.data


def test_codex_team_members_have_separate_predictions():
    def parse(user):
        return Codex.parse(
            {
                "accountId": "workspace",
                "account": {"type": "chatgpt", "email": user},
                "rateLimits": {"primary": {"usedPercent": 20}},
            }
        )

    assert parse("one@example.test").account == parse("ONE@example.test").account
    assert parse("one@example.test").account != parse("two@example.test").account


def test_signed_out_avoids_usage_subprocess(monkeypatch, tmp_path):
    binary = tmp_path / "agy.exe"
    binary.touch()
    calls = []

    def run(args, **kwargs):
        calls.append(args[1:])
        raise ChildProcessError(1)

    monkeypatch.setattr(quota, "resolve", lambda tool: [str(binary)])
    monkeypatch.setattr(quota, "run", run)
    with pytest.raises(AuthIssue) as error:
        Antigravity().fetch()
    assert error.value.code == "signed_out"
    assert calls == [["login", "--status"]]


def test_dialog_repaint_and_background_poll_no_database_reads(controller, qtbot, monkeypatch):
    c = controller
    w = PetWindow(c)
    qtbot.addWidget(w)
    dlg = AccountsDialog(w.panel)
    qtbot.addWidget(dlg)
    c.secondary.watch = {"env"}
    c.secondary.due["env"] = time.monotonic() + 60
    with monkeypatch.context() as mp:
        mp.setattr(c.store, "connect", lambda: pytest.fail("unexpected database access"))
        for name in dlg.tabs:
            dlg.select(name)
            dlg.sync()
            c.secondary.refresh()
    dlg.close()
    w.closing = True


def test_daily_tokens_equal_full_reports(controller):
    from contextlib import closing
    from datetime import date

    c = controller
    today = date.today()
    with closing(c.store.connect()) as db, db:
        for i, platform in enumerate(["Codex", "Codex", "Antigravity"]):
            db.execute(
                "INSERT INTO usage_event VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (str(i), "sid", 0, 1000, str(today), "project", "model", 56, 2, 0, 4, 0, platform),
            )
    actual = c.usage.daily_tokens(today)
    for platform in ("Codex", "Antigravity"):
        assert actual[platform] == c.usage.report(today, today, platform).total.total == 60

@pytest.mark.parametrize("same", [True, False])
def test_codex_ambiguous_rpc_requires_same_account(controller, same):
    from tripet.providers.quota.identity import account_scope

    account = {"type": "chatgpt", "userId": "user-1", "accountId": "test-workspace"}
    scope = account_scope("Codex", {"account": account})
    controller.receive("Codex", window(scope if same else "other"))
    response = b'{"id":1,"result":{}}\n{"id":2,"error":{"code":-32603,"message":"sensitive"}}\n'
    response += json.dumps({"id": 3, "result": {"account": account}}).encode()
    proc = SimpleNamespace(stdin=BytesIO(), stdout=BytesIO(response))
    with pytest.raises(codex.RpcIssue) as issue:
        codex.exchange(proc, identify=True)
    assert quota.error_code(issue.value) == "codex_rpc"
    assert "sensitive" not in str(issue.value)
    controller.receive("Codex", issue.value)
    assert ("Codex" in controller.data) is same
    assert "自动重试" in controller.errors["Codex"]


def test_codex_unknown_error_without_identity_is_not_signed_out():
    response = b'{"id":1,"result":{}}\n{"id":2,"error":{"message":"sensitive"}}\n{"id":3,"error":{}}'
    proc = SimpleNamespace(stdin=BytesIO(), stdout=BytesIO(response))
    with pytest.raises(codex.RpcIssue) as issue:
        codex.exchange(proc, identify=True)
    assert not issue.value.verified_scope
    assert "sensitive" not in str(issue.value)

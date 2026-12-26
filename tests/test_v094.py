"""v0.9.4 isolated onboarding, health, settings and private chat regression."""

import json
import sqlite3
from datetime import date, timedelta

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLineEdit, QMessageBox, QPushButton

from tripet.core.controller import Controller
from tripet.providers.chat import resolve_model
from tripet.storage import Store
from tripet.system import credentials, health
from tripet.ui.health import HealthDialog
from tripet.ui.history import HistorySearch
from tripet.ui.onboarding import Wizard
from tripet.ui.settings import RESET, SECTIONS
from tripet.ui.window import PetWindow


@pytest.fixture
def pet(tmp_path, qtbot, monkeypatch):
    monkeypatch.setattr(credentials, "api_key", lambda *a: "")
    monkeypatch.setattr(health.process_runner, "resolve", lambda name: missing())
    store = Store(tmp_path)
    store.set_many({"local_packs": False, "music_link": False, "privacy/logs": False})
    with store.settings_session():
        c = Controller(store, migrate_keys=False)
        w = PetWindow(c)
        qtbot.addWidget(w)
        for widget in (w, w.panel):
            widget.setAttribute(Qt.WA_DontShowOnScreen)
        try:
            yield w
        finally:
            w.closing = True
            w.panel.hide()
            w.multipet.close_all()
            w.sprite.release()
            c.pause(True)
            c.pool.waitForDone()
            c.diagnostics.close()


def missing():
    raise FileNotFoundError()


def test_existing_install_does_not_require_setup(tmp_path):
    assert Store(tmp_path).first_run
    assert not Store(tmp_path).first_run


def test_wizard_skip_and_local_chat(pet, qtbot, monkeypatch):
    c = pet.controller
    wizard = Wizard(pet.panel, first=True)
    qtbot.addWidget(wizard)
    wizard.forward()
    wizard.values.update(pet="Gemini", size=125, layout="compact", theme="薄荷", scheme="dark")
    wizard.forward()
    qtbot.waitUntil(lambda: wizard.found is not None)
    assert wizard.found[1] is False and wizard.step == 2
    wizard.forward()
    assert wizard.step == 3 and not wizard.enabled
    wizard.skip_platforms()
    assert wizard.step == 4
    wizard.forward()
    assert c.store.get("welcome_pending") is False
    assert pet.name == "Gemini" and pet.capsule.mode == "compact"
    assert pet.behavior.size == 125 and pet.behavior.theme == "薄荷"
    assert c.disabled_platforms == set(health.PLATFORMS)
    c.refresh_quotas(force=True)
    assert not c.busy
    assert resolve_model(c.store, c.store.get("chat_model")).provider == "local"
    c.chat.select("Gemini", "")
    assert c.chat.send("想休息", "local")
    qtbot.waitUntil(lambda: not c.chat.ticket)
    assert c.chat.history[-1]["local"] and "休息" in c.chat.history[0]["content"]
    assert not c.chat.regenerate("Flash")
    seen = []

    class Fake:
        def __init__(self, model):
            pass

        def stream(self, messages):
            seen.extend(messages)
            yield "reply"

    c.chat.provider = Fake
    assert c.chat.send("new question", "Flash")
    qtbot.waitUntil(lambda: not c.chat.ticket)
    assert "想休息" not in str(seen) and "new question" in str(seen)


def test_only_selected_platform_polled(pet, qtbot, monkeypatch):
    c = pet.controller
    wizard = Wizard(pet.panel, first=True)
    qtbot.addWidget(wizard)
    wizard.enable("DeepSeek", True)
    wizard.show_step(3)
    seen = []
    monkeypatch.setattr(c, "submit", lambda key, fn: seen.append(key))
    wizard.apply()
    c.refresh_quotas(force=True)
    assert seen == ["DeepSeek"]
    pet.panel.settings.toggle_sync("Codex", True)
    assert seen[-1] == "Codex"
    assert c.store.get("quota_disabled") == ["Antigravity"]


def test_first_close_defaults_to_local_reopen_cancel_preserves_settings(pet, qtbot):
    c = pet.controller
    w = Wizard(pet.panel, first=True)
    qtbot.addWidget(w)
    w.reject()
    assert not c.read_logs and c.disabled_platforms == set(health.PLATFORMS)
    w = Wizard(pet.panel)
    qtbot.addWidget(w)
    w.enable("DeepSeek", True)
    w.reject()
    assert "DeepSeek" in c.disabled_platforms


def test_health_without_tools_and_redacted_export(pet, qtbot, tmp_path):
    c = pet.controller
    dlg = HealthDialog(pet.panel)
    qtbot.addWidget(dlg)
    dlg.run()
    qtbot.waitUntil(lambda: dlg.export.isEnabled(), timeout=10000)
    assert dlg.safe["quick_check"] and dlg.safe["schema"] == 7
    assert dlg.safe["tools"]["Antigravity"]["version"] == "missing"
    assert dlg.safe["handles"] > 0 and dlg.safe["rss_mib"] > 0
    dlg.paths["Codex"] = "D:/private/name/codex.exe"
    dest = tmp_path / "health.json"
    c.diagnostics.export(dest, c, pet)
    raw = dest.read_text("utf8")
    data = json.loads(raw)["health_check"]
    assert "private/name" not in raw and not data["credential_present"]
    assert set(data["connections"].values()) == {"missing"}


def test_unsafe_version_output_is_not_exported(monkeypatch):
    monkeypatch.setattr(health.process_runner, "run", lambda *a, **kw: b"agy 1.5.22 /private/key")
    assert health.check_cli("agy", ["agy.exe"]) == "1.5.22"
    monkeypatch.setattr(health.process_runner, "run", lambda *a, **kw: b"secret")
    assert health.check_cli("agy", ["agy.exe"]) == "unreadable"


def test_schema_mismatch_and_missing_database_are_read_only(tmp_path):
    path = tmp_path / "data.sqlite3"
    assert health.check_database(path, 7) == (0, False)
    assert not path.exists()
    db = sqlite3.connect(path)
    db.execute("PRAGMA user_version=3")
    db.close()
    assert health.check_database(path, 7) == (3, False)


def test_settings_search_and_resets(pet, monkeypatch):
    s = pet.panel.settings
    s.open(None)
    page = pet.panel.scroll.widget()
    search = page.findChild(QLineEdit)
    search.setText("透明度")
    visible = [b.accessibleName() for b in page.findChildren(QPushButton) if not b.isHidden()]
    assert visible == ["外观"]
    search.clear()
    assert len(SECTIONS) == 8
    c = pet.controller
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.Yes)
    monkeypatch.setattr(c, "refresh_quotas", lambda **kw: None)
    monkeypatch.setattr(pet, "reload_packs", lambda: None)
    c.store.set("privacy/network", False)
    c.optional_network = False
    for key in RESET:
        s.open(key)
        s.reset()
    assert not c.store.get("privacy/network") and not c.read_logs
    assert pet.behavior.size == 100 and pet.capsule.mode == "standard"


def test_search_is_owner_scoped_and_delete_persists(pet, qtbot):
    c = pet.controller.chat
    pet.panel.select(5)
    for name in ("GPT", "Gemini"):
        c.select(name, "")
        assert c.send("needle-" + name, "local")
        qtbot.waitUntil(lambda: not c.ticket)
    tid = c.tid
    assert not c.search_history(c.owner, "needle-GPT")
    dlg = HistorySearch(pet.panel.chat)
    qtbot.addWidget(dlg)
    dlg.query.setText("NEEDLE")
    dlg.search()
    qtbot.waitUntil(lambda: dlg.go.isEnabled())
    assert len(dlg.matches) == 1 and dlg.matches[0][0] == tid
    assert c.delete_message(0)
    c.select("Gemini", tid)
    assert len(c.history) == 1 and not c.search_history(c.owner, "needle")
    assert not c.delete_message(9)
    c.change_scope("other")
    assert not c.search_history(c.owner, "needle")


def test_usage_navigation_does_not_move_into_future(pet):
    dashboard = pet.panel.dashboard
    dashboard.choose(date.today(), 7)

    def button(text):
        return next(b for b in pet.panel.scroll.widget().findChildren(QPushButton) if text in b.text())

    assert not button("后一天").isEnabled()
    button("前一天").click()
    assert dashboard.end == date.today() - timedelta(days=1)
    assert dashboard.span == 7
    button("后一天").click()
    assert dashboard.end is None


def test_burst_stream_order_and_retries(pet, qtbot):
    c = pet.controller
    page = pet.panel
    page.select(5)

    class Burst:
        def __init__(self, model):
            pass

        def stream(self, messages):
            for n in range(512):
                yield str(n)

    c.chat.provider = Burst
    chunks = []
    c.chat.piece.connect(lambda token, text: chunks.append(text))
    assert c.chat.send("hello", "Flash")
    qtbot.waitUntil(lambda: not c.chat.ticket)
    assert c.chat.history[-1]["content"] == "".join(map(str, range(512)))
    assert len(chunks) < 512
    assert "copy:0" in page.chat.log.toHtml()
    assert c.chat.regenerate("Flash")
    c.chat.stop()
    assert len(c.chat.history) == 2
    assert not c.chat.delete_message(-1)


def test_secondary_card_and_disabled_refresh(pet):
    c = pet.controller
    c.secondary.current_ds = "other"
    c.secondary.watch = {"env"}
    c.secondary.results["env"] = (100, "balance pending", False)
    pet.panel.select(0)
    from PySide6.QtWidgets import QLabel

    assert "balance pending" in [x.text() for x in pet.panel.scroll.widget().findChildren(QLabel)]
    pet.panel.select(1)
    pet.panel.refresh_current()
    assert "读取已关闭" in pet.panel.footer.text()


def test_diagnostic_cli_queue_is_exclusive(pet, monkeypatch):
    c = pet.controller
    runs = []
    monkeypatch.setattr(c, "_dispatch", lambda key, fn: runs.append(key))
    c.submit("self_check", lambda: None)
    c.submit("Codex", lambda: None)
    c.submit("Antigravity", lambda: None)
    assert runs == ["self_check"]
    c.receive("self_check", {})
    assert runs == ["self_check", "Codex"]
    c.receive("Codex", FileNotFoundError())
    assert runs[-1] == "Antigravity"
    c.receive("Antigravity", FileNotFoundError())
    assert not c.busy


def test_wizard_syncs_live_codex_and_reenables_platform(pet, qtbot, monkeypatch):
    c = pet.controller
    c.live_codex = None
    w = Wizard(pet.panel, first=True)
    qtbot.addWidget(w)
    w.reject()
    assert not c.read_logs and c.live_codex == ()
    seen = []
    monkeypatch.setattr(c, "refresh_quotas", lambda **kw: seen.append(kw))
    w2 = Wizard(pet.panel, first=False)
    qtbot.addWidget(w2)
    w2.enable("Codex", True)
    w2.apply()
    assert seen == [{"force": True, "only": "Codex"}]


def test_health_dialog_stops_timers_on_close(pet, qtbot):
    c = pet.controller
    c.busy.add("Codex")
    dlg = HealthDialog(pet.panel)
    qtbot.addWidget(dlg)
    dlg.run()
    assert dlg.wait.isActive() and dlg.checking
    dlg.reject()
    assert not dlg.wait.isActive() and not dlg.checking
    c.busy.discard("Codex")


def test_retry_falls_back_to_failed_question_when_entry_cleared(pet, qtbot):
    c = pet.controller
    page = pet.panel.chat
    pet.panel.select(5)
    c.chat.select("GPT", "")

    calls = []

    class FailOnce:
        def __init__(self, model):
            pass

        def stream(self, messages):
            calls.append(messages[-1]["content"])
            if len(calls) == 1:
                raise RuntimeError("boom")
            yield "recovered"

    c.chat.provider = FailOnce
    assert c.chat.send("retry me", "Flash")
    qtbot.waitUntil(lambda: not c.chat.ticket)
    assert c.chat.error and c.chat.question == "retry me"
    page.entry.clear()
    page.regenerate()
    qtbot.waitUntil(lambda: not c.chat.ticket)
    assert calls == ["retry me", "retry me"]
    assert c.chat.history[-1]["content"] == "recovered"


def test_deleting_last_message_removes_empty_thread(pet, qtbot):
    c = pet.controller.chat
    c.select("GPT", "")
    assert c.send("hello", "local")
    qtbot.waitUntil(lambda: not c.ticket)
    tid = c.tid
    assert tid and len(c.history) == 2
    assert c.delete_message(1)
    assert c.tid == tid and len(c.history) == 1
    assert c.delete_message(0)
    assert c.tid == "" and not c.history
    assert all(row[0] != tid for row in c.threads())

"""Tests for v0.6 features: soft chime + ✓ mark-read, DeepSeek discount, daily energy, SMTC music."""

import time
from datetime import UTC, date, datetime

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QMouseEvent

from tripet.core.companion import (
    CST,
    companion_line,
    compute_energy,
    deepseek_discount,
    estimate_focus_minutes,
)
from tripet.core.controller import Controller
from tripet.core.models import BalanceItem, Snapshot, Task
from tripet.pet.local_packs import BUNDLED_STARCAT, STARCAT, tripet_pack
from tripet.pet.state_machine import State
from tripet.storage import Store
from tripet.system.media import NowPlaying
from tripet.system.sound import play_chime, render_chime
from tripet.ui.behavior import BREAK_INTERVAL
from tripet.ui.window import PetWindow


def test_soft_chime_wav_and_mute():
    for kind in ("done", "warning", "break"):
        wav = render_chime(kind)
        assert wav[:4] == b"RIFF"
        assert wav[8:12] == b"WAVE"
        assert len(wav) > 2000
    assert play_chime("done", enabled=False) is False


def test_deepseek_discount_schedule():
    # Tuesday 10:30 CST -> peak, 1h30m until 12:00 off-peak
    d1 = deepseek_discount(datetime(2026, 12, 15, 10, 30, tzinfo=CST))
    assert not d1.off_peak
    assert "高峰" in d1.badge
    assert d1.seconds_left == 90 * 60
    assert "1 小时 30 分" in d1.countdown

    # Tuesday 12:30 CST -> off-peak, 1h30m until 14:00 peak
    d2 = deepseek_discount(datetime(2026, 12, 15, 12, 30, tzinfo=CST))
    assert d2.off_peak
    assert "5 折" in d2.badge
    assert d2.seconds_left == 90 * 60

    # Tuesday 15:00 CST -> peak, 3h until 18:00 off-peak
    d3 = deepseek_discount(datetime(2026, 12, 15, 15, 0, tzinfo=CST))
    assert not d3.off_peak
    assert d3.seconds_left == 3 * 3600

    # Tuesday 23:00 CST -> off-peak, 10h until Wed 09:00
    d4 = deepseek_discount(datetime(2026, 12, 15, 23, 0, tzinfo=CST))
    assert d4.off_peak
    assert d4.seconds_left == 10 * 3600

    # Friday 19:00 CST -> off-peak, 2d 14h until Mon 09:00
    d5 = deepseek_discount(datetime(2026, 12, 18, 19, 0, tzinfo=CST))
    assert d5.off_peak
    assert d5.seconds_left == (2 * 24 + 14) * 3600
    assert "2 天 14 小时" in d5.countdown

    # Saturday 15:00 CST -> off-peak, 1d 18h until Mon 09:00
    d6 = deepseek_discount(datetime(2026, 12, 19, 15, 0, tzinfo=CST))
    assert d6.off_peak
    assert "1 天 18 小时" in d6.countdown

    # UTC input converts cleanly to CST
    d7 = deepseek_discount(datetime(2026, 12, 15, 7, 0, tzinfo=UTC))  # 15:00 CST
    assert not d7.off_peak


def test_focus_and_cyber_energy(tmp_path):
    # Two focus sessions: [0, 300, 600] (10m) and [3000, 3600] (10m) -> 20 min
    assert estimate_focus_minutes([]) == 0
    assert estimate_focus_minutes([1000, 1300, 1600, 4000, 4600]) == 20

    idle = compute_energy(0, 0, 0, 0, 0, 0)
    assert idle.energy == 15
    assert idle.tier == "充电预热"

    high = compute_energy(55_000_000, 15_000_000, 40_000_000, 40, 6, 120)
    assert high.energy >= 85
    assert "星光" in high.tier
    assert "2 小时" in high.focus_text

    for pet in ("Gemini", "GPT", "DeepSeek"):
        line = companion_line(pet, high, kind="touch")
        assert line
        brk = companion_line(pet, high, kind="break")
        assert "55M" in brk

    store = Store(tmp_path)
    c = Controller(store)
    today = date.today().isoformat()
    now = time.time()
    with store.connect() as db, db:
        db.execute(
            "INSERT INTO usage_event VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                "s1",
                "t1",
                0,
                now - 600,
                today,
                "D:/sample-project",
                "gpt-6.2-sol",
                1_500_000,
                500_000,
                0,
                100_000,
                0,
                "Codex",
            ),
        )
        db.execute(
            "INSERT INTO usage_event VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                "agy/a1",
                "a1",
                0,
                now - 120,
                today,
                "D:/sample-project",
                "gemini-4-neon-high",
                3_000_000,
                2_000_000,
                0,
                400_000,
                0,
                "Antigravity",
            ),
        )
    e = c.usage.today_focus(date.today())
    assert e.tokens == 5_000_000
    assert e.codex_tokens == 1_600_000
    assert e.agy_tokens == 3_400_000
    assert e.turns == 2
    assert e.sessions == 2
    assert e.focus_minutes >= 8


def test_state_machine_music_priority():
    s = State()
    s.last = time.monotonic() - 999  # would normally sleep
    assert s.action() == "sleep"
    s.music = True
    assert s.action() == "music"
    # Active coding task overrides music
    s.task = "working"
    assert s.action() == "working"
    # Returning to idle resumes music
    s.task = "idle"
    assert s.action() == "music"
    # Bundled StarCat pack has music actions
    pack = tripet_pack(BUNDLED_STARCAT / "manifest.json", STARCAT, origin="bundled")
    assert set(pack.choices("music")) == {"happy", "cheer"}


def test_bubble_mark_read_and_music_ui(qtbot, tmp_path):
    store = Store(tmp_path)
    store.set("local_packs", False)
    store.set("sound", False)
    c = Controller(store)
    c.data["DeepSeek"] = Snapshot(balances=[BalanceItem("CNY", "26.80", "21.80", "5.00")])
    t = Task(
        sid="00000000-0000-4000-8000-000000000001",
        title="完成测试任务",
        cwd="",
        state="done",
        turn="turn1",
        stamp=time.time(),
        unread=True,
    )
    c.tasks = [t]
    win = PetWindow(c)
    qtbot.addWidget(win)
    win.show()
    win.sync()
    win.grab()

    assert win.unread == 1
    assert win.bubble.isVisible()
    win.bubble.grab()
    assert not win.bubble.read_rect.isEmpty()

    # Click directly on the ✓ one-click mark-read button on the speech bubble
    center = win.bubble.read_rect.center()
    global_pt = win.bubble.mapToGlobal(center.toPoint())
    release = QMouseEvent(
        QMouseEvent.Type.MouseButtonRelease,
        center,
        QPointF(global_pt),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    win.bubble.mouseReleaseEvent(release)
    assert win.unread == 0
    assert not win.bubble.isVisible()
    assert not win.panel.isVisible()

    # Auto-flip: moving pet to left edge flips speech bubble to right side
    area = win.screen().availableGeometry()
    win.move(area.left() + 4, area.bottom() - win.height() - 20)
    win.notify("happy", "靠左测试气泡自动翻转到右边啦！")
    assert win.bubble.isVisible()
    assert win.bubble.side == "right"
    win.clear_note()
    assert not win.bubble.isVisible()

    # Simulate Windows SMTC music playback while idle
    win.sprite.state.until = 0
    c.receive("media", NowPlaying(True, "星光闪烁", "Gemini", "Spotify"))
    assert win.sprite.state.music is True
    assert win.sprite.state.action() == "music"
    assert win.bubble.isVisible()
    assert win.bubble.kind == "music"
    assert "♪ 星光闪烁 - Gemini" in win.toolTip()

    # Turning off music linkage clears music state immediately
    win.behavior.option("music_link", False)
    assert win.sprite.state.music is False
    assert win.sprite.state.action() != "music"

    # Break reminder triggers cleanly when elapsed >= BREAK_INTERVAL
    c.nurture.clock = lambda: datetime(2026, 6, 15, 14, 0)
    c.proactive.clock = lambda: datetime(2026, 6, 15, 14, 0)
    c.energy = compute_energy(12_000_000, 4_000_000, 8_000_000, 15, 2, 60)
    win.behavior.option("break_remind", True)
    win.behavior.focus_since = time.monotonic() - BREAK_INTERVAL - 5
    win.behavior.check_companion()
    assert "12M" in win.note

    # Verify Quota and Usage panels build cleanly
    win.show_panel(0)
    win.show_panel(1)
    win.panel.dashboard.select_platform("DeepSeek")
    win.panel.hide()
    win.hide()


def test_deepseek_net_spend_and_all_view(qtbot, tmp_path):
    from datetime import timedelta
    from decimal import Decimal

    store = Store(tmp_path)
    store.set("local_packs", False)
    c = Controller(store)
    today = date.today()
    yday = today - timedelta(days=1)
    y_ts = datetime.combine(yday, datetime.min.time()).timestamp() + 23 * 3600
    t_base = datetime.combine(today, datetime.min.time()).timestamp()

    # Yesterday 23:00: 100.00 -> Today 00:30: 98.50 (spend 1.50)
    # -> Today 02:00: 148.50 (top-up +50.00, excluded!)
    # -> Today 05:00: 146.25 (spend 2.25) => total today spend = 3.75
    c.usage.balances(y_ts, [BalanceItem("CNY", "100.00", "100.00", "0.00")])
    c.usage.balances(t_base + 1800, [BalanceItem("CNY", "98.50", "98.50", "0.00")])
    c.usage.balances(t_base + 7200, [BalanceItem("CNY", "148.50", "148.50", "0.00")])
    c.usage.balances(t_base + 18000, [BalanceItem("CNY", "146.25", "146.25", "0.00")])

    rep = c.usage.deepseek_spend(today, today, "CNY")
    assert rep.total_spend == Decimal("3.75")
    assert rep.topup == Decimal("50.00")
    assert rep.topup_count == 1
    assert rep.latest == Decimal("146.25")
    assert rep.money(rep.total_spend) == "¥3.75"

    # Exchange rate card should NOT appear in "all" view
    win = PetWindow(c)
    qtbot.addWidget(win)
    win.panel.dashboard.platform = "all"
    win.show_panel(1)
    from PySide6.QtWidgets import QLabel

    texts = [lbl.text() for lbl in win.panel.scroll.widget().findChildren(QLabel)]
    assert not any("折算汇率" in t for t in texts)
    assert any("DeepSeek" in t and "余额消费" in t for t in texts)
    win.panel.hide()
    win.hide()


def test_custom_openai_compatible_chat(qtbot, tmp_path, monkeypatch):
    import json

    import httpx

    from tripet.providers import chat as chat_mod
    from tripet.ui.chat import ModelDialog

    secrets = {}
    monkeypatch.setattr(
        chat_mod,
        "set_secret",
        lambda slot, val: secrets.__setitem__(slot, val) if val else secrets.pop(slot, None),
    )
    monkeypatch.setattr(chat_mod, "get_secret", lambda slot: secrets.get(slot, ""))

    # Endpoint normalization
    assert (
        chat_mod.normalize_endpoint("https://api.openai.com/v1/")
        == "https://api.openai.com/v1/chat/completions"
    )
    assert (
        chat_mod.normalize_endpoint("http://127.0.0.1:11434/v1/chat/completions")
        == "http://127.0.0.1:11434/v1/chat/completions"
    )

    store = Store(tmp_path)
    store.set("local_packs", False)

    # Save an OpenAI-compatible model with key stored in credential manager (not SQLite/settings!)
    spec = chat_mod.save_custom_model(
        store,
        name="GPT-4o mini",
        base_url="https://api.openai.com/v1",
        model="gpt-4o-mini",
        requires_key=True,
        key="sk-test-custom-secret",
    )
    assert secrets[spec.secret_slot] == "sk-test-custom-secret"
    # Key must NEVER be stored inside settings JSON
    saved_raw = json.dumps(store.get("chat_models", []))
    assert "sk-test-custom-secret" not in saved_raw

    # Stream against mock OpenAI-compatible server; verify no DeepSeek-only 'thinking' field sent
    seen = {}

    def handle(request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        lines = [
            'data: {"choices":[{"delta":{"content":"你好，"}}]}',
            'data: {"choices":[{"delta":{"content":"自定义模型！"}}]}',
            "data: [DONE]",
        ]
        return httpx.Response(200, text="\n\n".join(lines))

    client = chat_mod.OpenAICompatibleChat(spec, transport=httpx.MockTransport(handle))
    chunks = list(client.stream([{"role": "user", "content": "hi"}]))
    assert chunks == ["你好，", "自定义模型！"]
    assert seen["url"] == "https://api.openai.com/v1/chat/completions"
    assert seen["auth"] == "Bearer sk-test-custom-secret"
    assert seen["body"]["model"] == "gpt-4o-mini"
    assert "thinking" not in seen["body"]

    # Local keyless Ollama model works without API key
    ollama = chat_mod.save_custom_model(
        store,
        name="Ollama Qwen",
        base_url="http://127.0.0.1:11434/v1",
        model="qwen2.5:7b",
        requires_key=False,
        key="",
    )
    client_local = chat_mod.OpenAICompatibleChat(ollama, transport=httpx.MockTransport(handle))
    assert list(client_local.stream([{"role": "user", "content": "local"}])) == [
        "你好，",
        "自定义模型！",
    ]
    assert seen["auth"] is None

    # UI ChatPage lists custom models and updates footer dynamically
    c = Controller(store)
    win = PetWindow(c)
    qtbot.addWidget(win)
    win.show_panel(5)
    ui = win.panel.chat
    ui.reload_models(spec.id)
    assert ui.current_model_id() == spec.id
    assert "自定义 OpenAI 兼容接口" in win.panel.footer.text()

    # Dialog preset populates fields cleanly
    dlg = ModelDialog(ui, store)
    qtbot.addWidget(dlg)
    dlg.apply_preset(1)  # OpenAI preset
    assert "api.openai.com" in dlg.url_edit.text()
    assert dlg.model_edit.text()

    # Delete removes both config and secret
    chat_mod.delete_custom_model(store, spec.id)
    assert spec.secret_slot not in secrets
    assert chat_mod.resolve_model(store, spec.id) is None
    win.panel.hide()
    win.hide()


def test_reset_time_tooltip():
    from tripet.core.models import WindowBucket

    base = datetime(2026, 12, 15, 16, 0).timestamp()
    w_today = WindowBucket("Codex", "5 小时", 50.0, reset=datetime(2026, 12, 15, 17, 15).timestamp())
    assert w_today.reset_tip(now=base) == "将于今日 17:15 重置"

    w_tomorrow = WindowBucket("Codex", "5 小时", 50.0, reset=datetime(2026, 12, 16, 2, 30).timestamp())
    assert w_tomorrow.reset_tip(now=base) == "将于明日 02:30 重置"

    w_week = WindowBucket("Codex", "每周", 80.0, reset=datetime(2026, 12, 21, 10, 15).timestamp())
    assert w_week.reset_tip(now=base) == "将于 12月21日 10:15（周一）重置"

    w_full = WindowBucket("Gemini", "5 小时", 100.0, reset=0)
    assert "满额" in w_full.reset_tip(now=base)


def test_fine_grained_task_behavior_all_pets():
    from tripet.pet.local_packs import Clip, Pack
    from tripet.providers.activity.external import agy_pet_state, dsh_pet_state

    # External scanners classify editing, waiting, working, replying, thinking accurately
    assert (
        agy_pet_state({"type": "PLANNER_RESPONSE", "tool_calls": [{"name": "edit_file"}]}) == "editing"
    )
    assert (
        agy_pet_state({"type": "PLANNER_RESPONSE", "tool_calls": [{"name": "ask_question"}]})
        == "waiting"
    )
    assert (
        agy_pet_state({"type": "PLANNER_RESPONSE", "tool_calls": [{"name": "run_command"}]}) == "working"
    )
    assert (
        agy_pet_state({"type": "PLANNER_RESPONSE", "status": "RUNNING", "response": "hi"}) == "replying"
    )
    assert agy_pet_state({"type": "USER_INPUT"}) == "thinking"

    assert dsh_pet_state({"event": "tool/call", "name": "write_file"}) == "editing"
    assert dsh_pet_state({"event": "tool/call", "name": "run_shell"}) == "working"
    assert dsh_pet_state({"event": "assistant/message"}) == "replying"
    assert dsh_pet_state({"event": "turn/start"}) == "thinking"

    # State separates coarse static action() vs fine-grained pack_mode()
    s = State()
    for task, coarse, fine in (
        ("thinking", "thinking", "thinking"),
        ("working", "working", "working"),
        ("editing", "working", "editing"),
        ("replying", "thinking", "replying"),
        ("waiting", "warning", "waiting"),
        ("error", "warning", "error"),
    ):
        s.task = task
        assert s.action() == coarse
        assert s.pack_mode() == fine

    # Bundled StarCat pack resolves every fine-grained task mode cleanly
    star = tripet_pack(BUNDLED_STARCAT / "manifest.json", STARCAT, origin="bundled")
    for mode in (
        "started",
        "thinking",
        "working",
        "editing",
        "replying",
        "waiting",
        "error",
        "happy",
        "music",
    ):
        assert star.choices(mode), f"StarCat missing {mode}"

    # Minimal custom pack falls back cleanly via ACTION_FALLBACKS
    dummy = Clip("idle", BUNDLED_STARCAT / "idle.webp", "待机")
    work = Clip("working", BUNDLED_STARCAT / "working.webp", "任务")
    warn = Clip("warning", BUNDLED_STARCAT / "warning.webp", "任务")
    minimal = Pack(
        "Custom",
        {"idle": dummy, "working": work, "warning": warn},
        {"working": ("working",), "warning": ("warning",)},
    )
    assert minimal.choices("editing") == ["working"]
    assert minimal.choices("waiting") == ["warning"]
    assert minimal.choices("error") == ["warning"]
    assert minimal.choices("started") == ["working"]


def test_unified_accounts_center(qtbot, tmp_path):
    from PySide6.QtWidgets import QLabel

    from tripet.ui.accounts import AccountsDialog, account_status

    store = Store(tmp_path)
    store.set("local_packs", False)
    c = Controller(store)
    rows = account_status(c)
    assert [r[0] for r in rows] == ["Codex", "Antigravity", "DeepSeek"]

    win = PetWindow(c)
    qtbot.addWidget(win)
    win.show_panel(3)
    texts = [lbl.text() for lbl in win.panel.scroll.widget().findChildren(QLabel)]
    assert "账号与连接" in texts
    assert "DeepSeek · 账户" not in texts
    assert "Antigravity · Google 账号" not in texts

    dlg = AccountsDialog(win.panel)
    qtbot.addWidget(dlg)
    dtexts = [lbl.text() for lbl in dlg.findChildren(QLabel)]
    assert any("Codex" in t for t in dtexts)
    assert any("Antigravity" in t for t in dtexts)
    assert any("DeepSeek" in t for t in dtexts)
    assert any("自定义聊天模型" in t for t in dtexts)
    dlg.close()
    win.panel.hide()
    win.hide()

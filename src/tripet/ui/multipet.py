"""Optional multi-pet coordinator (default single pet; dual/triple with shared backend & relations)."""

from __future__ import annotations

import sqlite3
import time
import weakref
from contextlib import suppress

import pywintypes
from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtGui import QGuiApplication

from tripet.pet.character import BUILTINS, characters
from tripet.pet.local_packs import DRAGON, LEGACY_NAMES, STARCAT, WHALE
from tripet.pet.player import IdleTurns
from tripet.system import desktop

from .companion_window import CompanionWindow

MULTIPET_MODES = {
    "single": "单宠（默认）",
    "dual": "双宠",
    "triple": "三宠",
}

HARNESS_BY_PET = {
    DRAGON: "Codex",
    STARCAT: "Antigravity",
    WHALE: "DeepSeek",
}
PET_BY_HARNESS = {v: k for k, v in HARNESS_BY_PET.items()}

DEFAULT_MULTIPET_CONFIG = {
    "mode": "single",
    "auto_summon": True,
    "idle_throttle": True,
    "pinned": [],
    "hidden": [],
}


def normalize_multipet_config(raw) -> dict:
    data = raw if isinstance(raw, dict) else {}
    mode = str(data.get("mode", "single"))
    if mode not in MULTIPET_MODES:
        mode = "single"
    pinned = []
    for r in data.get("pinned", []) if isinstance(data.get("pinned"), list) else []:
        if isinstance(r, str) and r.strip():
            norm = LEGACY_NAMES.get(r.strip(), r.strip())
            if norm not in pinned:
                pinned.append(norm)
    hidden = []
    for r in data.get("hidden", []) if isinstance(data.get("hidden"), list) else []:
        if isinstance(r, str) and r.strip():
            norm = LEGACY_NAMES.get(r.strip(), r.strip())
            if norm not in hidden:
                hidden.append(norm)
    return {
        "mode": mode,
        "auto_summon": bool(data.get("auto_summon", True)),
        "idle_throttle": bool(data.get("idle_throttle", True)),
        "pinned": pinned[:2],
        "hidden": hidden[:6],
    }


class MultiPetManager(QObject):
    """Coordinates optional secondary pet windows on top of one shared Controller, Tray, and Capsule."""

    def __init__(self, primary):
        super().__init__(primary)
        self.primary = primary
        self.controller = primary.controller
        self.store = primary.controller.store
        self.config = normalize_multipet_config(self.store.get("multipet_config"))
        self.idle_turns = IdleTurns()
        self.companions: dict[str, CompanionWindow] = {}
        self.saved_layout: dict[str, list[int]] = {}
        self._paused = False
        self._last_banter_mono = time.monotonic()
        self._prev_active_roles: set[str] = set()
        self._dismissed_active: set[str] = set()
        self._cowork_partners: dict[str, set[str]] = {}
        self._recent_participants: dict[str, tuple[float, set[str]]] = {}
        # Hold each PySide wrapper while its native screen is attached. Otherwise
        # a later screens() call can wrap the same screen with a different id.
        self._watched_screens: dict[int, QObject] = {}
        self._geometry_retries = 0
        self._relocate = QTimer(self, interval=180, singleShot=True)
        self._relocate.timeout.connect(self.relocate_all)
        app = QGuiApplication.instance()
        if app is not None:
            app.primaryScreenChanged.connect(self._on_screen_change)
            app.screenRemoved.connect(self._on_screen_removed)
            app.screenAdded.connect(self._on_screen_added)
            for screen in app.screens():
                self._watch_screen(screen)

    @property
    def mode(self) -> str:
        return self.config["mode"]

    @property
    def max_secondaries(self) -> int:
        return {"single": 0, "dual": 1, "triple": 2}.get(self.mode, 0)

    def _save(self):
        self.store.set("multipet_config", self.config)

    def _clean_lists(self) -> bool:
        """Keep primary out of secondary lists and keep hidden roles out of pinned slots."""
        primary = self.primary.name
        hidden = [r for r in self.config["hidden"] if r and r != primary]
        hidden_set = set(hidden)
        pinned = [r for r in self.config["pinned"] if r and r != primary and r not in hidden_set][:2]
        if self.mode == "single":
            pinned = []
            hidden = []
        elif self.mode == "dual":
            pinned = pinned[:1]
        if pinned != self.config["pinned"] or hidden != self.config["hidden"]:
            self.config["pinned"] = pinned
            self.config["hidden"] = hidden
            self._save()
            return True
        return False

    def on_primary_changed(self):
        self._dismissed_active.discard(self.primary.name)
        self._clean_lists()
        self.sync()

    def available_secondary_roles(self) -> list[str]:
        opts = list(characters(self.store).keys())
        for name in BUILTINS:
            if name not in opts:
                opts.append(name)
        return [r for r in opts if r != self.primary.name]

    def set_mode(self, mode: str):
        if mode not in MULTIPET_MODES:
            return
        self.config["mode"] = mode
        if mode == "single":
            self.config["pinned"] = []
            self.config["hidden"] = []
            self.saved_layout.clear()
            self._dismissed_active.clear()
            self._cowork_partners.clear()
            self._recent_participants.clear()
        elif mode == "dual":
            self.config["pinned"] = [
                r for r in self.config["pinned"] if r != self.primary.name and r not in self.config["hidden"]
            ][:1]
        self._save()
        self.sync()

    def set_option(self, key: str, value: bool):
        if key not in ("auto_summon", "idle_throttle"):
            return
        self.config[key] = bool(value)
        self._save()
        if key == "idle_throttle":
            for win in self.companions.values():
                win.apply_appearance()
                win.sprite.tick()
        else:
            self.sync()

    def return_to_single(self):
        """One-click fallback to single-pet mode, releasing all secondary windows/timers/caches."""
        self.set_mode("single")

    def summon(self, role: str) -> CompanionWindow | None:
        r = LEGACY_NAMES.get(role, role)
        if not r or r == self.primary.name:
            return None
        self._dismissed_active.discard(r)
        hidden = [x for x in self.config["hidden"] if x != r and x != self.primary.name]
        hidden_set = set(hidden)
        pinned = [
            x for x in self.config["pinned"] if x != r and x != self.primary.name and x not in hidden_set
        ]
        pinned.append(r)
        if self.mode == "single":
            self.config["mode"] = "dual"
        elif self.mode == "dual" and len(pinned) > 1:
            self.config["mode"] = "triple"
        self.config["hidden"] = hidden
        self.config["pinned"] = pinned[-2:]
        self._save()
        existed = r in self.companions
        self.sync()
        win = self.companions.get(r)
        if win is not None and not existed:
            self._emit_interaction("greet", r, self.primary.name)
        return win

    def hide_pet(self, role: str):
        """Temporarily hide one secondary pet while keeping its saved position and releasing resources."""
        r = LEGACY_NAMES.get(role, role)
        if not r or r == self.primary.name:
            return
        self.config["pinned"] = [x for x in self.config["pinned"] if x != r]
        if r not in self.config["hidden"]:
            self.config["hidden"].append(r)
        self._save()
        self._close_companion(r)
        self.primary.sync_primary_task()

    def dismiss(self, role: str):
        """Dismiss a secondary pet: keep its last position, release window/timer/decoder resources."""
        r = LEGACY_NAMES.get(role, role)
        self.config["pinned"] = [x for x in self.config["pinned"] if x != r]
        self.config["hidden"] = [x for x in self.config["hidden"] if x != r]
        plat = HARNESS_BY_PET.get(r)
        if plat and plat in self._active_platform_states():
            self._dismissed_active.add(r)
        self._save()
        self._close_companion(r)
        self.primary.sync_primary_task()

    def promote(self, role: str):
        """Promote a secondary pet to primary while optionally keeping the former primary as secondary."""
        r = LEGACY_NAMES.get(role, role)
        old_primary = self.primary.name
        if not r or r == old_primary:
            return
        was_pinned = r in self.config["pinned"]
        self._close_companion(r)
        self.config["pinned"] = [x for x in self.config["pinned"] if x != r]
        if was_pinned and self.max_secondaries > 0 and old_primary not in self.config["pinned"]:
            self.config["pinned"].insert(0, old_primary)
            self.config["pinned"] = self.config["pinned"][: self.max_secondaries]
        self._save()
        self.primary.pick_pet(r)
        self.sync()

    def _close_companion(self, role: str):
        win = self.companions.pop(role, None)
        if win is not None:
            win.dispose()

    def _active_platform_states(self) -> dict[str, str]:
        """Map platform -> highest-priority active state ordered by explicit focus, waiting, working, thinking."""
        c = self.controller
        c.refresh_focus()
        held_key = c.focus.primary.key if c.focus.primary else None
        raw: dict[str, tuple[str, tuple]] = {}

        for plat in {row.platform for row in c.focus.rows}:
            picked = c.focus.pick_for_platform(plat)
            if picked is not None:
                explicit = 0 if (c.focus.pinned is not None and picked.key == c.focus.pinned) else 1
                held = 0 if (held_key is not None and picked.key == held_key) else 1
                role = PET_BY_HARNESS.get(plat, "")
                on_screen = 0 if role in self.companions else 1
                raw[plat] = (picked.state, (explicit, picked.rank, held, on_screen, picked.started, plat))

        for plat, st in c.ext_states.items():
            if plat not in raw:
                rank = 0 if st == "waiting" else (2 if st in ("thinking", "replying") else 1)
                role = PET_BY_HARNESS.get(plat, "")
                on_screen = 0 if role in self.companions else 1
                raw[plat] = (st, (1, rank, 1, on_screen, float("inf"), plat))

        for plat, srcs in c.sources.items():
            if srcs and plat not in raw:
                role = PET_BY_HARNESS.get(plat, "")
                on_screen = 0 if role in self.companions else 1
                raw[plat] = ("working", (1, 1, 1, on_screen, float("inf"), plat))

        return {plat: item[0] for plat, item in sorted(raw.items(), key=lambda kv: kv[1][1])}

    def _desired_roles(self, active_platforms: dict[str, str]) -> list[str]:
        cap = self.max_secondaries
        if cap <= 0:
            return []
        hidden = set(self.config["hidden"])
        result: list[str] = []
        for r in self.config["pinned"]:
            if r != self.primary.name and r not in hidden and r not in result:
                result.append(r)
                if len(result) >= cap:
                    return result
        if self.config.get("auto_summon", True):
            for plat in active_platforms:
                r = PET_BY_HARNESS.get(plat)
                if (
                    r
                    and r != self.primary.name
                    and r not in hidden
                    and r not in self._dismissed_active
                    and r not in result
                ):
                    result.append(r)
                    if len(result) >= cap:
                        return result
        return result

    def _should_show_companions(self) -> bool:
        return (
            not self._paused
            and not self.primary.closing
            and self.primary.isVisible()
            and not self.primary.sleeping
            and not self.primary.stashed
            and not self.primary.behavior.covered
        )

    def sync_visibility(self):
        """Reconcile existing secondary windows with primary visibility and pause state."""
        show = self._should_show_companions()
        headless = self.primary.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        for win in self.companions.values():
            if headless:
                win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
            if show:
                if not win.isVisible():
                    win.clamp()
                    win.show()
            elif win.isVisible():
                win.hide()

    def sync(self, *, update_primary: bool = True):
        if self.primary.closing:
            self.close_all()
            return
        self._clean_lists()
        active_platforms = self._active_platform_states()
        # Clear dismissal suppression once that platform returns to idle.
        for role in list(self._dismissed_active):
            plat = HARNESS_BY_PET.get(role)
            if not plat or plat not in active_platforms:
                self._dismissed_active.discard(role)

        desired = self._desired_roles(active_platforms)
        desired_set = set(desired)

        # Dispose removed or primary-colliding secondary windows immediately.
        for existing in list(self.companions):
            if existing not in desired_set:
                self._close_companion(existing)

        # Create newly required secondary windows.
        for role in desired:
            if role not in self.companions:
                win = CompanionWindow(self.primary, self, role)
                self.companions[role] = win

        # Always reconcile visibility for both newly created and startup-restored companions.
        self.sync_visibility()

        # Sync each secondary pet's action state from its own platform (never duplicating primary queries).
        active_roles: set[str] = set()
        primary_plat = HARNESS_BY_PET.get(self.primary.name)
        if primary_plat and primary_plat in active_platforms:
            active_roles.add(self.primary.name)

        for role, win in self.companions.items():
            plat = HARNESS_BY_PET.get(role)
            st = active_platforms.get(plat, "idle") if plat else "idle"
            win.set_task_state(st)
            if st != "idle":
                active_roles.add(role)

        # Preserve real cowork participants briefly when a pet finishes and exits before alert delivery.
        now_m = time.monotonic()
        for role, (stamp, _) in list(self._recent_participants.items()):
            if now_m - stamp > 15.0:
                self._recent_participants.pop(role, None)
        for finished_role in self._prev_active_roles - active_roles:
            partners = self._cowork_partners.pop(finished_role, set())
            if partners:
                self._recent_participants[finished_role] = (now_m, set(partners))
        if len(active_roles) == 1:
            only_role = next(iter(active_roles))
            if only_role not in self._prev_active_roles:
                self._cowork_partners.pop(only_role, None)
                self._recent_participants.pop(only_role, None)

        # Update pet-to-pet cowork relation when multiple pets work simultaneously.
        if len(active_roles) >= 2:
            for role in active_roles:
                self._cowork_partners.setdefault(role, set()).update(active_roles - {role})
            if active_roles != self._prev_active_roles:
                ordered = sorted(active_roles)
                bucket = int(time.time() // 300)
                for i, a in enumerate(ordered):
                    for b in ordered[i + 1 :]:
                        self.controller.relations.record_cowork(a, b, f"{a}-{b}-{bucket}")
        self._prev_active_roles = active_roles
        if update_primary:
            self.primary.sync_primary_task()

    def on_task_completed(self, platform: str, event_id: str = ""):
        """Celebrate collaboratively only for actual cowork participants, deduplicated by event_id."""
        if self._paused or self.mode == "single":
            return
        finisher = PET_BY_HARNESS.get(platform)
        if not finisher:
            return
        partners = set(self._cowork_partners.pop(finisher, set()))
        recent = self._recent_participants.pop(finisher, None)
        if recent and time.monotonic() - recent[0] <= 15.0:
            partners.update(recent[1])
        partners.discard(finisher)
        if not partners:
            return
        on_screen = [self.primary.name, *self.companions.keys()]
        partner = next((r for r in on_screen if r in partners), min(partners))
        ev = event_id or f"{platform}:{int(time.time())}"
        self._emit_interaction("celebrate", finisher, partner, event_id=ev)

    def on_pet_touched(self, role: str):
        if not self.companions or self._paused:
            return
        on_screen = [self.primary.name, *self.companions.keys()]
        partner = next((r for r in on_screen if r != role), None)
        if partner:
            self._emit_interaction("banter", role, partner)

    def maybe_banter(self):
        """Occasional idle local-template banter respecting proactive DND, daily cap, and min interval."""
        if not self.companions:
            return
        pro = self.controller.proactive
        dt = pro.clock()
        now_m = time.monotonic()
        suppressed = bool(
            self._paused
            or self.primary.sleeping
            or self.primary.stashed
            or self.primary.behavior.covered
            or self.primary.behavior.edge
        )
        if suppressed or pro.in_dnd(dt):
            self._last_banter_mono = now_m
            return
        if self.controller.focus.primary is not None or self.primary.note:
            return
        if not pro.can_send_lifestyle(now=dt):
            return
        if now_m - self._last_banter_mono < 180.0:
            return
        if any(w.sprite.state.task != "idle" for w in self.companions.values()):
            return
        self._last_banter_mono = now_m
        partner = next(iter(self.companions))
        if self._emit_interaction("banter", self.primary.name, partner):
            ev_id = f"banter:{dt:%Y-%m-%d}:{int(dt.timestamp())}:{self.primary.name}:{partner}"
            pro.record_lifestyle_sent(ev_id, now=dt)

    def _emit_interaction(
        self, kind: str, speaker: str, partner: str, *, event_id: str | None = None
    ) -> bool:
        inter = self.controller.relations.interact(kind, speaker, partner, event_id=event_id)
        if inter is None:
            return False
        flash = "happy" if kind == "celebrate" else "touch"
        shown_s = self._show_role_line(inter.speaker, inter.speaker_line, flash=flash)
        shown_p = self._show_role_line(inter.partner, inter.partner_line, flash=flash)
        return shown_s or shown_p

    def _show_role_line(self, role: str, text: str, *, flash: str = "touch") -> bool:
        if role == self.primary.name:
            if not self.primary.note and self.controller.focus.primary is None:
                self.primary.note = text
                self.primary.note_kind = "note"
                self.primary.note_timer.start(4200)
                self.primary.sprite.state.flash(flash, 2.0)
                self.primary.sync_bubble()
                self.primary.update()
                return True
            return False
        if role in self.companions:
            win = self.companions[role]
            if win.sprite.state.task == "idle":
                win.sprite.state.flash(flash, 2.0)
            win.show_note(text)
            return True
        return False

    def gather(self):
        """Gather all secondary pets neatly beside the primary pet, saving previous layout first."""
        if not self.companions:
            return
        if not self.saved_layout:
            self.saved_layout = {r: [w.x(), w.y()] for r, w in self.companions.items()}
        occupied = [self.primary.geometry()]
        for idx, win in enumerate(self.companions.values(), start=1):
            win.expand()
            win.place_beside_primary(offset_index=idx, occupied=occupied)
            occupied.append(win.geometry())
        partner = next(iter(self.companions))
        self._emit_interaction("greet", self.primary.name, partner)

    def restore_layout(self):
        """Restore secondary pets to their saved pre-gather positions, clamped to active screens."""
        if not self.companions:
            return
        for role, win in self.companions.items():
            win.expand()
            pos = self.saved_layout.get(role) or self.store.get(f"multipet/pos/{role}")
            if isinstance(pos, list) and len(pos) == 2:
                win.move(int(pos[0]), int(pos[1]))
            win.clamp()
            win.save_position(snap=False)
        self.saved_layout.clear()

    def _watch_screen(self, screen):
        if screen is None:
            return
        sid = id(screen)
        if sid in self._watched_screens:
            return
        self._watched_screens[sid] = screen
        if hasattr(screen, "logicalDotsPerInchChanged"):
            screen.logicalDotsPerInchChanged.connect(self._on_screen_change)
        screen.geometryChanged.connect(self._on_screen_change)
        screen.availableGeometryChanged.connect(self._on_screen_change)
        # A screen can outlive the whole pet window. Do not retain its controller.
        owner = weakref.ref(self)

        def forget(_=None):
            manager = owner()
            if manager is not None:
                manager._watched_screens.pop(sid, None)

        screen.destroyed.connect(forget)

    def _on_screen_added(self, screen):
        self._watch_screen(screen)
        self.schedule_relocation()

    def _on_screen_removed(self, screen):
        if self._watched_screens.pop(id(screen), None) is not None:
            with suppress(RuntimeError):
                if hasattr(screen, "logicalDotsPerInchChanged"):
                    screen.logicalDotsPerInchChanged.disconnect(self._on_screen_change)
                screen.geometryChanged.disconnect(self._on_screen_change)
                screen.availableGeometryChanged.disconnect(self._on_screen_change)
        self.schedule_relocation()

    def _on_screen_change(self, _value=None):
        self.schedule_relocation()

    def schedule_relocation(self):
        self._geometry_retries = 0
        self._relocate.start()

    def relocate_all(self):
        """Correct visible bounds for primary and all secondary pets after screen disconnect/resize."""
        self._relocate.stop()
        if self.primary.closing:
            return
        # Qt can briefly expose an empty placeholder during a monitor handoff.
        # Never clamp to it or overwrite the last valid desktop positions.
        areas = [screen.availableGeometry() for screen in QGuiApplication.screens()]
        if not areas or any(area.isEmpty() for area in areas):
            if self._geometry_retries < 6:
                self._geometry_retries += 1
                self._relocate.start()
            return
        if self.primary.sprite.press is not None or self.primary.press is not None or any(
            win.press is not None or win.sprite.press is not None for win in self.companions.values()
        ):
            self._relocate.start()
            return
        self.primary.behavior.expand()
        if not any(area.contains(self.primary.geometry()) for area in areas):
            self.primary.clamp()
        if self.primary.bubble.isVisible():
            self.primary.bubble.reposition()
        positions = {}
        for win in self.companions.values():
            win.expand()
            if any(area.contains(win.geometry()) for area in areas):
                continue
            before = win.pos()
            win.clamp()
            if win.pos() != before:
                positions[win._pos_key()] = [win.x(), win.y()]
        if positions:
            persist = self.store.position_batch(positions)
            diagnostics = self.controller.diagnostics

            def save():
                try:
                    persist()
                except sqlite3.Error:
                    diagnostics.log_exception("screen_positions")

            self.controller.pool.start(save)

    def pause(self, flag: bool):
        self._paused = bool(flag)
        self.sync_visibility()

    def apply_appearance(self):
        for win in self.companions.values():
            win.apply_layout()
            win.apply_appearance()
            win.clamp()

    def reload_packs(self):
        for win in self.companions.values():
            win.load_character()

    def apply_passthrough(self, win: CompanionWindow):
        enabled = bool(self.primary.behavior.flags.get("passthrough"))
        if enabled and win.testAttribute(Qt.WidgetAttribute.WA_WState_Created):
            with suppress(pywintypes.error):
                desktop.mouse_passthrough(int(win.winId()), True)

    def set_passthrough(self, enabled: bool):
        for win in self.companions.values():
            if win.testAttribute(Qt.WidgetAttribute.WA_WState_Created) or (enabled and win.isVisible()):
                with suppress(pywintypes.error):
                    desktop.mouse_passthrough(int(win.winId()), bool(enabled))

    def close_all(self):
        self._relocate.stop()
        for role in list(self.companions):
            self._close_companion(role)

    def metrics(self) -> dict:
        """Return live multi-pet resource counters for benchmarking and acceptance checks."""
        sec_cache = sum(w.sprite.cache_bytes() for w in self.companions.values())
        sprites = [self.primary.sprite, *(w.sprite for w in self.companions.values())]
        stores = [s.player.loop_store for s in sprites if s.player]
        sec_paints = sum(w.sprite.paint_count for w in self.companions.values())
        sec_timers = sum(int(w.sprite.timer.isActive()) for w in self.companions.values())
        return {
            "mode": self.mode,
            "pet_count": 1 + len(self.companions),
            "secondary_count": len(self.companions),
            "secondary_roles": list(self.companions.keys()),
            "primary_cache_bytes": self.primary.sprite.cache_bytes(),
            "secondary_cache_bytes": sec_cache,
            "total_cache_bytes": self.primary.sprite.cache_bytes() + sec_cache,
            "temp_frame_bytes": sum(store.size for store in stores),
            "frame_index_bytes": sum(len(buf) for store in stores for buf in store.offsets.values()),
            "temp_frame_hits": sum(store.hits for store in stores),
            "primary_paint_count": self.primary.sprite.paint_count,
            "secondary_paint_count": sec_paints,
            "total_paint_count": self.primary.sprite.paint_count + sec_paints,
            "active_sprite_timers": int(self.primary.sprite.timer.isActive()) + sec_timers,
            "secondary_active_timers": sec_timers,
        }

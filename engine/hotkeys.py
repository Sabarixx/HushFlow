"""
engine/hotkeys.py - Deterministic Push-to-Talk & Hands-Free State Machine
"""

from core.constants import (
    DOUBLE_TAP_GAP_SEC,
    LOCK_STOP_GUARD_SEC,
    MAX_LOCKED_SEC,
    PTT_GRACE_SEC,
    PTT_TAP_MAX_SEC,
    TOGGLE_DEBOUNCE_SEC,
)


class HotkeyStateController:
    """
    Deterministic state machine unifying Push-to-Talk, Double-Tap Alt Lock
    (Hands-Free), Ctrl+Alt+Space toggle, and floating HUD Done/Discard actions.
    """

    def __init__(
        self,
        tap_max_sec: float = PTT_TAP_MAX_SEC,
        double_tap_gap_sec: float = DOUBLE_TAP_GAP_SEC,
        ptt_grace_sec: float = PTT_GRACE_SEC,
        long_hold_grace_sec: float = None,
        toggle_debounce_sec: float = TOGGLE_DEBOUNCE_SEC,
        lock_stop_guard_sec: float = LOCK_STOP_GUARD_SEC,
        max_locked_sec: float = MAX_LOCKED_SEC,
    ):
        self.tap_max_sec = tap_max_sec
        self.double_tap_gap_sec = double_tap_gap_sec
        self.ptt_grace_sec = ptt_grace_sec
        self.long_hold_grace_sec = ptt_grace_sec if long_hold_grace_sec is None else long_hold_grace_sec
        self.toggle_debounce_sec = toggle_debounce_sec
        self.lock_stop_guard_sec = lock_stop_guard_sec
        self.max_locked_sec = max_locked_sec

        self.mode = "idle"  # "idle" | "ptt" | "locked"
        self._prev_hotkey_down = False
        self._prev_toggle_down = False
        self._prev_esc_down = False
        self._ptt_start_time = -10.0
        self._ptt_press_time = None
        self._ptt_release_time = None
        self._last_hold_dur = 0.0
        self._last_short_tap_release_time = None
        self._last_toggle_time = -10.0
        self._lock_engaged_time = -10.0
        self._await_lock_release = False

    def _reset_to_idle(self, clear_tap_history: bool = True):
        self.mode = "idle"
        self._ptt_press_time = None
        self._ptt_release_time = None
        self._last_hold_dur = 0.0
        self._await_lock_release = False
        if clear_tap_history:
            self._last_short_tap_release_time = None

    def _engage_lock(self, now: float):
        self.mode = "locked"
        self._await_lock_release = True
        self._lock_engaged_time = now
        self._ptt_release_time = None
        self._last_short_tap_release_time = None

    def step(
        self,
        now: float,
        hotkey_down: bool,
        toggle_down: bool,
        esc_down: bool,
        config: dict,
        pill_action: str = None,
    ) -> str:
        """Advance state by one tick and return action: none|start_ptt|start_locked|upgrade_to_locked|transcribe|cancel."""
        hotkey_edge = hotkey_down and not self._prev_hotkey_down
        hotkey_fall = (not hotkey_down) and self._prev_hotkey_down
        toggle_edge = toggle_down and not self._prev_toggle_down
        esc_edge = esc_down and not self._prev_esc_down

        self._prev_hotkey_down = hotkey_down
        self._prev_toggle_down = toggle_down
        self._prev_esc_down = esc_down

        double_tap_enabled = bool(config.get("double_tap_lock", True))
        toggle_enabled = bool(config.get("hands_free_toggle_enabled", True))

        # 1. Explicit HUD floating pill buttons (Done -> transcribe, X -> discard)
        if pill_action == "cancel" and self.mode in ("ptt", "locked"):
            self._reset_to_idle(clear_tap_history=True)
            return "cancel"
        if pill_action == "finish" and self.mode in ("ptt", "locked"):
            self._reset_to_idle(clear_tap_history=True)
            return "transcribe"

        # 2. Hands-Free toggle chord [Ctrl + Alt + Space]
        if toggle_enabled and toggle_edge and (now - self._last_toggle_time) > self.toggle_debounce_sec:
            self._last_toggle_time = now
            if self.mode == "idle":
                self._engage_lock(now)
                return "start_locked"
            if self.mode == "ptt" and (now - self._ptt_start_time) <= self.toggle_debounce_sec:
                self._engage_lock(now)
                return "upgrade_to_locked"
            self._reset_to_idle(clear_tap_history=True)
            return "transcribe"

        # 3. Active Locked Hands-Free listening
        if self.mode == "locked":
            if self._await_lock_release:
                if not hotkey_down and not toggle_down:
                    self._await_lock_release = False
            else:
                if (now - self._lock_engaged_time) >= self.max_locked_sec:
                    self._reset_to_idle(clear_tap_history=True)
                    return "transcribe"
                if (now - self._lock_engaged_time) >= self.lock_stop_guard_sec:
                    if esc_edge or (hotkey_edge and not toggle_down):
                        self._reset_to_idle(clear_tap_history=True)
                        return "transcribe"
            return "none"

        # 4. Active Push-to-Talk hold
        if self.mode == "ptt":
            if hotkey_down:
                if hotkey_edge:
                    self._ptt_press_time = now
                    if (
                        double_tap_enabled
                        and self._last_short_tap_release_time is not None
                        and (now - self._last_short_tap_release_time) <= self.double_tap_gap_sec
                    ):
                        self._engage_lock(now)
                        return "upgrade_to_locked"
                self._ptt_release_time = None
                return "none"

            if hotkey_fall:
                self._ptt_release_time = now
                hold_dur = now - (self._ptt_press_time if self._ptt_press_time is not None else now)
                self._last_hold_dur = hold_dur
                self._last_short_tap_release_time = now if hold_dur <= self.tap_max_sec else None

            active_grace = self.long_hold_grace_sec if self._last_hold_dur > self.tap_max_sec else self.ptt_grace_sec
            if self._ptt_release_time is not None and (now - self._ptt_release_time) >= active_grace:
                self._reset_to_idle(clear_tap_history=False)
                return "transcribe"
            return "none"

        # 5. Idle state
        if hotkey_edge:
            if (
                double_tap_enabled
                and self._last_short_tap_release_time is not None
                and (now - self._last_short_tap_release_time) <= self.double_tap_gap_sec
            ):
                self._engage_lock(now)
                return "start_locked"
            self.mode = "ptt"
            self._ptt_start_time = now
            self._ptt_press_time = now
            self._ptt_release_time = None
            return "start_ptt"

        return "none"

"""
engine/dictation.py - Dictation State Machine & Session Handling

Handles:
- Push-to-Talk and Hands-Free state transitions
- Hotkey processing via HotkeyStateController
- Transcription pipeline (finish -> cleanup -> paste)
- QuickFix integration
"""

import time
import logging
import threading

from app_paths import APP_NAME, USER_DATA_DIR
from core.constants import QUICKFIX_WINDOW_SEC
from core.constants import LONG_HOLD_GRACE_SEC
from engine.hotkeys import HotkeyStateController
from platform_compat import (
    is_hotkey_combo_down,
    is_toggle_combo_down,
    is_escape_pressed,
    is_quickfix_combo_down,
    wait_modifiers_released,
    capture_active_window,
    get_window_title,
    restore_window_focus,
)
from security_utils import safe_error_summary
from security_utils import classify_window_category, copy_private_clipboard, send_text_unicode
from platform_compat import send_paste_shortcut
from core.logging_utils import LocalMetricsTracker
from smart_cleanup import apply_smart_cleanup
from quick_fix import spawn_quick_fix, record_correction_and_learn
from asr_pipeline import is_audio_silent, is_hallucination_or_empty, encode_wav_bytes
from app_paths import load_config, save_config, harden_path_acl


class DictationManager:
    """Manages dictation state machine and transcription workflow."""

    def __init__(
        self,
        audio_manager,
        model_manager,
        ipc_manager,
        tray_manager,
        hud_getter,
        config_getter,
        metrics: LocalMetricsTracker,
        shutdown_flag,
    ):
        self.audio_manager = audio_manager
        self.model_manager = model_manager
        self.ipc_manager = ipc_manager
        self.tray_manager = tray_manager
        self.hud_getter = hud_getter
        self.config_getter = config_getter
        self.metrics = metrics
        self.shutdown_flag = shutdown_flag

        self.controller = HotkeyStateController(long_hold_grace_sec=LONG_HOLD_GRACE_SEC)
        self.is_recording = False
        self.is_hands_free = False
        self.locked_target_hwnd = None
        self.last_dictation_event = {
            "text": "",
            "wav_path": "",
            "hwnd": None,
            "window_title": "",
            "timestamp": 0,
        }
        self._last_hud_watchdog = 0

    def _capture_active_target_hwnd(self):
        """Get foreground window, avoiding HUD window."""
        hud = self.hud_getter()
        try:
            fg = capture_active_window()
            if fg and (not hud or not hud.hwnd or fg != hud.hwnd):
                return fg
        except Exception:
            pass
        return self.locked_target_hwnd

    def _safe_tray_update(self, state: str, title: str):
        if self.tray_manager:
            self.tray_manager.update_state(state, title)

    def _set_hud_state(self, state: str, locked: bool = False, text: str = None):
        hud = self.hud_getter()
        if hud:
            if state == "recording":
                hud.set_state("recording", locked=locked)
            elif state == "transcribing":
                hud.set_state("transcribing")
            elif state == "done":
                hud.set_state("done", text=text)
            else:
                hud.set_state("idle")

    def _notify_studio(self, payload: dict):
        self.ipc_manager.notify_studio(payload)

    def _paste_text(self, text: str, target_hwnd=None):
        if not text:
            return

        wait_modifiers_released(0.35)
        time.sleep(0.015)

        old_clipboard = None
        config = self.config_getter()
        use_zero_clip = bool(config.get("zero_clipboard_typing", False))
        if not use_zero_clip:
            try:
                import pyperclip
                old_clipboard = pyperclip.paste()
            except Exception:
                pass

        if target_hwnd and restore_window_focus(target_hwnd):
            time.sleep(0.02)

        from platform_compat import IS_WINDOWS
        if use_zero_clip:
            if IS_WINDOWS and send_text_unicode(text):
                return
            if IS_WINDOWS:
                logging.warning("Zero-clipboard SendInput typing failed.")
                return

        try:
            copy_private_clipboard(text)
            time.sleep(0.02)
            send_paste_shortcut()
            time.sleep(0.03)
        except Exception as e:
            logging.warning(f"Clipboard paste failed: {safe_error_summary(e)}")

        def _restore_clipboard():
            try:
                time.sleep(0.20)
                copy_private_clipboard(old_clipboard if old_clipboard is not None else "")
            except Exception:
                pass

        threading.Thread(target=_restore_clipboard, daemon=True).start()

    def process_hotkeys(self):
        """Process hotkey state and return action if any."""
        now = time.time()
        hotkey_active = is_hotkey_combo_down(self.config_getter().get("hotkey", "ctrl+alt"))
        toggle_active = is_toggle_combo_down()
        esc_pressed = is_escape_pressed()
        pill_action = None  # HUD pill action would come from HUD callback

        action = self.controller.step(
            now,
            hotkey_down=hotkey_active,
            toggle_down=toggle_active,
            esc_down=esc_pressed,
            config=self.config_getter(),
            pill_action=pill_action,
        )
        return action

    def run_loop_iteration(self):
        """Run one iteration of the main loop. Returns True if should continue."""
        if self.shutdown_flag.is_set():
            return False

        now = time.time()

        # Handle mic reload flag
        if self.audio_manager.reload_flag.is_set() and not self.is_recording:
            self.audio_manager.reload_flag.clear()
            try:
                self.audio_manager.reload_stream(self.config_getter())
                logging.info("Audio input stream reloaded cleanly.")
            except Exception as exc:
                logging.warning(f"Failed reloading mic stream: {exc}")

        # HUD watchdog
        hud = self.hud_getter()
        if hud and (now - self._last_hud_watchdog > 1.0):
            self._last_hud_watchdog = now
            hud.ensure_alive()

        # Process hotkeys
        action = self.process_hotkeys()

        if action == "start_ptt":
            self._handle_start_ptt()
        elif action == "start_locked":
            self._handle_start_locked()
        elif action == "upgrade_to_locked":
            self._handle_upgrade_to_locked()
        elif action == "cancel" and self.is_recording:
            self._handle_cancel()
        elif action == "transcribe" and self.is_recording:
            self._handle_transcribe()

        # Check QuickFix Hotkey [Alt + Z]
        if is_quickfix_combo_down() and not self.is_recording:
            self._handle_quickfix()

        time.sleep(0.016)
        return True

    def _handle_start_ptt(self):
        self.model_manager.set_dictation_active(True)
        self.locked_target_hwnd = self._capture_active_target_hwnd()
        self.audio_manager.start_recording(self.config_getter(), self.locked_target_hwnd)
        self.is_hands_free = False
        self.is_recording = True
        from platform_compat import play_tone_async
        play_tone_async(900, 60)
        self._notify_studio({"type": "state", "state": "recording", "locked": False})
        self._set_hud_state("recording", locked=False)
        self._safe_tray_update("recording", f"{APP_NAME} — Listening...")

    def _handle_start_locked(self):
        self.model_manager.set_dictation_active(True)
        self.locked_target_hwnd = self._capture_active_target_hwnd()
        self.audio_manager.start_recording(self.config_getter(), self.locked_target_hwnd)
        self.is_hands_free = True
        self.is_recording = True
        from platform_compat import play_tone_async
        play_tone_async(1180, 75)
        self._notify_studio({"type": "state", "state": "recording", "locked": True})
        self._set_hud_state("recording", locked=True)
        self._safe_tray_update("recording", f"{APP_NAME} — Hands-Free Locked")

    def _handle_upgrade_to_locked(self):
        # Keep all audio & live streaming session already started on Tap 1 intact
        self.is_hands_free = True
        self.is_recording = True
        from platform_compat import play_tone_async
        play_tone_async(1180, 75)
        self._notify_studio({"type": "state", "state": "recording", "locked": True})
        self._set_hud_state("recording", locked=True)
        self._safe_tray_update("recording", f"{APP_NAME} — Hands-Free Locked")

    def _handle_cancel(self):
        self.is_recording = False
        self.is_hands_free = False
        sess = self.audio_manager.cancel_recording()
        self.model_manager.set_dictation_active(False)
        self.model_manager.apply_pending_model_switch()
        from platform_compat import play_tone_async
        play_tone_async(420, 55)
        self._set_hud_state("idle")
        self._notify_studio({"type": "state", "state": "idle"})
        self._safe_tray_update("idle", f"{APP_NAME} — Ready")

    def _handle_transcribe(self):
        self.is_recording = False
        self.is_hands_free = False
        sess = self.audio_manager.stop_recording()

        from platform_compat import play_tone_async
        play_tone_async(650, 60)
        self._notify_studio({"type": "state", "state": "transcribing"})
        self._set_hud_state("transcribing")
        self._safe_tray_update("transcribing", f"{APP_NAME} — Transcribing...")

        try:
            if sess is not None:
                t_rel = time.perf_counter()
                raw_text, audio_data, duration_sec, backend_used = sess.finish()
                rel_ms = (time.perf_counter() - t_rel) * 1000.0
                if getattr(sess, "dropped_frames", 0):
                    self.metrics.increment("audio_callback_drops", sess.dropped_frames)

                if len(audio_data) == 0 or is_audio_silent(audio_data, duration_sec):
                    self._set_hud_state("idle")
                    self._notify_studio({"type": "state", "state": "idle"})
                elif raw_text and not is_hallucination_or_empty(raw_text):
                    config = self.config_getter()
                    lvl = config.get("cleanup_level", self.model_manager.CLEANUP_LEVEL).lower()
                    cleaned_text = apply_smart_cleanup(raw_text, level=lvl, config=config)
                    self.metrics.record_dictation(backend_used, duration_sec, rel_ms, len(cleaned_text))
                    logging.info(
                        f"Transcribed ({duration_sec:.1f}s audio, {rel_ms:.0f}ms post-release, {backend_used}): len={len(cleaned_text)}"
                    )

                    target_hwnd = self._capture_active_target_hwnd() or self.locked_target_hwnd
                    target_title = get_window_title(target_hwnd)

                    # Strictly honor save_training_audio opt-in
                    last_wav_snapshot = None
                    if config.get("save_training_audio", False):
                        last_wav_snapshot = os.path.join(USER_DATA_DIR, f".hushflow_last_{int(time.time())}.wav")
                        try:
                            with open(last_wav_snapshot, "wb") as wf:
                                wf.write(encode_wav_bytes(audio_data, config.get("sample_rate", 16000)))
                            harden_path_acl(last_wav_snapshot, is_dir=False)
                        except Exception:
                            last_wav_snapshot = None

                    self.last_dictation_event = {
                        "text": cleaned_text,
                        "wav_path": last_wav_snapshot,
                        "hwnd": target_hwnd,
                        "window_category": classify_window_category(target_title),
                        "window_title": "",
                        "timestamp": time.time(),
                    }

                    self._paste_text(cleaned_text, target_hwnd=target_hwnd)
                    self._notify_studio({
                        "type": "transcript",
                        "raw": raw_text,
                        "cleaned": cleaned_text,
                        "backend": backend_used,
                        "latency_ms": round(rel_ms),
                        "ts": time.strftime("%H:%M:%S"),
                    })
                    self._set_hud_state("done", text="Done")
                else:
                    self.metrics.increment("dictations_failed")
                    self._set_hud_state("idle")
                    self._notify_studio({"type": "state", "state": "idle"})
            else:
                self._set_hud_state("idle")
                self._notify_studio({"type": "state", "state": "idle"})
        finally:
            self.model_manager.set_dictation_active(False)
            self.model_manager.apply_pending_model_switch()

        self._safe_tray_update("idle", f"{APP_NAME} — Ready")

    def _handle_quickfix(self):
        if self.last_dictation_event.get("text") and (time.time() - self.last_dictation_event.get("timestamp", 0) < QUICKFIX_WINDOW_SEC):
            orig_to_fix = self.last_dictation_event["text"]
            self.last_dictation_event["timestamp"] = 0

            def handle_correction_submitted(corrected_text):
                learned = record_correction_and_learn(self.last_dictation_event, corrected_text, self.config_getter())
                self.config_getter()
                lbl = f"Learned: {learned[0]}" if learned else "Lexicon Updated"
                self._set_hud_state("done", text=lbl)
                self._notify_studio({"type": "lexicon_updated"})

            spawn_quick_fix(orig_to_fix, handle_correction_submitted)
            time.sleep(0.35)

    def cleanup(self):
        """Cleanup on shutdown."""
        if self.is_recording:
            self.audio_manager.cancel_recording()
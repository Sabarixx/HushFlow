"""
engine/audio.py - Audio Stream Management & VAD Session Handling

Handles:
- Audio input stream lifecycle (open/reload/close)
- VAD session creation and management
- Audio callback (lock-free feed to VAD)
- HUD audio level updates
"""

import os
import logging
import threading
import time

import numpy as np

try:
    import sounddevice as sd
except (ImportError, OSError):
    sd = None

from app_paths import USER_DATA_DIR
from core.constants import SAMPLE_RATE
from core.constants import AUDIO_BLOCKSIZE, CHANNELS
from asr_pipeline import ASREngine, StreamingVADSession
from app_paths import get_input_devices
from security_utils import safe_error_summary
from core.logging_utils import LocalMetricsTracker


class AudioManager:
    """Manages audio input stream and VAD sessions."""

    def __init__(self, asr_engine: ASREngine, metrics: LocalMetricsTracker, hud=None):
        self.asr_engine = asr_engine
        self.metrics = metrics
        self.hud = hud

        self.stream = None
        self.temp_wav = os.path.join(USER_DATA_DIR, ".fallback_tmp.wav")

        # Session management
        self.active_session = None
        self.session_lock = threading.Lock()
        self.is_recording = False

    def _start_new_session(self, config: dict):
        """Create a new StreamingVADSession for the current dictation."""
        prompt = self._get_active_window_prompt(config)
        streaming_on = bool(config.get("streaming_vad_enabled", True))
        sess = StreamingVADSession(
            engine=self.asr_engine,
            config=config,
            base_prompt=prompt,
            temp_wav_path=self.temp_wav,
            sample_rate=SAMPLE_RATE,
            enabled=streaming_on,
        )
        with self.session_lock:
            self.active_session = sess

    def _get_active_window_prompt(self, config: dict) -> str:
        """Detect foreground window context and combine with custom lexicon terms."""
        from platform_compat import get_window_title, capture_active_window
        title = get_window_title(capture_active_window()).lower()

        base_priming = "Clear English speech dictation. Accurate punctuation, technical terminology, and natural phrasing."
        coding_indicators = [
            "code", "visual studio", "terminal", "powershell", "cmd", "bash", "sublime",
            "git", "intellij", "pycharm", ".py", ".ts", ".js", ".cpp", ".rs",
        ]
        comm_indicators = ["slack", "teams", "outlook", "chrome", "edge", "firefox", "discord", "mail", "whatsapp"]

        domain_terms = []
        if any(ind in title for ind in coding_indicators):
            domain_terms = ["Python", "PowerShell", "JSON", "API", "Git", "function", "variable", "CLI", "terminal", "async", "def", "class", "return", "import"]
        elif any(ind in title for ind in comm_indicators):
            domain_terms = ["email", "meeting", "schedule", "calendar", "message", "project", "client", "deadline", "regards"]

        custom_vocab = config.get("custom_vocabulary", [])
        rep_targets = list(config.get("word_replacements", {}).values())

        all_prompts = [base_priming]
        if domain_terms:
            all_prompts.append(", ".join(domain_terms))
        if custom_vocab:
            all_prompts.append(", ".join(custom_vocab))
        if rep_targets:
            all_prompts.append(", ".join(rep_targets))

        return " ".join(all_prompts)

    def open_stream(self, config: dict):
        """Open audio input stream with fallback attempts."""
        if sd is None:
            logging.error("PortAudio / sounddevice unavailable; cannot capture microphone audio.")
            raise RuntimeError("sounddevice not available")

        dev = config.get("mic_device")
        base_kwargs = dict(samplerate=SAMPLE_RATE, channels=CHANNELS, dtype="int16", callback=self._audio_callback)
        attempts = []
        if dev is not None:
            attempts.append(dict(base_kwargs, device=dev, blocksize=AUDIO_BLOCKSIZE))
            attempts.append(dict(base_kwargs, device=dev))
        attempts.append(dict(base_kwargs, blocksize=AUDIO_BLOCKSIZE, latency="low"))
        attempts.append(dict(base_kwargs))

        last_exc = None
        for kwargs in attempts:
            try:
                s = sd.InputStream(**kwargs)
                s.start()
                return s
            except Exception as exc:
                last_exc = exc
                logging.warning(f"Audio stream attempt ({kwargs.get('device', 'default')}) failed: {safe_error_summary(exc)}")

        # Fallback probe across all enumerated input devices
        for cand_idx, cand_name in get_input_devices():
            if cand_idx is None or cand_idx == dev:
                continue
            try:
                s = sd.InputStream(device=cand_idx, **base_kwargs)
                s.start()
                logging.info(f"Recovered audio capture via fallback mic [{cand_idx}] {cand_name}")
                self.metrics.increment("fallback_hits")
                return s
            except Exception:
                continue

        if last_exc:
            raise last_exc
        raise RuntimeError("No usable audio input device found.")

    def reload_stream(self, config: dict):
        """Reload audio stream (e.g., after mic device change)."""
        if self.stream:
            try:
                self.stream.stop()
                self.stream.close()
            except Exception:
                pass
        self.stream = self.open_stream(config)
        logging.info("Audio input stream reloaded cleanly.")

    def close_stream(self):
        """Close audio stream."""
        if self.stream:
            try:
                self.stream.stop()
                self.stream.close()
            except Exception:
                pass
            self.stream = None

    def _audio_callback(self, indata, frames, time_info, status):
        """Sounddevice callback — strictly lock-free feed to VAD session."""
        if status:
            self.metrics.increment("audio_callback_drops")
        if self.is_recording:
            with self.session_lock:
                sess = self.active_session
            if sess is not None:
                sess.feed(indata)
            if self.hud:
                peak = float(np.max(np.abs(indata)))
                self.hud.set_audio_level(min(1.0, peak / 2500.0))

    def start_recording(self, config: dict, locked_target_hwnd=None):
        """Begin a new dictation session."""
        self.is_recording = True
        self._start_new_session(config)

    def stop_recording(self):
        """Stop recording and return the session for transcription."""
        self.is_recording = False
        with self.session_lock:
            sess = self.active_session
            self.active_session = None
        return sess

    def cancel_recording(self):
        """Cancel recording without transcribing."""
        self.is_recording = False
        with self.session_lock:
            sess = self.active_session
            self.active_session = None
        if sess is not None:
            sess.cancel()
        return sess
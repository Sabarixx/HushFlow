"""
HushFlow Engine - Backward-compatible module re-exporting from engine.py.

This module exists for backward compatibility with existing entry points.
All logic has been moved to engine/ package modules and engine.py orchestrator.
"""

import sys
import os

# Add engine to path for imports
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Re-export main entry points from engine.py (the orchestrator, not the package)
import importlib.util
_engine_spec = importlib.util.spec_from_file_location("engine_orchestrator", os.path.join(os.path.dirname(os.path.abspath(__file__)), "engine.py"))
_engine_module = importlib.util.module_from_spec(_engine_spec)
_engine_spec.loader.exec_module(_engine_module)
_engine_main = _engine_module.main

# Re-export symbols needed by hushflow_main.py and tests
from app_paths import (
    load_config,
    save_config,
    get_groq_api_key,
    PID_FILE,
    USER_DATA_DIR,
    EVENTS_LOG_FILE,
)
from core.logging_utils import LocalMetricsTracker
from security_utils import sanitize_log_text
from security_utils import harden_path_acl
from asr_pipeline import ASREngine, GROQ_POOL
from engine.hotkeys import HotkeyStateController
from core.constants import DEFAULT_WHISPER_PORT, LONG_HOLD_GRACE_SEC
from platform_compat import get_whisper_server_url
from app_paths import find_binary

# Global state (kept for backward compatibility)
import threading
_config_lock = threading.RLock()
_dictation_state_lock = threading.Lock()
_dictation_active = False
_pending_model_switch = None

CONFIG = load_config()
CLEANUP_LEVEL = CONFIG.get("cleanup_level", "medium").lower()

WHISPER_SERVER = find_binary("whisper-server.exe")
WHISPER_CLI = find_binary("whisper-cli.exe")

from app_paths import resolve_model_path
ACTIVE_MODEL_PATH = resolve_model_path(CONFIG.get("model"))

SERVER_URL = get_whisper_server_url(USER_DATA_DIR, default_port=DEFAULT_WHISPER_PORT)
ASR_ENGINE = ASREngine(
    http_session=None,  # Will be set by engine
    server_url=SERVER_URL,
    whisper_cli_path=WHISPER_CLI,
)

_hud_ref = None
_reload_mic_flag = threading.Event()
_shutdown_flag = threading.Event()

server_process = None


def get_runtime_config() -> dict:
    """Thread-safe snapshot of active runtime config."""
    with _config_lock:
        return dict(CONFIG)


def _refresh_runtime_config() -> dict:
    global CONFIG, CLEANUP_LEVEL
    latest = load_config()
    with _config_lock:
        CONFIG = latest
        CLEANUP_LEVEL = latest.get("cleanup_level", "medium").lower()
        return dict(CONFIG)


def _set_dictation_active(active: bool) -> None:
    global _dictation_active
    with _dictation_state_lock:
        _dictation_active = bool(active)


def _is_dictation_active() -> bool:
    with _dictation_state_lock:
        return _dictation_active


def apply_pending_model_switch() -> None:
    """Apply any model hot-swap deferred while dictation was in progress."""
    global _pending_model_switch
    with _dictation_state_lock:
        if _dictation_active or not _pending_model_switch:
            return
        pending = _pending_model_switch
        _pending_model_switch = None
    set_active_model(pending)


def notify_studio(payload: dict):
    """Best-effort authenticated UDP loopback packet to HushFlow Studio."""
    from engine.ipc import IPCManager
    from app_paths import USER_DATA_DIR, STUDIO_IPC_PORT
    try:
        from security_utils import sign_ipc_payload
        import socket
        signed = sign_ipc_payload(payload, USER_DATA_DIR)
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.sendto(signed, ("127.0.0.1", STUDIO_IPC_PORT))
        sock.close()
    except Exception:
        pass


def open_studio_window():
    """Focus already-running HushFlow Studio via IPC, or spawn Studio process."""
    from engine.ipc import IPCManager
    IPCManager.open_studio_window()


def check_single_instance():
    """OS-enforced single instance lock (Windows Named Mutex / POSIX flock)."""
    from engine.ipc import IPCManager
    return IPCManager.check_single_instance()


def save_pid():
    with open(PID_FILE, "w", encoding="utf-8") as f:
        f.write(str(os.getpid()))


def cleanup_pid():
    if os.path.exists(PID_FILE):
        try:
            os.remove(PID_FILE)
        except Exception:
            pass


import atexit
atexit.register(cleanup_pid)


def is_server_healthy():
    from platform_compat import probe_whisper_server
    return probe_whisper_server(SERVER_URL, timeout=0.8)


def ensure_whisper_server():
    """Start whisper-server in background if not alive - delegates to ModelManager."""
    global server_process, SERVER_URL, ACTIVE_MODEL_PATH
    from engine.model import ModelManager
    from core.logging_utils import LocalMetricsTracker
    mgr = ModelManager(ASR_ENGINE, LocalMetricsTracker(EVENTS_LOG_FILE), _config_lock, _dictation_state_lock)
    mgr.WHISPER_SERVER = WHISPER_SERVER
    mgr.WHISPER_CLI = WHISPER_CLI
    mgr.ACTIVE_MODEL_PATH = ACTIVE_MODEL_PATH
    mgr.SERVER_URL = SERVER_URL
    result = mgr.ensure_whisper_server()
    server_process = mgr.server_process
    SERVER_URL = mgr.SERVER_URL
    ASR_ENGINE.server_url = SERVER_URL
    return result


def cleanup_server():
    global server_process
    from engine.model import ModelManager
    mgr = ModelManager(ASR_ENGINE, None, _config_lock, _dictation_state_lock)
    mgr.server_process = server_process
    mgr.cleanup_server()
    server_process = mgr.server_process


atexit.register(cleanup_server)


def play_beep_async(freq, duration_ms):
    from platform_compat import play_tone_async
    play_tone_async(freq, duration_ms)


def is_key_pressed(vk):
    from platform_compat import is_vk_pressed
    return is_vk_pressed(vk)


def is_hotkey_down():
    from platform_compat import is_hotkey_combo_down
    return is_hotkey_combo_down(get_runtime_config().get("hotkey", "ctrl+alt"))


def is_toggle_hotkey_down():
    from platform_compat import is_toggle_combo_down
    return is_toggle_combo_down()


def get_active_window_prompt():
    """Detect foreground window context and combine with custom lexicon terms."""
    from platform_compat import get_window_title, capture_active_window
    cfg = _refresh_runtime_config()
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

    custom_vocab = cfg.get("custom_vocabulary", [])
    rep_targets = list(cfg.get("word_replacements", {}).values())

    all_prompts = [base_priming]
    if domain_terms:
        all_prompts.append(", ".join(domain_terms))
    if custom_vocab:
        all_prompts.append(", ".join(custom_vocab))
    if rep_targets:
        all_prompts.append(", ".join(rep_targets))

    return " ".join(all_prompts)


def transcribe_audio(audio_source, temp_wav_path=None):
    """In-memory transcription using active ASR engine."""
    import numpy as np
    from asr_pipeline import encode_wav_bytes
    prompt = get_active_window_prompt()

    wav_bytes = None
    dur = 0.0
    if isinstance(audio_source, np.ndarray):
        wav_bytes = encode_wav_bytes(audio_source, 16000)
        dur = len(audio_source) / 16000
    elif isinstance(audio_source, (bytes, bytearray)):
        wav_bytes = bytes(audio_source)
    elif isinstance(audio_source, str) and os.path.exists(audio_source):
        with open(audio_source, "rb") as f:
            wav_bytes = f.read()

    if not wav_bytes:
        return ""
    cfg = get_runtime_config()
    text, _ = ASR_ENGINE.transcribe_wav_bytes(
        wav_bytes=wav_bytes,
        config=cfg,
        prompt=prompt,
        temp_wav_path=temp_wav_path,
        duration_sec=dur,
    )
    return text


def paste_text(text, target_hwnd=None):
    if not text:
        return

    from platform_compat import wait_modifiers_released, IS_WINDOWS, restore_window_focus, send_paste_shortcut
    from security_utils import copy_private_clipboard, send_text_unicode
    import time
    import threading

    wait_modifiers_released(0.35)
    time.sleep(0.015)

    old_clipboard = None
    use_zero_clip = bool(get_runtime_config().get("zero_clipboard_typing", False))
    if not use_zero_clip:
        try:
            import pyperclip
            old_clipboard = pyperclip.paste()
        except Exception:
            pass

    if target_hwnd and restore_window_focus(target_hwnd):
        time.sleep(0.02)

    if use_zero_clip:
        if IS_WINDOWS and send_text_unicode(text):
            return
        if IS_WINDOWS:
            import logging
            logging.warning("Zero-clipboard SendInput typing failed.")
            return

    try:
        copy_private_clipboard(text)
        time.sleep(0.02)
        send_paste_shortcut()
        time.sleep(0.03)
    except Exception as e:
        import logging
        from platform_compat import safe_error_summary
        logging.warning(f"Clipboard paste failed: {safe_error_summary(e)}")

    def _restore_clipboard():
        try:
            time.sleep(0.20)
            copy_private_clipboard(old_clipboard if old_clipboard is not None else "")
        except Exception:
            pass

    threading.Thread(target=_restore_clipboard, daemon=True).start()


def create_tray_icon_image(state="idle"):
    """Delegate tray icon rendering to 4x supersampled HushFlow squircle generator."""
    from brand_assets import render_tray_icon
    return render_tray_icon(state=state, size=64)


def set_cleanup_level(level, hud=None):
    global CLEANUP_LEVEL, CONFIG
    with _config_lock:
        CLEANUP_LEVEL = level
        cfg = load_config()
        cfg["cleanup_level"] = level
        save_config(cfg)
        CONFIG = cfg
    if hud:
        hud.set_state("idle")
    import logging
    logging.info(f"Cleanup level updated to: {level}")


def set_active_model(model_name):
    global ACTIVE_MODEL_PATH, CONFIG, _pending_model_switch
    from app_paths import canonical_model_key, is_cloud_model, resolve_model_path
    key = canonical_model_key(model_name)
    if _is_dictation_active():
        with _dictation_state_lock:
            _pending_model_switch = key
        import logging
        logging.info(f"Deferred model hot-swap to '{key}' until active dictation finishes.")
        return

    if is_cloud_model(key):
        with _config_lock:
            cfg = load_config()
            cfg["model"] = key
            save_config(cfg)
            CONFIG = cfg
        GROQ_POOL.warmup_async(get_groq_api_key(cfg))
        import logging
        logging.info(f"Active model set to cloud engine: {key}")
        return

    cand = resolve_model_path(key, fallback_any=False)
    if os.path.exists(cand):
        with _config_lock:
            ACTIVE_MODEL_PATH = cand
            cfg = load_config()
            cfg["model"] = key
            save_config(cfg)
            CONFIG = cfg
        import logging
        logging.info(f"Active model set to local GGML: {key} ({ACTIVE_MODEL_PATH})")
        cleanup_server()
        ensure_whisper_server()


def stop_running_engine():
    """Cleanly terminate any active HushFlow Engine and whisper-server processes."""
    from engine.ipc import IPCManager
    IPCManager.stop_running_engine()


def main():
    """Main entry point - delegates to engine.py"""
    _engine_main()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback
        from app_paths import MAIN_LOG_FILE
        os.makedirs(os.path.dirname(MAIN_LOG_FILE), exist_ok=True)
        with open(os.path.join(os.path.dirname(MAIN_LOG_FILE), "error.log"), "w", encoding="utf-8") as f:
            f.write(traceback.format_exc())
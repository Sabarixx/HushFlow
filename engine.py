"""
engine.py - HushFlow Engine Orchestrator

Main entry point that wires together all engine modules:
- AudioManager: audio stream & VAD sessions
- IPCManager: UDP control & Studio notifications
- TrayManager: system tray icon & menu
- ModelManager: model selection & whisper-server lifecycle
- DictationManager: state machine & transcription pipeline
"""

import os
import sys
import time
import logging
import threading
import atexit

import psutil
import requests
import requests.adapters

# Import all engine modules
from engine.audio import AudioManager
from engine.ipc import IPCManager
from engine.tray import TrayManager
from engine.model import ModelManager
from engine.dictation import DictationManager
from engine.hotkeys import HotkeyStateController

from app_paths import (
    APP_NAME,
    MAIN_LOG_FILE,
    EVENTS_LOG_FILE,
    PID_FILE,
    USER_DATA_DIR,
    CONFIG_PATH,
    load_config,
    save_config,
    get_groq_api_key,
    find_binary,
)
from core.constants import LONG_HOLD_GRACE_SEC
from core.logging_utils import LocalMetricsTracker, configure_rotating_logging
from security_utils import install_log_redaction_filter, harden_path_acl, sanitize_log_text
from platform_compat import IS_WINDOWS


# Initialize logging and metrics
configure_rotating_logging(
    MAIN_LOG_FILE,
    level=logging.INFO,
    redaction_installer=install_log_redaction_filter,
    acl_hardener=harden_path_acl,
)
METRICS = LocalMetricsTracker(
    events_path=EVENTS_LOG_FILE,
    sanitizer=sanitize_log_text,
    acl_hardener=harden_path_acl,
)

# Global state
_shutdown_flag = threading.Event()
_reload_mic_flag = threading.Event()
_config_lock = threading.RLock()
_dictation_state_lock = threading.Lock()
_hud_ref = None


def get_runtime_config() -> dict:
    """Thread-safe snapshot of active runtime config."""
    from app_paths import load_config
    with _config_lock:
        return dict(load_config())


def _refresh_runtime_config() -> dict:
    """Refresh and return latest config."""
    from app_paths import load_config, save_config
    global CONFIG, CLEANUP_LEVEL
    latest = load_config()
    with _config_lock:
        CONFIG = latest
        CLEANUP_LEVEL = latest.get("cleanup_level", "medium").lower()
        return dict(CONFIG)


# Initial config load
CONFIG = load_config()
CLEANUP_LEVEL = CONFIG.get("cleanup_level", "medium").lower()

# HTTP session with connection pooling
HTTP_SESSION = requests.Session()
HTTP_SESSION.mount("http://", requests.adapters.HTTPAdapter(pool_connections=5, pool_maxsize=10))


def save_pid():
    with open(PID_FILE, "w", encoding="utf-8") as f:
        f.write(str(os.getpid()))


def cleanup_pid():
    if os.path.exists(PID_FILE):
        try:
            os.remove(PID_FILE)
        except Exception:
            pass


atexit.register(cleanup_pid)


def main():
    global _hud_ref, CONFIG, CLEANUP_LEVEL

    # Single instance check
    from engine.ipc import IPCManager
    lock = IPCManager.check_single_instance()
    if lock is None:
        logging.warning("HushFlow Engine already running. Aborting duplicate start.")
        sys.exit(0)

    logging.info(f"{APP_NAME} engine started (PID {os.getpid()})")
    save_pid()

    # Initialize ASR Engine
    from app_paths import get_whisper_server_url, DEFAULT_WHISPER_PORT, find_binary
    from asr_pipeline import ASREngine, GROQ_POOL

    WHISPER_SERVER = find_binary("whisper-server.exe")
    WHISPER_CLI = find_binary("whisper-cli.exe")

    SERVER_URL = get_whisper_server_url(USER_DATA_DIR, default_port=DEFAULT_WHISPER_PORT)
    asr_engine = ASREngine(http_session=HTTP_SESSION, server_url=SERVER_URL, whisper_cli_path=WHISPER_CLI)

    # Initialize managers
    model_manager = ModelManager(asr_engine, METRICS, _config_lock, _dictation_state_lock)
    model_manager.initialize(CONFIG)

    audio_manager = AudioManager(asr_engine, METRICS, hud=None)  # HUD set later

    # IPC manager needs config_manager with get_groq_api_key and refresh_runtime_config
    class ConfigManager:
        def get_runtime_config(self):
            return get_runtime_config()

        def refresh_runtime_config(self):
            return _refresh_runtime_config()

        def get_groq_api_key(self, config):
            from app_paths import get_groq_api_key
            return get_groq_api_key(config)

    config_manager = ConfigManager()

    ipc_manager = IPCManager(
        config_manager=config_manager,
        model_manager=model_manager,
        audio_manager=audio_manager,
        hud_ref_getter=lambda: _hud_ref,
        shutdown_flag=_shutdown_flag,
    )
    ipc_manager.start_control_listener()

    # Warm up Groq pool
    from app_paths import get_groq_api_key
    GROQ_POOL.warmup_async(get_groq_api_key(CONFIG))

    # Start whisper server in background
    threading.Thread(target=model_manager.ensure_whisper_server, daemon=True).start()

    # Initialize HUD
    from desktop_hud import DesktopHUD
    hud = None
    try:
        hud_visible = CONFIG.get("hud_visible", True)
        hud = DesktopHUD(
            config_path=CONFIG_PATH,
            visible=hud_visible,
            on_finish=lambda: _queue_pill_action("finish"),
            on_cancel=lambda: _queue_pill_action("cancel"),
        )
        _hud_ref = hud
        audio_manager.hud = hud  # Set HUD reference for audio level updates
    except Exception as e:
        logging.warning(f"Could not initialize desktop HUD: {e}")

    # Initialize tray manager
    tray_manager = TrayManager(
        audio_manager=audio_manager,
        ipc_manager=ipc_manager,
        model_manager=model_manager,
        config_getter=get_runtime_config,
        hud_getter=lambda: _hud_ref,
        cleanup_level_getter=lambda: model_manager.CLEANUP_LEVEL,
        shutdown_flag=_shutdown_flag,
    )
    tray_manager.start()

    # Initialize dictation manager
    dictation_manager = DictationManager(
        audio_manager=audio_manager,
        model_manager=model_manager,
        ipc_manager=ipc_manager,
        tray_manager=tray_manager,
        hud_getter=lambda: _hud_ref,
        config_getter=get_runtime_config,
        metrics=METRICS,
        shutdown_flag=_shutdown_flag,
    )

    # Hotkey for emergency shutdown
    try:
        import keyboard
        keyboard.add_hotkey("ctrl+shift+q", lambda: _shutdown_flag.set())
    except Exception:
        pass

    # Pending pill action from HUD
    pending_pill_lock = threading.Lock()
    pending_pill_action = None

    def _queue_pill_action(act: str):
        nonlocal pending_pill_action
        with pending_pill_lock:
            pending_pill_action = act

    def _pop_pill_action():
        nonlocal pending_pill_action
        with pending_pill_lock:
            act = pending_pill_action
            pending_pill_action = None
            return act

    # Monkey-patch DictationManager to use our pill action queue
    original_process_hotkeys = dictation_manager.process_hotkeys
    def patched_process_hotkeys():
        now = time.time()
        hotkey_active = ipc_manager.is_hotkey_down if hasattr(ipc_manager, 'is_hotkey_down') else \
            __import__('platform_compat').platform_compat.is_hotkey_combo_down(get_runtime_config().get("hotkey", "ctrl+alt"))
        toggle_active = __import__('platform_compat').platform_compat.is_toggle_combo_down()
        esc_pressed = __import__('platform_compat').platform_compat.is_escape_pressed()
        pill_action = _pop_pill_action()

        action = dictation_manager.controller.step(
            now,
            hotkey_down=hotkey_active,
            toggle_down=toggle_active,
            esc_down=esc_pressed,
            config=get_runtime_config(),
            pill_action=pill_action,
        )
        return action

    dictation_manager.process_hotkeys = patched_process_hotkeys

    # Open audio stream
    try:
        audio_manager.stream = audio_manager.open_stream(get_runtime_config())
    except Exception as e:
        logging.error(f"Failed to open audio stream: {e}")
        sys.exit(1)

    # Main loop
    try:
        while not _shutdown_flag.is_set():
            if not dictation_manager.run_loop_iteration():
                break
    except (KeyboardInterrupt, SystemExit):
        logging.info("HushFlow exiting cleanly.")
    except Exception as e:
        logging.exception(f"HushFlow unexpected error: {e}")
    finally:
        cleanup_pid()
        model_manager.cleanup_server()
        if _hud_ref:
            _hud_ref.close()
        tray_manager.stop()
        audio_manager.close_stream()
        temp_wav = os.path.join(USER_DATA_DIR, ".fallback_tmp.wav")
        if os.path.exists(temp_wav):
            try:
                os.remove(temp_wav)
            except Exception:
                pass


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback
        os.makedirs(os.path.dirname(MAIN_LOG_FILE), exist_ok=True)
        with open(os.path.join(os.path.dirname(MAIN_LOG_FILE), "error.log"), "w", encoding="utf-8") as f:
            f.write(traceback.format_exc())
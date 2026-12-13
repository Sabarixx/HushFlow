"""
engine/model.py - Model Management & Whisper-Server Lifecycle

Handles:
- Active model resolution and switching
- Whisper-server startup/health-check/shutdown
- Model integrity verification
- Cleanup level management
"""

import os
import time
import logging
import threading
import subprocess
import psutil

import requests
import requests.adapters

from app_paths import (
    BUNDLED_BINARY_SHA256,
    BUNDLE_DIR,
    INSTALL_DIR,
    WHISPER_RUNTIME_DLLS,
    canonical_model_key,
    expected_model_integrity,
    find_binary,
    get_groq_api_key,
    get_hardware_summary,
    is_cloud_model,
    load_config,
    resolve_model_path,
    save_config,
    SERVER_LOG_FILE,
    USER_DATA_DIR,
)
from platform_compat import get_whisper_server_url
from core.constants import DEFAULT_WHISPER_PORT
from core.logging_utils import LocalMetricsTracker
from security_utils import verify_file_integrity, verify_whisper_bundle, harden_path_acl
from platform_compat import get_hidden_creationflags, get_subprocess_env, probe_whisper_server, select_available_server_port
from asr_pipeline import ASREngine, GROQ_POOL


class ModelManager:
    """Manages ASR model selection and whisper-server lifecycle."""

    def __init__(self, asr_engine: ASREngine, metrics: LocalMetricsTracker, config_lock, dictation_state_lock):
        self.asr_engine = asr_engine
        self.metrics = metrics
        self._config_lock = config_lock
        self._dictation_state_lock = dictation_state_lock
        self._pending_model_switch = None
        self._dictation_active = False

        # Server state
        self.server_process = None
        self.WHISPER_SERVER = find_binary("whisper-server.exe")
        self.WHISPER_CLI = find_binary("whisper-cli.exe")
        self.ACTIVE_MODEL_PATH = None
        self.SERVER_URL = get_whisper_server_url(USER_DATA_DIR, default_port=DEFAULT_WHISPER_PORT)

        self.CLEANUP_LEVEL = "medium"

    def set_dictation_active(self, active: bool):
        with self._dictation_state_lock:
            self._dictation_active = bool(active)

    def is_dictation_active(self) -> bool:
        with self._dictation_state_lock:
            return self._dictation_active

    def apply_pending_model_switch(self):
        """Apply any model hot-swap deferred while dictation was in progress."""
        with self._dictation_state_lock:
            if self._dictation_active or not self._pending_model_switch:
                return
            pending = self._pending_model_switch
            self._pending_model_switch = None
        self.set_active_model(pending)

    def refresh_runtime_config(self) -> dict:
        """Thread-safe snapshot of active runtime config."""
        from app_paths import CONFIG_PATH
        import json
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg = json.load(f)
        except Exception:
            cfg = {}
        with self._config_lock:
            return dict(cfg)

    def get_runtime_config(self) -> dict:
        """Thread-safe snapshot of active runtime config (alias)."""
        return self.refresh_runtime_config()

    def get_groq_api_key(self, config: dict) -> str:
        return get_groq_api_key(config)

    def initialize(self, config: dict):
        """Initialize model and server on startup."""
        self.CLEANUP_LEVEL = config.get("cleanup_level", "medium").lower()
        self.ACTIVE_MODEL_PATH = resolve_model_path(config.get("model"))
        self.SERVER_URL = get_whisper_server_url(USER_DATA_DIR, default_port=DEFAULT_WHISPER_PORT)
        self.asr_engine.server_url = self.SERVER_URL

    def is_server_healthy(self) -> bool:
        return probe_whisper_server(self.SERVER_URL, timeout=0.8)

    def ensure_whisper_server(self):
        """Start whisper-server in background if not alive, with hardware thread scaling & port fallback."""
        if self.is_server_healthy():
            logging.info(f"Whisper server is already running at {self.SERVER_URL}.")
            return True

        if not os.path.exists(self.WHISPER_SERVER) or not os.path.exists(self.ACTIVE_MODEL_PATH):
            logging.warning(f"whisper-server ({self.WHISPER_SERVER}) or model ({self.ACTIVE_MODEL_PATH}) missing. CLI fallback mode.")
            return False

        ok_srv, reason_srv = verify_whisper_bundle(self.WHISPER_SERVER, BUNDLED_BINARY_SHA256, WHISPER_RUNTIME_DLLS)
        if not ok_srv:
            logging.error(f"Refusing whisper-server launch due to integrity failure ({reason_srv}).")
            return False

        exp_sha, exp_size = expected_model_integrity(self.ACTIVE_MODEL_PATH)
        if exp_sha:
            ok_mdl, reason_mdl = verify_file_integrity(self.ACTIVE_MODEL_PATH, exp_sha, exp_size)
            if not ok_mdl:
                logging.error(f"Refusing local model load due to integrity failure ({reason_mdl}).")
                return False

        chosen_port = select_available_server_port(USER_DATA_DIR, preferred_port=8080)
        self.SERVER_URL = f"http://127.0.0.1:{chosen_port}"
        self.asr_engine.server_url = self.SERVER_URL

        threads = get_hardware_summary().get("opt_threads_num", "4")
        cmd = [
            self.WHISPER_SERVER,
            "-m", self.ACTIVE_MODEL_PATH,
            "--host", "127.0.0.1",
            "--port", str(chosen_port),
            "-l", "en",
            "-t", threads,
            "-bo", "1",
            "-bs", "1",
            "-fa",
            "-nt",
            "-sns",
            "-nth", "0.65",
        ]
        try:
            logging.info(f"Starting in-memory whisper server on port {chosen_port}: {' '.join(cmd)}")
            creationflags = get_hidden_creationflags()
            server_log_file = open(SERVER_LOG_FILE, "w", encoding="utf-8")
            harden_path_acl(SERVER_LOG_FILE, is_dir=False)
            self.server_process = subprocess.Popen(
                cmd,
                stdout=server_log_file,
                stderr=subprocess.STDOUT,
                env=get_subprocess_env(self.WHISPER_SERVER, (BUNDLE_DIR, INSTALL_DIR)),
                creationflags=creationflags,
            )
            for _ in range(40):
                time.sleep(0.3)
                if self.is_server_healthy():
                    logging.info(f"In-memory whisper-server online (PID {self.server_process.pid}, port {chosen_port})")
                    return True
            logging.warning("whisper-server did not respond within timeout. Falling back to CLI.")
            return False
        except Exception as e:
            logging.warning(f"Could not launch whisper-server: {e}. Will use CLI fallback.")
            return False

    def cleanup_server(self):
        if self.server_process is not None:
            try:
                logging.info(f"Terminating whisper server (PID {self.server_process.pid})")
                self.server_process.terminate()
                self.server_process.wait(timeout=2)
            except Exception:
                try:
                    self.server_process.kill()
                except Exception:
                    pass
            self.server_process = None
        # Ensure orphaned whisper-server bound to HushFlow stops cleanly
        for p in psutil.process_iter(["pid", "name"]):
            try:
                if "whisper-server" in (p.info.get("name") or "").lower():
                    p.terminate()
            except Exception:
                pass

    def set_cleanup_level(self, level, hud=None):
        with self._config_lock:
            self.CLEANUP_LEVEL = level
            cfg = self.refresh_runtime_config()
            cfg["cleanup_level"] = level
            save_config(cfg)
        if hud:
            hud.set_state("idle")
        logging.info(f"Cleanup level updated to: {level}")

    def set_active_model(self, model_name):
        key = canonical_model_key(model_name)
        if self.is_dictation_active():
            with self._dictation_state_lock:
                self._pending_model_switch = key
            logging.info(f"Deferred model hot-swap to '{key}' until active dictation finishes.")
            return

        if is_cloud_model(key):
            with self._config_lock:
                cfg = self.refresh_runtime_config()
                cfg["model"] = key
                save_config(cfg)
            GROQ_POOL.warmup_async(self.get_groq_api_key(cfg))
            self.metrics.increment("model_swaps")
            logging.info(f"Active model set to cloud engine: {key}")
            return

        cand = resolve_model_path(key, fallback_any=False)
        if os.path.exists(cand):
            with self._config_lock:
                self.ACTIVE_MODEL_PATH = cand
                cfg = self.refresh_runtime_config()
                cfg["model"] = key
                save_config(cfg)
            self.metrics.increment("model_swaps")
            logging.info(f"Active model set to local GGML: {key} ({self.ACTIVE_MODEL_PATH})")
            self.cleanup_server()
            self.ensure_whisper_server()
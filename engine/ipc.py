"""
engine/ipc.py - UDP IPC Control Listener & Studio Notifications

Handles:
- Authenticated UDP control listener (port 48766) for hot-reload commands from Studio
- Studio state notifications (recording, transcribing, idle, transcript)
- Single instance lock coordination
"""

import socket
import threading
import time
import logging
import psutil
import sys
import os

from app_paths import USER_DATA_DIR, STUDIO_IPC_PORT, ENGINE_CTL_PORT, INSTALL_DIR, IS_FROZEN
from security_utils import sign_ipc_payload, verify_ipc_packet


class IPCManager:
    """Manages UDP IPC communication with HushFlow Studio."""

    def __init__(self, config_manager, model_manager, audio_manager, hud_ref_getter, shutdown_flag):
        self.config_manager = config_manager
        self.model_manager = model_manager
        self.audio_manager = audio_manager
        self._hud_ref_getter = hud_ref_getter  # Callable that returns current HUD
        self.shutdown_flag = shutdown_flag

    def start_control_listener(self):
        """Listen on authenticated UDP for Studio hot-reload commands."""
        def _worker():
            seen_nonces = {}
            try:
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                sock.bind(("127.0.0.1", ENGINE_CTL_PORT))
                sock.settimeout(1.0)
            except Exception:
                return

            while not self.shutdown_flag.is_set():
                try:
                    data, _ = sock.recvfrom(8192)
                    msg = verify_ipc_packet(data, USER_DATA_DIR, max_bytes=4096, seen_nonces=seen_nonces)
                    if not isinstance(msg, dict):
                        continue
                    cmd = msg.get("cmd")
                    if cmd == "reload_config":
                        self._handle_reload_config()
                    elif cmd == "stop":
                        self.shutdown_flag.set()
                except socket.timeout:
                    continue
                except Exception:
                    pass
            try:
                sock.close()
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _handle_reload_config(self):
        """Handle config reload from Studio."""
        prev_cfg = self.config_manager.get_runtime_config()
        old_mic = prev_cfg.get("mic_device")
        old_model = prev_cfg.get("model")
        old_key = self.config_manager.get_groq_api_key(prev_cfg)

        new_cfg = self.config_manager.refresh_runtime_config()
        hud = self._hud_ref_getter()
        if hud is not None:
            hud.set_visible(bool(new_cfg.get("hud_visible", True)))
        if new_cfg.get("mic_device") != old_mic:
            self.audio_manager.reload_flag.set()
        new_key = self.config_manager.get_groq_api_key(new_cfg)
        if new_key != old_key:
            from asr_pipeline import GROQ_POOL
            GROQ_POOL.warmup_async(new_key)
        if new_cfg.get("model") != old_model:
            threading.Thread(target=self.model_manager.set_active_model, args=(new_cfg.get("model"),), daemon=True).start()

    def notify_studio(self, payload: dict):
        """Best-effort authenticated UDP loopback packet to HushFlow Studio."""
        try:
            signed = sign_ipc_payload(payload, USER_DATA_DIR)
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.sendto(signed, ("127.0.0.1", STUDIO_IPC_PORT))
            sock.close()
        except Exception:
            pass

    def open_studio_window(self):
        """Focus already-running HushFlow Studio via IPC, or spawn Studio process."""
        self.notify_studio({"type": "show_studio"})
        try:
            studio_alive = False
            for proc in psutil.process_iter(["pid", "name", "cmdline"]):
                try:
                    cmd = proc.info.get("cmdline") or []
                    cmd_str = " ".join(cmd).lower()
                    if "whisper_flow_studio.py" in cmd_str:
                        studio_alive = True
                        break
                    if IS_FROZEN and os.path.basename(sys.executable).lower() == (proc.info.get("name") or "").lower():
                        if "--engine" not in cmd_str and "--stop" not in cmd_str and "--quickfix" not in cmd_str:
                            studio_alive = True
                            break
                except Exception:
                    pass

            if not studio_alive:
                if IS_FROZEN:
                    import subprocess
                    subprocess.Popen([sys.executable], cwd=INSTALL_DIR)
                else:
                    studio_script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "whisper_flow_studio.py")
                    pythonw = sys.executable.replace("python.exe", "pythonw.exe")
                    if not os.path.exists(pythonw):
                        pythonw = sys.executable
                    import subprocess
                    subprocess.Popen([pythonw, studio_script], cwd=os.path.dirname(os.path.abspath(__file__)))
        except Exception as e:
            logging.warning(f"Could not launch HushFlow Studio: {e}")

    @staticmethod
    def check_single_instance():
        """OS-enforced single instance lock (Windows Named Mutex / POSIX flock)."""
        from platform_compat import acquire_single_instance_lock
        lock = acquire_single_instance_lock("HushFlow_Engine_SingleInstance_V2", USER_DATA_DIR)
        return lock

    @staticmethod
    def stop_running_engine():
        """Cleanly terminate any active HushFlow Engine and whisper-server processes."""
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.sendto(sign_ipc_payload({"cmd": "stop"}, USER_DATA_DIR), ("127.0.0.1", ENGINE_CTL_PORT))
            sock.close()
            time.sleep(0.4)
        except Exception:
            pass

        current_pid = os.getpid()
        for p in psutil.process_iter(["pid", "name", "cmdline"]):
            try:
                if p.info["pid"] == current_pid:
                    continue
                cmd = " ".join(p.info.get("cmdline") or []).lower()
                name = (p.info.get("name") or "").lower()
                if "whisper_flow.py" in cmd or ("hushflow" in name and "--engine" in cmd) or "whisper-server" in name:
                    p.terminate()
            except Exception:
                pass

        from app_paths import PID_FILE
        if os.path.exists(PID_FILE):
            try:
                os.remove(PID_FILE)
            except Exception:
                pass
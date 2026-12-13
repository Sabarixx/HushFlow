"""
platform_compat.py - Cross-Platform OS Abstraction Layer for HushFlow

Provides native Windows 10/11 implementations today alongside clean POSIX
(macOS / Linux) fallbacks and extension seams so core ASR, UI, and config
modules remain free of scattered Win32/OS conditionals.
"""

import ctypes
import hashlib
import hmac
import logging
import os
import platform
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
from typing import Dict, List, Optional, Sequence, Tuple

IS_WINDOWS = sys.platform == "win32"
IS_MACOS = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")

if IS_WINDOWS:
    from ctypes import wintypes
    import winreg
    import winsound
else:
    wintypes = None
    winreg = None
    winsound = None


# ---------------------------------------------------------------------------
# User Data Paths, OS Discovery & File Manager
# ---------------------------------------------------------------------------

def get_user_data_dir(app_name: str) -> str:
    """Return the per-user application data directory for the current OS."""
    if IS_WINDOWS:
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        return os.path.join(base, app_name)
    if IS_MACOS:
        return os.path.join(os.path.expanduser("~/Library/Application Support"), app_name)
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(base, app_name)


def get_os_display_name() -> str:
    """Return a clean human-readable OS + architecture summary."""
    arch = platform.machine() or "x64"
    if IS_WINDOWS:
        os_name = f"Windows {platform.release()}"
        try:
            if sys.getwindowsversion().build >= 22000:
                os_name = "Windows 11"
        except Exception:
            pass
        return f"{os_name} ({arch})"
    if IS_MACOS:
        ver = platform.mac_ver()[0] or platform.release()
        return f"macOS {ver} ({arch})"
    if IS_LINUX:
        try:
            with open("/etc/os-release", "r", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("PRETTY_NAME="):
                        pretty = line.split("=", 1)[1].strip().strip('"')
                        if pretty:
                            return f"{pretty} ({arch})"
        except Exception:
            pass
        return f"Linux ({arch})"
    return f"{platform.system()} ({arch})"


def open_folder_in_file_manager(path: str) -> bool:
    """Open a local directory in Explorer / Finder / xdg-open."""
    if not path:
        return False
    try:
        if IS_WINDOWS:
            os.startfile(path)
        elif IS_MACOS:
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Process, Single-Instance & Subprocess Environment Helpers
# ---------------------------------------------------------------------------

def acquire_single_instance_lock(lock_name: str, user_data_dir: str = "") -> Optional[object]:
    """
    Acquire an OS-enforced single-instance lock.
    Returns an opaque handle/file object on success, or None if already held.
    """
    if IS_WINDOWS:
        try:
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.CreateMutexW(None, False, f"Local\\{lock_name}")
            if handle and kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
                kernel32.CloseHandle(handle)
                return None
            return handle
        except Exception:
            return True

    try:
        import fcntl

        lock_dir = user_data_dir or os.path.expanduser("~")
        os.makedirs(lock_dir, exist_ok=True)
        lock_path = os.path.join(lock_dir, f".{lock_name}.lock")
        fp = open(lock_path, "w", encoding="utf-8")
        fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        fp.write(str(os.getpid()))
        fp.flush()
        return fp
    except BlockingIOError:
        return None
    except Exception:
        return True


def get_hidden_creationflags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WINDOWS else 0


def get_detached_creationflags() -> int:
    if not IS_WINDOWS:
        return 0
    return getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)


def get_subprocess_env(exe_path: str = "", extra_dirs: Sequence[str] = ()) -> Dict[str, str]:
    """
    Build child process environment with bundled binary/library search paths prepended
    so dynamically linked binaries (e.g. whisper-server + whisper.dll/ggml.dll) resolve
    correctly on clean systems without system-wide PATH entries.
    """
    env = os.environ.copy()
    candidates: List[str] = []
    if exe_path:
        exe_dir = os.path.dirname(os.path.abspath(exe_path))
        if exe_dir:
            candidates.append(exe_dir)
    for d in extra_dirs:
        if d:
            candidates.append(os.path.abspath(d))

    unique_dirs: List[str] = []
    seen = set()
    for d in candidates:
        norm = os.path.normcase(d)
        if os.path.isdir(d) and norm not in seen:
            seen.add(norm)
            unique_dirs.append(d)

    if not unique_dirs:
        return env

    sep = os.pathsep
    existing_path = env.get("PATH", "")
    env["PATH"] = sep.join(unique_dirs + ([existing_path] if existing_path else []))

    if IS_MACOS:
        existing_dyld = env.get("DYLD_LIBRARY_PATH", "")
        env["DYLD_LIBRARY_PATH"] = sep.join(unique_dirs + ([existing_dyld] if existing_dyld else []))
    elif IS_LINUX:
        existing_ld = env.get("LD_LIBRARY_PATH", "")
        env["LD_LIBRARY_PATH"] = sep.join(unique_dirs + ([existing_ld] if existing_ld else []))

    return env


# ---------------------------------------------------------------------------
# Dynamic Local Whisper Server Port Management (Avoids Port 8080 Conflicts)
# ---------------------------------------------------------------------------

def get_server_port_file(user_data_dir: str) -> str:
    return os.path.join(user_data_dir, "whisper_server.port")


def read_saved_server_port(user_data_dir: str, default_port: int = 8080) -> int:
    path = get_server_port_file(user_data_dir)
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                val = int(f.read().strip())
            if 1024 <= val <= 65535:
                return val
        except Exception:
            pass
    return default_port


def save_server_port(user_data_dir: str, port: int) -> None:
    try:
        os.makedirs(user_data_dir, exist_ok=True)
        path = get_server_port_file(user_data_dir)
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(str(int(port)))
        os.replace(tmp, path)
    except Exception:
        pass


def get_whisper_server_url(user_data_dir: str, default_port: int = 8080) -> str:
    port = read_saved_server_port(user_data_dir, default_port=default_port)
    return f"http://127.0.0.1:{port}"


def is_whisper_server_process_running() -> bool:
    """Return True if a local whisper-server binary process is currently active."""
    try:
        import psutil

        for proc in psutil.process_iter(["name"]):
            if "whisper-server" in (proc.info.get("name") or "").lower():
                return True
    except Exception:
        pass
    return False


def probe_whisper_server(base_url: str, timeout: float = 0.8) -> bool:
    """
    Confirm a live local HushFlow whisper-server instance.
    Requires both HTTP 200 /health AND active whisper-server process ownership
    (or cpp-httplib/whisper server identification) so unrelated apps on port 8080
    never trigger false positives.
    """
    try:
        import requests

        resp = requests.get(f"{base_url.rstrip('/')}/health", timeout=timeout)
        if resp.status_code != 200:
            return False
        server_hdr = (resp.headers.get("server") or "").lower()
        if "whisper" in server_hdr or "cpp-httplib" in server_hdr:
            return True
        if not is_whisper_server_process_running():
            return False
        try:
            body = resp.json()
            if isinstance(body, dict) and "status" in body:
                return str(body.get("status", "")).lower() == "ok"
        except Exception:
            pass
        return True
    except Exception:
        return False


def is_local_port_free(port: int, host: str = "127.0.0.1") -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind((host, int(port)))
        return True
    except OSError:
        return False
    finally:
        try:
            sock.close()
        except Exception:
            pass


def select_available_server_port(user_data_dir: str, preferred_port: int = 8080) -> int:
    """
    Pick preferred loopback port if bindable; otherwise pick a free fallback port
    so external apps on port 8080 never block local whisper-server startup.
    """
    candidates = [preferred_port] + list(range(18080, 18100))
    for port in candidates:
        if is_local_port_free(port):
            save_server_port(user_data_dir, port)
            return port

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        port = int(sock.getsockname()[1])
    finally:
        try:
            sock.close()
        except Exception:
            pass
    save_server_port(user_data_dir, port)
    return port


# ---------------------------------------------------------------------------
# POSIX Permissions & Per-User Encrypted Envelope Fallback
# ---------------------------------------------------------------------------

def harden_posix_permissions(path: str, is_dir: bool) -> bool:
    if not path or not os.path.exists(path):
        return False
    try:
        os.chmod(path, 0o700 if is_dir else 0o600)
        return True
    except Exception:
        return False


def _get_or_create_posix_master_key(user_data_dir: str) -> bytes:
    os.makedirs(user_data_dir, exist_ok=True)
    harden_posix_permissions(user_data_dir, is_dir=True)
    key_path = os.path.join(user_data_dir, ".posix_master.key")
    if os.path.exists(key_path):
        try:
            with open(key_path, "rb") as f:
                raw = f.read().strip()
            decoded = bytes.fromhex(raw.decode("ascii"))
            if len(decoded) == 32:
                return decoded
        except Exception:
            pass
    key = secrets.token_bytes(32)
    tmp = f"{key_path}.{os.getpid()}.tmp"
    with open(tmp, "wb") as f:
        f.write(key.hex().encode("ascii"))
    harden_posix_permissions(tmp, is_dir=False)
    os.replace(tmp, key_path)
    harden_posix_permissions(key_path, is_dir=False)
    return key


def _keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < length:
        block = hmac.new(
            enc_key,
            nonce + counter.to_bytes(4, "big"),
            hashlib.sha256,
        ).digest()
        out.extend(block)
        counter += 1
    return bytes(out[:length])


def posix_protect_bytes(raw: bytes, user_data_dir: str, purpose: str = "secret") -> bytes:
    """Authenticate-then-encrypt bytes for non-Windows hosts using a 0600 per-user key."""
    if not raw:
        return b""
    master = _get_or_create_posix_master_key(user_data_dir)
    enc_key = hmac.new(master, f"enc::{purpose}".encode("utf-8"), hashlib.sha256).digest()
    mac_key = hmac.new(master, f"mac::{purpose}".encode("utf-8"), hashlib.sha256).digest()
    nonce = secrets.token_bytes(16)
    stream = _keystream(enc_key, nonce, len(raw))
    ciphertext = bytes(a ^ b for a, b in zip(raw, stream))
    tag = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).digest()
    return nonce + tag + ciphertext


def posix_unprotect_bytes(blob: bytes, user_data_dir: str, purpose: str = "secret") -> bytes:
    """Verify MAC and decrypt bytes written by posix_protect_bytes."""
    if not blob or len(blob) < 48:
        raise ValueError("Invalid POSIX sealed payload.")
    master = _get_or_create_posix_master_key(user_data_dir)
    enc_key = hmac.new(master, f"enc::{purpose}".encode("utf-8"), hashlib.sha256).digest()
    mac_key = hmac.new(master, f"mac::{purpose}".encode("utf-8"), hashlib.sha256).digest()
    nonce = blob[:16]
    tag = blob[16:48]
    ciphertext = blob[48:]
    expected_tag = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected_tag):
        raise ValueError("POSIX payload MAC verification failed.")
    stream = _keystream(enc_key, nonce, len(ciphertext))
    return bytes(a ^ b for a, b in zip(ciphertext, stream))


# ---------------------------------------------------------------------------
# Window Chrome, Focus Restoration, WebView & Autostart
# ---------------------------------------------------------------------------

def apply_native_window_chrome(hwnd_or_title, icon_path: str = "", is_hwnd: bool = False) -> None:
    """Apply immersive dark titlebar (#131722) and optional Win32 icon on Windows."""
    if not IS_WINDOWS:
        return
    try:
        hwnd = int(hwnd_or_title) if is_hwnd else ctypes.windll.user32.FindWindowW(None, str(hwnd_or_title))
        if not hwnd:
            return
        dark = ctypes.c_int(1)
        caption_bgr = ctypes.c_int(0x00221713)  # #131722 in BGR COLORREF
        border_bgr = ctypes.c_int(0x00443027)   # #273044 in BGR
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), 4)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(caption_bgr), 4)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(border_bgr), 4)

        if icon_path and os.path.exists(icon_path):
            IMAGE_ICON = 1
            LR_LOADFROMFILE = 0x0010
            WM_SETICON = 0x0080
            h_big = ctypes.windll.user32.LoadImageW(0, icon_path, IMAGE_ICON, 48, 48, LR_LOADFROMFILE)
            h_small = ctypes.windll.user32.LoadImageW(0, icon_path, IMAGE_ICON, 16, 16, LR_LOADFROMFILE)
            if h_big:
                ctypes.windll.user32.SendMessageW(hwnd, WM_SETICON, 1, h_big)
            if h_small:
                ctypes.windll.user32.SendMessageW(hwnd, WM_SETICON, 0, h_small)
    except Exception:
        pass


def bring_window_to_front_by_title(title: str) -> None:
    if not IS_WINDOWS or not title:
        return
    try:
        hwnd = ctypes.windll.user32.FindWindowW(None, title)
        if hwnd:
            ctypes.windll.user32.SetForegroundWindow(hwnd)
    except Exception:
        pass


def capture_active_window() -> Optional[int]:
    if IS_WINDOWS:
        try:
            return ctypes.windll.user32.GetForegroundWindow()
        except Exception:
            return None
    if IS_LINUX and shutil.which("xdotool"):
        try:
            out = subprocess.check_output(["xdotool", "getactivewindow"], text=True, timeout=0.5).strip()
            return int(out)
        except Exception:
            return None
    return None


def get_window_title(handle: Optional[int]) -> str:
    if IS_WINDOWS:
        if not handle:
            return ""
        try:
            length = ctypes.windll.user32.GetWindowTextLengthW(handle)
            if length > 0:
                buf = ctypes.create_unicode_buffer(length + 1)
                ctypes.windll.user32.GetWindowTextW(handle, buf, length + 1)
                return buf.value
        except Exception:
            pass
        return ""
    if IS_LINUX and handle and shutil.which("xdotool"):
        try:
            return subprocess.check_output(["xdotool", "getwindowname", str(handle)], text=True, timeout=0.5).strip()
        except Exception:
            return ""
    return ""


def restore_window_focus(handle: Optional[int]) -> bool:
    if not handle:
        return False
    if IS_WINDOWS:
        try:
            user32 = ctypes.windll.user32
            if not user32.IsWindow(handle):
                return False
            fg_hwnd = user32.GetForegroundWindow()
            if fg_hwnd != handle:
                cur_thread = ctypes.windll.kernel32.GetCurrentThreadId()
                target_thread = user32.GetWindowThreadProcessId(handle, None)
                if cur_thread != target_thread:
                    user32.AttachThreadInput(cur_thread, target_thread, True)
                    user32.SetForegroundWindow(handle)
                    user32.BringWindowToTop(handle)
                    user32.AttachThreadInput(cur_thread, target_thread, False)
                else:
                    user32.SetForegroundWindow(handle)
            return True
        except Exception:
            return False
    if IS_LINUX and shutil.which("xdotool"):
        try:
            subprocess.run(["xdotool", "windowactivate", "--sync", str(handle)], timeout=1.0, check=False)
            return True
        except Exception:
            return False
    return False


def get_webview_gui() -> Optional[str]:
    return "edgechromium" if IS_WINDOWS else None


def get_screen_work_area_bounds() -> Tuple[int, int, int, int]:
    """Retrieve usable screen bounds (excluding taskbar/dock when supported)."""
    if IS_WINDOWS:
        try:
            rect = wintypes.RECT()
            ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0)  # SPI_GETWORKAREA
            return rect.left, rect.top, rect.right, rect.bottom
        except Exception:
            try:
                w = ctypes.windll.user32.GetSystemMetrics(0)
                h = ctypes.windll.user32.GetSystemMetrics(1)
                return 0, 0, w, h
            except Exception:
                pass
    return 0, 0, 1920, 1080


def _macos_plist_path(app_name: str) -> str:
    slug = app_name.lower().replace(" ", "")
    return os.path.expanduser(f"~/Library/LaunchAgents/com.{slug}.engine.plist")


def _linux_desktop_path(app_name: str) -> str:
    slug = app_name.lower().replace(" ", "")
    cfg_dir = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(cfg_dir, "autostart", f"{slug}.desktop")


def is_autostart_enabled(app_name: str) -> bool:
    if IS_WINDOWS:
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_READ
            ) as k:
                winreg.QueryValueEx(k, app_name)
                return True
        except Exception:
            return False
    if IS_MACOS:
        return os.path.exists(_macos_plist_path(app_name))
    return os.path.exists(_linux_desktop_path(app_name))


def set_autostart_enabled(app_name: str, enabled: bool, launch_args: Sequence[str]) -> bool:
    if IS_WINDOWS:
        legacy_startup = os.path.join(
            os.environ.get("APPDATA", ""),
            r"Microsoft\Windows\Start Menu\Programs\Startup\WhisperFlow.lnk",
        )
        if os.path.exists(legacy_startup):
            try:
                os.remove(legacy_startup)
            except Exception:
                pass
        key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as k:
                if enabled:
                    cmd = " ".join(f'"{a}"' if (" " in a or "\\" in a or "/" in a) else a for a in launch_args)
                    winreg.SetValueEx(k, app_name, 0, winreg.REG_SZ, cmd)
                else:
                    try:
                        winreg.DeleteValue(k, app_name)
                    except FileNotFoundError:
                        pass
            return True
        except Exception:
            return False

    if IS_MACOS:
        plist_path = _macos_plist_path(app_name)
        try:
            if enabled:
                os.makedirs(os.path.dirname(plist_path), exist_ok=True)
                args_xml = "\n".join(f"        <string>{a}</string>" for a in launch_args)
                slug = app_name.lower().replace(" ", "")
                plist = (
                    '<?xml version="1.0" encoding="UTF-8"?>\n'
                    '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
                    '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
                    '<plist version="1.0"><dict>\n'
                    f"    <key>Label</key><string>com.{slug}.engine</string>\n"
                    f"    <key>ProgramArguments</key><array>\n{args_xml}\n    </array>\n"
                    "    <key>RunAtLoad</key><true/>\n"
                    "</dict></plist>\n"
                )
                with open(plist_path, "w", encoding="utf-8") as f:
                    f.write(plist)
            elif os.path.exists(plist_path):
                os.remove(plist_path)
            return True
        except Exception:
            return False

    desktop_path = _linux_desktop_path(app_name)
    try:
        if enabled:
            os.makedirs(os.path.dirname(desktop_path), exist_ok=True)
            exec_cmd = " ".join(f'"{a}"' if " " in a else a for a in launch_args)
            entry = (
                "[Desktop Entry]\n"
                "Type=Application\n"
                f"Name={app_name}\n"
                f"Exec={exec_cmd}\n"
                "X-GNOME-Autostart-enabled=true\n"
            )
            with open(desktop_path, "w", encoding="utf-8") as f:
                f.write(entry)
        elif os.path.exists(desktop_path):
            os.remove(desktop_path)
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Hardware Hotkey Polling, Audio Cues & Text Injection
# ---------------------------------------------------------------------------

def is_vk_pressed(vk_code: int) -> bool:
    if IS_WINDOWS:
        try:
            return bool(ctypes.windll.user32.GetAsyncKeyState(vk_code) & 0x8000)
        except Exception:
            return False
    return False


def _posix_key_pressed(name: str) -> bool:
    try:
        import keyboard

        return bool(keyboard.is_pressed(name))
    except Exception:
        return False


def is_hotkey_combo_down(configured_hotkey: str) -> bool:
    """Query hardware Push-to-Talk combo while ignoring Alt+Tab switching."""
    configured = (configured_hotkey or "ctrl+alt").lower().strip()
    if IS_WINDOWS:
        if is_vk_pressed(0x09):  # VK_TAB
            return False
        alt = is_vk_pressed(0x12) or is_vk_pressed(0xA4) or is_vk_pressed(0xA5)
        ctrl = is_vk_pressed(0x11) or is_vk_pressed(0xA2) or is_vk_pressed(0xA3)
        win = is_vk_pressed(0x5B) or is_vk_pressed(0x5C)
        r_alt = is_vk_pressed(0xA5)
        if configured == "right_alt":
            return r_alt and not ctrl and not win
        if "win" in configured and "alt" in configured:
            return win and alt
        return (ctrl and alt) or (win and alt)

    if _posix_key_pressed("tab"):
        return False
    alt = _posix_key_pressed("alt") or _posix_key_pressed("right alt")
    ctrl = _posix_key_pressed("ctrl")
    if configured == "right_alt":
        return _posix_key_pressed("right alt") and not ctrl
    return ctrl and alt


def is_toggle_combo_down() -> bool:
    if IS_WINDOWS:
        if not is_vk_pressed(0x20):  # VK_SPACE
            return False
        alt = is_vk_pressed(0x12) or is_vk_pressed(0xA4) or is_vk_pressed(0xA5)
        ctrl = is_vk_pressed(0x11) or is_vk_pressed(0xA2) or is_vk_pressed(0xA3)
        win = is_vk_pressed(0x5B) or is_vk_pressed(0x5C)
        return (ctrl and alt) or (win and alt)
    return _posix_key_pressed("space") and _posix_key_pressed("ctrl") and _posix_key_pressed("alt")


def is_escape_pressed() -> bool:
    return is_vk_pressed(0x1B) if IS_WINDOWS else _posix_key_pressed("esc")


def is_quickfix_combo_down() -> bool:
    if IS_WINDOWS:
        alt = is_vk_pressed(0x12) or is_vk_pressed(0xA4) or is_vk_pressed(0xA5)
        return alt and is_vk_pressed(0x5A)
    return _posix_key_pressed("alt") and _posix_key_pressed("z")


def wait_modifiers_released(timeout_sec: float = 0.35) -> None:
    if not IS_WINDOWS:
        time.sleep(0.05)
        return
    start = time.time()
    while time.time() - start < timeout_sec:
        alt = is_vk_pressed(0x12) or is_vk_pressed(0xA4) or is_vk_pressed(0xA5)
        ctrl = is_vk_pressed(0x11) or is_vk_pressed(0xA2) or is_vk_pressed(0xA3)
        win = is_vk_pressed(0x5B) or is_vk_pressed(0x5C)
        if not (alt or ctrl or win):
            break
        time.sleep(0.01)


def play_tone_async(freq_hz: int, duration_ms: int) -> None:
    if not IS_WINDOWS or winsound is None:
        return

    def _beep():
        try:
            winsound.Beep(freq_hz, duration_ms)
        except Exception:
            pass

    threading.Thread(target=_beep, daemon=True).start()


def is_wayland_session() -> bool:
    return IS_LINUX and (
        os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland"
        or bool(os.environ.get("WAYLAND_DISPLAY"))
    )


def posix_copy_clipboard(text: str) -> bool:
    """Copy text cleanly on macOS (pbcopy) and Linux (wl-copy / xclip / xsel / pyperclip)."""
    payload = (text or "").encode("utf-8")
    try:
        if IS_MACOS and shutil.which("pbcopy"):
            subprocess.run(["pbcopy"], input=payload, timeout=1.5, check=True)
            return True
        if IS_LINUX:
            if is_wayland_session() and shutil.which("wl-copy"):
                subprocess.run(["wl-copy"], input=payload, timeout=1.5, check=True)
                return True
            if shutil.which("xclip"):
                subprocess.run(["xclip", "-selection", "clipboard"], input=payload, timeout=1.5, check=True)
                return True
            if shutil.which("xsel"):
                subprocess.run(["xsel", "--clipboard", "--input"], input=payload, timeout=1.5, check=True)
                return True
        import pyperclip

        pyperclip.copy(text or "")
        return True
    except Exception:
        return False


def send_paste_shortcut() -> bool:
    try:
        if IS_MACOS:
            subprocess.run(
                ["osascript", "-e", 'tell application "System Events" to keystroke "v" using command down'],
                timeout=1.5,
                check=False,
            )
            return True
        if IS_LINUX:
            if is_wayland_session() and shutil.which("wtype"):
                subprocess.run(["wtype", "-M", "ctrl", "-k", "v", "-m", "ctrl"], timeout=1.0, check=False)
                return True
            if shutil.which("xdotool"):
                subprocess.run(["xdotool", "key", "ctrl+v"], timeout=1.0, check=False)
                return True
        import keyboard

        keyboard.send("ctrl+v")
        return True
    except Exception as exc:
        logging.warning("send_paste_shortcut failed: %s", exc)
        return False


def send_undo_shortcut() -> bool:
    try:
        if IS_MACOS:
            subprocess.run(
                ["osascript", "-e", 'tell application "System Events" to keystroke "z" using command down'],
                timeout=1.5,
                check=False,
            )
            return True
        if IS_LINUX:
            if is_wayland_session() and shutil.which("wtype"):
                subprocess.run(["wtype", "-M", "ctrl", "-k", "z", "-m", "ctrl"], timeout=1.0, check=False)
                return True
            if shutil.which("xdotool"):
                subprocess.run(["xdotool", "key", "ctrl+z"], timeout=1.0, check=False)
                return True
        import keyboard

        keyboard.send("ctrl+z")
        return True
    except Exception as exc:
        logging.warning("send_undo_shortcut failed: %s", exc)
        return False

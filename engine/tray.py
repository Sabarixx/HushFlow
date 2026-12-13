"""
engine/tray.py - System Tray Icon & Menu

Handles:
- pystray icon creation and lifecycle
- Menu actions: quit, open studio, toggle HUD, cleanup level, model selection
- Icon state updates (idle, recording, transcribing)
"""

import logging
import threading

try:
    import pystray
except (ImportError, OSError, Exception):
    pystray = None

from app_paths import APP_NAME
from engine.audio import AudioManager
from engine.ipc import IPCManager
from engine.model import ModelManager
from security_utils import safe_error_summary


class TrayManager:
    """Manages system tray icon and menu."""

    def __init__(
        self,
        audio_manager: AudioManager,
        ipc_manager: IPCManager,
        model_manager: ModelManager,
        config_getter,
        hud_getter,
        cleanup_level_getter,
        shutdown_flag,
    ):
        self.audio_manager = audio_manager
        self.ipc_manager = ipc_manager
        self.model_manager = model_manager
        self.config_getter = config_getter
        self.hud_getter = hud_getter
        self.cleanup_level_getter = cleanup_level_getter
        self.shutdown_flag = shutdown_flag

        self.icon = None
        self._icon_thread = None

    def start(self):
        """Initialize and start tray icon."""
        if pystray is None:
            logging.warning("pystray unavailable; skipping system tray.")
            return

        try:
            self._build_menu()
            self.icon = pystray.Icon(
                APP_NAME,
                self._create_icon("idle"),
                f"{APP_NAME} — Ready",
                self.menu,
            )
            self._icon_thread = threading.Thread(target=self.icon.run, daemon=True)
            self._icon_thread.start()
        except Exception as e:
            logging.warning(f"Could not initialize system tray icon: {e}")

    def _create_icon(self, state: str):
        """Delegate tray icon rendering to 4x supersampled HushFlow squircle generator."""
        from brand_assets import render_tray_icon
        return render_tray_icon(state=state, size=64)

    def _build_menu(self):
        """Build tray menu with dynamic items."""

        def on_quit(icon, item):
            self.shutdown_flag.set()
            icon.stop()

        def toggle_hud(icon, item):
            hud = self.hud_getter()
            if hud:
                new_state = not hud.visible
                hud.set_visible(new_state)
                cfg = self.config_getter().copy()
                cfg["hud_visible"] = new_state
                from app_paths import save_config
                save_config(cfg)

        def set_cleanup_level(level):
            def _action(icon, item):
                self.model_manager.set_cleanup_level(level, self.hud_getter())
            return _action

        def set_active_model(model_name):
            def _action(icon, item):
                self.model_manager.set_active_model(model_name)
            return _action

        def is_cleanup_active(level):
            return lambda item: self.cleanup_level_getter() == level

        def is_model_active(model_key):
            from app_paths import canonical_model_key
            return lambda item: canonical_model_key(self.config_getter().get("model")) == model_key

        def is_model_enabled(model_key):
            from app_paths import resolve_model_path
            return lambda item: os.path.exists(resolve_model_path(model_key, fallback_any=False))

        import os
        from app_paths import canonical_model_key

        self.menu = pystray.Menu(
            pystray.MenuItem(f"{APP_NAME} — Ready", None, enabled=False),
            pystray.MenuItem(f"Open {APP_NAME} Studio", lambda icon, item: self.ipc_manager.open_studio_window(), default=True),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Floating Edge Indicator", toggle_hud, checked=lambda item: self.hud_getter().visible if self.hud_getter() else False),
            pystray.MenuItem(
                "Cleanup Mode",
                pystray.Menu(
                    pystray.MenuItem("None (Verbatim)", set_cleanup_level("none"), checked=is_cleanup_active("none")),
                    pystray.MenuItem("Light (Filler Removal)", set_cleanup_level("light"), checked=is_cleanup_active("light")),
                    pystray.MenuItem("Medium (Self-Correction)", set_cleanup_level("medium"), checked=is_cleanup_active("medium")),
                    pystray.MenuItem("High (Full Polish)", set_cleanup_level("high"), checked=is_cleanup_active("high")),
                ),
            ),
            pystray.MenuItem(
                "Speech Model",
                pystray.Menu(
                    pystray.MenuItem(
                        "Groq Whisper Large v3 Turbo (Cloud • Ultra-Fast)",
                        set_active_model("groq-whisper-large-v3-turbo"),
                        checked=is_model_active("groq-whisper-large-v3-turbo"),
                    ),
                    pystray.MenuItem(
                        "Groq Whisper Large v3 (Cloud • Max Accuracy)",
                        set_active_model("groq-whisper-large-v3"),
                        checked=is_model_active("groq-whisper-large-v3"),
                    ),
                    pystray.Menu.SEPARATOR,
                    pystray.MenuItem(
                        "Small English (Local Offline)",
                        set_active_model("small.en-q5_1"),
                        checked=is_model_active("small.en-q5_1"),
                        enabled=is_model_enabled("small.en-q5_1"),
                    ),
                    pystray.MenuItem(
                        "Large v3 Turbo (Local Offline)",
                        set_active_model("large-v3-turbo"),
                        checked=is_model_active("large-v3-turbo"),
                        enabled=is_model_enabled("large-v3-turbo"),
                    ),
                    pystray.MenuItem(
                        "Base English (Local Ultra-Light)",
                        set_active_model("base.en"),
                        checked=is_model_active("base.en"),
                        enabled=is_model_enabled("base.en"),
                    ),
                ),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(f"Quit {APP_NAME}", on_quit),
        )

    def update_state(self, state: str, title: str = None):
        """Update tray icon state and tooltip."""
        if self.icon:
            try:
                self.icon.icon = self._create_icon(state)
                if title:
                    self.icon.title = title
            except Exception:
                pass

    def stop(self):
        """Stop tray icon."""
        if self.icon:
            try:
                self.icon.stop()
            except Exception:
                pass
"""
hushflow_main.py - Unified Entry Point for Standalone HushFlow.exe
Configures Per-Monitor v2 DPI awareness before any GUI subsystem loads, then
routes cleanly without loading heavy GUI modules when launched headless:
- Default (no flags): Launches HushFlow Studio GUI
- --engine: Runs background voice dictation service (Tray + HUD + whisper-server)
- --quickfix: Opens Quick Correction popup dialog
- --stop: Stops active background Engine & whisper-server cleanly
"""

import ctypes
import sys


def _enable_early_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 (-4)
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def main():
    _enable_early_dpi_awareness()
    args = set(a.lower() for a in sys.argv[1:])
    if "--engine" in args:
        import whisper_flow
        whisper_flow.main()
    elif "--quickfix" in args:
        import quick_fix
        quick_fix.main()
    elif "--stop" in args:
        import whisper_flow
        whisper_flow.stop_running_engine()
    else:
        import whisper_flow_studio
        whisper_flow_studio.main()


if __name__ == "__main__":
    main()

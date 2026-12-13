"""
core/constants.py - Single Source of Truth for HushFlow Configuration, Ports, Timing & Models
"""

APP_NAME = "HushFlow"
APP_VERSION = "2.2.0"
APP_PUBLISHER = "HushFlow"
APP_TAGLINE = "Ultra-Fast Voice Dictation (Cloud Turbo + Local Fallback)"
REPO_URL = "https://github.com/Sabarixx/HushFlow"

# Loopback ports
STUDIO_IPC_PORT = 48765
ENGINE_CTL_PORT = 48766
DEFAULT_WHISPER_PORT = 8080
FALLBACK_WHISPER_PORTS = tuple(range(18080, 18100))

# Audio & Live VAD pipeline thresholds
SAMPLE_RATE = 16000
CHANNELS = 1
MIN_AUDIO_DURATION = 0.25
AUDIO_BLOCKSIZE = 1024
VAD_MIN_CHUNK_SEC = 1.6
VAD_MAX_CHUNK_SEC = 10.0
VAD_SILENCE_SPLIT_SEC = 0.32
VAD_SILENCE_RMS_THRESHOLD = 175.0
MAX_AUDIO_WAV_BYTES = 24 * 1024 * 1024

# Hotkey & HUD state machine timing
PTT_TAP_MAX_SEC = 0.38
DOUBLE_TAP_GAP_SEC = 0.52
PTT_GRACE_SEC = 0.45
LONG_HOLD_GRACE_SEC = 0.06
TOGGLE_DEBOUNCE_SEC = 0.45
LOCK_STOP_GUARD_SEC = 0.40
MAX_LOCKED_SEC = 900.0
QUICKFIX_WINDOW_SEC = 15.0
HUD_RENDER_SCALE = 3
HUD_TARGET_FPS = 60

# Security & IPC bounds
DPAPI_PREFIX = "dpapi:v1:"
POSIX_SECRET_PREFIX = "posix:v1:"
CRYPTPROTECT_UI_FORBIDDEN = 0x01
MAX_IPC_BYTES = 32768
MAX_RULE_COUNT = 500
MAX_RULE_LEN = 120
ALLOWED_HOTKEYS = {"ctrl+alt", "win+alt", "right_alt"}
ALLOWED_CLEANUP_LEVELS = {"none", "light", "medium", "high"}

# Logging rotation
LOG_MAX_BYTES = 2 * 1024 * 1024
LOG_BACKUP_COUNT = 3

MODEL_REGISTRY = {
    "groq-whisper-large-v3-turbo": {
        "backend": "groq",
        "api_model": "whisper-large-v3-turbo",
        "filename": "",
        "label": "Groq Whisper Large v3 Turbo (Cloud • Ultra-Fast)",
        "size_mb": 0,
        "ram_mb": "Cloud ~150 ms",
        "url": "",
    },
    "groq-whisper-large-v3": {
        "backend": "groq",
        "api_model": "whisper-large-v3",
        "filename": "",
        "label": "Groq Whisper Large v3 (Cloud • Max Accuracy)",
        "size_mb": 0,
        "ram_mb": "Cloud ~250 ms",
        "url": "",
    },
    "small.en-q5_1": {
        "backend": "local",
        "filename": "ggml-small.en-q5_1.bin",
        "label": "Small English (Local Offline)",
        "size_mb": 190,
        "size_bytes": 190098681,
        "sha256": "bfdff4894dcb76bbf647d56263ea2a96645423f1669176f4844a1bf8e478ad30",
        "ram_mb": "~190 MB",
        "url": "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-small.en-q5_1.bin",
    },
    "large-v3-turbo": {
        "backend": "local",
        "filename": "ggml-large-v3-turbo-q5_0.bin",
        "label": "Large v3 Turbo (Local Offline)",
        "size_mb": 574,
        "size_bytes": 574041195,
        "sha256": "394221709cd5ad1f40c46e6031ca61bce88931e6e088c188294c6d5a55ffa7e2",
        "ram_mb": "~574 MB",
        "url": "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo-q5_0.bin",
    },
    "base.en": {
        "backend": "local",
        "filename": "ggml-base.en.bin",
        "label": "Base English (Local Ultra-Light)",
        "size_mb": 148,
        "size_bytes": 147964211,
        "sha256": "a03779c86df3323075f5e796cb2ce5029f00ec8869eee3fdfb897afe36c6d002",
        "ram_mb": "~148 MB",
        "url": "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.en.bin",
    },
}

BUNDLED_BINARY_SHA256 = {
    "whisper-server.exe": "3dcfe9aa94e53e98d9a8d8584b78dc8e6c921269fbc8a4f17b17b915a752775c",
    "whisper-cli.exe": "e0edcaf6b84f4faf89d6a170e5ea88940d876fe7d2069255926677b4882ad11c",
    "whisper.dll": "d4f9fb812680755429cb67e256eb73bdd1c2f22389ef95851a2684503ff7236c",
    "ggml.dll": "84ae490e0689768273e3a4c5eeec7c8bd009070563f93c648d4c09f8fb7b315a",
    "ggml-cpu.dll": "8865ad343103076f62d45ba5435d0ac13674000019d3845d2a4b5e6c236efa8a",
    "ggml-base.dll": "d67d6bd4af1801d7c5d6feda38b1ac401c39975815ac18ee29b12b448ee41d36",
}

WHISPER_RUNTIME_DLLS = (
    "whisper.dll",
    "ggml.dll",
    "ggml-cpu.dll",
    "ggml-base.dll",
)

MODEL_ALIASES = {
    "groq": "groq-whisper-large-v3-turbo",
    "groq-turbo": "groq-whisper-large-v3-turbo",
    "whisper-large-v3-turbo": "groq-whisper-large-v3-turbo",
    "groq-whisper-large-v3-turbo": "groq-whisper-large-v3-turbo",
    "groq-whisper-large-v3": "groq-whisper-large-v3",
    "whisper-large-v3": "groq-whisper-large-v3",
    "small": "small.en-q5_1",
    "small.en": "small.en-q5_1",
    "small.en-q5_1": "small.en-q5_1",
    "large": "large-v3-turbo",
    "large-v3": "large-v3-turbo",
    "large-v3-turbo": "large-v3-turbo",
    "base": "base.en",
    "base.en": "base.en",
}

DEFAULT_CONFIG = {
    "cleanup_level": "medium",
    "model": "groq-whisper-large-v3-turbo",
    "local_fallback_model": "small.en-q5_1",
    "groq_api_key": "",
    "language": "en",
    "streaming_vad_enabled": True,
    "hud_visible": True,
    "hotkey": "ctrl+alt",
    "toggle_hotkey": "ctrl+alt+space",
    "double_tap_lock": True,
    "hands_free_toggle_enabled": True,
    "dock_y": 360,
    "mic_device": None,
    "save_training_audio": False,
    "zero_clipboard_typing": False,
    "onboarding_completed": False,
    "custom_vocabulary": [
        "HushFlow",
        "PowerShell",
        "FastAPI",
        "Python",
    ],
    "word_replacements": {},
}

"""
asr_pipeline.py - Low-Latency Hybrid ASR & Live VAD Streaming Pipeline for HushFlow

Architecture:
1. Primary Cloud Engine: Groq Whisper (`whisper-large-v3-turbo` / `whisper-large-v3`)
   via persistent keep-alive HTTP client (~150-300 ms per chunk).
2. Live VAD Chunked Streaming: Splits long speech at natural pauses *while the user
   is still speaking* and transcribes completed chunks in a background worker thread,
   leaving only the final tail when the hotkey is released.
3. Seamless Local Fallback: Automatically falls back to in-memory `whisper-server.exe`
   (port 8080) or `whisper-cli.exe` if offline or if no Groq API key is configured.
"""

import io
import logging
import os
import queue
import struct
import subprocess
import sys
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np
import requests
import requests.adapters

from app_paths import (
    BUNDLED_BINARY_SHA256,
    BUNDLE_DIR,
    INSTALL_DIR,
    MODEL_REGISTRY,
    WHISPER_RUNTIME_DLLS,
    canonical_model_key,
    expected_model_integrity,
    get_groq_api_key,
    get_hardware_summary,
    is_cloud_model,
    resolve_model_path,
)
from audio.vad import StreamingVADSession
from platform_compat import get_hidden_creationflags, get_subprocess_env
from security_utils import (
    MAX_AUDIO_WAV_BYTES,
    TokenBucketRateLimiter,
    harden_path_acl,
    safe_error_summary,
    verify_file_integrity,
    verify_whisper_bundle,
)

try:
    from groq import Groq
    GROQ_SDK_AVAILABLE = True
except ImportError:
    Groq = None
    GROQ_SDK_AVAILABLE = False

from core.constants import (
    CHANNELS,
    MIN_AUDIO_DURATION,
    SAMPLE_RATE,
    VAD_MAX_CHUNK_SEC,
    VAD_MIN_CHUNK_SEC,
    VAD_SILENCE_RMS_THRESHOLD,
    VAD_SILENCE_SPLIT_SEC,
)

from audio.utils import (
    encode_wav_bytes,
    calculate_audio_rms,
    is_audio_silent,
    is_hallucination_or_empty,
    merge_chunk_transcripts,
)


class GroqClientPool:
    """Thread-safe persistent Groq SDK client reusing HTTP/TLS keep-alive sockets."""

    def __init__(self):
        self._lock = threading.Lock()
        self._api_key: str = ""
        self._client = None
        self._key_test_limiter = TokenBucketRateLimiter(rate_per_sec=0.5, capacity=4.0)
        self._asr_limiter = TokenBucketRateLimiter(rate_per_sec=2.5, capacity=10.0)

    def get_client(self, api_key: str):
        key = (api_key or "").strip()
        if not key or not GROQ_SDK_AVAILABLE:
            return None
        with self._lock:
            if self._client is None or self._api_key != key:
                self._api_key = key
                self._client = Groq(api_key=key, timeout=8.0, max_retries=1)
            return self._client

    def warmup_async(self, api_key: str):
        """Warm TLS connection in background so the first dictation chunk has zero handshake lag."""
        key = (api_key or "").strip()
        if not key or not GROQ_SDK_AVAILABLE:
            return

        def _warm():
            try:
                client = self.get_client(key)
                if client is not None:
                    client.models.list()
            except Exception:
                pass

        threading.Thread(target=_warm, daemon=True).start()

    def validate_key(self, api_key: str) -> Tuple[bool, str]:
        """Validate a Groq API key by listing available models."""
        key = (api_key or "").strip()
        if not key:
            return False, "API key is empty."
        if not GROQ_SDK_AVAILABLE:
            return False, "groq Python SDK is not installed."
        if not self._key_test_limiter.allow():
            return False, "Rate limited: please wait a moment before testing again."
        try:
            client = Groq(api_key=key, timeout=5.0, max_retries=0)
            client.models.list()
            return True, "Connected to Groq Cloud."
        except Exception as exc:
            summary = safe_error_summary(exc, max_len=100)
            if "401" in summary or "invalid_api_key" in summary.lower() or "authentication" in summary.lower():
                return False, "Invalid Groq API key (401 Unauthorized)."
            return False, f"Connection failed: {summary}"


GROQ_POOL = GroqClientPool()


class ASREngine:
    """Unified speech-to-text dispatcher supporting Groq Cloud Turbo + local whisper.cpp fallback."""

    def __init__(
        self,
        http_session: Optional[requests.Session] = None,
        server_url: str = "http://127.0.0.1:8080",
        whisper_cli_path: str = "",
    ):
        if http_session is None:
            http_session = requests.Session()
            http_session.mount("http://", requests.adapters.HTTPAdapter(pool_connections=5, pool_maxsize=10))
        self.http_session = http_session
        safe_url = (server_url or "http://127.0.0.1:8080").strip().rstrip("/")
        if not safe_url.startswith(("http://127.0.0.1:", "http://localhost:")):
            safe_url = "http://127.0.0.1:8080"
        self.server_url = safe_url
        self.whisper_cli_path = whisper_cli_path

    def transcribe_wav_bytes(
        self,
        wav_bytes: bytes,
        config: Dict,
        prompt: str = "",
        temp_wav_path: Optional[str] = None,
        duration_sec: float = 0.0,
    ) -> Tuple[str, str]:
        """
        Transcribe WAV bytes using configured cloud or local model.
        Returns (transcript_text, backend_used).
        """
        if not wav_bytes or len(wav_bytes) > MAX_AUDIO_WAV_BYTES:
            if wav_bytes and len(wav_bytes) > MAX_AUDIO_WAV_BYTES:
                logging.warning("Audio payload exceeded MAX_AUDIO_WAV_BYTES cap; dropping oversized segment.")
            return "", "none"

        prompt = (prompt or "")[:1200]
        model_key = canonical_model_key(config.get("model"))
        meta = MODEL_REGISTRY[model_key]
        api_key = get_groq_api_key(config)
        lang = (config.get("language") or "en").strip().lower()

        # 1. Primary Cloud Path (Groq Whisper Large-v3-Turbo / Large-v3)
        if is_cloud_model(model_key) and api_key and GROQ_SDK_AVAILABLE:
            if GROQ_POOL._asr_limiter.allow():
                api_model = meta.get("api_model", "whisper-large-v3-turbo")
                t0 = time.perf_counter()
                try:
                    client = GROQ_POOL.get_client(api_key)
                    kwargs = {
                        "file": ("audio.wav", wav_bytes, "audio/wav"),
                        "model": api_model,
                        "response_format": "json",
                        "temperature": 0.0,
                    }
                    if prompt:
                        kwargs["prompt"] = prompt[-800:]
                    if lang and lang != "auto":
                        kwargs["language"] = lang
                    resp = client.audio.transcriptions.create(**kwargs)
                    text = (getattr(resp, "text", None) or "").strip()
                    elapsed_ms = (time.perf_counter() - t0) * 1000.0
                    logging.info(f"Groq ASR [{api_model}] {duration_sec:.1f}s audio -> {elapsed_ms:.0f} ms (len={len(text)})")
                    return text, f"groq:{api_model}"
                except Exception as exc:
                    logging.warning(f"Groq ASR failed ({safe_error_summary(exc)}); falling back to local whisper.")
            else:
                logging.warning("Groq ASR client rate limit reached; routing chunk to local whisper fallback.")

        # 2. Local In-Memory whisper-server Path (direct POST, zero pre-flight GET /health)
        dyn_timeout = max(20.0, duration_sec * 3.0) if duration_sec > 0 else 45.0
        try:
            files = {"file": ("audio.wav", wav_bytes, "audio/wav")}
            data = {"temperature": "0.0", "response_format": "json", "prompt": prompt}
            resp = self.http_session.post(
                f"{self.server_url}/inference",
                files=files,
                data=data,
                timeout=dyn_timeout,
            )
            if resp.status_code == 200:
                text = resp.json().get("text", "").strip()
                return text, "local:whisper-server"
        except Exception as exc:
            logging.warning(f"whisper-server inference failed ({safe_error_summary(exc)}); checking CLI fallback.")

        # 3. Last-resort whisper-cli Fallback (SHA-256 verified binary, runtime DLLs & model)
        if self.whisper_cli_path and os.path.exists(self.whisper_cli_path) and temp_wav_path:
            ok_cli, reason_cli = verify_whisper_bundle(
                self.whisper_cli_path,
                BUNDLED_BINARY_SHA256,
                WHISPER_RUNTIME_DLLS,
            )
            if not ok_cli:
                logging.error(f"Refusing whisper-cli execution ({reason_cli}).")
                return "", "none"

            fallback_model = config.get("local_fallback_model", "small.en-q5_1")
            model_path = resolve_model_path(fallback_model if is_cloud_model(model_key) else model_key)
            if os.path.exists(model_path):
                exp_sha, exp_size = expected_model_integrity(model_path)
                if exp_sha:
                    ok_mdl, reason_mdl = verify_file_integrity(model_path, exp_sha, exp_size)
                    if not ok_mdl:
                        logging.error(f"Refusing local model verification failure ({reason_mdl}).")
                        return "", "none"

                threads = get_hardware_summary().get("opt_threads_num", "4")
                try:
                    with open(temp_wav_path, "wb") as f:
                        f.write(wav_bytes)
                    harden_path_acl(temp_wav_path, is_dir=False)
                    cmd = [
                        self.whisper_cli_path,
                        "-m", model_path,
                        "-f", temp_wav_path,
                        "-nt", "-np", "-fa",
                        "-bo", "1", "-bs", "1",
                        "-t", threads,
                        "-nth", "0.65",
                        "-sns",
                        "--prompt", prompt,
                    ]
                    res = subprocess.run(
                        cmd,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        timeout=dyn_timeout,
                        env=get_subprocess_env(self.whisper_cli_path, (BUNDLE_DIR, INSTALL_DIR)),
                        creationflags=get_hidden_creationflags(),
                    )
                    return res.stdout.strip(), "local:whisper-cli"
                except Exception as exc:
                    logging.error(f"whisper-cli execution failed ({safe_error_summary(exc)}).")
                finally:
                    if os.path.exists(temp_wav_path):
                        try:
                            os.remove(temp_wav_path)
                        except Exception:
                            pass

        return "", "none"

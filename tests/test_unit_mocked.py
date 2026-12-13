"""
tests/test_unit_mocked.py - Fast, Deterministic, Headless Unit Tests

Runs cleanly on Windows, macOS, and Linux without live microphones,
GUI display servers, network access, or compiled whisper-server binaries.
"""

from http.server import BaseHTTPRequestHandler, HTTPServer
import hashlib
import json
import os
import sys
import tempfile
import threading
import time
from unittest.mock import Mock

import numpy as np

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import asr_pipeline as ap
from cleanup import CorrectionRule, RuleEngine
from core.config import ConfigStore, ModelIntegrityCache
from core.constants import DEFAULT_CONFIG, STUDIO_IPC_PORT, VAD_MIN_CHUNK_SEC
from core.logging_utils import LocalMetricsTracker
import platform_compat as pc
from security_utils import sanitize_log_text, verify_file_integrity
from studio_ui import build_studio_html
from ui.hud_base import AbstractHUD


def _speech_frames(seconds: float, sample_rate: int = 16000) -> np.ndarray:
    n = int(seconds * sample_rate)
    t = np.linspace(0, seconds * 200, n, dtype=np.float32)
    return (np.sin(t) * 6500).astype(np.int16).reshape(-1, 1)


def _silence_frames(seconds: float, sample_rate: int = 16000) -> np.ndarray:
    return np.zeros((int(seconds * sample_rate), 1), dtype=np.int16)


def test_config_store_thread_safety():
    state = {"val": 0, "model": DEFAULT_CONFIG["model"]}
    io_lock = threading.Lock()

    def _load():
        with io_lock:
            return dict(state)

    def _save(cfg):
        with io_lock:
            state.clear()
            state.update(cfg)
        return True

    store = ConfigStore(_load, _save)
    assert STUDIO_IPC_PORT == 48765

    errors = []

    def _worker(idx: int):
        try:
            for j in range(25):
                store.update({"val": idx * 100 + j})
                snap = store.get()
                assert isinstance(snap, dict)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5.0)
    assert not errors


def test_model_integrity_cache_rejects_corrupted_file():
    cache = ModelIntegrityCache()
    with tempfile.TemporaryDirectory() as tmp:
        bad_path = os.path.join(tmp, "corrupt.bin")
        with open(bad_path, "wb") as f:
            f.write(b"")  # 0-byte truncated file
        assert not cache.verify(bad_path, "a" * 64, 100, verify_file_integrity)

        good_path = os.path.join(tmp, "valid.bin")
        payload = b"GGML_VALID_MODEL_BYTES"
        with open(good_path, "wb") as f:
            f.write(payload)
        good_sha = hashlib.sha256(payload).hexdigest()

        assert cache.verify(good_path, good_sha, len(payload), verify_file_integrity)
        # Cached fast hit + size mismatch rejection
        assert cache.verify(good_path, good_sha, len(payload), verify_file_integrity)
        assert not cache.verify(good_path, good_sha, len(payload) + 10, verify_file_integrity)


def test_vad_lock_free_callback_and_pause_split():
    assert VAD_MIN_CHUNK_SEC == 1.6
    mock_engine = Mock(spec=ap.ASREngine)
    mock_engine.transcribe_wav_bytes.side_effect = [
        ("hello world", "mock:1"),
        ("second segment", "mock:2"),
    ]

    vad = ap.StreamingVADSession(
        engine=mock_engine,
        config={"model": "groq-whisper-large-v3-turbo"},
        base_prompt="vocab",
        min_chunk_sec=1.0,
        silence_split_sec=0.3,
        enabled=True,
    )

    t0 = time.perf_counter()
    for _ in range(6):
        vad.feed(_speech_frames(0.2))
    feed_elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert feed_elapsed_ms < 50.0

    for _ in range(2):
        vad.feed(_silence_frames(0.2))
    time.sleep(0.25)
    assert mock_engine.transcribe_wav_bytes.call_count == 1

    for _ in range(3):
        vad.feed(_speech_frames(0.2))
    text, full_audio, total_dur, backend = vad.finish()
    assert mock_engine.transcribe_wav_bytes.call_count == 2
    assert text == "hello world second segment"
    assert backend == "mock:2"
    assert total_dur > 1.5 and len(full_audio) > 0


def test_vad_cancel_discards_without_transcribing():
    mock_engine = Mock(spec=ap.ASREngine)
    vad = ap.StreamingVADSession(
        engine=mock_engine,
        config={"model": "groq-whisper-large-v3-turbo"},
        base_prompt="",
        enabled=True,
    )
    vad.feed(_speech_frames(0.3))
    vad.cancel()
    time.sleep(0.1)
    assert mock_engine.transcribe_wav_bytes.call_count == 0


def test_probe_whisper_server_rejects_unrelated_service(monkeypatch):
    class _UnrelatedHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Server", "FastAPI/Uvicorn")
            self.end_headers()
            self.wfile.write(b'{"status": "ok"}')

        def log_message(self, format, *args):
            return

    srv = HTTPServer(("127.0.0.1", 0), _UnrelatedHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        monkeypatch.setattr(pc, "is_whisper_server_process_running", lambda: False)
        assert pc.probe_whisper_server(f"http://127.0.0.1:{port}", timeout=0.5) is False

        monkeypatch.setattr(pc, "is_whisper_server_process_running", lambda: True)
        assert pc.probe_whisper_server(f"http://127.0.0.1:{port}", timeout=0.5) is True
    finally:
        srv.shutdown()
        srv.server_close()


def test_deferred_model_hot_swap(monkeypatch):
    import whisper_flow as wf

    orig_cfg = wf.get_runtime_config()
    orig_model = orig_cfg.get("model")
    try:
        monkeypatch.setattr(wf, "save_config", lambda c: True)
        monkeypatch.setattr(wf.GROQ_POOL, "warmup_async", lambda k: None)

        wf._set_dictation_active(True)
        wf.set_active_model("groq-whisper-large-v3")
        # Must remain deferred while dictation is active
        assert wf._pending_model_switch == "groq-whisper-large-v3"

        wf._set_dictation_active(False)
        wf.apply_pending_model_switch()
        assert wf._pending_model_switch is None
        assert wf.get_runtime_config().get("model") == "groq-whisper-large-v3"
    finally:
        wf._set_dictation_active(False)
        wf._pending_model_switch = None
        if orig_model:
            wf._config_lock.acquire()
            try:
                wf.CONFIG["model"] = orig_model
            finally:
                wf._config_lock.release()


def test_cleanup_rule_engine_and_retraction():
    rule = CorrectionRule("sample", r"\bfoo\b", "bar")
    pat, repl = rule.compile()
    assert pat.sub(repl, "say Foo") == "say bar"

    eng = RuleEngine()
    out = eng.clean("um let us meet at 8 30 am, scratch that make that 9 15 am", level="medium")
    assert "9:15 AM" in out and "8:30" not in out


def test_local_metrics_tracker_redacts_secrets():
    with tempfile.TemporaryDirectory() as tmp:
        ev_file = os.path.join(tmp, "events.jsonl")
        tracker = LocalMetricsTracker(events_path=ev_file, sanitizer=sanitize_log_text)
        tracker.record_dictation("groq:whisper-large-v3-turbo", 2.4, 145.2, 42)
        tracker.emit_event("error", detail="Bearer gsk_super_secret_token_123456")

        snap = tracker.snapshot()
        assert snap["dictations_total"] == 1
        assert snap["last_latency_ms"] == 145.2

        lines = [json.loads(ln) for ln in open(ev_file, encoding="utf-8")]
        assert lines[0]["event"] == "dictation_complete"
        assert "gsk_super_secret" not in json.dumps(lines[1])
        assert "[REDACTED]" in lines[1]["detail"]


def test_abstract_hud_and_studio_ui_csp():
    from desktop_hud import DesktopHUD

    assert issubclass(DesktopHUD, AbstractHUD)
    html = build_studio_html("")
    assert "script-src 'sha256-" in html
    assert "Download Local (190 MB)" in html

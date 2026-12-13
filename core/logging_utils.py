"""
core/logging_utils.py - Local-Only Rotating Logs, Secret Redaction & Latency Metrics

Strictly air-gapped: never sends telemetry over the network. Writes rotated
human-readable logs and optional redacted JSONL latency/error events locally.
"""

import json
import logging
from logging.handlers import RotatingFileHandler
import os
import threading
import time
from typing import Any, Dict, Optional

from core.constants import LOG_BACKUP_COUNT, LOG_MAX_BYTES


def configure_rotating_logging(
    log_file: str,
    level: int = logging.INFO,
    redaction_installer=None,
    acl_hardener=None,
) -> logging.Logger:
    """Attach a thread-safe RotatingFileHandler + secret redaction filter once."""
    parent = os.path.dirname(os.path.abspath(log_file))
    if parent:
        os.makedirs(parent, exist_ok=True)
        if acl_hardener:
            acl_hardener(parent, is_dir=True)

    root = logging.getLogger()
    root.setLevel(level)
    norm_target = os.path.normcase(os.path.abspath(log_file))

    has_handler = any(
        isinstance(h, RotatingFileHandler)
        and os.path.normcase(os.path.abspath(getattr(h, "baseFilename", ""))) == norm_target
        for h in root.handlers
    )
    if not has_handler:
        handler = RotatingFileHandler(
            log_file,
            maxBytes=LOG_MAX_BYTES,
            backupCount=LOG_BACKUP_COUNT,
            encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        root.addHandler(handler)
        if acl_hardener and os.path.exists(log_file):
            acl_hardener(log_file, is_dir=False)

    if redaction_installer:
        redaction_installer()
    return root


class LocalMetricsTracker:
    """Thread-safe local observability counters & redacted JSONL event sink."""

    def __init__(self, events_path: Optional[str] = None, sanitizer=None, acl_hardener=None):
        self._lock = threading.Lock()
        self._events_path = events_path
        self._sanitizer = sanitizer
        self._acl_hardener = acl_hardener
        self._counters: Dict[str, int] = {
            "dictations_total": 0,
            "dictations_failed": 0,
            "audio_callback_drops": 0,
            "fallback_hits": 0,
            "model_swaps": 0,
        }
        self._last_latency_ms: float = 0.0

    def increment(self, key: str, delta: int = 1) -> int:
        with self._lock:
            self._counters[key] = self._counters.get(key, 0) + delta
            return self._counters[key]

    def record_dictation(
        self,
        backend: str,
        duration_sec: float,
        post_release_ms: float,
        char_count: int,
    ) -> None:
        with self._lock:
            self._counters["dictations_total"] = self._counters.get("dictations_total", 0) + 1
            self._last_latency_ms = float(post_release_ms)
        self.emit_event(
            "dictation_complete",
            backend=backend,
            audio_sec=round(float(duration_sec), 2),
            post_release_ms=round(float(post_release_ms), 1),
            chars=int(char_count),
        )

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            snap = dict(self._counters)
            snap["last_latency_ms"] = round(self._last_latency_ms, 1)
            return snap

    def emit_event(self, event: str, **fields: Any) -> None:
        if not self._events_path:
            return
        payload = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": event}
        for k, v in fields.items():
            if isinstance(v, str) and self._sanitizer:
                payload[k] = self._sanitizer(v)
            else:
                payload[k] = v
        try:
            parent = os.path.dirname(os.path.abspath(self._events_path))
            os.makedirs(parent, exist_ok=True)
            line = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
            with self._lock:
                with open(self._events_path, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
                if self._acl_hardener:
                    self._acl_hardener(self._events_path, is_dir=False)
        except Exception:
            pass

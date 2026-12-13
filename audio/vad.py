"""
audio/vad.py - Lock-Free VAD Pipeline with Dedicated Worker Threads

Architecture:
- feed() callback thread: pure lock-free copy + enqueue (< 0.1ms)
- ingest thread: VAD logic, RMS calculation, chunking
- worker thread: ASR transcription of completed chunks
- All numpy ops moved OUT of audio callback thread
"""

import logging
import queue
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable, Dict, List, Optional, Tuple

import numpy as np

if TYPE_CHECKING:
    from asr_pipeline import ASREngine

from audio.utils import encode_wav_bytes, is_audio_silent, is_hallucination_or_empty
from core.constants import (
    CHANNELS,
    SAMPLE_RATE,
    VAD_MAX_CHUNK_SEC,
    VAD_MIN_CHUNK_SEC,
    VAD_SILENCE_RMS_THRESHOLD,
    VAD_SILENCE_SPLIT_SEC,
)


@dataclass(frozen=True)
class VADConfig:
    """Immutable VAD configuration — passed at construction, never mutated."""
    min_chunk_sec: float = VAD_MIN_CHUNK_SEC
    max_chunk_sec: float = VAD_MAX_CHUNK_SEC
    silence_split_sec: float = VAD_SILENCE_SPLIT_SEC
    silence_rms_threshold: float = VAD_SILENCE_RMS_THRESHOLD
    enabled: bool = True
    max_raw_queue: int = 4096


class _AudioRingBuffer:
    """Lock-free single-producer single-consumer ring buffer for int16 audio frames."""

    def __init__(self, capacity_sec: float = 30.0, sample_rate: int = SAMPLE_RATE, channels: int = CHANNELS):
        self._capacity_samples = int(capacity_sec * sample_rate)
        self._channels = channels
        self._buffer = np.zeros((self._capacity_samples, channels), dtype=np.int16)
        self._write_pos = 0
        self._read_pos = 0
        self._available = 0

    def write(self, frames: np.ndarray) -> int:
        """Write frames, return samples written (may truncate if full)."""
        n = len(frames)
        if n == 0:
            return 0
        if n >= self._capacity_samples:
            # Buffer too small for this chunk — take tail only
            frames = frames[-self._capacity_samples:]
            n = len(frames)

        end = self._write_pos + n
        if end <= self._capacity_samples:
            self._buffer[self._write_pos:end] = frames
        else:
            first = self._capacity_samples - self._write_pos
            self._buffer[self._write_pos:] = frames[:first]
            self._buffer[:end - self._capacity_samples] = frames[first:]
        self._write_pos = end % self._capacity_samples
        self._available = min(self._available + n, self._capacity_samples)
        return n

    def read_chunk(self, num_samples: int) -> np.ndarray:
        """Read num_samples from buffer (assumes available)."""
        if num_samples == 0:
            return np.empty((0, self._channels), dtype=np.int16)
        end = self._read_pos + num_samples
        if end <= self._capacity_samples:
            chunk = self._buffer[self._read_pos:end].copy()
        else:
            first = self._capacity_samples - self._read_pos
            chunk = np.concatenate([
                self._buffer[self._read_pos:],
                self._buffer[:end - self._capacity_samples]
            ], axis=0)
        self._read_pos = end % self._capacity_samples
        self._available -= num_samples
        return chunk

    def available_samples(self) -> int:
        return self._available

    def clear(self):
        self._write_pos = 0
        self._read_pos = 0
        self._available = 0


def _calculate_audio_rms(audio_data: np.ndarray) -> float:
    """RMS calculation — called from ingest thread only."""
    if len(audio_data) == 0:
        return 0.0
    samples = audio_data.astype(np.float64).reshape(-1)
    return float(np.sqrt(np.mean(samples * samples)))


class StreamingVADSession:
    """
    Live VAD-chunked background transcription session.

    Threading model:
    - feed(): called from sounddevice callback — lock-free enqueue ONLY
    - _ingest_loop(): dedicated thread — VAD, RMS, chunking
    - _worker_loop(): dedicated thread — ASR transcription
    """

    def __init__(
        self,
        engine: ASREngine,
        config: Dict,
        base_prompt: str,
        temp_wav_path: Optional[str] = None,
        sample_rate: int = SAMPLE_RATE,
        # Backward compatible individual params (deprecated, use vad_config instead)
        min_chunk_sec: Optional[float] = None,
        max_chunk_sec: Optional[float] = None,
        silence_split_sec: Optional[float] = None,
        silence_rms_threshold: Optional[float] = None,
        enabled: bool = True,
        max_raw_queue: int = 4096,
        # New preferred config object
        vad_config: Optional[VADConfig] = None,
    ):
        self.engine = engine
        self.config = dict(config)
        self.base_prompt = base_prompt
        self.temp_wav_path = temp_wav_path
        self.sample_rate = sample_rate

        # Build VADConfig from individual params if provided (backward compat)
        if vad_config is not None:
            self.vad_config = vad_config
        else:
            self.vad_config = VADConfig(
                min_chunk_sec=min_chunk_sec if min_chunk_sec is not None else VAD_MIN_CHUNK_SEC,
                max_chunk_sec=max_chunk_sec if max_chunk_sec is not None else VAD_MAX_CHUNK_SEC,
                silence_split_sec=silence_split_sec if silence_split_sec is not None else VAD_SILENCE_SPLIT_SEC,
                silence_rms_threshold=silence_rms_threshold if silence_rms_threshold is not None else VAD_SILENCE_RMS_THRESHOLD,
                enabled=enabled,
                max_raw_queue=max_raw_queue,
            )

        self._min_chunk_samples = int(self.vad_config.min_chunk_sec * sample_rate)
        self._max_chunk_samples = int(self.vad_config.max_chunk_sec * sample_rate)
        self._silence_split_samples = int(self.vad_config.silence_split_sec * sample_rate)
        self._silence_rms_threshold = self.vad_config.silence_rms_threshold

        self._lock = threading.Lock()
        self._aborted = False
        self.dropped_frames = 0

        # Lock-free queues between threads
        self._raw_queue: "queue.Queue[Optional[np.ndarray]]" = queue.Queue(maxsize=self.vad_config.max_raw_queue)
        self._chunk_queue: "queue.Queue[Optional[Tuple[np.ndarray, float]]]" = queue.Queue()

        # State for ingest thread
        self._pending_frames: List[np.ndarray] = []
        self._pending_samples: int = 0
        self._silence_samples: int = 0
        self._has_speech: bool = False

        # Accumulated audio for final finish()
        self._all_frames: List[np.ndarray] = []
        self._completed_texts: List[str] = []
        self._last_backend: str = "none"

        # Threads
        self._ingest_thread = threading.Thread(target=self._ingest_loop, daemon=True)
        self._ingest_thread.start()

        self._worker_thread: Optional[threading.Thread] = None
        if self.vad_config.enabled:
            self._worker_thread = threading.Thread(target=self._worker_loop, daemon=True)
            self._worker_thread.start()

    def feed(self, indata: np.ndarray):
        """Called from sounddevice audio callback — STRICTLY lock-free & non-blocking."""
        if self._aborted or indata is None or len(indata) == 0:
            return
        try:
            self._raw_queue.put_nowait(indata.copy())
        except queue.Full:
            self.dropped_frames += 1

    def _process_raw_chunk(self, chunk: np.ndarray):
        """VAD logic — runs in ingest thread, NOT callback thread."""
        n_samples = len(chunk)
        if n_samples == 0:
            return

        # Accumulate for final finish()
        self._all_frames.append(chunk)

        if not self.vad_config.enabled:
            return

        rms = _calculate_audio_rms(chunk)
        self._pending_frames.append(chunk)
        self._pending_samples += n_samples

        if rms >= self._silence_rms_threshold:
            self._has_speech = True
            self._silence_samples = 0
        elif self._has_speech:
            self._silence_samples += n_samples

        should_split_pause = (
            self._has_speech
            and self._pending_samples >= self._min_chunk_samples
            and self._silence_samples >= self._silence_split_samples
        )
        should_split_max = self._has_speech and self._pending_samples >= self._max_chunk_samples

        if should_split_pause or should_split_max:
            combined = np.concatenate(self._pending_frames, axis=0)
            dur = len(combined) / self.sample_rate
            self._pending_frames = []
            self._pending_samples = 0
            self._silence_samples = 0
            self._has_speech = False
            self._chunk_queue.put((combined, dur))

    def _ingest_loop(self):
        """Dedicated thread: consumes raw audio, runs VAD, enqueues chunks for ASR."""
        while True:
            item = self._raw_queue.get()
            try:
                if item is None:
                    # Shutdown signal — finish() will enqueue tail_audio + sentinel
                    return
                if not self._aborted:
                    self._process_raw_chunk(item)
            except Exception as exc:
                logging.warning(f"Audio ingest chunk error: {exc}")
            finally:
                self._raw_queue.task_done()

    def _build_chunk_prompt(self) -> str:
        tail = " ".join(self._completed_texts[-2:]).strip()
        if not tail:
            return self.base_prompt
        if not self.base_prompt:
            return tail[-200:]
        return f"{self.base_prompt} {tail[-200:]}"

    def _transcribe_segment(self, audio_seg: np.ndarray, duration_sec: float):
        if self._aborted or is_audio_silent(audio_seg, duration_sec):
            return
        wav_bytes = encode_wav_bytes(audio_seg, self.sample_rate)
        prompt = self._build_chunk_prompt()
        text, backend = self.engine.transcribe_wav_bytes(
            wav_bytes=wav_bytes,
            config=self.config,
            prompt=prompt,
            temp_wav_path=self.temp_wav_path,
            duration_sec=duration_sec,
        )
        if backend != "none":
            self._last_backend = backend
        if text and not is_hallucination_or_empty(text):
            self._completed_texts.append(text)

    def _worker_loop(self):
        """Dedicated thread: consumes chunk queue, runs ASR."""
        while True:
            item = self._chunk_queue.get()
            try:
                if item is None:
                    return
                if not self._aborted:
                    audio_seg, dur = item
                    self._transcribe_segment(audio_seg, dur)
            except Exception as exc:
                logging.warning(f"Streaming VAD chunk error: {exc}")
            finally:
                self._chunk_queue.task_done()

    def cancel(self):
        """Abort recording and discard any pending audio without transcribing."""
        self._aborted = True
        for q in (self._raw_queue, self._chunk_queue):
            while not q.empty():
                try:
                    q.get_nowait()
                    q.task_done()
                except queue.Empty:
                    break
        try:
            self._raw_queue.put_nowait(None)
        except queue.Full:
            pass

    def finish(self) -> Tuple[str, np.ndarray, float, str]:
        """
        Flush raw ingest queue, enqueue remaining audio tail, wait for in-flight
        chunks, and return:
        (merged_raw_text, full_audio_int16, total_duration_sec, backend_used)
        """
        self._raw_queue.put(None)
        self._ingest_thread.join(timeout=10.0)

        full_audio = np.empty((0, CHANNELS), dtype=np.int16)
        tail_audio: Optional[np.ndarray] = None
        tail_dur = 0.0

        if self._all_frames:
            full_audio = np.concatenate(self._all_frames, axis=0)
        if self.vad_config.enabled and self._pending_frames:
            tail_audio = np.concatenate(self._pending_frames, axis=0)
            tail_dur = len(tail_audio) / self.sample_rate
            self._pending_frames = []
            self._pending_samples = 0

        total_dur = len(full_audio) / self.sample_rate

        if not self.vad_config.enabled:
            if not is_audio_silent(full_audio, total_dur):
                self._transcribe_segment(full_audio, total_dur)
            return self._merge_completed(), full_audio, total_dur, self._last_backend

        if tail_audio is not None and not is_audio_silent(tail_audio, tail_dur):
            self._chunk_queue.put((tail_audio, tail_dur))

        self._chunk_queue.put(None)
        if self._worker_thread is not None:
            self._worker_thread.join(timeout=45.0)

        return self._merge_completed(), full_audio, total_dur, self._last_backend

    def _merge_completed(self) -> str:
        parts = [c.strip() for c in self._completed_texts if c and not is_hallucination_or_empty(c)]
        if not parts:
            return ""
        merged = parts[0]
        for nxt in parts[1:]:
            if merged.endswith(("-", "\n")):
                merged += nxt
            else:
                merged += " " + nxt
        return merged.strip()
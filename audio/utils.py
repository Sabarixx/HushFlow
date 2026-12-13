"""
audio/utils.py - Shared audio utilities (extracted from asr_pipeline to break circular import)
"""

import struct

import numpy as np

from core.constants import CHANNELS, MIN_AUDIO_DURATION, SAMPLE_RATE

HALLUCINATION_BLACKLIST = {
    "[blank_audio]",
    "[silence]",
    "(silence)",
    "(music)",
    "(applause)",
    "[applause]",
    "(bell rings)",
    "[whispering]",
    "(whispering)",
    ".",
    "you",
    "thank you.",
    "thank you",
    "thanks for watching.",
    "bye.",
}


def encode_wav_bytes(audio_int16: np.ndarray, sample_rate: int = SAMPLE_RATE) -> bytes:
    """Serialize mono int16 PCM samples into a 44-byte RIFF WAV buffer in RAM (<0.1 ms)."""
    pcm = np.asarray(audio_int16, dtype=np.int16).reshape(-1)
    pcm_bytes = pcm.tobytes()
    data_size = len(pcm_bytes)
    byte_rate = sample_rate * CHANNELS * 2
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + data_size,
        b"WAVE",
        b"fmt ",
        16,          # PCM subchunk size
        1,           # AudioFormat = PCM
        CHANNELS,
        sample_rate,
        byte_rate,
        CHANNELS * 2,
        16,          # BitsPerSample
        b"data",
        data_size,
    )
    return header + pcm_bytes


def calculate_audio_rms(audio_data: np.ndarray) -> float:
    if len(audio_data) == 0:
        return 0.0
    samples = audio_data.astype(np.float64).reshape(-1)
    return float(np.sqrt(np.mean(samples * samples)))


def is_audio_silent(audio_data: np.ndarray, duration_sec: float) -> bool:
    if duration_sec < MIN_AUDIO_DURATION or len(audio_data) == 0:
        return True
    peak = float(np.max(np.abs(audio_data)))
    rms = calculate_audio_rms(audio_data)
    if duration_sec < 1.0 and peak < 450.0 and rms < 110.0:
        return True
    if peak < 260.0 and rms < 70.0:
        return True
    return False


def is_hallucination_or_empty(text: str) -> bool:
    if not text:
        return True
    cleaned = text.strip()
    if not cleaned or len(cleaned) <= 1:
        return True
    if cleaned.lower() in HALLUCINATION_BLACKLIST:
        return True
    if "Numbers, OTPs, codes" in cleaned:
        return True
    return False


def merge_chunk_transcripts(chunks: List[str]) -> str:
    """Join sequential chunk transcripts cleanly without broken spacing."""
    parts = [c.strip() for c in chunks if c and not is_hallucination_or_empty(c)]
    if not parts:
        return ""
    merged = parts[0]
    for nxt in parts[1:]:
        if merged.endswith(("-", "\n")):
            merged += nxt
        else:
            merged += " " + nxt
    return merged.strip()
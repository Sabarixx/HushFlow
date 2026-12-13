"""
cleanup/engine.py - Composable Speech Cleanup Pipeline & Optional Cloud LLM Polish
"""

import json
import logging
import re
from typing import Dict, Optional
import urllib.error
import urllib.request

from app_paths import get_groq_api_key
from cleanup.retraction import resolve_self_corrections_iterative
from cleanup.rules import (
    INTERROGATIVE_WORDS,
    apply_voice_formatting_commands,
    clean_fillers,
    normalize_spoken_numbers,
    resolve_contextual_homophones,
)
from core.constants import MAX_RULE_COUNT, MAX_RULE_LEN
from security_utils import TokenBucketRateLimiter, safe_error_summary

try:
    from groq import Groq

    _GROQ_AVAILABLE = True
except ImportError:
    Groq = None
    _GROQ_AVAILABLE = False

_CLEANUP_GROQ_KEY = ""
_CLEANUP_GROQ_CLIENT = None
_LLM_CLEANUP_LIMITER = TokenBucketRateLimiter(rate_per_sec=2.0, capacity=8.0)


def format_text(text: str) -> str:
    """Capitalizes sentences and applies smart punctuation (? for questions, . for statements)."""
    if not text:
        return ""
    text = text.strip()
    if text and text[0].islower():
        text = text[0].upper() + text[1:]

    text = re.sub(r"[,;:]+$", "", text).strip()
    if text and text[-1] not in ".!?":
        first_word = text.split()[0].lower() if text.split() else ""
        text += "?" if first_word in INTERROGATIVE_WORDS else "."
    return text


def _get_cleanup_groq_client(api_key: str):
    global _CLEANUP_GROQ_KEY, _CLEANUP_GROQ_CLIENT
    key = (api_key or "").strip()
    if not key or not _GROQ_AVAILABLE:
        return None
    if _CLEANUP_GROQ_CLIENT is None or _CLEANUP_GROQ_KEY != key:
        _CLEANUP_GROQ_KEY = key
        _CLEANUP_GROQ_CLIENT = Groq(api_key=key, timeout=1.8, max_retries=0)
    return _CLEANUP_GROQ_CLIENT


def try_cloud_llm_polish(raw_text: str, config: dict) -> Optional[str]:
    """Optional ultra-fast Groq Llama-3.1-8B-Instant polish used strictly in 'high' cleanup mode."""
    groq_key = get_groq_api_key(config)
    if not groq_key:
        return None
    if not _LLM_CLEANUP_LIMITER.allow():
        logging.debug("Cloud LLM polish rate limit active; returning local cleanup.")
        return None

    raw_text = (raw_text or "")[:6000]
    sys_prompt = (
        "You are a fast voice-to-text cleanup editor. "
        "Clean up filler words, stutters, self-corrections/retractions, punctuation, and grammar. "
        "Output ONLY the final cleaned text with zero commentary or preamble."
    )
    try:
        client = _get_cleanup_groq_client(groq_key)
        if client is not None:
            completion = client.chat.completions.create(
                model="llama-3.1-8b-instant",
                messages=[
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": raw_text},
                ],
                temperature=0.0,
                max_tokens=512,
            )
            out = (completion.choices[0].message.content or "").strip()
            return out or None

        endpoint = "https://api.groq.com/openai/v1/chat/completions"
        req_data = json.dumps(
            {
                "model": "llama-3.1-8b-instant",
                "messages": [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": raw_text},
                ],
                "temperature": 0.0,
                "max_tokens": 512,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=req_data,
            headers={"Authorization": f"Bearer {groq_key}", "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=1.8) as resp:
            res = json.loads(resp.read().decode("utf-8"))
            return res["choices"][0]["message"]["content"].strip()
    except Exception as e:
        logging.debug(f"Cloud LLM polish skipped ({safe_error_summary(e)})")
    return None


class RuleEngine:
    """Testable object-oriented wrapper over HushFlow's cleanup pipeline."""

    def clean(self, raw_text: str, level: str = "medium", config: Optional[Dict] = None) -> str:
        if not raw_text or level == "none":
            return raw_text

        cleaned = apply_voice_formatting_commands(raw_text)
        cleaned = resolve_contextual_homophones(cleaned)
        cleaned = normalize_spoken_numbers(
            cleaned,
            config=config,
            max_rule_count=MAX_RULE_COUNT,
            max_rule_len=MAX_RULE_LEN,
        )
        cleaned = clean_fillers(cleaned)

        if level in ("medium", "high"):
            cleaned = resolve_self_corrections_iterative(cleaned)
            cleaned = clean_fillers(cleaned)

        cleaned = format_text(cleaned)

        if level == "high" and config:
            llm_result = try_cloud_llm_polish(cleaned, config)
            if llm_result:
                cleaned = llm_result
        return cleaned


_DEFAULT_RULE_ENGINE = RuleEngine()


def apply_smart_cleanup(raw_text: str, level: str = "medium", config: dict = None) -> str:
    """Main cleanup entry point matching HushFlow levels (none/light/medium/high)."""
    return _DEFAULT_RULE_ENGINE.clean(raw_text, level=level, config=config)

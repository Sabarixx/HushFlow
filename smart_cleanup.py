"""
smart_cleanup.py - Compatibility Facade for Modular Cleanup Engine (`cleanup/`)
Preserves all existing top-level imports while delegating to `cleanup.*`.
"""

from cleanup import (
    DIGIT_WORDS,
    FILLER_PATTERNS,
    INTERROGATIVE_WORDS,
    MULTIPLIERS,
    RETRACTION_PATTERNS,
    RETRACTION_REGEX,
    CorrectionRule,
    RuleEngine,
    apply_smart_cleanup,
    apply_voice_formatting_commands,
    clean_fillers,
    format_text,
    normalize_spoken_numbers,
    normalize_time_expressions,
    resolve_contextual_homophones,
    resolve_self_corrections_iterative,
    resolve_single_correction,
    try_cloud_llm_polish,
)

__all__ = [
    "CorrectionRule",
    "DIGIT_WORDS",
    "FILLER_PATTERNS",
    "INTERROGATIVE_WORDS",
    "MULTIPLIERS",
    "RETRACTION_PATTERNS",
    "RETRACTION_REGEX",
    "RuleEngine",
    "apply_smart_cleanup",
    "apply_voice_formatting_commands",
    "clean_fillers",
    "format_text",
    "normalize_spoken_numbers",
    "normalize_time_expressions",
    "resolve_contextual_homophones",
    "resolve_self_corrections_iterative",
    "resolve_single_correction",
    "try_cloud_llm_polish",
]

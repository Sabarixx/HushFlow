"""
cleanup/rules.py - Typed Cleanup Rules, Voice Formatting & Number Normalizer
"""

from dataclasses import dataclass
import re
from typing import Callable, Dict, List, Optional, Tuple, Union


@dataclass(frozen=True)
class CorrectionRule:
    """Typed declarative regex replacement rule for deterministic speech cleanup."""

    name: str
    pattern: str
    replacement: Union[str, Callable[[re.Match], str]]
    flags: int = re.IGNORECASE

    def compile(self) -> Tuple[re.Pattern, Union[str, Callable[[re.Match], str]]]:
        return re.compile(self.pattern, flags=self.flags), self.replacement


FILLER_PATTERNS = [
    r"\b(um|uh|uhm|umm|ah|er|eh|hmm|uh-huh)\b[,.]?",
    r"(?:^|,\s*)\b(you know|like I mean)\b(?:\s*,|\s+)",
]

DIGIT_WORDS = {
    "zero": "0",
    "oh": "0",
    "one": "1",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
    "six": "6",
    "seven": "7",
    "eight": "8",
    "nine": "9",
}

MULTIPLIERS = {
    "double": 2,
    "triple": 3,
    "quadruple": 4,
    "quad": 4,
}

INTERROGATIVE_WORDS = {
    "who", "what", "where", "when", "why", "how",
    "is", "are", "was", "were", "do", "does", "did",
    "can", "could", "would", "should", "may", "might", "shall",
    "will", "won't", "aren't", "isn't", "doesn't", "don't",
}

HOMOPHONE_RULES: List[CorrectionRule] = [
    CorrectionRule(
        "homophone_read_rate_context",
        r"\b(?:read|red)\b(?=.*?\b(?:out\s+of\s+\d+|score|rating|criterion|criteria)\b)",
        "rate",
    ),
    CorrectionRule("homophone_read_out_of_10", r"\b(?:read|red)\s+out\s+of\s+10\b", "rate out of 10"),
    CorrectionRule("homophone_out_of_10_in_all", r"\bout\s+of\s+10\s+emails\b", "out of 10 in all"),
]

TECH_VOCAB_RULES: List[CorrectionRule] = [
    CorrectionRule("localhost_port", r"\blocalhost(\d+)\b", r"localhost \1"),
    CorrectionRule("python_case", r"\bpython\b", "Python", flags=0),
    CorrectionRule("git_case", r"\bgit\b", "Git", flags=0),
    CorrectionRule("fastapi_case", r"\bfastapi\b", "FastAPI"),
]

_COMPILED_HOMOPHONES = [r.compile() for r in HOMOPHONE_RULES]
_COMPILED_TECH_VOCAB = [r.compile() for r in TECH_VOCAB_RULES]


def clean_fillers(text: str) -> str:
    """Removes vocal filler sounds and stuttering repetitions."""
    if not text:
        return ""
    cleaned = text
    for pat in FILLER_PATTERNS:
        cleaned = re.sub(pat, " ", cleaned, flags=re.IGNORECASE)

    cleaned = re.sub(r"\b([a-zA-Z]+)\s+\1\b", r"\1", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"[ \t]+", " ", cleaned)
    cleaned = re.sub(r"\s+([,.!?])", r"\1", cleaned)
    cleaned = re.sub(r"([,.!?]){2,}", r"\1", cleaned)
    return cleaned.strip()


def apply_voice_formatting_commands(text: str) -> str:
    """Translates spoken punctuation and casing commands into real characters."""
    if not text:
        return ""

    punctuation_rules = (
        (r"(?<=\w)\s+\bcomma\b", ","),
        (r"(?<=\w)\s+\bperiod\b", "."),
        (r"(?<=\w)\s+\bfull\s+stop\b", "."),
        (r"(?<=\w)\s+\bquestion\s+mark\b", "?"),
        (r"(?<=\w)\s+\bexclamation\s+(?:mark|point)\b", "!"),
        (r"(?<=\w)\s+\bcolon\b(?!\s*\d)", ":"),
        (r"(?<=\w)\s+\bsemicolon\b", ";"),
    )
    for pat, repl in punctuation_rules:
        text = re.sub(pat, repl, text, flags=re.IGNORECASE)

    text = re.sub(r"\s*\b(?:new\s+paragraph)\b\s*", "\n\n", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*\b(?:new\s+line|next\s+line)\b\s*", "\n", text, flags=re.IGNORECASE)

    def _camel(m):
        words = m.group(1).split()
        return words[0].lower() + "".join(w.capitalize() for w in words[1:]) if words else ""

    def _snake(m):
        return "_".join(m.group(1).lower().split())

    def _kebab(m):
        return "-".join(m.group(1).lower().split())

    def _allcaps(m):
        return m.group(1).upper()

    text = re.sub(r"\bcamel\s+case\s+([a-zA-Z0-9_\s]+?)(?=[,.\n]|$)", _camel, text, flags=re.IGNORECASE)
    text = re.sub(r"\bsnake\s+case\s+([a-zA-Z0-9_\s]+?)(?=[,.\n]|$)", _snake, text, flags=re.IGNORECASE)
    text = re.sub(r"\bkebab\s+case\s+([a-zA-Z0-9_\s]+?)(?=[,.\n]|$)", _kebab, text, flags=re.IGNORECASE)
    text = re.sub(r"\ball\s+caps\s+([a-zA-Z0-9_]+)\b", _allcaps, text, flags=re.IGNORECASE)
    return text


def resolve_contextual_homophones(text: str) -> str:
    """Resolves frequent acoustic homophones based on surrounding sentence context."""
    if not text:
        return ""
    for pat, repl in _COMPILED_HOMOPHONES:
        text = pat.sub(repl, text)
    return text


def normalize_spoken_numbers(
    text: str,
    config: Optional[Dict] = None,
    max_rule_count: int = 500,
    max_rule_len: int = 120,
) -> str:
    """Normalizes spoken multipliers, digit sequences, times, currency, and custom replacements."""
    if not text:
        return ""

    text = re.sub(r"\b(\d+)\s+dollars?\b", r"$\1", text, flags=re.IGNORECASE)
    text = re.sub(r"\b(\d+)\s+percent\b", r"\1%", text, flags=re.IGNORECASE)
    word_to_num = {
        "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
        "six": "6", "seven": "7", "eight": "8", "nine": "9", "ten": "10",
        "twenty": "20", "thirty": "30", "forty": "40", "fifty": "50",
        "sixty": "60", "seventy": "70", "eighty": "80", "ninety": "90",
        "hundred": "100",
    }
    for w, n in word_to_num.items():
        text = re.sub(rf"\b{w}\s+dollars?\b", f"${n}", text, flags=re.IGNORECASE)
        text = re.sub(rf"\b{w}\s+percent\b", f"{n}%", text, flags=re.IGNORECASE)

    time_words = {
        "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
        "six": "6", "seven": "7", "eight": "8", "nine": "9", "ten": "10",
        "eleven": "11", "twelve": "12",
    }
    for tw, tn in time_words.items():
        text = re.sub(rf"\b{tw}\s+thirty\s*(am|pm)?\b", rf"{tn}:30 \1", text, flags=re.IGNORECASE)
        text = re.sub(rf"\b{tw}\s+fifteen\s*(am|pm)?\b", rf"{tn}:15 \1", text, flags=re.IGNORECASE)
        text = re.sub(rf"\b{tw}\s+forty-?five\s*(am|pm)?\b", rf"{tn}:45 \1", text, flags=re.IGNORECASE)
        text = re.sub(rf"\b{tw}\s*(am|pm)\b", rf"{tn}:00 \1", text, flags=re.IGNORECASE)

    text = re.sub(r"\b(\d{1,2})\s+(\d{2})\b", r"\1:\2", text)
    text = re.sub(
        r"\b(\d{1,2})[.:](\d{2})\s*(am|pm)\b",
        lambda m: f"{m.group(1)}:{m.group(2)} {m.group(3).upper()}",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r"\b(\d{1,2}):00\s*(am|pm)\b",
        lambda m: f"{m.group(1)}:00 {m.group(2).upper()}",
        text,
        flags=re.IGNORECASE,
    )

    word_thousands = {
        "twenty": 20000, "thirty": 30000, "forty": 40000,
        "fifty": 50000, "ten": 10000, "fifteen": 15000, "five": 5000,
    }
    for wt, val in word_thousands.items():
        text = re.sub(rf"\b{wt}\s+thousand\s+dollars\b", f"${val:,}", text, flags=re.IGNORECASE)
    text = re.sub(r"\b(\d+)\s+thousand\s+dollars\b", lambda m: f"${int(m.group(1)) * 1000:,}", text, flags=re.IGNORECASE)
    text = re.sub(r"(\d+)\s*\$", r"$\1", text)
    text = re.sub(r"\$(\d{4,})\b", lambda m: f"${int(m.group(1)):,}", text)

    for pat, repl in _COMPILED_TECH_VOCAB:
        text = pat.sub(repl, text)

    text = re.sub(r"\b(at\s+)(\d{1,2})\b(?!\s*[:\d])", r"\g<1>\g<2>:00", text, flags=re.IGNORECASE)

    pat_mult = r"\b(double|triple|quadruple|quad)\s+(\d|zero|oh|one|two|three|four|five|six|seven|eight|nine)\b"

    def replace_mult(m):
        count = MULTIPLIERS.get(m.group(1).lower(), 1)
        target = m.group(2).lower()
        return DIGIT_WORDS.get(target, target) * count

    text = re.sub(pat_mult, replace_mult, text, flags=re.IGNORECASE)

    text = re.sub(r"\b(\d+)\s+oh\s+(\d+)\b", r"\1 0 \2", text, flags=re.IGNORECASE)
    text = re.sub(r"\b(\d+)\s+oh\b", r"\1 0", text, flags=re.IGNORECASE)
    text = re.sub(r"\boh\s+(\d+)\b", r"0 \1", text, flags=re.IGNORECASE)

    tokens = text.split()
    new_tokens = []
    i = 0
    while i < len(tokens):
        run = []
        j = i
        while j < len(tokens):
            w = tokens[j].strip(".,!?;:")
            w_lower = w.lower()
            if w.isdigit():
                run.append((j, tokens[j], w))
            elif w_lower in DIGIT_WORDS:
                run.append((j, tokens[j], DIGIT_WORDS[w_lower]))
            else:
                break
            j += 1

        if len(run) >= 3 or (
            len(run) == 2
            and any(len(d[2]) >= 2 for d in run)
            and not any(w in ["and", "to", "or"] for w in [tokens[max(0, i - 1)].lower() if i > 0 else ""])
        ):
            last_orig = run[-1][1]
            punct = last_orig[-1] if last_orig and last_orig[-1] in ".,!?;:" else ""
            new_tokens.append("".join(r[2] for r in run) + punct)
            i = j
        elif len(run) == 2 and run[0][2].isdigit() and run[1][2].isdigit() and (len(run[0][2]) > 1 or len(run[1][2]) > 1):
            last_orig = run[-1][1]
            punct = last_orig[-1] if last_orig and last_orig[-1] in ".,!?;:" else ""
            new_tokens.append("".join(r[2] for r in run) + punct)
            i = j
        else:
            new_tokens.append(tokens[i])
            i += 1

    text = " ".join(new_tokens)

    if config and isinstance(config.get("word_replacements"), dict):
        applied = 0
        for src, dst in config["word_replacements"].items():
            if applied >= max_rule_count:
                break
            src_s = (src or "").strip()[:max_rule_len]
            dst_s = (dst or "").strip()[:max_rule_len]
            if not src_s:
                continue
            text = re.sub(rf"\b{re.escape(src_s)}\b", lambda _m, r=dst_s: r, text, flags=re.IGNORECASE)
            applied += 1

    return text


def normalize_time_expressions(text: str) -> str:
    """Formats spoken time expressions cleanly."""
    return normalize_spoken_numbers(text)

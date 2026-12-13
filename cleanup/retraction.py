"""
cleanup/retraction.py - Multi-Sentence-Safe Surgical Retraction Resolver
"""

import re

RETRACTION_PATTERNS = [
    r"(?:\b(?:wait|actually|sorry)\s*[,.]?\s*)+(?:\bno\b\s*[,.]?\s*)+",
    r"(?:\bno\b\s*[,.]?\s*){2,}",
    r"\b(?:wait|actually|sorry)\s*[,.]?\s*(?:scratch\s+that|never\s+mind|strike\s+that)\b",
    r"\b(?:scratch\s+that|never\s+mind|take\s+that\s+back|strike\s+that)\b",
    r"\b(?:what\s+I\s+meant\s+was|what\s+I\s+meant\s+to\s+say\s+was|or\s+rather)\b",
    r"(?<!\bto\s)(?<!\bto\s\s)\bmake\s+that\b",
]

RETRACTION_REGEX = re.compile("|".join(f"(?:{p})" for p in RETRACTION_PATTERNS), flags=re.IGNORECASE)


def resolve_single_correction(text: str) -> str:
    """
    Surgical single pass of retraction resolution preserving all preceding
    and subsequent sentences (zero multi-sentence speech truncation).
    """
    match = RETRACTION_REGEX.search(text)
    if not match:
        return text

    m_start = match.start()
    m_end = match.end()
    while m_end < len(text) and text[m_end] in " ,.!?":
        m_end += 1

    before_part = text[:m_start].strip()
    after_part = text[m_end:].strip()

    if not before_part:
        return after_part
    if not after_part:
        return before_part

    before_trimmed = re.sub(r"[,.!?\s]+$", "", before_part).strip()
    matches = list(re.finditer(r"(?<=[.!?])\s+(?=[A-Z])", before_trimmed))
    if matches:
        last_split = matches[-1].start()
        prefix = before_trimmed[: last_split + 1].strip() + " "
        target_clause = before_trimmed[last_split + 1 :].strip()
    else:
        prefix = ""
        target_clause = before_trimmed

    after_match = re.search(r"(?<=[.!?])\s+(?=[A-Z])", after_part)
    if after_match:
        replacement_clause = after_part[: after_match.start()].strip()
        suffix = " " + after_part[after_match.end() :].strip()
    else:
        replacement_clause = after_part.strip()
        suffix = ""

    before_clean = re.sub(r"^[,.!?\s]+|[,.!?\s]+$", "", target_clause).strip()
    after_clean = re.sub(r"^[,.!?\s]+|[,.!?\s]+$", "", replacement_clause).strip()

    resolved = None

    time_pat = r"\b((?:at|for)?\s*\d+[:.\d]*\s*(?:am|pm)?)\b"
    t_before = re.search(time_pat, before_clean, flags=re.IGNORECASE)
    t_after = re.search(time_pat, after_clean, flags=re.IGNORECASE)
    if t_before and t_after and any(k in after_clean.lower() for k in ["am", "pm", ":", ".", "make it"]):
        head = before_clean[: t_before.start()].strip()
        prep = "for " if "for" in t_before.group().lower() else ("at " if "at" in t_before.group().lower() else "")
        new_time = t_after.group().strip()
        if not new_time.lower().startswith(("at", "for")) and prep:
            new_time = prep + new_time
        after_tail = after_clean[t_after.end() :].strip()
        tail = f" {after_tail}" if after_tail and after_tail.lower() not in ["please"] else ""
        resolved = f"{head} {new_time}{tail}".strip()

    if not resolved:
        num_before = re.search(r"(\$?\d+[\d,.]*\$?)", before_clean)
        num_after = re.search(r"(\$?\d+[\d,.]*\$?)", after_clean)
        if num_before and num_after:
            head = before_clean[: num_before.start()].strip()
            head = re.sub(r"[\$£€¥\s]+$", "", head).strip()
            resolved = f"{head} {after_clean}".strip()

    if not resolved:
        words_before = before_clean.split()
        words_after = after_clean.split()
        if len(words_before) <= 4 and len(words_after) <= 6:
            resolved = after_clean
        elif len(words_after) <= 4 and len(words_before) > len(words_after) and len(words_before) <= 8:
            resolved = " ".join(words_before[: -len(words_after)]) + " " + after_clean
        else:
            resolved = f"{before_clean}. {after_clean}"

    resolved = re.sub(r"[,.!?\s]+$", "", resolved).strip() + "."
    return f"{prefix}{resolved}{suffix}".strip()


def resolve_self_corrections_iterative(text: str, max_passes: int = 3) -> str:
    """Iteratively resolves nested/multiple corrections across sentences."""
    current = text
    for _ in range(max_passes):
        updated = resolve_single_correction(current)
        if updated == current:
            break
        current = updated
    return current

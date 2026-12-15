"""Вынесено из main.py (фича 68, фаза 1)."""
import hashlib
import random
import re

from data.content import (
    _TOPIC_SEED_LOOKUP,
    AUDIO_WORDS_COUNT,
    CIRCLE_CODE_CHARS,
    CONTEXT_CUES,
    ORDINAL_WORDS,
    TOPIC_KEYWORDS,
    TOPICS,
    VOICE_NEXT,
    VOICE_REPEAT,
    VOICE_STOP,
    VOICE_TRANSLATE,
)


def flag_bucket(user_id: int, key: str) -> int:
    """Стабильный бакет 0..99: один пользователь всегда в одной группе."""
    return int(hashlib.sha256(f"{user_id}:{key}".encode()).hexdigest(), 16) % 100


def flag_decision(enabled: bool, rollout: int, bucket: int) -> bool:
    if not enabled:
        return False
    rollout = max(0, min(100, int(rollout)))
    return bucket < rollout


def make_circle_code() -> str:
    return "".join(random.choices(CIRCLE_CODE_CHARS, k=6))


def guess_topic(word: str, translation: str) -> str | None:
    w = (word or "").strip()
    t = (translation or "").strip().lower()
    if w in _TOPIC_SEED_LOOKUP:
        return _TOPIC_SEED_LOOKUP[w]
    if t in _TOPIC_SEED_LOOKUP:
        return _TOPIC_SEED_LOOKUP[t]
    for key, kws in TOPIC_KEYWORDS.items():
        if any(k in w for k in kws) or any(k in t for k in kws):
            return key
    return None


def clamp_level(v) -> int | None:
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return n if 1 <= n <= 6 else None


def llm_cache_key(*parts) -> str:
    norm = " ".join(" ".join(str(p).split()).lower() for p in parts)
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def ordinal_of_token(tok: str):
    tok = (tok or "").strip("?!.,;: ")
    if tok in ORDINAL_WORDS:
        return ORDINAL_WORDS[tok]
    if tok.startswith("№") and tok[1:].isdigit():
        return int(tok[1:])
    m = re.fullmatch(r"(\d)-?(?:е|я|й|ое|ая|ый|ую)", tok)
    if m:
        return int(m.group(1))
    return None


def match_context(text: str):
    tokens = (text or "").lower().strip().strip("?!.,;:").split()
    if not tokens:
        return None
    ords = [ordinal_of_token(t) for t in tokens]
    found = [o for o in ords if o is not None]
    if not found:
        return None
    if len(tokens) == 1:
        return found[0]
    if ords[-1] is not None:
        return ords[-1]
    if any(c in " ".join(tokens) for c in CONTEXT_CUES):
        return found[0]
    return None


def group_pool(count: int = 10):
    seen, out = set(), []
    for meta in TOPICS.values():
        for kr, ru in meta["words"]:
            if kr not in seen:
                seen.add(kr)
                out.append({"word": kr, "translation": ru})
    random.shuffle(out)
    return out[:count]


def match_voice_command(text: str):
    t = re.sub(r"\s+", " ", (text or "").lower().strip().strip(".!?,;:"))
    if any(k in t for k in VOICE_STOP):
        return "stop", ""
    if any(t.startswith(k) for k in VOICE_TRANSLATE):
        kw = next(k for k in VOICE_TRANSLATE if t.startswith(k))
        return "translate", t[len(kw):].strip()
    if any(k in t for k in VOICE_REPEAT):
        return "repeat", ""
    if any(k in t for k in VOICE_NEXT):
        return "next", ""
    if any(k in t for k in VOICE_TRANSLATE):
        kw = next(k for k in VOICE_TRANSLATE if k in t)
        return "translate", t.split(kw, 1)[1].strip()
    return None, t


def select_audio_words(due: list, others: list, limit: int = AUDIO_WORDS_COUNT) -> list:
    """Сначала слова, которые пора повторить, затем случайные; без дублей."""
    out, seen = [], set()
    for r in list(due) + list(others):
        w = r.get("word")
        if w and w not in seen:
            seen.add(w)
            out.append(r)
        if len(out) >= limit:
            break
    return out

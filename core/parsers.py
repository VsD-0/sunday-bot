"""Вынесено из main.py (фича 68, фаза 1)."""
import json
import re
from datetime import datetime, timedelta

from core.misc import clamp_level
from core.srs import EF_MAX, EF_MIN
from core.text import HANGUL_RE
from data.content import TOPIC_ALIASES, TOPICS
from llm_prompts import (
    CORR_PREFIX,
    RU_PREFIX,
)


def _parse_import_word(item: dict) -> dict | None:
    """Нормализует одну запись импорта; None = брак (пустое слово/перевод)."""
    word = str(item.get("word") or "").strip()
    translation = str(item.get("translation") or "").strip()
    if not word or not translation:
        return None
    try:
        interval = max(1, min(30, int(item.get("interval") or 1)))
    except (TypeError, ValueError):
        interval = 1
    next_review = datetime.now() + timedelta(days=interval)
    raw_nr = item.get("next_review")
    if raw_nr:
        try:
            next_review = datetime.fromisoformat(str(raw_nr).replace("Z", "+00:00")).replace(tzinfo=None)
        except ValueError:
            pass
    topic = item.get("topic")
    if topic not in TOPICS:
        syn = parse_relations(item.get("synonyms")) if item.get("synonyms") is not None else None
        ant = parse_relations(item.get("antonyms")) if item.get("antonyms") is not None else None
        try:
            ef = max(EF_MIN, min(EF_MAX, float(item.get("ef") or 2.5)))
        except (TypeError, ValueError):
            ef = 2.5
        try:
            reps = max(0, int(item.get("reps") or 0))
        except (TypeError, ValueError):
            reps = 0
        return {
            "word": word[:200],
            "translation": translation[:200],
            "interval": interval,
            "next_review": next_review,
            "topic": topic,
            "synonyms": format_relations(syn) if syn is not None else None,
            "antonyms": format_relations(ant) if ant is not None else None,
            "level": clamp_level(item.get("level")),
            "fav": None if item.get("fav") is None else str(item.get("fav")).lower() in ("1", "true", "да", "yes"),
            "ef": ef, "reps": reps,
        }


def parse_dialog_reply(raw: str) -> tuple[str, str, str]:
    lines = [line.strip() for line in (raw or "").split("\n") if line.strip()]
    kr = lines[0] if lines else ""
    ru = next((line for line in lines[1:] if line.startswith(RU_PREFIX)), "")
    corr = next((line for line in lines[1:] if line.startswith(CORR_PREFIX)), "")
    return kr, ru, corr


def parse_senses(value) -> list[dict]:
    if not value:
        return []
    try:
        data = json.loads(value) if isinstance(value, str) else value
    except Exception:
        return []
    if not isinstance(data, list):
        return []
    return [
        {"ru": str(i["ru"]), "ctx": str(i.get("ctx") or "")}
        for i in data if isinstance(i, dict) and i.get("ru")
    ]


def parse_wordday_payload(text: str) -> dict:
    empty = {"etymology": "", "culture": "", "example_kr": "", "example_ru": ""}
    if not text:
        return empty
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    m = re.search(r"\{.*\}", t, re.S)
    if not m:
        return empty
    try:
        data = json.loads(m.group(0))
    except Exception:
        return empty
    if not isinstance(data, dict):
        return empty
    return {k: str(data.get(k) or "")[:600] for k in empty}


def parse_examples_payload(text: str) -> list[dict]:
    """Достаёт JSON-массив примеров из ответа LLM (терпит markdown-обёртки и мусор)."""
    if not text:
        return []
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    m = re.search(r"\[.*\]", t, re.S)
    if not m:
        return []
    try:
        data = json.loads(m.group(0))
    except Exception:
        return []
    out = []
    if isinstance(data, list):
        for item in data[:3]:
            if not isinstance(item, dict):
                continue
            kr = str(item.get("kr") or "").strip()
            ru = str(item.get("ru") or "").strip()
            if kr and ru and HANGUL_RE.search(kr):
                out.append({"kr": kr[:200], "ru": ru[:200]})
    return out


def parse_relations(value) -> list[dict]:
    """Принимает JSON-список, legacy 'kr, kr', список dict/строк/'kr — ru'. Возвращает [{kr, ru}]."""
    if value is None:
        return []
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return []
        if s.startswith("["):
            try:
                value = json.loads(s)
            except Exception:
                value = re.split(r"[,;\n]+", s)
        else:
            value = re.split(r"[,;\n]+", s)
    if not isinstance(value, list | tuple):
        return []
    out, seen = [], set()
    for item in value:
        if isinstance(item, dict):
            kr = str(
                item.get("kr") or item.get("korean") or item.get("word") or item.get("term") or ""
            ).strip()
            ru = str(
                item.get("ru") or item.get("russian") or item.get("translation") or item.get("meaning") or ""
            ).strip()
        else:
            text = str(item or "").strip()
            if not text:
                continue
            parts = re.split(r"\s*(?:—|–|-|:|=)\s*", text, maxsplit=1)
            kr = parts[0].strip()
            ru = parts[1].strip() if len(parts) > 1 else ""
        if not kr or not HANGUL_RE.search(kr):
            continue
        kr, ru = kr[:60], ru[:80]
        if kr in seen:
            continue
        seen.add(kr)
        out.append({"kr": kr, "ru": ru})
    return out[:6]


def parse_word_list(value) -> list[str]:
    return [i["kr"] for i in parse_relations(value)]


def format_relations(items) -> str:
    return json.dumps(items or [], ensure_ascii=False)


def format_word_list(lst) -> str:
    return ", ".join(lst or [])


def relations_to_text(items) -> str:
    return ", ".join(i["kr"] + (" — " + i["ru"] if i["ru"] else "") for i in (items or []))


def parse_relations_payload(text: str) -> dict | None:
    """None = ответ нечитаем (не кэшируем как «нет»); dict = валидный JSON, даже с пустыми массивами."""
    if not text:
        return None
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    m = re.search(r"\{.*\}", t, re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    if "synonyms" not in data and "antonyms" not in data:
        for v in data.values():
            if isinstance(v, dict) and ("synonyms" in v or "antonyms" in v):
                data = v
                break
    return {
        "synonyms": parse_relations(data.get("synonyms")),
        "antonyms": parse_relations(data.get("antonyms")),
    }


def parse_random_filters(text: str):
    topic, level = None, None
    for tok in (text or "").split()[1:]:
        if "=" not in tok:
            continue
        k, v = tok.split("=", 1)
        k, v = k.strip().lower(), v.strip().lower()
        if k in ("тема", "topic"):
            topic = TOPIC_ALIASES.get(v) or (v if v in TOPICS else None)
        elif k in ("уровень", "level"):
            try:
                level = int(v)
            except ValueError:
                level = None
    return topic, level

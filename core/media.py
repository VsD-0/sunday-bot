"""Вынесено из main.py (фича 68, фаза 1)."""
from urllib.parse import quote, urlparse

from data.content import DRAMA_PACKS


def youtube_search_url(query: str) -> str:
    return "https://www.youtube.com/results?search_query=" + quote(query)


def is_youtube_url(url: str) -> bool:
    try:
        host = urlparse(url).netloc.lower()
    except Exception:
        return False
    return host in ("youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be", "www.youtu.be")


def lesson_url(lesson: dict, pin: str | None) -> str:
    return pin or youtube_search_url(lesson["query"])


def drama_scene_lookup(word: str):
    w = (word or "").strip()
    for did, d in DRAMA_PACKS.items():
        for kr, ru, lv, ep, lkr, lru, sc in d["words"]:
            if kr == w:
                return {"drama_id": did, "drama_title": d["title"], "word": kr, "translation": ru,
                        "level": lv, "episode": ep, "line_kr": lkr, "line_ru": lru, "scene": sc}
    return None

"""Вынесено из main.py (фича 68, фаза 1)."""
import re
import unicodedata


def syllable_accuracy(target: str, spoken: str) -> float:
    t = normalize_hangul(target)
    s = normalize_hangul(spoken)
    if not t or not s:
        return 0.0
    d = levenshtein(t, s)
    return max(0.0, 1 - d / max(len(t), len(s)))


HANGUL = '가-힣㄰-㆏'


HANGUL_RE = re.compile(f'[{HANGUL}]+')


def strip_tts_garbage(text: str) -> str:
    """Вырезаем теги [TTS] и мусор вида [TT5a]."""
    text = re.sub(r'\[/?TTS\]', '', text, flags=re.I)
    text = re.sub(r'\[[A-Za-z0-9/]{1,12}\]', '', text)
    text = re.sub(r'\bttss?\b', '', text, flags=re.I)
    text = re.sub(r'\s*/\s*(?=\s|$)', '', text)
    return text


def extract_voice(text: str) -> str:
    """Извлекает слово для озвучки."""
    m = re.findall(r'\[TTS\](.*?)\[/TTS\]', text, flags=re.I)
    if m:
        return m[-1].strip()
    cleaned = strip_tts_garbage(text)
    m = re.search(rf'(?:слово|повтори)[^{HANGUL}]*?([{HANGUL}]+)', cleaned, re.I)
    if m:
        return m.group(1)
    runs = HANGUL_RE.findall(cleaned)
    if len(runs) > 4:
        return ''
    return runs[-1] if runs else ''


def strip_model_tags(text: str) -> str:
    """Удаляет HTML-теги, которые модель вставила сама."""
    return re.sub(r'</?[a-zA-Z][^>]*>', '', text)


def to_html(text: str) -> str:
    """Форматирует текст для Telegram (выделяет хангыль жирным)."""
    text = strip_model_tags(text)
    text = text.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
    text = HANGUL_RE.sub(lambda m: f'<b>{m.group(0)}</b>', text)
    text = re.sub(r'[ \t]+\n', '\n', text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()


def normalize_hangul(s: str) -> str:
    """NFC (собирает jamo в слоги) + удаление пробелов и пунктуации для точного сравнения."""
    s = unicodedata.normalize("NFC", s or "")
    return "".join(ch for ch in s if not ch.isspace() and ch not in ".,;:!?-—–_'\"()[]{}")


def levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def word_has_final(word: str) -> bool:
    clean = normalize_hangul(word)
    ch = clean[-1:] if clean else ""
    if not ch:
        return False
    code = ord(ch)
    if code < 0xAC00 or code > 0xD7A3:
        return False
    return (code - 0xAC00) % 28 != 0

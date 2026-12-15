"""Вынесено из main.py (фича 68, фаза 1)."""
import random

from core.text import word_has_final
from data.content import PARTICLE_PAIRS, PARTICLE_ROLE_RU, PARTICLE_TEMPLATES


def make_listening_options(target_ru: str, candidates: list[str]) -> tuple[list[str], int]:
    pool = [c for c in candidates if c and c != target_ru]
    uniq = list(dict.fromkeys(pool))
    random.shuffle(uniq)
    distractors = uniq[:3]
    filler = ["Да", "Нет", "Не знаю"]
    i = 0
    while len(distractors) < 3 and i < len(filler):
        if filler[i] != target_ru and filler[i] not in distractors:
            distractors.append(filler[i])
        i += 1
    options = distractors + [target_ru]
    random.shuffle(options)
    return options, options.index(target_ru)


def particle_correct_form(word: str, role: str) -> str:
    pair = PARTICLE_PAIRS[role]
    return pair[0] if word_has_final(word) else pair[1]


def particle_explanation(word: str, role: str, chosen: str | None = None) -> str:
    pair = PARTICLE_PAIRS[role]
    ending = "согласный (пакчим)" if word_has_final(word) else "гласный"
    base = (
        f"Слово «{word}» заканчивается на {ending}, а в роли «{PARTICLE_ROLE_RU[role]}» "
        f"пара {pair[0]}/{pair[1]} даёт форму «{particle_correct_form(word, role)}» "
        f"({pair[0]} после согласных, {pair[1]} после гласных)."
    )
    if chosen and chosen != particle_correct_form(word, role):
        base += (
            f" Форма «{chosen}» ставится после {'согласных' if chosen in ('은', '이', '을') else 'гласных'}, "
            f"поэтому здесь она не подходит."
        )
    return base


def build_particle_item(noun: str, translation: str) -> dict:
    role = random.choice(list(PARTICLE_PAIRS.keys()))
    suffix_kr, suffix_ru = random.choice(PARTICLE_TEMPLATES[role])
    correct = particle_correct_form(noun, role)
    pair = PARTICLE_PAIRS[role]
    wrong_same = pair[1] if correct == pair[0] else pair[0]
    other_role = random.choice([r for r in PARTICLE_PAIRS if r != role])
    wrong_other = particle_correct_form(noun, other_role)
    options = list(dict.fromkeys([correct, wrong_same, wrong_other]))
    random.shuffle(options)
    return {
        "noun": noun,
        "translation": translation,
        "role": role,
        "role_ru": PARTICLE_ROLE_RU[role],
        "sentence_kr": noun + "___" + suffix_kr,
        "sentence_ru": suffix_ru,
        "options": options,
        "correct": correct,
        "explanation": particle_explanation(noun, role),
    }

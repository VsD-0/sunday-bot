"""Механический раздел main.py на модули (фича 68, фаза 1).

Переносит только «листовые» символы: их зависимости целиком внутри переносимого
набора либо во внешних импортах. Остальное остаётся в main.py.
main.py получает ре-экспорты -> тесты и monkeypatch работают без изменений.

    python tools/split_main.py --dry-run
    python tools/split_main.py --apply
"""
from __future__ import annotations

import argparse
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAIN = ROOT / "main.py"

PHASE1: dict[str, list[str]] = {
    "data/content.py": [
        "TOPICS", "TOPIC_KEYWORDS", "_TOPIC_SEED_LOOKUP", "TOPIC_ALIASES",
        "WORD_PACKS", "DRAMA_PACKS", "HOLIDAYS", "HOLIDAY_CALENDAR", "HOLIDAY_FIXED",
        "VIDEO_LESSONS", "VIDEO_CHANNELS", "CULTURE_SEED", "LEVEL_SEED",
        "DICTATION_POOL", "LISTENING_PHRASES", "PARTICLE_SEED_NOUNS",
        "PARTICLE_PAIRS", "PARTICLE_ROLE_RU", "PARTICLE_TEMPLATES",
        "HOMONYMS", "DIALOG_SCENARIOS", "SPEECH_LABELS", "INLINE_SEED",
        "CIRCLE_CODE_CHARS", "IMPORT_MAX_WORDS", "CHALLENGE_GOAL",
        "CHALLENGE_POINTS_PER_TASK", "AUDIO_WORDS_COUNT",
        "ORDINAL_WORDS", "CONTEXT_CUES",
        "VOICE_STOP", "VOICE_REPEAT", "VOICE_NEXT", "VOICE_TRANSLATE",
    ],
    "core/text.py": [
        "HANGUL", "HANGUL_RE", "normalize_hangul", "levenshtein",
        "strip_tts_garbage", "strip_model_tags", "to_html", "extract_voice",
        "syllable_accuracy", "word_has_final",
    ],
    "core/srs.py": [
        "EF_MIN", "EF_MAX", "INTERVAL_CAP", "FAST_MS", "MID_MS",
        "compute_quality", "is_mistake", "sm2_next", "match_quality",
    ],
    "core/parsers.py": [
        "parse_relations", "format_relations", "parse_word_list", "format_word_list",
        "relations_to_text", "parse_relations_payload", "parse_senses",
        "parse_examples_payload", "parse_wordday_payload", "parse_dialog_reply",
        "_parse_import_word", "parse_random_filters",
    ],
    "core/particles.py": [
        "particle_correct_form", "particle_explanation", "build_particle_item",
        "make_listening_options",
    ],
    "core/calendar.py": ["holiday_date", "holiday_today", "next_holiday"],
    "core/scoring.py": [
        "compute_xp", "accuracy_score", "pron_skill_score", "exam_grade",
        "exam_percent", "forecast_days", "fmt_duration", "challenge_payload",
    ],
    "core/misc.py": [
        "make_circle_code", "ordinal_of_token", "match_context", "match_voice_command",
        "select_audio_words", "group_pool", "guess_topic", "clamp_level",
        "llm_cache_key", "flag_bucket", "flag_decision",
    ],
    "core/media.py": ["youtube_search_url", "is_youtube_url", "lesson_url", "drama_scene_lookup"],
}

def _target_names(t: ast.AST) -> list[str]:
    if isinstance(t, ast.Name):
        return [t.id]
    if isinstance(t, ast.Tuple | ast.List):
        return [n for el in t.elts for n in _target_names(el)]
    return []

def start_line(node: ast.AST) -> int:
    line = node.lineno
    for dec in getattr(node, "decorator_list", []):
        line = min(line, dec.lineno)
    return line


def collect(tree: ast.Module):
    symbols: dict[str, ast.AST] = {}
    imports: list[ast.AST] = []
    for node in tree.body:
        if isinstance(node, ast.Import | ast.ImportFrom):
            imports.append(node)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            symbols[node.name] = node
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                for name in _target_names(t):
                    symbols[name] = node
        elif isinstance(node, ast.AnnAssign):
            for name in _target_names(node.target):
                symbols[name] = node
    return symbols, imports


def bound_names(node: ast.AST) -> set[str]:
    bound: set[str] = set()
    for n in ast.walk(node):
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            bound.add(n.name)
            a = n.args
            for arg in [*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg]:
                if arg is not None:
                    bound.add(arg.arg)
        elif isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store | ast.Del):
            bound.add(n.id)
        elif isinstance(n, ast.Import | ast.ImportFrom):
            for al in n.names:
                bound.add((al.asname or al.name).split(".")[0])
        elif isinstance(n, ast.ExceptHandler) and n.name:
            bound.add(n.name)
        elif isinstance(n, ast.comprehension):
            for t in ast.walk(n.target):
                if isinstance(t, ast.Name):
                    bound.add(t.id)
    return bound


def refs(node: ast.AST) -> set[str]:
    bound = bound_names(node)
    out: set[str] = set()
    for n in ast.walk(node):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
            out.add(n.id)
        elif isinstance(n, ast.Global):
            out.update(n.names)
    return out - bound


def make_plan(symbols, manifest):
    owner = {n: mod for mod, names in manifest.items() for n in names if n in symbols}
    missing = sorted({n for names in manifest.values() for n in names if n not in symbols})
    skipped: dict[str, list[str]] = {}
    changed = True
    while changed:
        changed = False
        for name in list(owner):
            node = symbols[name]
            own = {k for k, v in symbols.items() if v is node}
            deps = (refs(node) & symbols.keys()) - own
            bad = deps - owner.keys()
            if bad:
                skipped[name] = sorted(bad)
                del owner[name]
                changed = True
    return owner, skipped, missing


def main() -> None:
    ap = argparse.ArgumentParser()
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="записать изменения")
    mode.add_argument("--dry-run", action="store_true", help="только план (по умолчанию)")
    args = ap.parse_args()

    src = MAIN.read_text(encoding="utf-8")
    lines = src.splitlines()
    tree = ast.parse(src)
    symbols, imports = collect(tree)
    owner, skipped, missing = make_plan(symbols, PHASE1)

    print(f"переносим: {len(owner)} символов")
    for mod in PHASE1:
        names = sorted(n for n, m in owner.items() if m == mod)
        print(f"  {mod}: {len(names)}")
    if missing:
        print("нет в main.py (пропущены):", ", ".join(missing))
    for name, bad in sorted(skipped.items()):
        print(f"остаётся в main.py: {name} -> зависит от {', '.join(bad)}")
    if not args.apply:
        print("\n--dry-run: файлы не изменены")
        return

    by_mod: dict[str, list[ast.AST]] = {}
    for name, mod in owner.items():
        node = symbols[name]
        bucket = by_mod.setdefault(mod, [])
        if all(id(node) != id(x) for x in bucket):
            bucket.append(node)

    import_text = "\n".join("\n".join(lines[start_line(n) - 1:n.end_lineno]) for n in imports)
    for mod, nodes in by_mod.items():
        nodes.sort(key=start_line)
        extra: dict[str, set[str]] = {}
        for node in nodes:
            own = {k for k, v in symbols.items() if v is node}
            for dep in (refs(node) & owner.keys()) - own:
                if owner[dep] != mod:
                    extra.setdefault(owner[dep], set()).add(dep)
        cross = "\n".join(
            f"from {m.replace('/', '.')[:-3]} import {', '.join(sorted(ns))}"
            for m, ns in sorted(extra.items())
        )
        body = "\n\n\n".join("\n".join(lines[start_line(n) - 1:n.end_lineno]) for n in nodes)
        path = ROOT / mod
        path.parent.mkdir(parents=True, exist_ok=True)
        init = path.parent / "__init__.py"
        if not init.exists():
            init.write_text("", encoding="utf-8")
        path.write_text(
            f'"""Вынесено из main.py (фича 68, фаза 1)."""\n{import_text}\n{cross}\n\n\n{body}\n',
            encoding="utf-8",
        )
        print("записан", mod)

    moved_lines: set[int] = set()
    for node in {id(symbols[n]): symbols[n] for n in owner}.values():
        moved_lines.update(range(start_line(node), node.end_lineno + 1))
    reexports = []
    for mod in PHASE1:
        names = sorted(n for n, m in owner.items() if m == mod)
        if names:
            mod_name = mod.replace("/", ".")[:-3]
            reexports.append(f"from {mod_name} import {', '.join(names)}  # noqa: F401")
    last_import = max(n.end_lineno for n in imports)
    out: list[str] = []
    for i, line in enumerate(lines, 1):
        if i in moved_lines:
            continue
        out.append(line)
        if i == last_import:
            out.append("")
            out.extend(reexports)
    MAIN.write_text("\n".join(out) + "\n", encoding="utf-8")
    print("main.py обновлён (ре-экспорты добавлены)")


if __name__ == "__main__":
    main()

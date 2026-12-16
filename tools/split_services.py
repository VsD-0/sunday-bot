"""Фаза 3: вынос сервисного слоя из main.py в services/.

1) Переносит функции из манифеста OWNERS в services/<alias>.py (только если
   их зависимости замкнуты внутри переносимого набора + core/data/внешние).
2) В main.py удаляет определения, добавляет `from services import ...`
   и переписывает оголённые вызовы в атрибутную форму (llm.cached_chat(...)).
3) В тестах переписывает main.<name> / monkeypatch.setattr(main, "<name>")
   на владелец-модуль.
"""
from __future__ import annotations

import argparse
import ast
import io
import re
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAIN = ROOT / "main.py"

OWNERS: dict[str, list[str]] = {
    "db": [
        "run_migrations", "init_db", "user_local_day", "save_message",
        "get_history_messages", "save_word", "get_due_words", "update_srs",
        "bump_activity", "_active_streak", "push_context_word", "get_context_words",
        "snapshot_today", "mastered_pace", "session_beat", "session_stats",
        "bump_skill", "record_dictation_round", "get_settings", "backfill_levels",
        "learn_topic", "ensure_level",
    ],
    "llm": [
        "client", "llm_cache_get", "llm_cache_set",
        "_examples_sem", "_relations_sem",
        "cached_chat", "transcribe_bytes", "generate_examples",
        "generate_relations", "resolve_relation_translations",
        "ensure_relations", "ensure_examples", "guess_level",
        "generate_wordday", "get_or_create_wordday", "get_culture",
        "inline_translate", "llm_inline",
    ],
    "tts": ["generate_voice"],
    "reports": ["compute_report", "build_report_text", "forecast_line", "build_leaderboard_text"],
    "jobs": [
        "send_daily_reminders", "send_word_of_day", "send_audio_repeats",
        "send_audio_repeats_for", "send_weekly_reports", "send_seasonal_push",
        "pick_dictation_word", "pick_audio_words", "send_wordday_message",
    ],
    "achievements": ["evaluate_achievements"],
}

SKIP_TOKENS = {tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT,
               tokenize.COMMENT, tokenize.ENCODING}


def start_line(node: ast.AST) -> int:
    line = node.lineno
    for dec in getattr(node, "decorator_list", []):
        line = min(line, dec.lineno)
    return line


def collect(tree: ast.Module):
    symbols, imports = {}, []
    for node in tree.body:
        if isinstance(node, ast.Import | ast.ImportFrom):
            imports.append(node)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            symbols[node.name] = node
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                for n in _names(t):
                    symbols[n] = node
    return symbols, imports


def _names(t: ast.AST) -> list[str]:
    if isinstance(t, ast.Name):
        return [t.id]
    if isinstance(t, ast.Tuple | ast.List):
        return [n for el in t.elts for n in _names(el)]
    return []


def bound_names(node: ast.AST) -> set[str]:
    bound = set()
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
    out = set()
    for n in ast.walk(node):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
            out.add(n.id)
        elif isinstance(n, ast.Global):
            out.update(n.names)
    return out - bound


def make_plan(symbols):
    owner = {n: a for a, names in OWNERS.items() for n in names if n in symbols}
    skipped = {}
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
    return owner, skipped


def rewrite_names(src: str, mapping: dict[str, str]) -> str:
    """mapping: имя -> префикс ('llm' и т.п.). Переписывает оголённые Name-токены."""
    lines = src.splitlines(keepends=True)
    edits = []
    prev = None
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        if tok.type == tokenize.NAME and tok.string in mapping:
            line = lines[tok.start[0] - 1]
            stripped = line.lstrip()
            is_import = stripped.startswith(("import ", "from "))
            is_attr = prev is not None and prev.string == "."
            is_def = stripped.startswith(("def ", "async def "))
            if not is_import and not is_attr and not is_def:
                edits.append((tok.start[0], tok.start[1], tok.string))
        if tok.type not in SKIP_TOKENS:
            prev = tok
    for row, col, name in sorted(edits, reverse=True):
        line = lines[row - 1]
        lines[row - 1] = line[:col] + f"{mapping[name]}." + line[col:]
    text = "".join(lines)
    names = "|".join(sorted(mapping))
    text = re.sub(rf"(\{{)(?P<n>{names})(?=[\(\[\.}} ])", lambda m: f"{{{mapping[m.group('n')]}.{m.group('n')}", text)
    return text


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
    owner, skipped = make_plan(symbols)

    print(f"переносим: {len(owner)}")
    for alias in OWNERS:
        print(f"  services/{alias}.py: {sum(1 for a in owner.values() if a == alias)}")
    for name, bad in sorted(skipped.items()):
        print(f"остаётся в main.py: {name} -> зависит от {', '.join(bad)}")
    if not args.apply:
        print("\n--dry-run: файлы не изменены")
        return

    # --- 1. файлы сервисов ---
    import_text = "\n".join("\n".join(lines[start_line(n) - 1:n.end_lineno]) for n in imports)
    by_alias: dict[str, list[ast.AST]] = {}
    for name, alias in owner.items():
        node = symbols[name]
        if all(node is not x for x in by_alias.get(alias, [])):
            by_alias.setdefault(alias, []).append(node)
    for alias, nodes in by_alias.items():
        nodes.sort(key=start_line)
        cross = {o for n in nodes for o in {owner[d] for d in (refs(n) & owner.keys())} if o != alias}
        cross_hdr = "\n".join(f"from services import {c}" for c in sorted(cross))
        segs = []
        for node in nodes:
            seg = "\n".join(lines[start_line(node) - 1:node.end_lineno])
            mapping = {n: o for n, o in owner.items() if o != alias}
            segs.append(rewrite_names(seg, mapping))
        path = ROOT / "services" / f"{alias}.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        (path.parent / "__init__.py").touch(exist_ok=True)
        path.write_text(f'"""Сервисный слой (фича 68, фаза 3)."""\n{import_text}\n{cross_hdr}\n\n\n'
                        + "\n\n\n".join(segs) + "\n", encoding="utf-8")
        print("записан services/" + alias + ".py")

    # --- 2. main.py: убрать определения, добавить импорт, переписать вызовы ---
    moved_lines: set[int] = set()
    for name in owner:
        node = symbols[name]
        moved_lines.update(range(start_line(node), node.end_lineno + 1))
    out = []
    anchor_done = False
    for i, line in enumerate(lines, 1):
        if i in moved_lines:
            continue
        out.append(line)
        if not anchor_done and line.startswith("from core.scheduler_app import"):
            out.append("from services import " + ", ".join(sorted(by_alias)))
            anchor_done = True
    text = "\n".join(out) + "\n"
    text = rewrite_names(text, owner)
    MAIN.write_text(text, encoding="utf-8")
    print("main.py обновлён")

    # --- 3. тесты: main.<name> -> <alias>.<name> ---
    test_files = [ROOT / "conftest.py", *sorted((ROOT / "tests").glob("*.py"))]
    for path in test_files:
        t = path.read_text(encoding="utf-8")
        used: set[str] = set()
        for name, alias in owner.items():
            t2 = re.sub(rf"\bmain\.{re.escape(name)}\b", f"{alias}.{name}", t)
            t2 = re.sub(rf'(setattr\(\s*)main(\s*,\s*["\']){re.escape(name)}\2',
                        lambda m, a=alias: f"{m.group(1)}{a}{m.group(2)}{name}{m.group(2)}", t2)
            if t2 != t:
                used.add(alias)
                t = t2
        if used:
            imp = "\n".join(f"from services import {a}" for a in sorted(used))
            tl = t.splitlines(keepends=True)
            idx = max((i for i, ln in enumerate(tl) if ln.startswith(("import ", "from "))), default=0)
            tl.insert(idx + 1, imp + "\n")
            t = "".join(tl)
            path.write_text(t, encoding="utf-8")
            print(f"тесты обновлены: {path.name}")


if __name__ == "__main__":
    main()

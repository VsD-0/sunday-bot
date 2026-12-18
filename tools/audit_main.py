"""Аудит main.py: дубликаты, мёртвые ре-экспорты, пустые секции, пробелы в доках.

Ничего не改写 — только печатает отчёт.
    python tools/audit_main.py [путь_к_файлу]
"""
from __future__ import annotations

import ast
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TARGET = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "main.py"
src = TARGET.read_text(encoding="utf-8")
lines = src.splitlines()
tree = ast.parse(src)
FUNCS = ast.FunctionDef | ast.AsyncFunctionDef


def report(title: str, items) -> None:
    items = list(items)
    print(f"\n== {title}: {len(items)}")
    for it in items[:40]:
        print("  ", it)


# 1. дубликаты имён верхнего уровня
names: dict[str, list[int]] = defaultdict(list)
for n in tree.body:
    if isinstance(n, FUNCS | ast.ClassDef):
        names[n.name].append(n.lineno)
report("ДУБЛИКАТЫ определений", [(k, v) for k, v in names.items() if len(v) > 1])

# 2. дубликаты маршрутов (method, path)
routes: dict[tuple[str, str], list] = defaultdict(list)
for n in tree.body:
    if not isinstance(n, FUNCS):
        continue
    for d in n.decorator_list:
        if (isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute)
                and d.func.attr != "middleware"
                and isinstance(d.func.value, ast.Name) and d.func.value.id in {"api", "router"}
                and d.args and isinstance(d.args[0], ast.Constant)):
            routes[(d.func.attr.upper(), d.args[0].value)].append((n.name, n.lineno))
report("ДУБЛИКАТЫ маршрутов", [(k, v) for k, v in routes.items() if len(v) > 1])

# 3. пустые секции (заголовок есть, кода под ним нет)
titles = [(i, ln) for i, ln in enumerate(lines) if re.match(r"^#\s*\d+[a-z]?\.", ln.strip())]
empty = []
for (i, t), (j, _) in zip(titles, titles[1:]):
    body = [ln for ln in lines[i + 1:j] if ln.strip() and not ln.lstrip().startswith("#")]
    if not body:
        empty.append((i + 1, t.strip()))
report("ПУСТЫЕ секции (остались после выноса)", empty)

# 4. мёртвые ре-экспорты: имя из noqa-импорта нигде не используется
import_lines: set[int] = set()
reexports: list[str] = []
for n in tree.body:
    if isinstance(n, ast.Import | ast.ImportFrom):
        import_lines.update(range(n.lineno, (n.end_lineno or n.lineno) + 1))
        block = "\n".join(lines[n.lineno - 1:(n.end_lineno or n.lineno)])
        if "noqa" in block and isinstance(n, ast.ImportFrom):
            reexports += [(a.asname or a.name) for a in n.names]
code_only = "\n".join(ln for i, ln in enumerate(lines, 1) if i not in import_lines)
tests_src = "\n".join(p.read_text(encoding="utf-8") for p in (ROOT / "tests").glob("*.py"))
dead = [n for n in reexports
        if not re.search(rf"\b{re.escape(n)}\b", code_only) and f"main.{n}" not in tests_src]
report("МЁРТВЫЕ ре-экспорты (кандидаты на удаление)", dead)

# 5. функции без docstring
report("БЕЗ docstring", [(n.name, n.lineno) for n in tree.body
                         if isinstance(n, FUNCS) and ast.get_docstring(n) is None])

# 6. самые длинные функции
report("ТОП-10 длинных функций", sorted(
    ((n.end_lineno - n.lineno + 1, n.name, n.lineno) for n in tree.body if isinstance(n, FUNCS)),
    reverse=True)[:10])

# 7. except без логирования и без re-raise
parents = {c: n for n in ast.walk(tree) for c in ast.iter_child_nodes(n)}


def owner_func(node):
    cur = node
    while cur in parents:
        cur = parents[cur]
        if isinstance(cur, FUNCS):
            return cur.name
    return "<module>"


silent = []
for n in ast.walk(tree):
    if not isinstance(n, ast.ExceptHandler):
        continue
    body_src = ast.get_source_segment(src, n) or ""
    if "logging" in body_src or "raise" in body_src or "намеренно" in body_src:
        continue
    kind = ast.unparse(n.type) if n.type else "bare"
    first = ast.unparse(n.body[0]) if n.body else "pass"
    silent.append(f"{n.lineno:>5} | {owner_func(n):<26} | except {kind:<18} | {first[:70]}")
report("МОЛЧАЛИВЫЕ except (детали)", silent)

# 8. повторная инициализация состояния, которым владеет core/runtime
report("РЕ-ИНИЦИАЛИЗАЦИЯ runtime.* на уровне модуля", [
    (i + 1, ln.strip()) for i, ln in enumerate(lines)
    if re.match(r"^runtime\.\w+\s*(:[^=]+)?=", ln)])

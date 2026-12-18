"""Восстанавливает две пустые строки перед top-level def/class (PEP8 E302)."""
import ast
import sys
from pathlib import Path

p = Path(sys.argv[1] if len(sys.argv) > 1 else "main.py")
src = p.read_text(encoding="utf-8")
lines = src.splitlines(keepends=True)
insert_at = []
for node in ast.parse(src).body:
    if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        continue
    start = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])
    i = start - 1
    blanks, j = 0, i - 1
    while j >= 0 and lines[j].strip() == "":
        blanks += 1
        j -= 1
    if j >= 0 and blanks == 1 and not lines[j].lstrip().startswith("#"):
        insert_at.append(i)
print(f"вставить пустую строку: {len(insert_at)} мест")
if "--apply" in sys.argv:
    for i in sorted(insert_at, reverse=True):
        lines.insert(i, "\n")
    p.write_text("".join(lines), encoding="utf-8")
    print("записано")

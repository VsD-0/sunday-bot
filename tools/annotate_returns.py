"""Проставляет аннотации возврата там, где тип выводится однозначно."""
from __future__ import annotations

import ast
import io
import sys
import tokenize
from pathlib import Path

SRC = Path("main.py")
APPLY = "--apply" in sys.argv
RESPONSES = {"Response", "FileResponse", "JSONResponse"}


def collect_returns(fn):
    out = []

    def walk(n):
        for c in ast.iter_child_nodes(n):
            if isinstance(c, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.Lambda):
                continue
            if isinstance(c, ast.Return):
                out.append(c)
            walk(c)

    walk(fn)
    return out


def infer(fn):
    if any(isinstance(n, ast.Yield | ast.YieldFrom) for n in ast.walk(fn)):
        return None
    rets = collect_returns(fn)
    if not rets or all(r.value is None for r in rets):
        return "None"
    kinds = set()
    for r in rets:
        v = r.value
        if v is None:
            kinds.add("None")
        elif isinstance(v, ast.Dict):
            kinds.add("dict")
        elif isinstance(v, ast.List | ast.ListComp):
            kinds.add("list")
        elif isinstance(v, ast.Constant) and isinstance(v.value, str):
            kinds.add("str")
        elif isinstance(v, ast.Call) and isinstance(v.func, ast.Name) and v.func.id in RESPONSES:
            kinds.add(v.func.id)
        else:
            return None
    if len(kinds) == 1:
        return next(iter(kinds))
    if len(kinds) == 2 and "None" in kinds:
        return f"{(kinds - {'None'}).pop()} | None"
    return None


text = SRC.read_text(encoding="utf-8")
lines = text.splitlines(keepends=True)
tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))


def colon_pos(fn):
    depth = 0
    for tok in tokens:
        row, col = tok.start
        if row < fn.lineno or row > fn.body[0].lineno:
            continue
        if tok.type == tokenize.OP:
            if tok.string in "([{":
                depth += 1
            elif tok.string in ")]}":
                depth -= 1
            elif tok.string == ":" and depth == 0:
                return row, col
    return None


edits = []
for node in ast.walk(ast.parse(text)):
    if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) or node.returns is not None:
        continue
    kind = infer(node)
    pos = colon_pos(node) if kind else None
    if pos is None:
        print(f"SKIP {node.lineno}: {node.name}")
        continue
    edits.append((pos, kind, node.name, node.lineno))

for (row, col), kind, name, lineno in sorted(edits, key=lambda e: e[0], reverse=True):
    line = lines[row - 1]
    lines[row - 1] = line[:col] + f" -> {kind}" + line[col:]
    print(f"{lineno}: {name} -> {kind}")

if APPLY:
    SRC.write_text("".join(lines), encoding="utf-8")
print(f"{'применено' if APPLY else '--dry-run'}: {len(edits)} правок")

"""Реорганизация main.py: отчёт, перенумерация секций, безопасный перенос хелперов.

Безопасностная модель:
- Хендлеры (@dp.*) и эндпоинты (@api.*) не перемещаются: порядок регистраций
  равен порядку диспетчеризации.
- Узлы до первой секции и после последней никогда не теряются.
- Любая запись самопроверяется (парсинг, имена верхнего уровня, число строк,
  отпечаток регистраций); при расхождении — отказ без записи.
По умолчанию dry-run; запись только с --apply.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import re
import sys
from pathlib import Path

MAIN = Path(__file__).resolve().parent.parent / "main.py"
SEC_MID = re.compile(r"^#\s*(\d+[a-z]?)\.\s*(\S.*)$")
SEC_BAR = re.compile(r"^#\s*=+\s*$")
FUNCS = ast.FunctionDef | ast.AsyncFunctionDef
EXEC = (ast.Assign, ast.AnnAssign, ast.Expr, ast.If, ast.For, ast.While,
        ast.Try, ast.With, ast.Raise, ast.Assert, ast.Delete)


def bound_in(n: ast.AST) -> set[str]:
    out = set()
    for x in ast.walk(n):
        if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Store | ast.Del):
            out.add(x.id)
        elif isinstance(x, ast.Import | ast.ImportFrom):
            out.update((a.asname or a.name).split(".")[0] for a in x.names)
        elif isinstance(x, FUNCS | ast.ClassDef):
            out.add(x.name)
    return out


def loads(n: ast.AST) -> set[str]:
    return {x.id for x in ast.walk(n)
            if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Load)} - bound_in(n)


def def_deps(n: ast.AST) -> set[str]:
    out: set[str] = set()
    a = getattr(n, "args", None)
    if a:
        for d in [*a.defaults, *[k for k in a.kw_defaults if k]]:
            out |= loads(d)
        for arg in [*a.posonlyargs, *a.args, *a.kwonlyargs,
                    *[x for x in (a.vararg, a.kwarg) if x]]:
            if arg.annotation:
                out |= loads(arg.annotation)
    for b in getattr(n, "bases", []):
        out |= loads(b)
    return out


def parse(src: str):
    lines = src.splitlines()
    tree = ast.parse(src)
    headers = []
    for i in range(len(lines) - 2):
        if SEC_BAR.match(lines[i]) and SEC_BAR.match(lines[i + 2]):
            m = SEC_MID.match(lines[i + 1])
            if m:
                headers.append({"line": i + 2, "num": m.group(1), "title": m.group(2)})
    nodes = []
    for n in tree.body:
        start = min([n.lineno] + [d.lineno for d in getattr(n, "decorator_list", [])])
        nodes.append({"node": n, "start": start})
    nodes.sort(key=lambda d: d["start"])
    units = sorted(
        [{"kind": "hdr", "ref": h, "start": h["line"] - 1} for h in headers]
        + [{"kind": "node", "ref": d, "start": d["start"]} for d in nodes],
        key=lambda u: u["start"],
    )
    for pos, u in enumerate(units):
        nxt = units[pos + 1]["start"] - 1 if pos + 1 < len(units) else len(lines)
        u["lines"] = lines[u["start"] - 1:nxt]
    for h in headers:
        h["lines"] = next(u["lines"] for u in units if u["kind"] == "hdr" and u["ref"] is h)
    chunk = {id(d): next(u["lines"] for u in units if u["kind"] == "node" and u["ref"] is d)
             for d in nodes}
    pre = lines[: units[0]["start"] - 1] if units else list(lines)
    hlines = [h["line"] for h in headers]
    for d in nodes:
        d["sec"] = sum(1 for hl in hlines if hl < d["start"])
    return lines, tree, headers, nodes, chunk, pre


def fingerprint(nodes) -> tuple[str, list[str]]:
    seq = []
    for d in nodes:
        n = d["node"]
        if not isinstance(n, FUNCS):
            continue
        for dec in n.decorator_list:
            if (isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute)
                    and isinstance(dec.func.value, ast.Name)
                    and dec.func.value.id in {"dp", "api"}):
                pat = (ast.unparse(dec.args[0])
                       if dec.args and isinstance(dec.args[0], ast.Constant)
                       else ast.unparse(dec))
                seq.append(f"{dec.func.value.id}.{dec.func.attr}:{pat}")
    return hashlib.sha1("\n".join(seq).encode()).hexdigest(), seq


def binders(nodes) -> dict[str, int]:
    out: dict[str, int] = {}
    for i, d in enumerate(nodes):
        n = d["node"]
        names = set()
        if isinstance(n, FUNCS | ast.ClassDef):
            names.add(n.name)
        elif isinstance(n, ast.Assign):
            for t in n.targets:
                names |= {x.id for x in ast.walk(t) if isinstance(x, ast.Name)}
        elif isinstance(n, ast.Import | ast.ImportFrom):
            names.update((a.asname or a.name).split(".")[0] for a in n.names)
        for nm in names:
            out.setdefault(nm, i)
    return out


def groups_of(nodes, n_headers):
    g = {k: [] for k in range(n_headers + 1)}
    for d in nodes:
        g[d["sec"]].append(d)
    return g


def safety(old_src: str, new_src: str, old_fp: str) -> None:
    new_tree = ast.parse(new_src)
    old_names = sorted(n.name for n in ast.parse(old_src).body
                       if isinstance(n, FUNCS | ast.ClassDef))
    new_names = sorted(n.name for n in new_tree.body if isinstance(n, FUNCS | ast.ClassDef))
    if old_names != new_names:
        sys.exit("отказ: изменился набор функций/классов верхнего уровня")
    if len(old_src.splitlines()) != len(new_src.splitlines()):
        sys.exit("отказ: изменилось число строк")
    new_fp, _ = fingerprint([{"node": n} for n in new_tree.body])
    if new_fp != old_fp:
        sys.exit("отказ: изменился порядок регистраций хендлеров/роутов")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--renumber", action="store_true")
    ap.add_argument("--fingerprint", action="store_true")
    ap.add_argument("--move", action="append", default=[], metavar="NAME:SECTION")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    src = MAIN.read_text(encoding="utf-8")
    lines, tree, headers, nodes, chunk, pre = parse(src)
    fp, _ = fingerprint(nodes)
    H = len(headers)

    if args.fingerprint:
        print(fp)
        return

    if args.report:
        g = groups_of(nodes, H)
        print(f"отпечаток: {fp}; секций: {H}; узлов до 1-й секции: {len(g[0])}")
        if g[0]:
            print("§0 (до первой секции):", ", ".join(
                getattr(d["node"], "name", type(d["node"]).__name__) for d in g[0][:12]))
        prev = -1
        for k, h in enumerate(headers, 1):
            lead = int(re.match(r"\d+", h["num"]).group())
            flag = "" if lead > prev else "  <-- НОМЕР НЕ МОНОТОНЕН"
            prev = lead
            names = [d["node"].name for d in g[k] if isinstance(d["node"], FUNCS)]
            print(f"§{h['num']:>3} стр.{h['line']:>5} {h['title'][:40]:<40} функций: {len(names)}{flag}")
        return

    if args.renumber:
        out = list(lines)
        for new, h in enumerate(headers, 1):
            out[h["line"] - 1] = f"# {new}. {h['title']}"
        text = "\n".join(out) + "\n"
        if not args.apply:
            for new, h in enumerate(headers, 1):
                print(f"  {h['num']} -> {new}  {h['title']}")
            print("--dry-run: файл не изменён")
            return
        safety(src, text, fp)
        MAIN.write_text(text, encoding="utf-8")
        print(f"записано: секции перенумерованы 1..{H}")
        return

    if args.move:
        plan = []
        for spec in args.move:
            name, sec = spec.rsplit(":", 1)
            d = next((x for x in nodes if getattr(x["node"], "name", None) == name), None)
            if d is None:
                sys.exit(f"не найдено: {name}")
            if d["node"].decorator_list:
                sys.exit(f"отказ: {name} с декораторами перемещать нельзя")
            k = int(sec)
            if not 1 <= k <= H:
                sys.exit(f"нет секции {k}")
            plan.append((d, k))
        g = groups_of(nodes, H)
        for d, k in plan:
            g[d["sec"]].remove(d)
            g[k].insert(0, d)
        order = [d for k in range(H + 1) for d in g[k]]
        new_fp, _ = fingerprint(order)
        if new_fp != fp:
            sys.exit("отказ: изменился порядок регистраций")
        idx = {id(d): i for i, d in enumerate(order)}
        bind = binders(order)
        for d, k in plan:
            name = d["node"].name
            for dep in def_deps(d["node"]):
                if dep in bind and bind[dep] >= idx[id(d)]:
                    sys.exit(f"отказ: {name} зависит от {dep}, который окажется ниже")
            for i, e in enumerate(order):
                if isinstance(e["node"], EXEC) and name in loads(e["node"]) and i <= idx[id(d)]:
                    sys.exit(f"отказ: модульный код позиции {i} вызывает {name} раньше нового места")
        out = list(pre)
        out += [ln for d in g[0] for ln in chunk[id(d)]]
        for k, h in enumerate(headers, 1):
            out += h["lines"]
            out += [ln for d in g[k] for ln in chunk[id(d)]]
        text = "\n".join(out) + "\n"
        if not args.apply:
            for d, k in plan:
                print(f"  {d['node'].name} -> секция {k} ({headers[k - 1]['title']})")
            print("--dry-run: файл не изменён")
            return
        safety(src, text, fp)
        MAIN.write_text(text, encoding="utf-8")
        print("записано:", ", ".join(d["node"].name for d, _ in plan))


if __name__ == "__main__":
    main()

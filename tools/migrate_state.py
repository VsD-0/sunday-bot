"""Фаза 2a: перевод изменяемого состояния на core/runtime.py.

    python tools/migrate_state.py --dry-run
    python tools/migrate_state.py --apply
"""
from __future__ import annotations

import argparse
import io
import re
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATE = {
    "db_pool", "_RATE", "_SESSION_CACHE", "_client_err_hits", "_sentry_quota",
    "_flags_cache", "_metrics_cache", "_health_failures", "DICTATION_ROUNDS",
    "GROUP_QUIZ", "LAST_VOICE", "INLINE_CACHE", "MON",
    "SENTRY_ENABLED", "SENTRY_STATUS",
}
NAMES_RE = "|".join(sorted(STATE))


def rewrite_main(src: str) -> tuple[str, int]:
    lines = src.splitlines(keepends=True)
    edits: list[tuple[int, int]] = []
    prev: tokenize.TokenInfo | None = None
    skip = {tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT,
            tokenize.COMMENT, tokenize.ENCODING}
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        if tok.type == tokenize.NAME and tok.string in STATE:
            is_attr = prev is not None and prev.string == "."
            is_global = lines[tok.start[0] - 1].lstrip().startswith("global ")
            if not is_attr and not is_global:
                edits.append((tok.start[0], tok.start[1]))
        if tok.type not in skip:
            prev = tok
    for row, col in sorted(edits, reverse=True):
        line = lines[row - 1]
        lines[row - 1] = line[:col] + "runtime." + line[col:]
    out = []
    for line in lines:
        s = line.strip()
        if s.startswith("global ") and all(n.strip() in STATE for n in s[7:].split(",")):
            continue
        out.append(line)
    text = "".join(out)
    text = re.sub(rf'(\{{)(?P<n>{NAMES_RE})(?=[\[\}}\'"])', r"\1runtime.\g<n>", text)
    if "from core import runtime" not in text:
        text = text.replace("from config import settings",
                            "from config import settings\nfrom core import runtime", 1)
    return text, len(edits)


def rewrite_test(src: str) -> tuple[str, int]:
    n = 0

    def sub_setattr(m: re.Match) -> str:
        nonlocal n
        n += 1
        q = m.group(1)
        return f"setattr(runtime, {q}{m.group(2)}{q}"

    src = re.sub(rf'setattr\(\s*main\s*,\s*([\'"])({NAMES_RE})\1', sub_setattr, src)
    src, k = re.subn(rf'\bmain\.({NAMES_RE})\b', r'runtime.\1', src)
    n += k
    if n and "from core import runtime" not in src:
        lines = src.splitlines(keepends=True)
        idx = max(i for i, line in enumerate(lines) if line.startswith(("import ", "from ")))
        lines.insert(idx + 1, "from core import runtime\n")
        src = "".join(lines)
    return src, n


def main() -> None:
    ap = argparse.ArgumentParser()
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    targets = [ROOT / "main.py", *sorted((ROOT / "tests").glob("*.py"))]
    total = 0
    for path in targets:
        src = path.read_text(encoding="utf-8")
        new, n = rewrite_main(src) if path.name == "main.py" else rewrite_test(src)
        total += n
        print(f"{path.relative_to(ROOT)}: {n} замен")
        if args.apply and n:
            path.write_text(new, encoding="utf-8")
    print(f"итого: {total}")
    if not args.apply:
        print("--dry-run: файлы не изменены")


if __name__ == "__main__":
    main()

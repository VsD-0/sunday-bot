import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests"

REPLACEMENTS = {
    r"\bapi_app\.require_user\b": "main.require_user",
    r"\bmain\.api\b": "api_app.api",
    r"\bmain\.require_user\b": "api_app.require_user",
    r"\bmain\.bot\b": "bot_app.bot",
    r"\bmain\.dp\b": "bot_app.dp",
    r"\bmain\.scheduler\b": "scheduler_app.scheduler",
}

for path in TESTS.glob("*.py"):
    src = path.read_text(encoding="utf-8")
    new = src
    for old, repl in REPLACEMENTS.items():
        new = re.sub(old, repl, new)

    if new != src:
        imports = []
        if "api_app." in new and "from core import api_app" not in new:
            imports.append("from core import api_app")
        if "bot_app." in new and "from core import bot_app" not in new:
            imports.append("from core import bot_app")
        if "scheduler_app." in new and "from core import scheduler_app" not in new:
            imports.append("from core import scheduler_app")

        if imports:
            lines = new.splitlines(keepends=True)
            idx = max((i for i, line in enumerate(lines) if line.startswith(("import ", "from "))), default=0)
            for imp in imports:
                lines.insert(idx + 1, imp + "\n")
            new = "".join(lines)

        path.write_text(new, encoding="utf-8")
        print(f"updated {path.name}")

import re
from pathlib import Path

import main
from db_models import Base

USED = {
    ("vocabulary", "created_at"),   # get_stats, compute_report, mastered_pace, export
}


def test_columns_referenced_in_sql_exist_in_models():
    missing = [(t, c) for t, c in USED if c not in Base.metadata.tables[t].c]
    assert not missing, f"SQL ссылается на колонки, которых нет в моделях: {missing}"


def test_export_select_covers_all_accessed_keys():
    """Все читаемые в export колонки входят в EXPORT_COLUMNS."""
    src = Path("main.py").read_text(encoding="utf-8")
    block = src.split("async def export_vocabulary")[1].split("@api.post")[0]
    accessed = set(re.findall(r'r\["(\w+)"\]', block))
    allowed = set(main.EXPORT_COLUMNS)
    assert accessed <= allowed, f"читаются колонки вне EXPORT_COLUMNS: {accessed - allowed}"

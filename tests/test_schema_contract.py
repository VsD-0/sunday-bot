import re
from pathlib import Path

from db_models import Base

USED = {
    ("vocabulary", "created_at"),   # get_stats, compute_report, mastered_pace, export
    ("vocabulary", "updated_at"),   # admin_reset_srs
}


def test_columns_referenced_in_sql_exist_in_models():
    missing = [(t, c) for t, c in USED if c not in Base.metadata.tables[t].c]
    assert not missing, f"SQL ссылается на колонки, которых нет в моделях: {missing}"


def test_export_select_covers_all_accessed_keys():
    src = Path("main.py").read_text(encoding="utf-8")
    block = src.split("async def export_vocabulary")[1].split("@api.post")[0]
    selected = set(re.findall(r"\b(word|translation|interval|next_review|created_at|topic|synonyms|antonyms|level|fav|ef|reps)\b",
                              block.split("rows = await conn.fetch")[1].split("stamp =")[0]))
    accessed = set(re.findall(r'r\["(\w+)"\]', block))
    assert accessed <= selected, f"читаются не-SELECT-нутые колонки: {accessed - selected}"

import json
import re
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.stdout.reconfigure(encoding="utf-8")
terms = [
    "frameshift", "frame shift", "noncoding", "non-coding", "lncrna",
    "long noncoding", "alternative open reading", "dORF", "altORF",
    "cryptic", "phospho", "citrull", "glycosyl", "post-translational",
    "tryptophan", "noncanonical", "non-canonical", "KRAS G12", "neoantigen",
]
query = " OR ".join("title LIKE ?" for _ in terms)
conn = sqlite3.connect(str(ROOT / "data" / "inventory" / "gui_curation.sqlite"))
conn.row_factory = sqlite3.Row
rows = [dict(row) for row in conn.execute(
    "SELECT candidate_id,pmid,doi,title,journal,year,fulltext_url,download_status,downloaded_path "
    "FROM literature_candidates WHERE " + query + " ORDER BY year DESC",
    tuple("%" + term + "%" for term in terms),
).fetchall()]
conn.close()
print(json.dumps(rows, ensure_ascii=False, indent=2))

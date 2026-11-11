import json
import sqlite3
import sys

sys.stdout.reconfigure(encoding="utf-8")
db = r"D:\AAA课题\data\inventory\gui_curation.sqlite"
conn = sqlite3.connect(db)
conn.row_factory = sqlite3.Row
rows = conn.execute(
    "SELECT c.candidate_id,c.pmid,c.title,c.journal,c.downloaded_path,c.download_status,"
    "(SELECT count(*) FROM candidate_observations o WHERE o.study_id='ARCHIVE:'||c.candidate_id "
    "AND o.data_profile='peptide_observation' AND o.review_status<>'rejected') AS observations "
    "FROM literature_candidates c WHERE c.download_status='downloaded' ORDER BY c.last_seen_at DESC"
).fetchall()
selected = [dict(row) for row in rows if int(row["observations"] or 0) == 0]
print(json.dumps(selected, ensure_ascii=False, indent=2))

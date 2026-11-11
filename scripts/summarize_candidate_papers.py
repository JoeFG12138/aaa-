import sqlite3
import json
import sys

sys.stdout.reconfigure(encoding="utf-8")
db = r"D:\AAA课题\data\inventory\gui_curation.sqlite"
conn = sqlite3.connect(db)
conn.row_factory = sqlite3.Row
rows = conn.execute(
    "SELECT c.study_id, s.pmid, s.title, s.journal, "
    "sum(CASE WHEN c.provisional_class IN ('point_mutation','frameshift_mutation','protein_specific_modification','noncoding_region_encoded','canonical_protein_derived') THEN 1 ELSE 0 END) AS labeled, "
    "sum(CASE WHEN c.provisional_class IS NULL OR c.provisional_class='' OR c.provisional_class='unclassified' THEN 1 ELSE 0 END) AS unclassified, "
    "count(*) AS total "
    "FROM candidate_observations c LEFT JOIN studies s ON s.study_id=c.study_id "
    "WHERE c.data_profile='peptide_observation' AND c.review_status<>'rejected' "
    "GROUP BY c.study_id ORDER BY total DESC"
).fetchall()
print(json.dumps([dict(row) for row in rows], ensure_ascii=False, indent=2))

for study_id in (
    "ARCHIVE:lit_98240f1da11470e3", "ARCHIVE:lit_pmc5414866",
    "ARCHIVE:lit_pmc12875866", "ARCHIVE:lit_4c745714ba8351c8",
    "ARCHIVE:lit_b8496d4fd9938e10", "ARCHIVE:lit_254a072abbfac79a",
):
    rows = conn.execute(
        "SELECT candidate_id, provisional_class, extraction_status, payload_json "
        "FROM candidate_observations WHERE study_id=?", (study_id,)
    ).fetchall()
    items = []
    for row in rows:
        payload = json.loads(row["payload_json"] or "{}")
        items.append({
            "id": row["candidate_id"], "db_class": row["provisional_class"],
            "payload_class": payload.get("provisional_class"),
            "seq": payload.get("peptide_sequence") or payload.get("peptide"),
            "status": row["extraction_status"],
        })
    print("DETAIL", study_id)
    print(json.dumps(items, ensure_ascii=False, indent=2))

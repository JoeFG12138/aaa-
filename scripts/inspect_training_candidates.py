import json
import sqlite3
import sys

sys.stdout.reconfigure(encoding="utf-8")
db = r"D:\AAA课题\data\inventory\gui_curation.sqlite"
conn = sqlite3.connect(db)
conn.row_factory = sqlite3.Row
sys.path.insert(0, r"D:\AAA课题\gui")
import agent_backend
run_ids = ("run_e048306a2ffa70eb", "run_25d497c6860a6e14")
rows = conn.execute(
    "SELECT candidate_id, study_id, provisional_class, classification_status, "
    "classification_confidence, classification_locator, classification_quote, payload_json "
    "FROM candidate_observations WHERE run_id IN (?, ?) ORDER BY study_id, candidate_id",
    run_ids,
).fetchall()
out = []
for row in rows:
    payload = json.loads(row["payload_json"] or "{}")
    out.append({
        "id": row["candidate_id"],
        "study": row["study_id"],
        "class": row["provisional_class"],
        "status": row["classification_status"],
        "confidence": row["classification_confidence"],
        "locator": row["classification_locator"],
        "quote": row["classification_quote"],
        "seq": payload.get("peptide_sequence"),
        "type": payload.get("peptide_type"),
    })
print(json.dumps(out, ensure_ascii=False, indent=2))

seq_rows = conn.execute(
    "SELECT study_id, candidate_id, provisional_class, "
    "json_extract(payload_json, '$.peptide_sequence') AS seq, extraction_status "
    "FROM candidate_observations WHERE data_profile='peptide_observation' "
    "AND json_extract(payload_json, '$.peptide_sequence') IS NOT NULL "
    "ORDER BY seq, study_id"
).fetchall()
groups = {}
for row in seq_rows:
    groups.setdefault(str(row["seq"]), []).append(dict(row))
print("DUPLICATES")
print(json.dumps({k: v for k, v in groups.items() if len(v) > 1}, ensure_ascii=False, indent=2))

run_rows = conn.execute(
    "SELECT run_id, status, provider, model, phase, error FROM agent_runs "
    "WHERE run_id IN (?, ?) ORDER BY run_id",
    run_ids,
).fetchall()
print("RUNS")
print(json.dumps([dict(row) for row in run_rows], ensure_ascii=False, indent=2))

for run_id in run_ids:
    rows = conn.execute(
        "SELECT candidate_id, provisional_class, classification_evidence_ids, "
        "classification_locator, classification_quote, evidence_ids, payload_json "
        "FROM candidate_observations WHERE run_id=?",
        (run_id,),
    ).fetchall()
    print("CHECK", run_id)
    for row in rows:
        payload = json.loads(row["payload_json"] or "{}")
        print(json.dumps({
            "id": row["candidate_id"],
            "class": row["provisional_class"],
            "class_evidence": row["classification_evidence_ids"],
            "locator": row["classification_locator"],
            "quote": row["classification_quote"],
            "evidence": row["evidence_ids"],
            "payload_class_evidence": payload.get("classification_evidence_ids"),
        }, ensure_ascii=False))

for study in ("ARCHIVE:lit_d744b3a3e244cbdb", "ARCHIVE:lit_4c745714ba8351c8"):
    print("STUDY_COUNT", study, dict(conn.execute(
        "SELECT count(*) AS total, sum(CASE WHEN run_id IN (?, ?) THEN 1 ELSE 0 END) AS new "
        "FROM candidate_observations WHERE study_id=?", (*run_ids, study)
    ).fetchone()))

examples, diagnostics = agent_backend._peptide_origin_training_examples(conn)
print("TRAIN_DIAGNOSTICS")
print(json.dumps(diagnostics, ensure_ascii=False, indent=2))
print("NEW_MATCHING_EXAMPLES")
print(json.dumps([
    {"label": e["label"], "group": e["group"], "sequence": e["sequence_key"]}
    for e in examples if e["group"] in ("PMID:37353482", "PMID:32835827", "ARCHIVE:lit_d744b3a3e244cbdb", "ARCHIVE:lit_4c745714ba8351c8")
], ensure_ascii=False, indent=2))

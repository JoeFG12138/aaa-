import json
import re
import sqlite3
import sys
import unicodedata

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, r"D:\AAA课题\gui")
import agent_backend

db = r"D:\AAA课题\data\inventory\gui_curation.sqlite"
conn = sqlite3.connect(db)
conn.row_factory = sqlite3.Row
classes = (
    "point_mutation", "frameshift_mutation", "protein_specific_modification",
    "noncoding_region_encoded", "canonical_protein_derived",
)
rows = conn.execute(
    "SELECT c.candidate_id,c.study_id,c.provisional_class,c.classification_evidence_ids,"
    "c.classification_locator,c.classification_quote,c.payload_json,s.title "
    "FROM candidate_observations c LEFT JOIN studies s ON s.study_id=c.study_id "
    "WHERE c.data_profile='peptide_observation' AND c.provisional_class IN (?,?,?,?,?)",
    classes,
).fetchall()
for row in rows:
    evidence_ids = agent_backend._decode_json_string_list(row["classification_evidence_ids"])
    evidence = agent_backend._peptide_origin_evidence(conn, row["study_id"], evidence_ids)
    quote = str(row["classification_quote"] or "")
    def norm(value):
        text = unicodedata.normalize("NFKC", str(value or ""))
        text = text.replace("\u00ad", "")
        text = re.sub(r"\s+", " ", text).strip().casefold()
        text = re.sub(r"\s+([()\[\]{},;:/])", r"\1", text)
        text = re.sub(r"([([{])\s+", r"\1", text)
        text = re.sub(r"\s+([)\]}])", r"\1", text)
        text = re.sub(r"\s*-\s*", "-", text)
        return text
    matching_ids = [item["evidence_id"] for item in evidence if quote and norm(quote) in norm(item.get("quote"))]
    supported = bool(matching_ids)
    if not evidence_ids or not evidence or not str(row["classification_locator"] or "").strip() or not supported:
        payload = json.loads(row["payload_json"] or "{}")
        print(json.dumps({
            "candidate_id": row["candidate_id"], "study_id": row["study_id"],
            "title": row["title"], "class": row["provisional_class"],
            "seq": payload.get("peptide_sequence") or payload.get("peptide"),
            "evidence_ids": evidence_ids,
            "locator": row["classification_locator"], "quote": quote,
            "matching_ids": matching_ids,
        }, ensure_ascii=False, indent=2))

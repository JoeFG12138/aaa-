import csv
import json
from collections import Counter
from pathlib import Path


ROOT = Path(r"D:\AAA课题")
INV = ROOT / "data" / "inventory"
INPUT = INV / "cross_source_overlap_register.csv"
OUTPUT = INV / "cross_source_overlap_register_v2.csv"
SUMMARY = INV / "cross_source_overlap_processing_summary.json"


def main():
    counts = Counter()
    rows = []
    with INPUT.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            sources = set(filter(None, row.get("source_databases", "").split(";")))
            views = set(filter(None, row.get("source_views", "").split(";")))
            if "CROSSTCR" in sources and len(views) > 1 and sources == {"CROSSTCR"}:
                classification = "crosstcr_multi_view_overlap"
            elif len(sources) > 1:
                classification = "cross_database_same_pair_candidate"
            else:
                classification = "same_database_multi_record_candidate"
            row["overlap_classification"] = classification
            row["handling"] = "retain_separate_observations_until_source_identity_review"
            row["review_status"] = "pending_source_record_identity_check"
            counts[classification] += 1
            rows.append(row)
    fields = list(rows[0]) if rows else []
    with OUTPUT.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    summary = {
        "input_groups": len(rows),
        "classifications": dict(counts),
        "handling": "no_records_deleted_or_folded; observations retained separately",
    }
    with SUMMARY.open("w", encoding="utf-8") as handle:
        json.dump(summary, handle, ensure_ascii=False, indent=2)
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()

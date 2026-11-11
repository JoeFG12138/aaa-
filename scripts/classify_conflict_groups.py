import csv
import json
from collections import Counter
from pathlib import Path


ROOT = Path(r"D:\AAA课题")
INV = ROOT / "data" / "inventory"
INPUT = INV / "conflict_review_register.csv"
OUTPUT = INV / "conflict_review_register_v2.csv"
SUMMARY = INV / "conflict_classification_summary.json"


def semantic(value: str) -> str:
    text = value.strip().lower()
    if text in {"positive", "binding", "binder", "bind", "yes", "true"}:
        return "positive"
    if text in {"negative", "non-binding", "nonbinding", "non_binder", "non-binder", "no", "false"}:
        return "negative"
    return "other"


def main():
    counts = Counter()
    rows = []
    with INPUT.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            outcomes = [x for x in row.get("outcomes", "").split(";") if x]
            classes = sorted({semantic(x) for x in outcomes})
            if "positive" in classes and "negative" in classes:
                classification = "true_direction_conflict"
                handling = "retain_both_and_backtrace_assay_conditions"
            elif len(classes) == 1 and classes[0] == "positive":
                classification = "positive_label_harmonization"
                handling = "retain_sources_and_harmonize_outcome_label"
            elif len(classes) == 1 and classes[0] == "negative":
                classification = "negative_label_harmonization"
                handling = "retain_sources_and_harmonize_outcome_label"
            else:
                classification = "unresolved_outcome_semantics"
                handling = "retain_sources_and_review_source_vocabulary"
            row["outcome_classes"] = ";".join(classes)
            row["conflict_classification"] = classification
            row["handling"] = handling
            row["review_status"] = (
                "resolved_label_level_pending_primary_assay_review"
                if classification.endswith("label_harmonization")
                else "pending_primary_source_backtrace"
            )
            rows.append(row)
            counts[classification] += 1

    fields = list(rows[0]) if rows else []
    with OUTPUT.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    summary = {
        "input_groups": len(rows),
        "classifications": dict(counts),
        "true_direction_conflicts": counts["true_direction_conflict"],
        "label_only_harmonization_groups": counts["positive_label_harmonization"] + counts["negative_label_harmonization"],
        "unresolved_semantics_groups": counts["unresolved_outcome_semantics"],
    }
    with SUMMARY.open("w", encoding="utf-8") as handle:
        json.dump(summary, handle, ensure_ascii=False, indent=2)
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()

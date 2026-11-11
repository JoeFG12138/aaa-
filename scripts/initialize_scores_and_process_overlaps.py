import csv
import hashlib
import json
from collections import defaultdict
from pathlib import Path

from audit_dedup_provenance import pair_key


ROOT = Path(r"D:\AAA课题")
INVENTORY = ROOT / "data" / "inventory"
INPUT = INVENTORY / "tcr_pmhc_all_records.csv"
COLLISIONS = INVENTORY / "dedup_collision_groups.csv"
OUTPUT = INVENTORY / "tcr_pmhc_all_records_v1_scored.csv"
CONFLICT_REGISTER = INVENTORY / "conflict_review_register.csv"
CONFLICT_REGISTER_V2 = INVENTORY / "conflict_review_register_v2.csv"
OVERLAP_REGISTER = INVENTORY / "cross_source_overlap_register.csv"
SUMMARY = INVENTORY / "score_overlap_processing_summary.json"


DIMENSION_FIELDS = [
    "source_traceability",
    "identity_completeness",
    "association_certainty",
    "result_fidelity",
    "method_metadata_completeness",
    "independent_verification",
]
EXTRA_FIELDS = [
    *DIMENSION_FIELDS,
    "data_confidence_score",
    "data_confidence_grade",
    "dedup_pair_key",
    "dedup_group_id",
    "duplicate_status",
    "conflict_status",
    "confidence_rationale",
]


def group_id(key: str) -> str:
    return "PK_" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]


def load_collision_groups():
    groups = {}
    with COLLISIONS.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            flags = set(filter(None, row["flags"].split(";")))
            if "outcome_conflict" not in flags and "cross_source_overlap" not in flags:
                continue
            key = row["pair_key"]
            groups[key] = {
                "group_id": group_id(key),
                "pair_key": key,
                "record_count": row["record_count"],
                "source_databases": row["source_databases"],
                "source_views": row["source_views"],
                "outcomes": row["outcomes"],
                "source_references": row["source_references"],
                "flags": row["flags"],
            }
    return groups


def load_conflict_classifications():
    classifications = {}
    if not CONFLICT_REGISTER_V2.exists():
        return classifications
    with CONFLICT_REGISTER_V2.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            classifications[row["pair_key"]] = row.get("conflict_classification", "")
    return classifications


def collect_group_provenance(groups):
    records = defaultdict(list)
    with INPUT.open("r", encoding="utf-8-sig", newline="") as handle:
        for row_number, row in enumerate(csv.DictReader(handle), start=2):
            key = pair_key(row)
            if key not in groups:
                continue
            records[key].append(
                {
                    "source": row.get("source_database", ""),
                    "view": row.get("source_table_or_view", ""),
                    "row": row.get("source_row_number", "") or str(row_number),
                    "record_id": row.get("source_record_id", ""),
                    "raw_file": row.get("raw_file", ""),
                    "reference": row.get("source_reference", ""),
                    "outcome": row.get("binding_outcome_as_reported", ""),
                }
            )
    return records


def write_review_register(path: Path, groups, records, kind: str) -> int:
    fields = [
        "group_id", "pair_key", "record_count", "source_databases", "source_views",
        "outcomes", "source_references", "raw_files", "source_rows", "record_ids",
        "flags", "handling", "review_status",
    ]
    count = 0
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for key in sorted(groups):
            meta = groups[key]
            flags = set(meta["flags"].split(";"))
            if kind == "conflict" and "outcome_conflict" not in flags:
                continue
            if kind == "overlap" and "cross_source_overlap" not in flags:
                continue
            items = records.get(key, [])
            writer.writerow(
                {
                    **meta,
                    "raw_files": ";".join(sorted({item["raw_file"] for item in items if item["raw_file"]})),
                    "source_rows": ";".join(f"{item['source']}:{item['row']}" for item in items),
                    "record_ids": ";".join(item["record_id"] for item in items if item["record_id"]),
                    "handling": "retain_separate_observations",
                    "review_status": (
                        "pending_primary_source_backtrace" if kind == "conflict"
                        else "pending_cross_source_identity_review"
                    ),
                }
            )
            count += 1
    return count


def write_scored_table(groups, classifications):
    with INPUT.open("r", encoding="utf-8-sig", newline="") as source, OUTPUT.open(
        "w", encoding="utf-8-sig", newline=""
    ) as target:
        reader = csv.DictReader(source)
        fieldnames = list(reader.fieldnames or [])
        for field in EXTRA_FIELDS:
            if field not in fieldnames:
                fieldnames.append(field)
        writer = csv.DictWriter(target, fieldnames=fieldnames)
        writer.writeheader()
        for row in reader:
            key = pair_key(row)
            meta = groups.get(key)
            flags = set(meta["flags"].split(";")) if meta else set()
            if "outcome_conflict" in flags:
                duplicate_status = "outcome_conflict_group"
                if classifications.get(key) == "positive_label_harmonization":
                    conflict_status = "outcome_label_harmonization_candidate"
                else:
                    conflict_status = "true_direction_conflict_pending_backtrace"
            elif "cross_source_overlap" in flags:
                duplicate_status = "cross_source_overlap_group"
                conflict_status = "none"
            elif meta:
                duplicate_status = "duplicate_candidate"
                conflict_status = "none"
            else:
                duplicate_status = "unique_pair_key"
                conflict_status = "none"
            row.update(
                {
                    field: "1" for field in DIMENSION_FIELDS
                }
            )
            row.update(
                {
                    "data_confidence_score": "",
                    "data_confidence_grade": "D_unresolved",
                    "truth_score": "",
                    "truth_score_status": "baseline_dimensions_initialized_only",
                    "dedup_pair_key": key,
                    "dedup_group_id": meta["group_id"] if meta else "",
                    "duplicate_status": duplicate_status,
                    "conflict_status": conflict_status,
                    "confidence_rationale": "六个真实性维度按项目当前阶段要求初始化为1；完成原始证据回溯和人工复核后再修订。",
                }
            )
            writer.writerow(row)


def main():
    groups = load_collision_groups()
    classifications = load_conflict_classifications()
    records = collect_group_provenance(groups)
    conflict_count = write_review_register(CONFLICT_REGISTER, groups, records, "conflict")
    overlap_count = write_review_register(OVERLAP_REGISTER, groups, records, "overlap")
    write_scored_table(groups, classifications)
    with INPUT.open("r", encoding="utf-8-sig", newline="") as handle:
        input_rows = sum(1 for _ in csv.DictReader(handle))
    summary = {
        "input_rows": input_rows,
        "scored_output": str(OUTPUT),
        "dimension_initial_value": 1,
        "initial_dimension_sum": 6,
        "normalized_score": "not_assigned_until_primary_source_review",
        "conflict_groups_review_register": conflict_count,
        "cross_source_overlap_groups_register": overlap_count,
        "conflict_handling": "retain_separate_observations_and_backtrace_primary_sources",
        "cross_source_handling": "retain_records_and_review_identity_before_any_fold",
    }
    with SUMMARY.open("w", encoding="utf-8") as handle:
        json.dump(summary, handle, ensure_ascii=False, indent=2)
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()

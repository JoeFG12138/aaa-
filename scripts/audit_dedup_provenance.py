import csv
import json
import re
import sqlite3
import unicodedata
from collections import Counter
from pathlib import Path


ROOT = Path(r"D:\AAA课题")
INPUT = ROOT / "data" / "inventory" / "tcr_pmhc_all_records.csv"
OUT = ROOT / "data" / "inventory"
DB_PATH = OUT / "dedup_audit.sqlite"
COLLISIONS = OUT / "dedup_collision_groups.csv"
SUMMARY = OUT / "dedup_audit_summary.json"
READINESS = OUT / "confidence_readiness_by_source.csv"


def normalize_text(value: str) -> str:
    text = unicodedata.normalize("NFKC", value or "").upper().strip()
    return re.sub(r"\s+", "", text)


def normalize_chain(value: str) -> str:
    text = normalize_text(value)
    return re.sub(r"[-._]", "", text)


def normalize_peptide(value: str) -> str:
    return normalize_text(value)


def normalize_mhc(value: str) -> str:
    text = normalize_text(value).replace("_", "-")
    text = re.sub(r"^HLA-?", "", text)
    match = re.fullmatch(r"(A|B|C|DRB[0-9]+|DQB[0-9]+|DPB[0-9]+)[*:-]?([0-9]{2,3})(?:[:.-]?([0-9]{2}))?", text)
    if not match:
        return text
    locus, first, second = match.groups()
    if second is None and len(first) == 3:
        first, second = first[:2], first[2:]
    return f"HLA-{locus}*{first}:{second}" if second else f"HLA-{locus}*{first}"


def pair_key(row: dict) -> str:
    alpha = normalize_chain(row.get("tcr_alpha_cdr3", "")) or "-"
    beta = normalize_chain(row.get("tcr_beta_cdr3", "")) or "-"
    peptide = normalize_peptide(row.get("peptide", "")) or "-"
    mhc = normalize_mhc(row.get("mhc_allele", "")) or "-"
    return "|".join((alpha, beta, peptide, mhc))


def init_db(connection: sqlite3.Connection) -> None:
    connection.executescript(
        """
        DROP TABLE IF EXISTS record_index;
        CREATE TABLE record_index (
            row_number INTEGER PRIMARY KEY,
            source_database TEXT NOT NULL,
            source_view TEXT NOT NULL,
            source_record_id TEXT,
            source_reference TEXT,
            raw_file TEXT,
            pair_key TEXT NOT NULL,
            outcome TEXT
        );
        CREATE INDEX idx_record_pair ON record_index(pair_key);
        """
    )


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DB_PATH)
    init_db(connection)
    insert_sql = "INSERT INTO record_index VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
    total = 0
    source_stats = {}
    with INPUT.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        batch = []
        for row in reader:
            total += 1
            source = row.get("source_database", "")
            stats_for_source = source_stats.setdefault(
                source,
                Counter(
                    rows=0,
                    raw_file=0,
                    source_row=0,
                    source_record_id=0,
                    source_reference=0,
                    binding_outcome=0,
                    assay_type=0,
                    paired_alpha_beta=0,
                    truth_score=0,
                ),
            )
            stats_for_source["rows"] += 1
            for field, counter_key in (
                ("raw_file", "raw_file"),
                ("source_row_number", "source_row"),
                ("source_record_id", "source_record_id"),
                ("source_reference", "source_reference"),
                ("binding_outcome_as_reported", "binding_outcome"),
                ("assay_type_as_reported", "assay_type"),
                ("truth_score", "truth_score"),
            ):
                if row.get(field, "").strip():
                    stats_for_source[counter_key] += 1
            if row.get("record_scope", "") == "paired_alpha_beta":
                stats_for_source["paired_alpha_beta"] += 1
            batch.append(
                (
                    total,
                    row.get("source_database", ""),
                    row.get("source_table_or_view", ""),
                    row.get("source_record_id", ""),
                    row.get("source_reference", ""),
                    row.get("raw_file", ""),
                    pair_key(row),
                    row.get("binding_outcome_as_reported", ""),
                )
            )
            if len(batch) >= 5000:
                connection.executemany(insert_sql, batch)
                batch.clear()
        if batch:
            connection.executemany(insert_sql, batch)
    connection.commit()

    group_sql = """
        SELECT pair_key, source_database, source_view, source_record_id,
               source_reference, outcome
        FROM record_index
        ORDER BY pair_key, row_number
    """
    collision_fields = [
        "pair_key", "record_count", "source_database_count", "source_databases",
        "source_view_count", "source_views", "outcomes", "source_references",
        "example_source_record_ids", "flags",
    ]
    stats = Counter()
    with COLLISIONS.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=collision_fields)
        writer.writeheader()
        current_key = None
        group = []

        def flush(items):
            if not items:
                return
            key = items[0][0]
            if len(items) == 1:
                return
            sources = sorted({item[1] for item in items if item[1]})
            views = sorted({f"{item[1]}:{item[2]}" for item in items if item[1] or item[2]})
            outcomes = sorted({item[5].strip().lower() for item in items if item[5].strip()})
            references = sorted({item[4] for item in items if item[4]})
            record_ids = [item[3] for item in items if item[3]][:10]
            flags = ["duplicate_candidate"]
            if len(sources) > 1:
                flags.append("cross_source_overlap")
                stats["cross_source_groups"] += 1
            if len(views) > 1:
                stats["multi_view_groups"] += 1
            if len(outcomes) > 1:
                flags.append("outcome_conflict")
                stats["outcome_conflict_groups"] += 1
            stats["collision_groups"] += 1
            stats["duplicate_candidate_rows"] += len(items) - 1
            writer.writerow(
                {
                    "pair_key": key,
                    "record_count": len(items),
                    "source_database_count": len(sources),
                    "source_databases": ";".join(sources),
                    "source_view_count": len(views),
                    "source_views": ";".join(views),
                    "outcomes": ";".join(outcomes),
                    "source_references": ";".join(references[:20]),
                    "example_source_record_ids": ";".join(record_ids),
                    "flags": ";".join(flags),
                }
            )

        for item in connection.execute(group_sql):
            if current_key is None:
                current_key = item[0]
            if item[0] != current_key:
                flush(group)
                group = []
                current_key = item[0]
            group.append(item)
        flush(group)

    distinct_pairs = connection.execute("SELECT COUNT(DISTINCT pair_key) FROM record_index").fetchone()[0]
    stats["total_rows"] = total
    stats["distinct_pair_keys"] = distinct_pairs
    stats["unique_pair_rows"] = distinct_pairs
    stats["database_path"] = str(DB_PATH)
    stats["collision_csv"] = str(COLLISIONS)
    readiness_fields = [
        "source_database", "rows", "raw_file_rate", "source_row_rate",
        "source_record_id_rate", "source_reference_rate", "binding_outcome_rate",
        "assay_type_rate", "paired_alpha_beta_rate", "final_truth_score_filled",
        "initial_status", "blocking_reason",
    ]
    with READINESS.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=readiness_fields)
        writer.writeheader()
        for source in sorted(source_stats):
            item = source_stats[source]
            rows = item["rows"]
            writer.writerow(
                {
                    "source_database": source,
                    "rows": rows,
                    "raw_file_rate": round(item["raw_file"] / rows, 4),
                    "source_row_rate": round(item["source_row"] / rows, 4),
                    "source_record_id_rate": round(item["source_record_id"] / rows, 4),
                    "source_reference_rate": round(item["source_reference"] / rows, 4),
                    "binding_outcome_rate": round(item["binding_outcome"] / rows, 4),
                    "assay_type_rate": round(item["assay_type"] / rows, 4),
                    "paired_alpha_beta_rate": round(item["paired_alpha_beta"] / rows, 4),
                    "final_truth_score_filled": item["truth_score"],
                    "initial_status": "source_imported_unreviewed",
                    "blocking_reason": "原始论文定位、实验关联和人工复核尚未完成；不得填写最终真实性分数",
                }
            )
    stats["readiness_csv"] = str(READINESS)
    with SUMMARY.open("w", encoding="utf-8") as handle:
        json.dump(dict(stats), handle, ensure_ascii=False, indent=2)
    connection.close()
    print(json.dumps(dict(stats), ensure_ascii=False))


if __name__ == "__main__":
    main()

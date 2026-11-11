"""Create a non-destructive candidate-label layer for the full TCR-pMHC export.

The source CSV is never changed. Labels derived here are review candidates and
carry an explicit provenance/status column; they are not final evidence claims.
"""

from __future__ import annotations

import csv
import json
from collections import Counter, defaultdict
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
INFILE = ROOT / "data" / "inventory" / "tcr_pmhc_all_records_v1_scored.csv"
OUTFILE = ROOT / "data" / "inventory" / "tcr_pmhc_all_records_v1_labeled_candidates.csv"
SUMMARY = ROOT / "data" / "inventory" / "label_supplement_summary.json"

APPENDED_FIELDS = [
    "source_type",
    "journal",
    "journal_status",
    "evidence_tags",
    "evidence_tag_status",
    "provenance_tags",
    "antigen_class",
    "antigen_description",
    "antigen_evidence_tags",
    "antigen_label_status",
    "label_origin",
    "label_reason",
    "label_review_status",
]


def load_vdjdb_method_metadata() -> dict[str, dict[str, str]]:
    """Load method fields that were present in VDJdb but not in the old export.

    The unified table deliberately kept a compact schema and therefore lost
    several useful method columns.  Reading them by source row lets us enrich
    candidate labels without treating the label as a paper-level fact.
    """
    paths = sorted((ROOT / "data" / "extracted").glob("vdjdb-*/**/vdjdb_full.txt"))
    if not paths:
        return {}
    fields = (
        "method.identification", "method.verification", "method.sequencing",
        "method.frequency", "meta.structure.id", "meta.tissue",
    )
    output: dict[str, dict[str, str]] = {}
    with paths[0].open("r", encoding="utf-8-sig", errors="replace", newline="") as handle:
        for row_number, row in enumerate(csv.DictReader(handle, delimiter="\t"), start=2):
            output[str(row_number)] = {
                field: str(row.get(field, "") or "").strip() for field in fields
            }
    return output


def as_json(values: list[str]) -> str:
    return json.dumps(list(dict.fromkeys(values)), ensure_ascii=False)


def contains_any(value: str, markers: tuple[str, ...]) -> bool:
    lowered = str(value or "").lower()
    return any(marker.lower() in lowered for marker in markers)


def infer_labels(row: dict[str, str], vdjdb_metadata: dict[str, dict[str, str]]) -> dict[str, str]:
    source = (row.get("source_database") or "").strip()
    reference = (row.get("source_reference") or "").strip()
    outcome = (row.get("binding_outcome_as_reported") or "").strip()
    assay = (row.get("assay_type_as_reported") or "").strip()
    tumor_context = (row.get("tumor_context") or "").strip()
    antigen_gene = (row.get("antigen_gene") or "").strip()
    method = vdjdb_metadata.get(str(row.get("source_row_number") or ""), {}) if source == "VDJdb" else {}
    method_identification = method.get("method.identification", "")
    method_verification = method.get("method.verification", "")
    method_sequencing = method.get("method.sequencing", "")
    structure_id = (row.get("source_pdb") or method.get("meta.structure.id", "")).strip()
    method_text = " ".join(
        value for value in (
            assay, row.get("source_evidence_level", ""), method_identification,
            method_verification, method_sequencing, structure_id,
        ) if value
    )
    functional_text = " ".join(
        value for value in (row.get("functional_response_as_reported", ""), method_verification) if value
    )

    # All four input files are database exports. This is a provenance label,
    # not a claim that the underlying observation was experimentally validated.
    source_type = "database"
    source_type_reason = "直接数据库导出记录"

    journal = ""
    journal_status = "needs_pubmed_lookup" if reference.upper().startswith("PMID:") else "not_available_in_source"

    # Keep the provenance marker for compatibility, but derive useful method
    # candidates separately.  These are source-level hints and still require
    # paper/figure/table confirmation before they become formal evidence.
    evidence_tags = ["database_curated"]
    provenance_tags = ["database_curated"]
    evidence_reasons = ["来源文件属于数据库导出"]
    derived_tags: list[str] = []
    if method_text and contains_any(method_text, (
        "tetramer", "multimer", "binding", "affinity", "functional", "stimulation",
        "activation", "cytotoxic", "structure", "pdb", "experimental", "validated",
        "antigen-loaded", "antigen-expressing", "实验", "验证",
    )):
        derived_tags.append("explicit_experimental_validation")
        evidence_reasons.append("来源记录包含实验方法或验证字段")
    if contains_any(method_text, ("tetramer", "multimer", "四聚体", "多聚体")):
        derived_tags.append("tetramer_staining")
        evidence_reasons.append("来源方法包含 tetramer/multimer")
    if contains_any(method_text, ("binding assay", "affinity assay", "surface plasmon", "biacore", "binding", "结合")):
        derived_tags.append("binding_assay")
        evidence_reasons.append("来源方法包含结合或亲和力测定")
    if contains_any(method_text + " " + functional_text, (
        "functional", "cytotoxic", "cytokine", "ifn", "elispot", "activation",
        "stimulation", "killing", "功能", "细胞因子", "激活",
    )):
        derived_tags.append("functional_assay")
        evidence_reasons.append("来源记录包含功能反应或功能实验描述")
    if structure_id and structure_id.lower() not in {"na", "nan", "none"}:
        derived_tags.append("structural_validation")
        evidence_reasons.append("来源记录包含结构/PDB 标识")
    if contains_any(method_text, ("replicate", "replication", "independent", "重复", "独立验证")):
        derived_tags.append("independent_replication")
        evidence_reasons.append("来源记录明确包含重复或独立验证")
    if contains_any(method_text, ("supplement", "supplementary", "table", "figure", "补充", "表格", "图")):
        derived_tags.append("paper_table_or_supplement")
        evidence_reasons.append("来源记录包含表格/补充材料定位提示")
    evidence_tags.extend(derived_tags)
    if not derived_tags:
        evidence_tags.append("evidence_unclear")
        evidence_reasons.append("当前来源字段没有可确认的实验方法或原文定位")
    evidence_status = "source_method_candidate" if derived_tags else "source_only_pending_paper"

    # NeoTCR is explicitly a neoantigen-specific source and is therefore a
    # mutation-derived candidate. The remaining sources are left unclassified
    # rather than guessing the antigen origin from a gene name alone.
    if source == "NeoTCR":
        antigen_class = "mutation_derived"
        antigen_reason = "来源数据库声明为肿瘤新抗原特异性数据；仍需回溯原始论文确认来源类型"
        antigen_tags = ["explicit_tumor_antigen_claim"]
    elif source == "TRAIT" or tumor_context:
        antigen_class = "unclassified"
        antigen_reason = "来源或肿瘤背景提示肿瘤相关，但无法仅凭导出记录确定三类来源"
        antigen_tags = ["explicit_tumor_antigen_claim"] if source == "TRAIT" else []
    else:
        antigen_class = "unclassified"
        antigen_reason = "缺少足以判断肿瘤抗原来源类别的原文证据"
        antigen_tags = []

    description_parts = [item for item in (tumor_context, antigen_gene) if item]
    return {
        "source_type": source_type,
        "journal": journal,
        "journal_status": journal_status,
        "evidence_tags": as_json(evidence_tags),
        "evidence_tag_status": evidence_status,
        "provenance_tags": as_json(provenance_tags),
        "antigen_class": antigen_class,
        "antigen_description": " | ".join(description_parts),
        "antigen_evidence_tags": as_json(antigen_tags),
        "antigen_label_status": "candidate_needs_review",
        "label_origin": "derived_source_metadata",
        "label_reason": f"{source_type_reason}；{'; '.join(evidence_reasons)}；{antigen_reason}",
        "label_review_status": "pending_source_review",
    }


def main() -> None:
    counts = Counter()
    by_source = defaultdict(Counter)
    tag_counts = Counter()
    status_counts = Counter()
    vdjdb_metadata = load_vdjdb_method_metadata()
    with INFILE.open("r", encoding="utf-8-sig", newline="") as source, OUTFILE.open(
        "w", encoding="utf-8-sig", newline=""
    ) as target:
        reader = csv.DictReader(source)
        fieldnames = list(reader.fieldnames or [])
        for field in APPENDED_FIELDS:
            if field not in fieldnames:
                fieldnames.append(field)
        writer = csv.DictWriter(target, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in reader:
            labels = infer_labels(row, vdjdb_metadata)
            row.update(labels)
            writer.writerow(row)
            status_counts[labels["evidence_tag_status"]] += 1
            source_name = row.get("source_database", "") or "(empty)"
            counts["rows"] += 1
            by_source[source_name]["rows"] += 1
            for field in ("evidence_tags", "provenance_tags", "antigen_class", "antigen_evidence_tags"):
                if labels[field] not in ("", "[]"):
                    counts[field] += 1
                    by_source[source_name][field] += 1
            for tag in json.loads(labels["evidence_tags"]):
                tag_counts[tag] += 1
            if labels["journal"]:
                counts["journal_filled"] += 1
            else:
                counts["journal_missing"] += 1

    summary = {
        "input": str(INFILE),
        "output": str(OUTFILE),
        "rows": counts["rows"],
        "policy": "candidate_labels_only; original source CSV unchanged",
        "counts": dict(counts),
        "evidence_tag_counts": dict(sorted(tag_counts.items())),
        "evidence_tag_status_counts": dict(sorted(status_counts.items())),
        "by_source": {source: dict(values) for source, values in sorted(by_source.items())},
        "fields": APPENDED_FIELDS,
    }
    SUMMARY.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()

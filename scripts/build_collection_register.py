from __future__ import annotations

import csv
import json
from pathlib import Path

from openpyxl import load_workbook


ROOT = Path(r"D:\AAA课题")
RAW = ROOT / "data" / "raw"
EXTRACTED = ROOT / "data" / "extracted"
OUT = ROOT / "data" / "inventory"
OUT.mkdir(parents=True, exist_ok=True)


def value(row: dict, key: str) -> str:
    raw = row.get(key, "")
    return "" if raw is None else str(raw).strip()


def normalize_trait_mhc(value_text: str) -> str:
    if value_text.startswith("A") and value_text[1:].isdigit() and len(value_text) == 5:
        return f"HLA-A*{value_text[1:3]}:{value_text[3:]}"
    if value_text.startswith("B") and value_text[1:].isdigit() and len(value_text) == 5:
        return f"HLA-B*{value_text[1:3]}:{value_text[3:]}"
    return value_text


def record_scope(alpha: str, beta: str, peptide: str, mhc: str) -> str:
    if alpha and beta and peptide and mhc:
        return "paired_alpha_beta"
    if alpha or beta:
        return "incomplete_core_fields" if not (peptide and mhc) else "partial_or_single_chain"
    return "missing_tcr"


def normalized_record(**kwargs: str) -> dict:
    fields = {
        "source_database": "",
        "source_table_or_view": "",
        "source_row_number": "",
        "source_record_id": "",
        "source_group_id": "",
        "record_scope": "",
        "tcr_alpha_cdr3": "",
        "tcr_beta_cdr3": "",
        "v_alpha": "",
        "j_alpha": "",
        "v_beta": "",
        "j_beta": "",
        "peptide": "",
        "antigen_gene": "",
        "tumor_context": "",
        "mhc_allele": "",
        "mhc_class": "",
        "binding_outcome_as_reported": "",
        "functional_response_as_reported": "",
        "assay_type_as_reported": "",
        "source_evidence_level": "",
        "source_binding_score": "",
        "source_specificity_score": "",
        "source_reference": "",
        "source_pdb": "",
        "donor": "",
        "tissue": "",
        "raw_file": "",
        "data_origin": "direct_database_export",
        "truth_score": "",
        "truth_score_status": "pending_source_audit",
    }
    fields.update({key: str(val) for key, val in kwargs.items() if key in fields})
    return fields


def read_xlsx(path: Path, sheet_name: str = "") -> list[dict]:
    workbook = load_workbook(path, read_only=True, data_only=True)
    sheet = workbook[sheet_name] if sheet_name else workbook.worksheets[0]
    iterator = sheet.iter_rows(values_only=True)
    header = ["" if item is None else str(item).strip() for item in next(iterator, ())]
    rows = []
    for raw in iterator:
        row = {}
        for index, key in enumerate(header):
            if key:
                row[key] = "" if index >= len(raw) or raw[index] is None else raw[index]
        rows.append(row)
    workbook.close()
    return rows


def read_tsv(path: Path):
    with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as handle:
        yield from csv.DictReader(handle, delimiter="\t")


def add_vdjdb_records(records: list[dict], path: Path) -> int:
    added = 0
    for row_number, row in enumerate(read_tsv(path), start=2):
        alpha = value(row, "cdr3.alpha")
        beta = value(row, "cdr3.beta")
        peptide = value(row, "antigen.epitope")
        mhc = value(row, "mhc.a")
        if not any(value(row, key) for key in ("cdr3.alpha", "cdr3.beta", "antigen.epitope", "mhc.a")):
            continue
        records.append(
            normalized_record(
                source_database="VDJdb",
                source_table_or_view="vdjdb_full",
                source_row_number=str(row_number),
                source_record_id=value(row, "TCR_hash") or f"vdjdb_full:{row_number}",
                record_scope=record_scope(alpha, beta, peptide, mhc),
                tcr_alpha_cdr3=alpha,
                tcr_beta_cdr3=beta,
                v_alpha=value(row, "v.alpha"),
                j_alpha=value(row, "j.alpha"),
                v_beta=value(row, "v.beta"),
                j_beta=value(row, "j.beta"),
                peptide=peptide,
                antigen_gene=value(row, "antigen.gene"),
                mhc_allele=mhc,
                mhc_class=value(row, "mhc.class"),
                source_specificity_score=value(row, "vdjdb.score"),
                source_reference=value(row, "reference.id"),
                raw_file=str(path),
            )
        )
        added += 1
    return added


def add_neotcr_records(records: list[dict], path: Path) -> int:
    rows = read_xlsx(path)
    added = 0
    for row_number, row in enumerate(rows, start=2):
        alpha = value(row, "TRA_CDR3")
        beta = value(row, "TRB_CDR3")
        peptide = value(row, "Neoepitope")
        mhc = value(row, "HLA Allele")
        if not any(value(row, key) for key in ("TRA_CDR3", "TRB_CDR3", "Neoepitope", "HLA Allele", "Tumor")):
            continue
        records.append(
            normalized_record(
                source_database="NeoTCR",
                source_table_or_view="All",
                source_row_number=str(row_number),
                source_record_id=f"All:{row_number}",
                record_scope=record_scope(alpha, beta, peptide, mhc),
                tcr_alpha_cdr3=alpha,
                tcr_beta_cdr3=beta,
                v_alpha=value(row, "TRAV"),
                j_alpha=value(row, "TRAJ"),
                v_beta=value(row, "TRBV"),
                j_beta=value(row, "TRBJ"),
                peptide=peptide,
                antigen_gene=value(row, "Antigen"),
                tumor_context=value(row, "Tumor"),
                mhc_allele=mhc,
                source_reference=value(row, "PubMed ID") or value(row, "Source"),
                raw_file=str(path),
            )
        )
        added += 1
    return added


def add_crosstcr_records(records: list[dict], path: Path, table_name: str) -> int:
    rows = read_xlsx(path)
    added = 0
    for row_number, row in enumerate(rows, start=2):
        alpha = value(row, "CDR3_alpha")
        beta = value(row, "CDR3_beta")
        peptide = value(row, "Peptide")
        mhc = value(row, "MHC_Allele")
        if not any(value(row, key) for key in ("CDR3_alpha", "CDR3_beta", "Peptide", "MHC_Allele")):
            continue
        records.append(
            normalized_record(
                source_database="CROSSTCR",
                source_table_or_view=table_name,
                source_row_number=str(row_number),
                source_record_id=value(row, "Record_ID") or f"{table_name}:{row_number}",
                source_group_id=value(row, "CrossReactive_Group_ID"),
                record_scope=record_scope(alpha, beta, peptide, mhc),
                tcr_alpha_cdr3=alpha,
                tcr_beta_cdr3=beta,
                v_alpha=value(row, "V_alpha"),
                j_alpha=value(row, "J_alpha"),
                v_beta=value(row, "V_beta"),
                j_beta=value(row, "J_beta"),
                peptide=peptide,
                antigen_gene=value(row, "Peptide_gene"),
                tumor_context=value(row, "Clinical_Context"),
                mhc_allele=mhc,
                mhc_class=value(row, "MHC_class") or value(row, "MHC_Class"),
                binding_outcome_as_reported=value(row, "Binding_Outcome"),
                functional_response_as_reported=value(row, "Functional_Response"),
                assay_type_as_reported=value(row, "Assay_Type"),
                source_evidence_level=value(row, "Evidence_Level"),
                source_binding_score=value(row, "Binding_Score"),
                source_reference=value(row, "Reference"),
                source_pdb=value(row, "PDB"),
                donor=value(row, "Donor"),
                tissue=value(row, "Tissue"),
                raw_file=str(path),
            )
        )
        added += 1
    return added


def add_trait_records(records: list[dict], trait_dir: Path) -> int:
    added_total = 0
    for path in sorted(trait_dir.glob("*.txt")):
        added_file = 0
        for row_number, row in enumerate(read_tsv(path), start=2):
            peptide_field = value(row, "pMHC")
            peptide_parts = peptide_field.split("_")
            mhc = peptide_parts[0] if peptide_parts else ""
            peptide = peptide_parts[1] if len(peptide_parts) > 1 else ""
            if not any(value(row, key) for key in ("CDR3a", "CDR3b", "pMHC", "Binding")):
                continue
            records.append(
                normalized_record(
                    source_database="TRAIT",
                    source_table_or_view=path.stem,
                    source_row_number=str(row_number),
                    source_record_id=f"{path.stem}:{row_number}",
                    record_scope=record_scope(value(row, "CDR3a"), value(row, "CDR3b"), peptide, mhc),
                    tcr_alpha_cdr3=value(row, "CDR3a"),
                    tcr_beta_cdr3=value(row, "CDR3b"),
                    v_alpha=value(row, "TRAV"),
                    j_alpha=value(row, "TRAJ"),
                    v_beta=value(row, "TRBV"),
                    j_beta=value(row, "TRBJ"),
                    peptide=peptide,
                    antigen_gene="_".join(peptide_parts[2:-2]) if len(peptide_parts) > 4 else "",
                    tumor_context="Cancer",
                    mhc_allele=normalize_trait_mhc(mhc),
                    mhc_class="MHCI",
                    binding_outcome_as_reported=value(row, "Binding"),
                    source_evidence_level="TRAIT omics export",
                    donor=value(row, "Donor"),
                    source_binding_score=value(row, "Count"),
                    raw_file=str(path),
                )
            )
            added_file += 1
            added_total += 1
    return added_total


vdjdb_path = next(EXTRACTED.glob("vdjdb-2026-06-03/**/vdjdb_full.txt"))
neotcr_path = next(EXTRACTED.glob("NeoTCR-master/**/data/NeoTCR data-20221220.xlsx"))
crosstcr_path = RAW / "TCR_CrossReactive_pMHCs.v1.4.0.xlsx"
pmhc_path = RAW / "pMHC_CrossReactive_TCRs.v1.4.0.xlsx"
trait_dir = EXTRACTED / "TRAIT"

all_records = []
vdjdb_rows = add_vdjdb_records(all_records, vdjdb_path)
neotcr_rows = add_neotcr_records(all_records, neotcr_path)
crosstcr_tcr_rows = add_crosstcr_records(all_records, crosstcr_path, "TCR-centered")
crosstcr_pmhc_rows = add_crosstcr_records(all_records, pmhc_path, "pMHC-centered")
trait_rows = add_trait_records(all_records, trait_dir)

field_order = list(all_records[0]) if all_records else []
with (OUT / "tcr_pmhc_all_records.csv").open("w", encoding="utf-8-sig", newline="") as handle:
    writer = csv.DictWriter(handle, fieldnames=field_order)
    writer.writeheader()
    writer.writerows(all_records)

register = [
    {
        "source_database": "VDJdb",
        "release": "2026-06-03",
        "download_url": "https://github.com/antigenomics/vdjdb-db/releases/download/2026-06-03/vdjdb-2026-06-03.zip",
        "raw_file": str(RAW / "vdjdb-2026-06-03.zip"),
        "status": "downloaded_and_extracted",
        "records_collected": vdjdb_rows,
        "notes": "General TCR antigen-specificity database; source score preserved separately.",
    },
    {
        "source_database": "NeoTCR",
        "release": "data-20221220",
        "download_url": "https://github.com/lyotvincent/NeoTCR",
        "raw_file": str(RAW / "NeoTCR-master.zip"),
        "status": "downloaded_and_extracted",
        "records_collected": neotcr_rows,
        "notes": "Tumor neoantigen-specific TCR source; PubMed/source fields retained.",
    },
    {
        "source_database": "CROSSTCR",
        "release": "v1.4.0",
        "download_url": "https://i.uestc.edu.cn/CROSSTCR/download.html",
        "raw_file": str(RAW / "TCR_CrossReactive_pMHCs.v1.4.0.xlsx"),
        "status": "downloaded",
        "records_collected": crosstcr_tcr_rows,
        "notes": "TCR-centered cross-reactivity view; source evidence fields retained.",
    },
    {
        "source_database": "CROSSTCR",
        "release": "v1.4.0",
        "download_url": "https://i.uestc.edu.cn/CROSSTCR/download.html",
        "raw_file": str(RAW / "pMHC_CrossReactive_TCRs.v1.4.0.xlsx"),
        "status": "downloaded",
        "records_collected": crosstcr_pmhc_rows,
        "notes": "pMHC-centered supplementary view; kept separate to avoid silent duplicate merging.",
    },
    {
        "source_database": "TRAIT",
        "release": "download page accessed 2026-10-09",
        "download_url": "https://pgx.zju.edu.cn/traitdb/download/",
        "raw_file": str(RAW / "TRAIT"),
        "status": "downloaded_and_extracted",
        "records_collected": trait_rows,
        "notes": "Nine cancer pMHCs, separate binding and non-binding exports; source reference is not present in the export files.",
    },
]

with (OUT / "collection_register.csv").open("w", encoding="utf-8-sig", newline="") as handle:
    writer = csv.DictWriter(handle, fieldnames=list(register[0]))
    writer.writeheader()
    writer.writerows(register)

by_source = {}
for item in register:
    by_source[item["source_database"]] = by_source.get(item["source_database"], 0) + item["records_collected"]
print(json.dumps({"all_records": len(all_records), "register_rows": len(register), "by_source": by_source}, ensure_ascii=False))

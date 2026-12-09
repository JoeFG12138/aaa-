"""Auto-extracted from agent_backend.py by scripts/split_agent_backend.py.

Domain module: ab_core. Import through gui.agent_backend for stability.
"""

from __future__ import annotations

import csv
import difflib
import hashlib
import html
from collections import defaultdict
from io import BytesIO
import json
import os
import queue
import re
import shutil
import sqlite3
import sys
import threading
import time
import traceback
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlparse
import xml.etree.ElementTree as ET

import requests

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 fallback
    tomllib = None
if os.getenv("TCR_PMHC_ROOT"):
    ROOT = Path(os.environ["TCR_PMHC_ROOT"]).resolve()
elif getattr(sys, "frozen", False):
    ROOT = Path(sys.executable).resolve().parent
else:
    ROOT = Path(__file__).resolve().parents[1]

# Code (ROOT/gui) and data (DATA_ROOT/data) can live in different folders.
# This lets a share build keep its patched source while reading the user's
# full local database from another checkout.
DATA_ROOT = Path(os.getenv("TCR_PMHC_DATA_ROOT", str(ROOT))).resolve()

INV = DATA_ROOT / "data" / "inventory"

DATA = INV / "tcr_pmhc_all_records_v1_labeled_candidates.csv"

if not DATA.exists():
    DATA = INV / "tcr_pmhc_all_records_v1_scored.csv"

SOURCE_INVENTORY = INV / "source_inventory.csv"

MASTER_INDEX_DB = INV / "master_records_index.sqlite"

MASTER_INDEX_COLUMNS = (
    "source_database", "source_table_or_view", "source_record_id", "dedup_pair_key",
    "tcr_alpha_cdr3", "tcr_beta_cdr3", "peptide", "mhc_allele", "source_reference",
    "binding_outcome_as_reported", "raw_file", "source_type", "journal", "evidence_tags",
    "evidence_tag_status", "provenance_tags", "antigen_class", "antigen_description",
    "antigen_evidence_tags",
)

def _select_persistent_database() -> Path:
    """Keep the database writable when a frozen app is installed read-only."""
    sidecar = INV / "gui_curation.sqlite"
    if not getattr(sys, "frozen", False):
        return sidecar
    try:
        INV.mkdir(parents=True, exist_ok=True)
        probe = INV / ".write_probe"
        probe.write_text("", encoding="ascii")
        probe.unlink(missing_ok=True)
        return sidecar
    except (OSError, PermissionError):
        local_root = Path(os.getenv("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "TCR-pMHC-Workbench"
        local_inv = local_root / "inventory"
        local_inv.mkdir(parents=True, exist_ok=True)
        local_db = local_inv / "gui_curation.sqlite"
        if not local_db.exists() and sidecar.exists():
            shutil.copy2(sidecar, local_db)
            for suffix in ("-wal", "-shm"):
                sidecar_aux = Path(str(sidecar) + suffix)
                if sidecar_aux.exists():
                    shutil.copy2(sidecar_aux, Path(str(local_db) + suffix))
        return local_db

DB = _select_persistent_database()

# Schema migration and legacy backfill are process-wide maintenance tasks.
# Running them from every short-lived query connection makes the desktop UI
# scan all candidate/formal observations repeatedly and can keep SQLite busy
# long after a page action has finished.  Serialize the first initialization
# and keep subsequent connections lightweight.
_SCHEMA_READY = False

_SCHEMA_INIT_LOCK = threading.Lock()

# Model gateways expose an account-wide concurrency limit.  Serialize model
# requests in this process so a batch worker, a chat request, and a resumed
# paper extraction cannot submit simultaneously.
_MODEL_REQUEST_LOCK = threading.RLock()

_STALE_RUNS_RECOVERED = False

# Direct single-paper extraction can create an ``agent_runs`` row without an
# ``agent_tasks`` row.  Keep a process-local guard so orphan cleanup never
# interrupts a live worker, while a run left behind by a crashed process can
# be released on the next attempt.
_ACTIVE_DOCUMENT_RUNS: set[str] = set()

_ACTIVE_DOCUMENT_RUNS_LOCK = threading.RLock()

_DOCUMENT_AGENT_SESSIONS: dict[str, dict[str, Any]] = {}

_DOCUMENT_AGENT_SESSIONS_LOCK = threading.RLock()

SCORE_FIELDS = [
    "source_traceability",
    "identity_completeness",
    "association_certainty",
    "result_fidelity",
    "method_metadata_completeness",
    "independent_verification",
]

PLAN_STEP_STATUSES = {
    "pending", "running", "paused", "completed", "failed", "cancelled",
}

# Plan actions are explicit workflow keys rather than free-form model text.
# A step without an action remains a review/checkpoint step and cannot trigger
# a data mutation by itself.
PLAN_ACTIONS = {
    "search_literature",
    "search_all",
    "filter_literature",
    "queue_literature",
    "extract_literature",
    "search_local",
    "compare_observations",
    "find_tumor_antigens",
    "extract_candidate_fields",
    "propose_score_components",
    "general_question",
    "inspect_local",
    "review_checkpoint",
    "literature_pipeline",
    # Read-only catalogues and review queues exposed through natural language.
    "list_labels",
    "list_label_assignments",
    "list_evidence",
    "list_studies",
    "list_tasks",
    "list_candidates",
    "list_proposals",
    "list_scores",
    "list_import_batches",
    "list_import_records",
    "list_plans",
    # Controlled review/operations route.  The concrete mutation is carried
    # in the route's ``action`` field and is executed only by the allow-listed
    # dispatcher below.
    "review_action",
}

REVIEW_ACTIONS = {
    "preview_import", "import_file", "review_import", "publish_import",
    "merge_pair_evidence", "review_candidate_observation",
    "confirm_candidate_classification", "publish_candidate_observation",
    "approve_field_proposal", "publish_field_proposal", "approve_score",
    "publish_score", "review_label_assignment", "review_new_label",
    "pause_plan", "resume_plan", "cancel_plan", "execute_plan",
    "approve_task", "run_task", "pause_task", "resume_task", "cancel_task",
    "export_audit_report", "export_database_release", "rollback",
    "approve_all_reviews", "publish_all_reviews",
    "save_label_definition", "toggle_label_definition", "save_label_assignment",
}

# ``auto`` leaves the request untouched so gateways can apply their own
# default. The remaining values match the reasoning controls exposed by the
# Responses API and the OpenAI-compatible Chat Completions extensions. ``max``
# is supported by newer GPT-5.6/6 gateways but remains optional for older
# relays; request-time fallback handles gateways that reject it.
REASONING_EFFORTS = ("auto", "none", "minimal", "low", "medium", "high", "xhigh", "max")

MODEL_PRESETS = (
    "gpt-5.6-sol", "gpt-5.6-luna", "gpt-5.6-terra", "gpt-5.6",
    "gpt-6-sol", "gpt-6-luna", "gpt-5.5", "gpt-5-mini",
    "gpt-4.1-mini", "gpt-4o-mini", "deepseek-chat", "deepseek-reasoner",
)

# Field names that may be written to an observation by a reviewed proposal.
# Unknown model-generated field names must never become arbitrary JSON keys in
# the formal database.
PUBLISHABLE_FIELDS = {
    "tcr_alpha_cdr3", "tcr_beta_cdr3", "peptide", "mhc_allele",
    "peptide_sequence", "peptide_length", "peptide_variant", "wild_type_peptide",
    "peptide_type", "reported_peptide_type", "research_use", "study_purpose", "information_confidence",
    "source_gene", "source_protein", "source_transcript", "genomic_origin",
    "mutation", "mutation_type", "noncoding_region", "post_translational_modification",
    "mutation_evidence_scope", "mutation_evidence_ids", "mutation_locator", "mutation_quote",
    "mutation_rationale",
    "mhc_class", "mhc_restriction_evidence", "presentation_evidence",
    "immunogenicity_result", "functional_result", "cytotoxicity_result",
    "binding_affinity", "binding_measurement", "tumor_type", "sample",
    "normal_tissue_expression", "source_dataset", "source_record_reference",
    "binding_outcome_as_reported", "assay", "assay_method", "donor",
    "clone", "experiment", "study", "antigen_class", "antigen_description",
    "antigen_evidence_tags", "source_reference", "source_type", "journal",
    "evidence_ids", "evidence_tags", "method_metadata", "replication_details",
    "explicit_experimental_validation", "binding_assay", "tetramer_staining",
    "functional_assay", "structural_validation", "independent_replication",
    "paper_table_or_supplement", "antigen_origin", "mutation_derived",
    "noncoding_derived", "post_translationally_modified",
    "tumor_restricted_expression", "normal_tissue_exclusion", "tumor_immunogenicity",
    "peptide_id", "peptide_sequence", "source_gene", "source_protein", "mutation_type",
    "provisional_class", "confirmed_class", "classification_status", "classification_basis",
    "classification_parent", "classification_confidence", "classification_evidence_ids", "classification_locator",
    "classification_quote", "classification_rationale", "original_origin_text",
    "classification_version", "experimental_observations", "field_uncertainty",
    "pair_key",
}

SOURCE_TYPES = {
    "database": "数据库",
    "literature": "文献",
}

EVIDENCE_TAGS = {
    "explicit_experimental_validation": "明确说明有实验验证",
    "binding_assay": "结合实验",
    "tetramer_staining": "四聚体/多聚体染色",
    "functional_assay": "功能实验",
    "structural_validation": "结构验证",
    "independent_replication": "独立重复验证",
    "paper_table_or_supplement": "正文表格或补充材料定位",
    "database_curated": "来源属性：数据库整理（非实验验证）",
    "evidence_unclear": "证据不明确",
}

# Controlled origin classes for tumor antigens. These labels describe origin,
# not proof of tumor specificity; the original wording and evidence locator
# remain authoritative for review.
ANTIGEN_CLASSES = {
    "gene_mutation_derived": "基因突变来源",
    "non_gene_mutation_derived": "非基因突变来源",
    "mutation_derived": "突变来源肿瘤抗原",
    "noncoding_derived": "非编码区意外开启来源肿瘤抗原",
    "post_translationally_modified": "翻译后修饰来源肿瘤抗原",
    "unclassified": "尚未分类",
}

# Stable taxonomy for the peptide collection Agent. ``antigen_class`` is kept
# as a compatibility field for older imports, while new observations use the
# leaf classes in this tree. Parent classes are display/grouping nodes only.
PEPTIDE_CLASSIFICATION_TREE = {
    "gene_mutation_derived": {
        "label": "基因突变来源",
        "label_en": "gene_mutation_derived",
        "children": ("point_mutation", "frameshift_mutation"),
    },
    "non_gene_mutation_derived": {
        "label": "非基因突变来源",
        "label_en": "non_gene_mutation_derived",
        "children": (
            "protein_specific_modification",
            "noncoding_region_encoded",
            "canonical_protein_derived",
        ),
    },
}

PEPTIDE_CLASSIFICATION_CLASSES = {
    "point_mutation": "点突变来源",
    "frameshift_mutation": "移码突变来源",
    "protein_specific_modification": "蛋白质特异性/翻译后修饰来源",
    "noncoding_region_encoded": "非编码区/隐匿阅读框编码来源",
    "canonical_protein_derived": "经典蛋白编码区来源",
    "unclassified": "其他或尚未分类",
}

PEPTIDE_CLASSIFICATION_PARENTS = {
    "point_mutation": "gene_mutation_derived",
    "frameshift_mutation": "gene_mutation_derived",
    "protein_specific_modification": "non_gene_mutation_derived",
    "noncoding_region_encoded": "non_gene_mutation_derived",
    "canonical_protein_derived": "non_gene_mutation_derived",
    "unclassified": "unclassified",
}

PEPTIDE_CLASSIFICATION_LEGACY_ALIASES = {
    # These values are retained only so old records can be read. A generic
    # mutation_derived value is intentionally not mapped to a new leaf: the
    # new taxonomy requires the paper to distinguish point mutation vs.
    # frameshift.
    "noncoding_derived": "noncoding_region_encoded",
    "post_translationally_modified": "protein_specific_modification",
    "mutation_derived": "gene_mutation_derived",
}

PEPTIDE_CLASSIFICATION_PARENT_SYNONYMS = {
    "gene_mutation_derived": (
        "gene mutation derived", "gene-mutation-derived", "gene mutation origin",
        "mutation derived", "mutation-derived", "突变来源", "突变来源肿瘤抗原",
        "基因突变来源", "基因突变来源肿瘤抗原",
    ),
    "non_gene_mutation_derived": (
        "non gene mutation derived", "non-gene-mutation-derived",
        "non gene mutation origin", "非基因突变来源", "非基因突变来源肿瘤抗原",
    ),
}

# Human and model outputs use several equivalent names for the same leaf. Keep
# these aliases at the taxonomy boundary so storage, filters, and review pages
# all converge on one stable key. Generic ``mutation_derived`` remains
# unresolved because it does not distinguish point mutation from frameshift.
PEPTIDE_CLASSIFICATION_SYNONYMS = {
    "point_mutation": (
        "point mutation", "point mutation derived", "point mutation origin",
        "single nucleotide variant", "single nucleotide mutation", "snv",
        "missense", "missense mutation", "amino acid substitution",
        "point_mutation_derived", "点突变", "点突变来源", "点突变肽",
        "点突变来源肿瘤抗原", "单点突变", "单碱基突变", "单核苷酸变异",
        "错义突变", "错义突变来源", "氨基酸替换", "替换突变",
    ),
    "frameshift_mutation": (
        "frameshift", "frameshift mutation", "frameshift derived",
        "frameshift_mutation_derived", "insertion deletion frameshift",
        "insertion/deletion causing a frameshift", "移码", "移码突变",
        "移码来源", "移码突变来源", "移码突变肽", "插入缺失导致移码",
    ),
    "protein_specific_modification": (
        "post-translational", "post-translational modification",
        "post translational modification", "post_translationally_modified",
        "protein-specific modification", "protein specific modification",
        "protein_specific_modification_derived", "ptm", "modified peptide",
        "phosphorylation", "phosphorylated", "glycosylation", "glycosylated",
        "citrullination", "citrullinated", "翻译后修饰", "翻译后修饰来源",
        "蛋白质特异性修饰", "蛋白质特异性/翻译后修饰来源", "蛋白特异性修饰",
    ),
    "noncoding_region_encoded": (
        "noncoding", "non-coding", "non coding", "noncoding derived",
        "non-coding derived", "noncoding region encoded", "non-coding region encoded",
        "noncoding_region_encoded_derived", "cryptic translation", "cryptic orf",
        "alternative open reading frame", "alternative orf", "altorf",
        "lncrna-derived", "lncrna encoded", "noncoding_derived",
        "非编码区", "非编码区来源", "非编码区编码", "非编码区意外开启来源肿瘤抗原",
        "非编码区/隐匿阅读框编码来源", "隐匿阅读框", "隐匿翻译", "替代阅读框",
        "替代翻译来源",
    ),
    "canonical_protein_derived": (
        "canonical protein", "canonical protein derived", "canonical protein-coding region",
        "canonical coding", "canonical open reading frame", "protein-coding region",
        "protein coding region", "wild-type protein coding", "wild type protein coding",
        "wild-type peptide from", "wild type peptide from", "canonical_protein_derived_origin",
        "经典蛋白编码区", "经典蛋白编码区来源", "经典蛋白来源", "经典蛋白来源肽",
        "野生型蛋白编码区", "野生型蛋白编码区来源", "野生型蛋白来源",
    ),
}

PEPTIDE_CLASSIFICATION_CONFIDENCES = {"weak", "medium", "strong", "unknown"}

PEPTIDE_CLASSIFICATION_BASES = {"direct", "inferred"}

PEPTIDE_CLASSIFICATION_STATUSES = {"pending", "approved", "rejected", "unresolved"}

PEPTIDE_CLASSIFICATION_VERSION = "v2"

# Expose the v1 keys through the existing UI/filter vocabulary as well.
ANTIGEN_CLASSES.update(PEPTIDE_CLASSIFICATION_CLASSES)

ANTIGEN_EVIDENCE_TAGS = {
    "explicit_tumor_antigen_claim": "文献明确称为肿瘤抗原",
    "tumor_restricted_expression": "肿瘤限制性表达描述",
    "normal_tissue_exclusion": "排除正常组织表达",
    "tumor_immunogenicity": "肿瘤免疫原性或 T 细胞反应",
}

LITERATURE_TOPIC_PRESETS = {
    "peptide_tumor": '(peptide OR epitope OR neoantigen OR "tumor antigen" OR "cancer antigen" OR "antigen presentation") AND (HLA OR MHC OR "antigen presentation" OR immunogenicity OR immunopeptidomics OR "mass spectrometry") AND (tumor OR tumour OR cancer OR neoplasm)',
    "tcr_pmhc_tumor": '("T-cell receptor" OR TCR OR CDR3) AND (pMHC OR "peptide-MHC" OR HLA OR tetramer) AND (tumor OR cancer OR neoantigen)',
    "tumor_neoantigen": '(neoantigen OR "tumor antigen" OR "cancer antigen") AND (peptide OR epitope OR HLA OR MHC OR immunogenicity)',
    "tcr_binding": '(TCR OR "T-cell receptor" OR CDR3) AND (pMHC OR "peptide-MHC" OR tetramer OR multimer) AND (binding OR affinity OR staining)',
    "tcr_function": '(TCR OR "T-cell receptor") AND (pMHC OR HLA) AND (functional OR cytotoxicity OR cytokine OR activation)',
}

LITERATURE_LABELS = {
    "contains_tcr": "包含 TCR",
    "contains_peptide": "包含肽",
    "contains_mhc": "包含 MHC/HLA",
    "open_access": "开放全文",
    "abstract_available": "有摘要",
    "tcr_pmhc_relevant": "TCR-pMHC 相关",
    "explicit_experimental_validation": "明确说明有实验验证",
    "binding_assay": "结合实验",
    "tetramer_staining": "四聚体/多聚体染色",
    "functional_assay": "功能实验",
    "structural_validation": "结构验证",
    "independent_replication": "独立重复验证",
    "paper_table_or_supplement": "正文表格或补充材料",
    "point_mutation": "点突变来源",
    "frameshift_mutation": "移码突变来源",
    "protein_specific_modification": "蛋白质特异性修饰来源",
    "noncoding_region_encoded": "非编码区编码来源",
    "canonical_protein_derived": "经典蛋白编码区来源",
    "mutation_derived": "突变来源肿瘤抗原",
    "noncoding_derived": "非编码区意外开启来源肿瘤抗原",
    "post_translationally_modified": "翻译后修饰来源肿瘤抗原",
    "explicit_tumor_antigen_claim": "文献明确称为肿瘤抗原",
    "tumor_restricted_expression": "肿瘤限制性表达描述",
    "normal_tissue_exclusion": "排除正常组织表达",
    "tumor_immunogenicity": "肿瘤免疫原性或 T 细胞反应",
    "label_pending": "标签待确认",
}

LITERATURE_LABEL_NAMESPACES = {
    "contains_tcr": "content", "contains_peptide": "content", "contains_mhc": "content",
    "tcr_pmhc_relevant": "content", "open_access": "access", "abstract_available": "access",
    "explicit_experimental_validation": "evidence", "binding_assay": "evidence",
    "tetramer_staining": "evidence", "functional_assay": "evidence",
    "structural_validation": "evidence", "independent_replication": "evidence",
    "paper_table_or_supplement": "evidence",
    "point_mutation": "antigen", "frameshift_mutation": "antigen",
    "protein_specific_modification": "antigen", "noncoding_region_encoded": "antigen",
    "canonical_protein_derived": "antigen",
    "mutation_derived": "antigen", "noncoding_derived": "antigen",
    "post_translationally_modified": "antigen", "explicit_tumor_antigen_claim": "antigen",
    "tumor_restricted_expression": "antigen", "normal_tissue_exclusion": "antigen",
    "tumor_immunogenicity": "antigen",
    "label_pending": "status",
}

# Versioned label catalogue for the tumor-peptide database.  The legacy
# literature label map remains available for old screens and old exports, but
# new assignments use these stable keys and definitions.
LABEL_GROUPS = {
    "peptide_identity": "肽身份与来源",
    "tumor_relation": "肿瘤抗原关系",
    "processing_presentation": "抗原加工与呈递",
    "immune_function": "免疫反应与功能",
    "experimental_structure": "实验与结构证据",
    "source_research": "来源与研究类型",
    "evidence_state": "证据状态",
}

BUILTIN_LABEL_DEFINITIONS = (
    ("gene_mutation_derived", "基因突变来源", "peptide_identity", "来自基因突变的肽；点突变和移码突变是其受控子类。", "peptide"),
    ("non_gene_mutation_derived", "非基因突变来源", "peptide_identity", "不属于基因突变来源的肽；修饰、非编码区和经典蛋白来源是其受控子类。", "peptide"),
    ("mutation_derived", "突变来源肽", "peptide_identity", "由肿瘤相关突变产生的肽。", "peptide"),
    ("noncoding_derived", "非编码区或替代阅读框来源", "peptide_identity", "来自非编码区、隐匿翻译或替代阅读框。", "peptide"),
    ("post_translationally_modified", "翻译后修饰肽", "peptide_identity", "翻译后发生磷酸化等修饰的肽。", "peptide"),
    ("point_mutation", "点突变来源肽", "peptide_identity", "正文明确由点突变、SNV、错义突变或单氨基酸替换产生的肽。", "peptide"),
    ("frameshift_mutation", "移码突变来源肽", "peptide_identity", "正文明确由移码突变或导致移码的插入缺失产生的肽。", "peptide"),
    ("protein_specific_modification", "蛋白质特异性修饰肽", "peptide_identity", "正文明确报告蛋白特异性翻译后修饰的肽。", "peptide"),
    ("noncoding_region_encoded", "非编码区编码肽", "peptide_identity", "正文明确来自非编码区、隐匿或替代阅读框、lncRNA 或替代翻译。", "peptide"),
    ("canonical_protein_derived", "经典蛋白编码区来源肽", "peptide_identity", "正文明确来自经典或野生型蛋白编码区。", "peptide"),
    ("wild_type_counterpart", "野生型对应肽", "peptide_identity", "文中明确给出野生型对应序列。", "peptide"),
    ("source_gene_known", "来源基因明确", "peptide_identity", "肽的来源基因已明确。", "peptide"),
    ("source_protein_known", "来源蛋白明确", "peptide_identity", "肽的来源蛋白已明确。", "peptide"),
    ("source_transcript_known", "来源转录本明确", "peptide_identity", "肽的来源转录本已明确。", "peptide"),
    ("pathogen_derived", "病毒或病原体来源", "peptide_identity", "来自病毒或其他病原体。", "peptide"),
    ("peptide_variant_reported", "肽变体已报告", "peptide_identity", "文中明确比较或报告了肽变体。", "peptide"),
    ("neoantigen", "新抗原", "tumor_relation", "文中明确称为新抗原。", "peptide"),
    ("tumor_antigen", "肿瘤抗原", "tumor_relation", "文中明确称为肿瘤抗原。", "peptide"),
    ("tumor_associated_antigen", "肿瘤相关抗原", "tumor_relation", "文中明确称为肿瘤相关抗原。", "peptide"),
    ("tumor_restricted_expression", "肿瘤限制性表达", "tumor_relation", "文中支持肿瘤限制性表达。", "peptide"),
    ("normal_tissue_low_or_absent", "正常组织未检测到或低表达", "tumor_relation", "文中报告正常组织未检测到或低表达。", "peptide"),
    ("tumor_specific_expression", "肿瘤特异性表达", "tumor_relation", "文中支持肿瘤特异性表达。", "peptide"),
    ("shared_self_antigen", "共享自身抗原", "tumor_relation", "在多个肿瘤或个体中共享的自身抗原。", "peptide"),
    ("tumor_type_known", "肿瘤类型已明确", "tumor_relation", "研究对象的肿瘤类型已明确。", "peptide"),
    ("naturally_processed", "天然加工产生", "processing_presentation", "文中支持肽由天然抗原加工产生。", "peptide"),
    ("immunopeptidomics_detected", "免疫肽组学检测", "processing_presentation", "通过免疫肽组学发现或验证。", "peptide"),
    ("mass_spectrometry_detected", "质谱检测", "processing_presentation", "通过质谱检测到该肽。", "peptide"),
    ("mhc_presentation_evidence", "HLA/MHC 呈递证据", "processing_presentation", "有 HLA/MHC 呈递证据。", "peptide"),
    ("mhc_binding_experiment", "MHC 结合实验", "processing_presentation", "有 MHC 结合实验。", "peptide"),
    ("mhc_stability_experiment", "MHC 稳定性实验", "processing_presentation", "有 MHC 稳定性实验。", "peptide"),
    ("hla_restriction_known", "HLA 等位基因限制已明确", "processing_presentation", "HLA/MHC 等位基因限制已明确。", "peptide"),
    ("t_cell_response", "T 细胞反应", "immune_function", "文中报告 T 细胞反应。", "peptide"),
    ("immunogenicity", "免疫原性", "immune_function", "文中直接评估免疫原性。", "peptide"),
    ("cytokine_response", "细胞因子反应", "immune_function", "文中报告细胞因子反应。", "peptide"),
    ("cytotoxicity", "细胞毒性", "immune_function", "文中报告细胞毒性。", "peptide"),
    ("functional_experiment", "功能实验", "immune_function", "有功能实验结果。", "peptide"),
    ("tumor_cell_recognition", "肿瘤细胞识别", "immune_function", "T 细胞或受体识别肿瘤细胞。", "peptide"),
    ("clinical_response_related", "临床反应相关", "immune_function", "与临床反应或治疗结果相关。", "peptide"),
    ("explicit_experimental_validation", "明确实验验证", "experimental_structure", "原文明确说明实验验证。", "both"),
    ("tetramer_multimer_staining", "四聚体或多聚体染色", "experimental_structure", "使用四聚体或多聚体染色。", "peptide"),
    ("binding_experiment", "结合实验", "experimental_structure", "进行了结合实验。", "peptide"),
    ("structural_validation", "结构验证", "experimental_structure", "有结构验证或复合物结构。", "peptide"),
    ("independent_replication", "独立重复", "experimental_structure", "有独立实验或重复验证。", "peptide"),
    ("multiple_donors_samples", "多供体或多样本验证", "experimental_structure", "多个供体或样本重复验证。", "peptide"),
    ("paper_table_locator", "正文表格定位", "experimental_structure", "肽或标签可定位到正文表格。", "both"),
    ("supplement_locator", "补充材料定位", "experimental_structure", "肽或标签可定位到补充材料。", "both"),
    ("original_research", "原始研究", "source_research", "论文为原始研究。", "paper"),
    ("review_article", "综述", "source_research", "论文为综述。", "paper"),
    ("preprint", "预印本", "source_research", "论文为预印本。", "paper"),
    ("database_curated", "数据库整理", "source_research", "记录来自数据库整理。", "both"),
    ("public_dataset", "公共数据集", "source_research", "使用或发布公共数据集。", "both"),
    ("open_access", "开放全文", "source_research", "存在可访问的开放全文。", "paper"),
    ("abstract_only", "仅摘要可用", "source_research", "目前只有摘要可用。", "paper"),
    ("fulltext_located", "正文已定位", "evidence_state", "证据可定位到正文。", "both"),
    ("supplement_located", "补充材料已定位", "evidence_state", "证据可定位到补充材料。", "both"),
    ("abstract_located", "摘要已定位", "evidence_state", "证据可定位到摘要。", "both"),
    ("metadata_only", "仅标题或元数据提示", "evidence_state", "标签来自标题或元数据，不能当作正文证据。", "both"),
    ("evidence_pending", "证据待补充", "evidence_state", "标签或证据尚未完成定位。", "both"),
    ("label_conflict", "标签存在冲突", "evidence_state", "不同来源或不同证据对该标签结论冲突。", "both"),
    ("human_confirmed", "人工已确认", "evidence_state", "标签已由人工审核确认。", "both"),
)

# Compatibility names used by the first literature-label implementation.
# New assignments use the controlled vocabulary above; unsupported keyword
# labels remain available only through the legacy table and are not promoted
# to evidence labels.
LEGACY_LABEL_TO_BUILTIN = {
    "open_access": "open_access",
    "explicit_experimental_validation": "explicit_experimental_validation",
    "binding_assay": "binding_experiment",
    "tetramer_staining": "tetramer_multimer_staining",
    "functional_assay": "functional_experiment",
    "structural_validation": "structural_validation",
    "independent_replication": "independent_replication",
    "mutation_derived": "mutation_derived",
    "noncoding_derived": "noncoding_region_encoded",
    "post_translationally_modified": "protein_specific_modification",
    "explicit_tumor_antigen_claim": "tumor_antigen",
    "tumor_restricted_expression": "tumor_restricted_expression",
    "normal_tissue_exclusion": "normal_tissue_low_or_absent",
    "tumor_immunogenicity": "immunogenicity",
    "label_pending": "evidence_pending",
}

# A paper can be revisited for a different collection goal.  Keep the field
# scopes explicit so the model prompt, processing ledger, and GUI status all
# use the same stable profile key.
LITERATURE_DATA_PROFILES = {
    "peptide_observation": {
        "label": "肽观察及相关信息",
        "fields": (
            "peptide", "peptide_sequence", "peptide_length", "peptide_variant",
            "peptide_type", "research_use", "study_purpose", "information_confidence",
            "wild_type_peptide", "source_gene", "source_protein", "source_transcript",
            "genomic_origin", "mutation", "mutation_type", "noncoding_region",
            "post_translational_modification", "mutation_evidence_scope", "mutation_evidence_ids",
            "mutation_locator", "mutation_quote", "mutation_rationale",
            "antigen_class", "antigen_description",
            "antigen_origin", "antigen_evidence_tags", "tumor_type", "sample",
            "provisional_class", "confirmed_class", "classification_status",
            "classification_parent", "classification_basis", "classification_confidence",
            "classification_evidence_ids", "classification_locator",
            "classification_quote", "classification_rationale", "original_origin_text",
            "classification_version", "field_uncertainty",
            "tumor_restricted_expression", "normal_tissue_exclusion",
            "normal_tissue_expression", "tumor_immunogenicity", "mhc_class",
            "mhc_allele", "mhc_restriction_evidence", "presentation_evidence",
            "tcr_alpha_cdr3", "tcr_beta_cdr3", "clone", "donor", "assay",
            "assay_method", "binding_outcome_as_reported", "binding_affinity",
            "binding_measurement", "immunogenicity_result", "functional_result",
            "cytotoxicity_result", "experiment", "study", "evidence_tags",
            "method_metadata", "replication_details", "source_dataset",
            "source_record_reference",
        ),
        "instructions": (
            "以肽为观察对象，提取论文中出现的所有明确肽序列及其相关信息。 "
            "记录肽序列、长度、变体和野生型对应物、来源基因/蛋白/转录本、突变或非编码区来源、"
            "翻译后修饰、抗原类别、肿瘤类型和样本、MHC/HLA及呈递证据、TCR、实验、结合、"
            "免疫原性、功能、细胞毒性和真实性证据。补充肽类型（如突变肽、野生型肽、非编码来源肽、翻译后修饰肽或其他文中明确类型）、研究用途（该肽在本文中用于什么研究）和信息置信度。"
            "置信度只能反映原文支持程度，不要从常识推断。缺失字段留空，不要从常识推断。"
            "即使缺少 TCR 或 MHC，也必须保留有明确肽序列的观察。每个肽观察必须有独立 entity_id，"
            "同一肽在不同实验、克隆、供体、样本或 HLA 背景下应分开。"
            "抗原来源主分类必须从五个子类中选择：point_mutation、frameshift_mutation、"
            "protein_specific_modification、noncoding_region_encoded、canonical_protein_derived；"
            "无法可靠归入时使用 unclassified。"
            "同时保存 provisional_class、classification_status=pending、classification_basis（direct 或 inferred）、"
            "classification_confidence、classification_evidence_ids、classification_locator、classification_quote、"
            "classification_rationale、original_origin_text 和当前分类版本。"
            "每个肽只允许一个 provisional_class；冲突时使用 unclassified 并在 uncertainty 或 conflicts 中说明。"
            "突变来源必须额外记录作用域：mutation_evidence_scope 取 per_peptide（原文把该突变逐条绑定到本肽）、"
            "group_level（一段来源描述整组覆盖多个肽，没有逐条对应）或 unstated（有突变词但未说明对应关系）。"
            "mutation_evidence_ids、mutation_locator、mutation_quote、mutation_rationale 是本条肽专属的突变证据，"
            "不得直接复用 classification_* 字段充当突变对应关系证据。"
            "group_level 或 unstated 时不得把组级突变拆成逐条对应；没有突变来源时这些字段留空。"
        ),
    },
    "tcr_pmhc": {
        "label": "TCR-pMHC 三元组",
        "fields": (
            "tcr_alpha_cdr3", "tcr_beta_cdr3", "peptide", "mhc_allele",
            "binding_outcome_as_reported", "assay", "assay_method", "donor",
            "clone", "experiment", "study",
        ),
        "instructions": "抽取 TCR α/β、CDR3、肽段、MHC/HLA、克隆、供体、实验、检测方法和原文结果方向。",
    },
    "evidence": {
        "label": "实验与真实性证据",
        "fields": (
            "assay", "assay_method", "binding_outcome_as_reported",
            "evidence_tags", "method_metadata", "replication_details",
            "explicit_experimental_validation", "binding_assay", "tetramer_staining",
            "functional_assay", "structural_validation", "independent_replication",
            "paper_table_or_supplement",
        ),
        "instructions": "抽取实验验证、结合实验、四聚体/多聚体染色、功能实验、结构验证、独立重复、表格或补充材料定位，以及实验方法信息。",
    },
    "tumor_antigen": {
        "label": "肿瘤抗原与标签",
        "fields": (
            "antigen_class", "antigen_description", "antigen_origin", "antigen_evidence_tags",
            "mutation_derived", "noncoding_derived", "post_translationally_modified",
            "tumor_restricted_expression", "normal_tissue_exclusion",
            "tumor_immunogenicity",
        ),
        "instructions": "抽取肿瘤抗原类别、抗原来源、突变来源、非编码区来源、翻译后修饰、肿瘤限制性表达、正常组织排除和肿瘤免疫原性。",
    },
}

def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def _backend_log_path() -> Path:
    path = DATA_ROOT / "data" / "logs" / "backend_errors.log"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return path

def _log_swallowed(context: str, exc: BaseException) -> None:
    """Record an intentionally swallowed backend failure for later diagnosis.

    Logging must never itself raise: these call sites are reached precisely
    when the surrounding operation has already failed.
    """
    try:
        detail = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        entry = f"\n[{stamp}] {context}\n{detail}"
        with _backend_log_path().open("a", encoding="utf-8") as handle:
            handle.write(entry)
    except Exception:
        pass

def stable_id(prefix: str, value: str) -> str:
    return f"{prefix}_{hashlib.sha256(value.encode('utf-8')).hexdigest()[:16]}"

def _seed_label_definitions(conn: sqlite3.Connection) -> None:
    """Install the built-in label catalogue without changing user labels."""
    now = utc_now()
    for key, name, group_key, description, scope in BUILTIN_LABEL_DEFINITIONS:
        label_id = stable_id("label", key)
        conn.execute(
            "INSERT OR IGNORE INTO label_definitions(label_id,label_key,label_name,group_key,description,scope,active,version,aliases_json,criteria_json,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (label_id, key, name, group_key, description, scope, 1, 1, "[]", "{}", now, now),
        )
    # The old broad origin labels are retained for audit compatibility but no
    # longer appear as active choices beside the five peptide leaf classes.
    legacy_origin_keys = ("mutation_derived", "noncoding_derived", "post_translationally_modified")
    placeholders = ",".join("?" for _ in legacy_origin_keys)
    conn.execute(
        f"UPDATE label_definitions SET active=0,updated_at=? WHERE label_key IN ({placeholders})",
        (now, *legacy_origin_keys),
    )

def _migrate_legacy_label_assignments(conn: sqlite3.Connection) -> None:
    """Copy legacy paper labels into the versioned assignment layer once."""
    rows = conn.execute(
        "SELECT label_id,candidate_id,label_key,source,evidence_id,rationale,review_status,reviewer,reviewed_at,created_at FROM literature_labels"
    ).fetchall()
    for row in rows:
        canonical_key = canonical_label_key(str(row["label_key"] or ""))
        definition = conn.execute(
            "SELECT label_id,version FROM label_definitions WHERE label_key=?",
            (canonical_key or str(row["label_key"] or ""),),
        ).fetchone()
        if not definition:
            # Legacy/custom labels are preserved as active paper labels so
            # migration does not silently discard user-defined vocabulary.
            key = canonical_key or str(row["label_key"] or "legacy_label").strip() or "legacy_label"
            label_id = stable_id("label", f"legacy|{key}")
            conn.execute(
                "INSERT OR IGNORE INTO label_definitions(label_id,label_key,label_name,group_key,description,scope,active,version,aliases_json,criteria_json,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (label_id, key, str(row["label_key"] or key), "legacy", "从旧论文标签迁移", "paper", 1, 1, "[]", "{}", row["created_at"] or utc_now(), utc_now()),
            )
            definition = conn.execute(
                "SELECT label_id,version FROM label_definitions WHERE label_key=?", (key,)
            ).fetchone()
        existing = conn.execute(
            "SELECT 1 FROM label_assignments WHERE assignment_id=?", (stable_id("labelassign", f"legacy|{row['label_id']}"),)
        ).fetchone()
        if existing:
            continue
        evidence_id = str(row["evidence_id"] or "").strip()
        status = str(row["review_status"] or "suggested")
        evidence_row = conn.execute(
            "SELECT evidence_type,locator,quote FROM evidence_items WHERE evidence_id=?",
            (evidence_id,),
        ).fetchone() if evidence_id else None
        evidence_type = str(evidence_row["evidence_type"] or "") if evidence_row else ""
        locator_status = (
            "supplement" if "supplement" in evidence_type.lower() else
            "abstract" if "abstract" in evidence_type.lower() else
            "fulltext" if evidence_id else "metadata"
        )
        evidence_strength = "medium" if evidence_id else "unknown"
        conn.execute(
            "INSERT INTO label_assignments(assignment_id,subject_type,subject_id,label_id,label_version,source,ai_confidence,evidence_strength,locator_status,evidence_ids_json,locator,quote,rationale,uncertainty,review_status,run_id,reviewer,reviewed_at,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (stable_id("labelassign", f"legacy|{row['label_id']}"), "literature_candidate", str(row["candidate_id"]),
             str(definition["label_id"]), int(definition["version"] or 1), str(row["source"] or "import"),
             "medium", evidence_strength, locator_status, json.dumps([evidence_id] if evidence_id else [], ensure_ascii=False),
             str(evidence_row["locator"] or "") if evidence_row else "",
             str(evidence_row["quote"] or "") if evidence_row else "",
             str(row["rationale"] or ""), "", status, "", str(row["reviewer"] or ""),
             str(row["reviewed_at"] or ""), str(row["created_at"] or utc_now()), utc_now()),
        )
    # Legacy keyword labels are historical evidence only.  Keep their rows
    # and audit trail, but prevent them from appearing as current controlled
    # labels in the new peptide database UI.
    conn.execute("UPDATE label_definitions SET active=0,updated_at=? WHERE group_key='legacy' AND active=1", (utc_now(),))
    conn.execute(
        "UPDATE label_assignments SET review_status='superseded',updated_at=? "
        "WHERE label_id IN (SELECT label_id FROM label_definitions WHERE group_key='legacy') "
        "AND review_status IN ('suggested','confirmed','confirmed_metadata')",
        (utc_now(),),
    )
    # Older builds could already have stored an origin alias directly in the
    # versioned assignment table. Keep those rows for audit, but remove them
    # from the current vocabulary after the canonical assignment is created.
    legacy_keys = tuple(PEPTIDE_CLASSIFICATION_LEGACY_ALIASES)
    placeholders = ",".join("?" for _ in legacy_keys)
    conn.execute(
        f"UPDATE label_assignments SET review_status='superseded',updated_at=? "
        f"WHERE label_id IN (SELECT label_id FROM label_definitions WHERE label_key IN ({placeholders})) "
        "AND review_status IN ('suggested','confirmed','confirmed_metadata')",
        (utc_now(), *legacy_keys),
    )

def _initialize_database_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    # See connect(): enforcement is opt-in because legacy soft references have
    # no parent row.  Apply the same policy to the schema-init connection.
    if str(os.getenv("TCR_PMHC_ENFORCE_FOREIGN_KEYS", "0")).strip().lower() in {"1", "true", "yes", "on"}:
        conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS source_files (
            file_id TEXT PRIMARY KEY, source_database TEXT, release TEXT,
            path TEXT UNIQUE, url TEXT, sha256 TEXT, imported_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS studies (
            study_id TEXT PRIMARY KEY, pmid TEXT, doi TEXT, title TEXT,
            journal TEXT, year TEXT, source_url TEXT, status TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS literature_searches (
            search_id TEXT PRIMARY KEY, query TEXT NOT NULL, sources_json TEXT NOT NULL,
            last_run_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS literature_search_progress (
            search_id TEXT PRIMARY KEY,
            pubmed_offset INTEGER NOT NULL DEFAULT 0,
            europepmc_page INTEGER NOT NULL DEFAULT 1,
            crossref_cursor TEXT NOT NULL DEFAULT '*',
            openalex_page INTEGER NOT NULL DEFAULT 1,
            pubmed_exhausted INTEGER NOT NULL DEFAULT 0,
            europepmc_exhausted INTEGER NOT NULL DEFAULT 0,
            crossref_exhausted INTEGER NOT NULL DEFAULT 0,
            openalex_exhausted INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL,
            FOREIGN KEY(search_id) REFERENCES literature_searches(search_id)
        );
        CREATE TABLE IF NOT EXISTS literature_candidates (
            candidate_id TEXT PRIMARY KEY, search_id TEXT NOT NULL, source TEXT NOT NULL,
            external_id TEXT NOT NULL, pmid TEXT, doi TEXT, title TEXT, journal TEXT,
            year TEXT, authors TEXT, abstract_url TEXT, fulltext_url TEXT,
            open_access INTEGER NOT NULL DEFAULT 0, metadata_json TEXT NOT NULL DEFAULT '{}',
            canonical_id TEXT, abstract_text TEXT, fulltext_status TEXT NOT NULL DEFAULT 'unknown',
            extraction_status TEXT NOT NULL DEFAULT 'pending', label_status TEXT NOT NULL DEFAULT 'pending',
            selected_for_review INTEGER NOT NULL DEFAULT 0, last_error TEXT,
            first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'discovered',
            UNIQUE(source, external_id), FOREIGN KEY(search_id) REFERENCES literature_searches(search_id)
        );
        CREATE INDEX IF NOT EXISTS idx_literature_candidates_search ON literature_candidates(search_id);
        CREATE INDEX IF NOT EXISTS idx_literature_candidates_status ON literature_candidates(status);
        CREATE TABLE IF NOT EXISTS literature_download_attempts (
            attempt_id TEXT PRIMARY KEY,
            candidate_id TEXT NOT NULL,
            url TEXT NOT NULL,
            attempt_no INTEGER NOT NULL,
            status TEXT NOT NULL,
            http_status INTEGER,
            content_type TEXT,
            error TEXT,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            selected INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY(candidate_id) REFERENCES literature_candidates(candidate_id)
        );
        CREATE INDEX IF NOT EXISTS idx_literature_download_attempts_candidate
            ON literature_download_attempts(candidate_id, started_at);
        CREATE TABLE IF NOT EXISTS literature_processing_state (
            processing_id TEXT PRIMARY KEY, candidate_id TEXT NOT NULL,
            data_profile TEXT NOT NULL, search_id TEXT, status TEXT NOT NULL DEFAULT 'pending',
            last_run_id TEXT, attempt_count INTEGER NOT NULL DEFAULT 0,
            proposal_count INTEGER NOT NULL DEFAULT 0, candidate_observation_ids TEXT NOT NULL DEFAULT '[]',
            last_error TEXT, started_at TEXT, finished_at TEXT, updated_at TEXT NOT NULL,
            UNIQUE(candidate_id, data_profile),
            FOREIGN KEY(candidate_id) REFERENCES literature_candidates(candidate_id)
        );
        CREATE INDEX IF NOT EXISTS idx_literature_processing_profile ON literature_processing_state(data_profile, status);
        CREATE TABLE IF NOT EXISTS literature_field_status (
            status_id TEXT PRIMARY KEY, candidate_id TEXT NOT NULL,
            data_profile TEXT NOT NULL, field_name TEXT NOT NULL,
            status TEXT NOT NULL, value_json TEXT NOT NULL DEFAULT '',
            evidence_ids TEXT NOT NULL DEFAULT '[]', locator TEXT NOT NULL DEFAULT '',
            rationale TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL,
            UNIQUE(candidate_id, data_profile, field_name),
            FOREIGN KEY(candidate_id) REFERENCES literature_candidates(candidate_id)
        );
        CREATE INDEX IF NOT EXISTS idx_literature_field_status_candidate
            ON literature_field_status(candidate_id, data_profile, status);
        CREATE TABLE IF NOT EXISTS literature_search_hits (
            search_id TEXT NOT NULL, candidate_id TEXT NOT NULL, source TEXT NOT NULL,
            external_id TEXT NOT NULL, seen_at TEXT NOT NULL, metadata_json TEXT NOT NULL DEFAULT '{}',
            PRIMARY KEY(search_id, candidate_id, source, external_id),
            FOREIGN KEY(search_id) REFERENCES literature_searches(search_id),
            FOREIGN KEY(candidate_id) REFERENCES literature_candidates(candidate_id)
        );
        CREATE INDEX IF NOT EXISTS idx_literature_search_hits_candidate ON literature_search_hits(candidate_id);
        CREATE TABLE IF NOT EXISTS literature_labels (
            label_id TEXT PRIMARY KEY, candidate_id TEXT NOT NULL, namespace TEXT NOT NULL,
            label_key TEXT NOT NULL, label_value TEXT NOT NULL, source TEXT NOT NULL,
            evidence_id TEXT, rationale TEXT, review_status TEXT NOT NULL DEFAULT 'suggested',
            reviewer TEXT, reviewed_at TEXT, created_at TEXT NOT NULL,
            UNIQUE(candidate_id, namespace, label_key), FOREIGN KEY(candidate_id) REFERENCES literature_candidates(candidate_id)
        );
        CREATE INDEX IF NOT EXISTS idx_literature_labels_candidate ON literature_labels(candidate_id);
        CREATE INDEX IF NOT EXISTS idx_literature_labels_key ON literature_labels(namespace, label_key, review_status);
        CREATE TABLE IF NOT EXISTS label_definitions (
            label_id TEXT PRIMARY KEY, label_key TEXT NOT NULL UNIQUE,
            label_name TEXT NOT NULL, group_key TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '', scope TEXT NOT NULL DEFAULT 'peptide',
            active INTEGER NOT NULL DEFAULT 1, version INTEGER NOT NULL DEFAULT 1,
            aliases_json TEXT NOT NULL DEFAULT '[]', criteria_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_label_definitions_group ON label_definitions(group_key, active);
        CREATE TABLE IF NOT EXISTS label_assignments (
            assignment_id TEXT PRIMARY KEY, subject_type TEXT NOT NULL,
            subject_id TEXT NOT NULL, label_id TEXT NOT NULL, label_version INTEGER NOT NULL DEFAULT 1,
            source TEXT NOT NULL DEFAULT 'ai', ai_confidence TEXT NOT NULL DEFAULT 'weak',
            evidence_strength TEXT NOT NULL DEFAULT 'unknown', locator_status TEXT NOT NULL DEFAULT 'missing',
            evidence_ids_json TEXT NOT NULL DEFAULT '[]', locator TEXT NOT NULL DEFAULT '',
            quote TEXT NOT NULL DEFAULT '', rationale TEXT NOT NULL DEFAULT '', uncertainty TEXT NOT NULL DEFAULT '',
            review_status TEXT NOT NULL DEFAULT 'suggested', run_id TEXT, reviewer TEXT,
            reviewed_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            FOREIGN KEY(label_id) REFERENCES label_definitions(label_id)
        );
        CREATE INDEX IF NOT EXISTS idx_label_assignments_subject ON label_assignments(subject_type, subject_id, review_status);
        CREATE INDEX IF NOT EXISTS idx_label_assignments_label ON label_assignments(label_id, ai_confidence, evidence_strength, locator_status);
        CREATE TABLE IF NOT EXISTS label_proposals (
            proposal_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, subject_type TEXT NOT NULL,
            subject_id TEXT NOT NULL, proposed_key TEXT NOT NULL, proposed_name TEXT NOT NULL,
            group_key TEXT NOT NULL DEFAULT 'custom', scope TEXT NOT NULL DEFAULT 'both',
            description TEXT NOT NULL DEFAULT '', aliases_json TEXT NOT NULL DEFAULT '[]',
            criteria_json TEXT NOT NULL DEFAULT '{}', evidence_ids_json TEXT NOT NULL DEFAULT '[]',
            locator_status TEXT NOT NULL DEFAULT 'missing', locator TEXT NOT NULL DEFAULT '',
            quote TEXT NOT NULL DEFAULT '', rationale TEXT NOT NULL DEFAULT '',
            uncertainty TEXT NOT NULL DEFAULT '', ai_confidence TEXT NOT NULL DEFAULT 'weak',
            evidence_strength TEXT NOT NULL DEFAULT 'unknown', relation_json TEXT NOT NULL DEFAULT '{}',
            review_status TEXT NOT NULL DEFAULT 'suggested', reviewer TEXT NOT NULL DEFAULT '',
            reviewed_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_label_proposals_subject ON label_proposals(subject_type, subject_id, review_status);
        CREATE INDEX IF NOT EXISTS idx_label_proposals_status ON label_proposals(review_status, created_at);
        CREATE TABLE IF NOT EXISTS observations (
            observation_id TEXT PRIMARY KEY, source_database TEXT NOT NULL,
            source_table_or_view TEXT, source_record_id TEXT, pair_key TEXT,
            source_file_id TEXT, source_sha256 TEXT, source_release TEXT,
            source_row_number INTEGER,
            provisional_class TEXT, confirmed_class TEXT, classification_status TEXT,
            classification_basis TEXT, classification_confidence TEXT,
            classification_evidence_ids TEXT NOT NULL DEFAULT '[]', classification_locator TEXT,
            classification_quote TEXT, classification_rationale TEXT, original_origin_text TEXT,
            classification_version TEXT,
            mutation_evidence_scope TEXT, mutation_evidence_ids TEXT NOT NULL DEFAULT '[]',
            mutation_locator TEXT, mutation_quote TEXT, mutation_rationale TEXT,
            payload_json TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1,
            published_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS peptide_entities (
            peptide_id TEXT PRIMARY KEY,
            sequence_normalized TEXT NOT NULL UNIQUE,
            sequence_display TEXT NOT NULL,
            peptide_length INTEGER,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS peptide_observation_entities (
            observation_key TEXT PRIMARY KEY,
            peptide_id TEXT NOT NULL,
            study_id TEXT,
            data_profile TEXT NOT NULL,
            candidate_id TEXT,
            formal_observation_id TEXT,
            source_reference TEXT,
            run_id TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY(peptide_id) REFERENCES peptide_entities(peptide_id)
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_peptide_observation_candidate
            ON peptide_observation_entities(candidate_id) WHERE candidate_id IS NOT NULL;
        CREATE INDEX IF NOT EXISTS idx_peptide_observation_peptide
            ON peptide_observation_entities(peptide_id);
        CREATE TABLE IF NOT EXISTS peptide_observation_links (
            link_id TEXT PRIMARY KEY,
            observation_key TEXT NOT NULL,
            candidate_id TEXT,
            formal_observation_id TEXT,
            run_id TEXT,
            relation_type TEXT NOT NULL DEFAULT 'source_observation',
            source_reference TEXT,
            created_at TEXT NOT NULL,
            UNIQUE(observation_key, candidate_id, formal_observation_id, run_id),
            FOREIGN KEY(observation_key) REFERENCES peptide_observation_entities(observation_key)
        );
        CREATE INDEX IF NOT EXISTS idx_peptide_observation_links_candidate
            ON peptide_observation_links(candidate_id);
        CREATE TABLE IF NOT EXISTS pair_groups (
            pair_key TEXT PRIMARY KEY, group_id TEXT NOT NULL,
            status TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS evidence_items (
            evidence_id TEXT PRIMARY KEY, study_id TEXT, evidence_type TEXT,
            source_path TEXT, source_url TEXT, locator TEXT, quote TEXT,
            content_hash TEXT, retrieved_at TEXT NOT NULL, agent_run_id TEXT,
            evidence_tags TEXT NOT NULL DEFAULT '[]',
            FOREIGN KEY(study_id) REFERENCES studies(study_id)
        );
        CREATE TABLE IF NOT EXISTS agent_runs (
            run_id TEXT PRIMARY KEY, task_type TEXT NOT NULL, mode TEXT NOT NULL,
            provider TEXT NOT NULL, model TEXT, prompt_version TEXT,
            input_scope TEXT, status TEXT NOT NULL, output_json TEXT,
            error TEXT, started_at TEXT NOT NULL, finished_at TEXT
        );
        CREATE TABLE IF NOT EXISTS model_usage (
            usage_id TEXT PRIMARY KEY, run_id TEXT NOT NULL,
            conversation_id TEXT NOT NULL DEFAULT '', provider TEXT NOT NULL DEFAULT '',
            model TEXT NOT NULL DEFAULT '', route TEXT NOT NULL DEFAULT 'manual',
            input_tokens INTEGER NOT NULL DEFAULT 0, output_tokens INTEGER NOT NULL DEFAULT 0,
            total_tokens INTEGER NOT NULL DEFAULT 0, cached_tokens INTEGER NOT NULL DEFAULT 0,
            estimated_cost REAL NOT NULL DEFAULT 0, currency TEXT NOT NULL DEFAULT 'CNY',
            tokens_estimated INTEGER NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            metadata_json TEXT NOT NULL DEFAULT '{}'
        );
        CREATE INDEX IF NOT EXISTS idx_model_usage_run ON model_usage(run_id, created_at);
        CREATE TABLE IF NOT EXISTS agent_runtime_events (
            event_id TEXT PRIMARY KEY, run_id TEXT NOT NULL,
            sequence_no INTEGER NOT NULL, event_type TEXT NOT NULL,
            stage TEXT NOT NULL DEFAULT '', title TEXT NOT NULL DEFAULT '',
            detail TEXT NOT NULL DEFAULT '', payload_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            FOREIGN KEY(run_id) REFERENCES agent_runs(run_id),
            UNIQUE(run_id, sequence_no)
        );
        CREATE INDEX IF NOT EXISTS idx_agent_runtime_events_run
            ON agent_runtime_events(run_id, sequence_no);
        CREATE TABLE IF NOT EXISTS agent_plans (
            plan_id TEXT PRIMARY KEY, plan_run_id TEXT NOT NULL UNIQUE,
            instruction TEXT NOT NULL, route_json TEXT NOT NULL,
            plan_json TEXT NOT NULL, original_text TEXT NOT NULL,
            edited_text TEXT, status TEXT NOT NULL DEFAULT 'draft',
            execution_run_id TEXT, error TEXT,
            pause_requested INTEGER NOT NULL DEFAULT 0,
            cancel_requested INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            FOREIGN KEY(plan_run_id) REFERENCES agent_runs(run_id)
        );
        CREATE INDEX IF NOT EXISTS idx_agent_plans_status ON agent_plans(status);
        CREATE TABLE IF NOT EXISTS agent_plan_steps (
            step_id TEXT PRIMARY KEY, plan_id TEXT NOT NULL,
            step_index INTEGER NOT NULL, step_key TEXT NOT NULL,
            title TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '',
            action TEXT NOT NULL DEFAULT '', arguments_json TEXT NOT NULL DEFAULT '{}',
            depends_on_json TEXT NOT NULL DEFAULT '[]',
            inputs_json TEXT NOT NULL DEFAULT '[]', outputs_json TEXT NOT NULL DEFAULT '[]',
            requires_review INTEGER NOT NULL DEFAULT 1,
            status TEXT NOT NULL DEFAULT 'pending',
            input_json TEXT, output_json TEXT, error TEXT, run_id TEXT,
            started_at TEXT, finished_at TEXT, updated_at TEXT NOT NULL,
            UNIQUE(plan_id, step_index),
            FOREIGN KEY(plan_id) REFERENCES agent_plans(plan_id)
        );
        CREATE INDEX IF NOT EXISTS idx_agent_plan_steps_plan ON agent_plan_steps(plan_id, step_index);
        CREATE TABLE IF NOT EXISTS agent_tasks (
            task_id TEXT PRIMARY KEY, task_type TEXT NOT NULL, mode TEXT NOT NULL,
            provider TEXT NOT NULL, model TEXT, input_json TEXT NOT NULL,
            status TEXT NOT NULL, run_id TEXT, error TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS agent_conversations (
            conversation_id TEXT PRIMARY KEY, title TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            session_context_json TEXT NOT NULL DEFAULT '{}',
            active_run_id TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS agent_messages (
            message_id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL,
            role TEXT NOT NULL, content TEXT NOT NULL, run_id TEXT,
            status TEXT NOT NULL DEFAULT 'completed',
            execution_trace_json TEXT NOT NULL DEFAULT '[]',
            metadata_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL,
            FOREIGN KEY(conversation_id) REFERENCES agent_conversations(conversation_id)
        );
        CREATE INDEX IF NOT EXISTS idx_agent_messages_conversation
            ON agent_messages(conversation_id, created_at);
        CREATE INDEX IF NOT EXISTS idx_agent_conversations_updated
            ON agent_conversations(updated_at);
        CREATE TABLE IF NOT EXISTS field_proposals (
            proposal_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, entity_type TEXT,
            entity_id TEXT NOT NULL, field_name TEXT NOT NULL, original_value TEXT,
            proposed_value TEXT, evidence_ids TEXT, rationale TEXT,
            uncertainty TEXT, locator TEXT, status TEXT NOT NULL, created_at TEXT NOT NULL,
            FOREIGN KEY(run_id) REFERENCES agent_runs(run_id)
        );
        CREATE TABLE IF NOT EXISTS candidate_observations (
            candidate_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, study_id TEXT,
            data_profile TEXT NOT NULL DEFAULT 'tcr_pmhc',
            extraction_status TEXT NOT NULL DEFAULT 'completed',
            source_type TEXT NOT NULL DEFAULT 'literature', source_database TEXT,
            journal TEXT, source_reference TEXT, pair_key TEXT,
            provisional_class TEXT, confirmed_class TEXT, classification_status TEXT NOT NULL DEFAULT 'unresolved',
            classification_basis TEXT, classification_confidence TEXT,
            classification_evidence_ids TEXT NOT NULL DEFAULT '[]', classification_locator TEXT,
            classification_quote TEXT, classification_rationale TEXT, original_origin_text TEXT,
            classification_version TEXT NOT NULL DEFAULT 'v1',
            mutation_evidence_scope TEXT, mutation_evidence_ids TEXT NOT NULL DEFAULT '[]',
            mutation_locator TEXT, mutation_quote TEXT, mutation_rationale TEXT,
            payload_json TEXT NOT NULL, evidence_ids TEXT NOT NULL DEFAULT '[]',
            review_status TEXT NOT NULL DEFAULT 'pending', reviewer TEXT,
            review_notes TEXT, reviewed_at TEXT, created_at TEXT NOT NULL,
            record_status TEXT NOT NULL DEFAULT 'active',
            FOREIGN KEY(run_id) REFERENCES agent_runs(run_id)
        );
        CREATE INDEX IF NOT EXISTS idx_candidate_observations_status ON candidate_observations(review_status);
        CREATE INDEX IF NOT EXISTS idx_candidate_observations_pair ON candidate_observations(pair_key);
        CREATE TABLE IF NOT EXISTS literature_extraction_attempts (
            attempt_id TEXT PRIMARY KEY, candidate_id TEXT NOT NULL, study_id TEXT,
            run_id TEXT, status TEXT NOT NULL,
            observation_count INTEGER NOT NULL DEFAULT 0,
            model TEXT, prompt_version TEXT, created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_extraction_attempts_candidate ON literature_extraction_attempts(candidate_id);
        CREATE INDEX IF NOT EXISTS idx_extraction_attempts_status ON literature_extraction_attempts(status);
        CREATE TABLE IF NOT EXISTS score_components (
            entity_id TEXT PRIMARY KEY, run_id TEXT, mode TEXT NOT NULL,
            subject_type TEXT NOT NULL DEFAULT 'observation', observation_id TEXT,
            peptide_id TEXT, total_score INTEGER, truth_score REAL,
            truth_score_status TEXT NOT NULL DEFAULT 'candidate',
            source_traceability INTEGER, identity_completeness INTEGER,
            association_certainty INTEGER, result_fidelity INTEGER,
            method_metadata_completeness INTEGER, independent_verification INTEGER,
            rationale TEXT, evidence_ids TEXT NOT NULL DEFAULT '[]', review_status TEXT NOT NULL, reviewer TEXT,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS audit_log (
            audit_id TEXT PRIMARY KEY, entity_type TEXT NOT NULL, entity_id TEXT NOT NULL,
            field_name TEXT, old_value TEXT, new_value TEXT, reason TEXT,
            evidence_ids TEXT, run_id TEXT, actor TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS review_actions (
            action_type TEXT NOT NULL, group_id TEXT NOT NULL, status TEXT NOT NULL,
            reviewer TEXT, notes TEXT, updated_at TEXT NOT NULL,
            PRIMARY KEY(action_type, group_id)
        );
        CREATE TABLE IF NOT EXISTS import_batches (
            batch_id TEXT PRIMARY KEY, source_database TEXT NOT NULL, release TEXT,
            path TEXT NOT NULL, sha256 TEXT NOT NULL, row_count INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL, header_json TEXT, mapping_json TEXT, error TEXT, created_at TEXT NOT NULL,
            finished_at TEXT, source_type TEXT NOT NULL DEFAULT 'database', journal TEXT,
            default_evidence_tags TEXT NOT NULL DEFAULT '[]',
            default_antigen_evidence_tags TEXT NOT NULL DEFAULT '[]'
        );
        CREATE TABLE IF NOT EXISTS imported_records (
            record_id TEXT PRIMARY KEY, batch_id TEXT NOT NULL, row_number INTEGER NOT NULL,
            source_record_id TEXT, pair_key TEXT, raw_json TEXT NOT NULL,
            normalized_json TEXT NOT NULL, review_status TEXT NOT NULL DEFAULT 'pending',
            reviewer TEXT, review_notes TEXT, reviewed_at TEXT, created_at TEXT NOT NULL,
            source_database TEXT, source_type TEXT NOT NULL DEFAULT 'database', journal TEXT,
            evidence_tags TEXT NOT NULL DEFAULT '[]', validation_flags TEXT NOT NULL DEFAULT '[]',
            FOREIGN KEY(batch_id) REFERENCES import_batches(batch_id)
        );
        CREATE INDEX IF NOT EXISTS idx_imported_records_batch ON imported_records(batch_id);
        CREATE INDEX IF NOT EXISTS idx_imported_records_pair ON imported_records(pair_key);
        CREATE TABLE IF NOT EXISTS mapping_templates (
            template_id TEXT PRIMARY KEY, name TEXT UNIQUE NOT NULL,
            mapping_json TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """
    )
    _ensure_column(conn, "import_batches", "mapping_json", "TEXT")
    _ensure_column(conn, "imported_records", "review_status", "TEXT NOT NULL DEFAULT 'pending'")
    _ensure_column(conn, "imported_records", "reviewer", "TEXT")
    _ensure_column(conn, "imported_records", "review_notes", "TEXT")
    _ensure_column(conn, "imported_records", "reviewed_at", "TEXT")
    _ensure_column(conn, "imported_records", "source_database", "TEXT")
    _ensure_column(conn, "import_batches", "source_type", "TEXT NOT NULL DEFAULT 'database'")
    _ensure_column(conn, "import_batches", "journal", "TEXT")
    _ensure_column(conn, "import_batches", "default_evidence_tags", "TEXT NOT NULL DEFAULT '[]'")
    _ensure_column(conn, "import_batches", "default_antigen_evidence_tags", "TEXT NOT NULL DEFAULT '[]'")
    _ensure_column(conn, "imported_records", "source_type", "TEXT NOT NULL DEFAULT 'database'")
    _ensure_column(conn, "imported_records", "journal", "TEXT")
    _ensure_column(conn, "imported_records", "evidence_tags", "TEXT NOT NULL DEFAULT '[]'")
    _ensure_column(conn, "imported_records", "validation_flags", "TEXT NOT NULL DEFAULT '[]'")
    _ensure_column(conn, "evidence_items", "evidence_tags", "TEXT NOT NULL DEFAULT '[]'")
    _ensure_column(conn, "field_proposals", "locator", "TEXT")
    _ensure_column(conn, "observations", "source_file_id", "TEXT")
    _ensure_column(conn, "observations", "source_sha256", "TEXT")
    _ensure_column(conn, "observations", "source_release", "TEXT")
    _ensure_column(conn, "observations", "source_row_number", "INTEGER")
    _ensure_column(conn, "observations", "provisional_class", "TEXT")
    _ensure_column(conn, "observations", "confirmed_class", "TEXT")
    _ensure_column(conn, "observations", "classification_status", "TEXT")
    _ensure_column(conn, "observations", "classification_basis", "TEXT")
    _ensure_column(conn, "observations", "classification_confidence", "TEXT")
    _ensure_column(conn, "observations", "classification_evidence_ids", "TEXT NOT NULL DEFAULT '[]'")
    _ensure_column(conn, "observations", "classification_locator", "TEXT")
    _ensure_column(conn, "observations", "classification_quote", "TEXT")
    _ensure_column(conn, "observations", "classification_rationale", "TEXT")
    _ensure_column(conn, "observations", "original_origin_text", "TEXT")
    _ensure_column(conn, "observations", "classification_version", "TEXT")
    _ensure_column(conn, "observations", "mutation_evidence_scope", "TEXT")
    _ensure_column(conn, "observations", "mutation_evidence_ids", "TEXT NOT NULL DEFAULT '[]'")
    _ensure_column(conn, "observations", "mutation_locator", "TEXT")
    _ensure_column(conn, "observations", "mutation_quote", "TEXT")
    _ensure_column(conn, "observations", "mutation_rationale", "TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_observations_source_file ON observations(source_file_id)")
    _ensure_column(conn, "score_components", "evidence_ids", "TEXT NOT NULL DEFAULT '[]'")
    _ensure_column(conn, "score_components", "subject_type", "TEXT NOT NULL DEFAULT 'observation'")
    _ensure_column(conn, "score_components", "observation_id", "TEXT")
    _ensure_column(conn, "score_components", "peptide_id", "TEXT")
    _ensure_column(conn, "score_components", "total_score", "INTEGER")
    _ensure_column(conn, "score_components", "truth_score", "REAL")
    _ensure_column(conn, "score_components", "truth_score_status", "TEXT NOT NULL DEFAULT 'candidate'")
    _ensure_column(conn, "literature_candidates", "canonical_id", "TEXT")
    _ensure_column(conn, "literature_candidates", "abstract_text", "TEXT")
    _ensure_column(conn, "literature_candidates", "fulltext_status", "TEXT NOT NULL DEFAULT 'unknown'")
    _ensure_column(conn, "literature_candidates", "extraction_status", "TEXT NOT NULL DEFAULT 'pending'")
    _ensure_column(conn, "literature_candidates", "label_status", "TEXT NOT NULL DEFAULT 'pending'")
    _ensure_column(conn, "literature_candidates", "selected_for_review", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column(conn, "literature_candidates", "last_error", "TEXT")
    _ensure_column(conn, "literature_candidates", "download_status", "TEXT NOT NULL DEFAULT 'not_requested'")
    _ensure_column(conn, "literature_candidates", "downloaded_path", "TEXT")
    _ensure_column(conn, "literature_candidates", "downloaded_sha256", "TEXT")
    _ensure_column(conn, "literature_candidates", "downloaded_bytes", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column(conn, "literature_candidates", "downloaded_at", "TEXT")
    _ensure_column(conn, "literature_candidates", "evidence_coverage_status", "TEXT NOT NULL DEFAULT 'unknown'")
    _ensure_column(conn, "literature_candidates", "evidence_coverage_count", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column(conn, "literature_candidates", "evidence_coverage_total", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column(conn, "literature_candidates", "evidence_coverage_json", "TEXT NOT NULL DEFAULT '{}'")
    _ensure_column(conn, "agent_runs", "data_profile", "TEXT")
    _ensure_column(conn, "agent_runs", "conversation_id", "TEXT")
    _ensure_column(conn, "agent_runs", "skill_id", "TEXT")
    _ensure_column(conn, "agent_runs", "parent_run_id", "TEXT")
    _ensure_column(conn, "agent_runs", "phase", "TEXT")
    _ensure_column(conn, "agent_runs", "tool_round", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column(conn, "agent_runs", "requires_approval", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column(conn, "agent_runs", "study_id", "TEXT")
    # Historically the batch passed study_id as input_scope.  Give it an
    # explicit column so a zero-observation run can always be tied to a paper.
    conn.execute(
        "UPDATE agent_runs SET study_id=input_scope "
        "WHERE (study_id IS NULL OR study_id='') "
        "AND (input_scope LIKE 'ARCHIVE:%' OR input_scope LIKE 'PMID:%' OR input_scope LIKE 'DOI:%')"
    )
    _ensure_column(conn, "candidate_observations", "data_profile", "TEXT NOT NULL DEFAULT 'tcr_pmhc'")
    _ensure_column(conn, "candidate_observations", "extraction_status", "TEXT NOT NULL DEFAULT 'completed'")
    _ensure_column(conn, "candidate_observations", "provisional_class", "TEXT")
    _ensure_column(conn, "candidate_observations", "confirmed_class", "TEXT")
    _ensure_column(conn, "candidate_observations", "classification_status", "TEXT NOT NULL DEFAULT 'unresolved'")
    _ensure_column(conn, "candidate_observations", "classification_basis", "TEXT")
    _ensure_column(conn, "candidate_observations", "classification_confidence", "TEXT")
    _ensure_column(conn, "candidate_observations", "classification_evidence_ids", "TEXT NOT NULL DEFAULT '[]'")
    _ensure_column(conn, "candidate_observations", "classification_locator", "TEXT")
    _ensure_column(conn, "candidate_observations", "classification_quote", "TEXT")
    _ensure_column(conn, "candidate_observations", "classification_rationale", "TEXT")
    _ensure_column(conn, "candidate_observations", "original_origin_text", "TEXT")
    _ensure_column(conn, "candidate_observations", "classification_version", "TEXT NOT NULL DEFAULT 'v1'")
    _ensure_column(conn, "candidate_observations", "mutation_evidence_scope", "TEXT")
    _ensure_column(conn, "candidate_observations", "mutation_evidence_ids", "TEXT NOT NULL DEFAULT '[]'")
    _ensure_column(conn, "candidate_observations", "mutation_locator", "TEXT")
    _ensure_column(conn, "candidate_observations", "mutation_quote", "TEXT")
    _ensure_column(conn, "candidate_observations", "mutation_rationale", "TEXT")
    _ensure_column(conn, "candidate_observations", "record_status", "TEXT NOT NULL DEFAULT 'active'")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_candidate_observations_record ON candidate_observations(record_status, study_id)"
    )
    conn.execute(
        "UPDATE candidate_observations SET extraction_status=CASE "
        "WHEN COALESCE(json_extract(payload_json,'$.peptide_sequence'),json_extract(payload_json,'$.peptide'),'')='' "
        "THEN 'incomplete' ELSE 'completed' END "
        "WHERE data_profile='peptide_observation'"
    )
    _ensure_column(conn, "label_assignments", "locator", "TEXT NOT NULL DEFAULT ''")
    _ensure_column(conn, "label_assignments", "quote", "TEXT NOT NULL DEFAULT ''")
    _ensure_column(conn, "label_assignments", "uncertainty", "TEXT NOT NULL DEFAULT ''")
    _ensure_column(conn, "agent_plans", "pause_requested", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column(conn, "agent_plans", "cancel_requested", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column(conn, "agent_plan_steps", "action", "TEXT NOT NULL DEFAULT ''")
    _ensure_column(conn, "agent_plan_steps", "arguments_json", "TEXT NOT NULL DEFAULT '{}'")
    _ensure_column(conn, "agent_plan_steps", "depends_on_json", "TEXT NOT NULL DEFAULT '[]'")
    _ensure_column(conn, "agent_tasks", "conversation_id", "TEXT")
    _ensure_column(conn, "agent_tasks", "skill_id", "TEXT")
    _ensure_column(conn, "agent_tasks", "parent_run_id", "TEXT")
    _ensure_column(conn, "agent_tasks", "requires_approval", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column(conn, "agent_tasks", "started_at", "TEXT")
    _ensure_column(conn, "agent_tasks", "finished_at", "TEXT")
    _ensure_column(conn, "agent_tasks", "attempt_count", "INTEGER NOT NULL DEFAULT 0")
    # Queue progress is kept on the task row so it remains visible after the
    # worker thread or the desktop process has gone away.  The JSON payload is
    # intentionally compact: it contains the latest auditable event, not a
    # model's hidden chain of thought.
    _ensure_column(conn, "agent_tasks", "progress_json", "TEXT NOT NULL DEFAULT '{}'")
    _ensure_column(conn, "agent_tasks", "current_stage", "TEXT NOT NULL DEFAULT ''")
    _ensure_column(conn, "agent_tasks", "progress_current", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column(conn, "agent_tasks", "progress_total", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column(conn, "agent_tasks", "heartbeat_at", "TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_literature_candidates_canonical ON literature_candidates(canonical_id)")
    _backfill_literature_processing_state(conn)
    _backfill_completed_literature_candidates(conn)
    _seed_label_definitions(conn)
    _migrate_legacy_label_assignments(conn)
    _backfill_peptide_entities(conn)
    _backfill_invalid_peptide_candidates(conn)
    _backfill_score_totals(conn)
    conn.commit()
    sync_source_inventory(conn)
    return conn

def _recover_stale_agent_runs(conn: sqlite3.Connection, stale_hours: int = 6) -> int:
    """Close runs left in ``running`` after the application was interrupted.

    Agent runs have no live process handle in SQLite.  A run older than the
    startup recovery window with no recent runtime event cannot be the worker
    that just opened this process, so leaving it running would make the next
    retry look like an active duplicate forever.
    """
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=max(1, int(stale_hours)))).isoformat(timespec="seconds")
    now = utc_now()
    # Direct Agent actions (for example single-paper extraction from the
    # paper page) legitimately create an ``agent_runs`` row without creating
    # an ``agent_tasks`` row.  After a crash or force-close, however, that row
    # can remain ``running`` forever and block the next extraction.  At
    # initialization time there is no live worker from this process yet, so
    # release such orphaned runs immediately.  Evidence and output_json are
    # intentionally left untouched for resume/review.
    # A conversation-backed Agent run is resumable work, not a disposable
    # orphan. Preserve it as paused so the UI can restore the live assistant
    # item and continue from its saved transcript after a restart.
    conversation_orphan_cursor = conn.execute(
        """UPDATE agent_runs
           SET status='paused', error=?, finished_at=?
         WHERE status='running' AND conversation_id IS NOT NULL
           AND conversation_id <> ''
           AND NOT EXISTS (
                 SELECT 1 FROM agent_tasks t WHERE t.run_id=agent_runs.run_id
           )""",
        ("程序上次中断；会话已暂停，可从最近保存的 Agent 检查点继续。", now),
    )
    conn.execute(
        """UPDATE agent_conversations SET status='paused', updated_at=?
           WHERE active_run_id IS NOT NULL AND active_run_id <> ''
             AND EXISTS (SELECT 1 FROM agent_runs r
                         WHERE r.run_id=agent_conversations.active_run_id
                           AND r.status='paused')""",
        (now,),
    )
    orphan_cursor = conn.execute(
        """UPDATE agent_runs
           SET status='failed', error=?, finished_at=?
         WHERE status='running'
           AND NOT EXISTS (
                 SELECT 1 FROM agent_tasks t WHERE t.run_id=agent_runs.run_id
           )
           AND NOT (conversation_id IS NOT NULL AND conversation_id <> '')""",
        ("未找到对应任务队列记录；程序启动时已释放孤立运行，可从已保存证据继续。", now),
    )
    cursor = conn.execute(
        """UPDATE agent_runs
           SET status='failed', error=?, finished_at=?
         WHERE status='running'
           AND COALESCE(
                 (SELECT MAX(created_at) FROM agent_runtime_events e WHERE e.run_id=agent_runs.run_id),
                 started_at
               ) < ?""",
        ("程序上次中断，运行已恢复为可重试状态", now, cutoff),
    )
    conn.commit()
    return int((cursor.rowcount or 0) + (orphan_cursor.rowcount or 0) + (conversation_orphan_cursor.rowcount or 0))

def connect() -> sqlite3.Connection:
    """Open a lightweight connection after one-time schema maintenance.

    The first caller performs migrations, legacy backfills, label seeding and
    source inventory synchronization.  Later calls only open SQLite and set
    the busy timeout, so GUI construction and read-only searches do not repeat
    the expensive full-table maintenance work.
    """
    global _SCHEMA_READY
    if not _SCHEMA_READY:
        with _SCHEMA_INIT_LOCK:
            if not _SCHEMA_READY:
                conn = _initialize_database_connection()
                _SCHEMA_READY = True
                global _STALE_RUNS_RECOVERED
                if not _STALE_RUNS_RECOVERED:
                    try:
                        _recover_stale_agent_runs(conn)
                    finally:
                        _STALE_RUNS_RECOVERED = True
                return conn
    conn = sqlite3.connect(DB, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    # Foreign-key enforcement is opt-in.  Legacy rows intentionally use soft
    # references (DOI:/PMID:/LOCAL: study ids, TEST/DEBUG run ids, seeded
    # search ids) that have no parent row; enabling enforcement unconditionally
    # would make save_evidence() and the extraction flow fail on those ids.
    # Clean/new databases can opt in with TCR_PMHC_ENFORCE_FOREIGN_KEYS=1 after
    # running scripts/audit_foreign_keys.py.  Keep the first (schema-init)
    # connection consistent with later ones.
    if str(os.getenv("TCR_PMHC_ENFORCE_FOREIGN_KEYS", "0")).strip().lower() in {"1", "true", "yes", "on"}:
        conn.execute("PRAGMA foreign_keys=ON")
    return conn

def _ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in existing:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

def _backfill_peptide_entities(conn: sqlite3.Connection) -> None:
    """Backfill stable peptide identities for observations created by older builds."""
    try:
        candidate_rows = conn.execute(
            "SELECT candidate_id,run_id,payload_json FROM candidate_observations"
        ).fetchall()
        formal_rows = conn.execute(
            "SELECT observation_id,payload_json FROM observations"
        ).fetchall()
    except sqlite3.OperationalError:
        return
    for row in candidate_rows:
        try:
            payload = json.loads(row["payload_json"] or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            payload = {}
        if not isinstance(payload, dict) or not (payload.get("peptide") or payload.get("peptide_sequence")):
            continue
        before = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        _register_peptide_observation_entity(conn, payload, str(row["candidate_id"]), str(row["run_id"] or ""))
        after = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        if before != after:
            conn.execute(
                "UPDATE candidate_observations SET payload_json=? WHERE candidate_id=?",
                (json.dumps(payload, ensure_ascii=False), str(row["candidate_id"])),
            )
    for row in formal_rows:
        try:
            payload = json.loads(row["payload_json"] or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            payload = {}
        if not isinstance(payload, dict) or not (payload.get("peptide") or payload.get("peptide_sequence")):
            continue
        _register_peptide_observation_entity(
            conn, payload, str(payload.get("candidate_id") or ""), str(payload.get("run_id") or ""),
        )
        observation_key = str(payload.get("observation_key") or "").strip()
        if observation_key:
            conn.execute(
                "UPDATE peptide_observation_entities SET formal_observation_id=?,updated_at=? WHERE observation_key=?",
                (str(row["observation_id"]), utc_now(), observation_key),
            )
            conn.execute(
                "UPDATE peptide_observation_links SET formal_observation_id=? WHERE observation_key=?",
                (str(row["observation_id"]), observation_key),
            )

def _backfill_invalid_peptide_candidates(conn: sqlite3.Connection) -> int:
    """Quarantine obvious non-peptide values without deleting provenance."""
    try:
        rows = conn.execute(
            "SELECT candidate_id,payload_json,review_status FROM candidate_observations "
            "WHERE data_profile='peptide_observation'"
        ).fetchall()
    except sqlite3.OperationalError:
        return 0
    changed = 0
    for row in rows:
        try:
            payload = json.loads(str(row["payload_json"] or "{}"))
        except (TypeError, ValueError, json.JSONDecodeError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        # ``peptide`` is a display value and may contain formatting such as
        # ``AAF-DRAVHF``.  Validate the normalized sequence first so a valid
        # observation is not quarantined and its audited source label is not
        # cleared during database startup.
        sequence = payload.get("peptide_sequence") or payload.get("peptide")
        if _is_plausible_peptide_value(sequence, json.dumps(payload, ensure_ascii=False)):
            # A later extraction retry may have replaced an old descriptive
            # label with a valid sequence. Remove only the stale quarantine
            # marker and preserve the row's provenance and review state.
            if payload.pop("invalid_sequence_reason", None) is not None:
                conn.execute(
                    "UPDATE candidate_observations SET payload_json=? WHERE candidate_id=?",
                    (json.dumps(payload, ensure_ascii=False), str(row["candidate_id"] or "")),
                )
                changed += 1
            continue
        payload["extraction_status"] = "incomplete"
        payload["classification_status"] = "unresolved"
        payload["invalid_sequence_reason"] = "序列值不是可验证的氨基酸肽序列，已移出训练和发布候选。"
        candidate_id = str(row["candidate_id"] or "")
        if str(row["review_status"] or "").lower() == "published":
            conn.execute(
                "UPDATE candidate_observations SET payload_json=?,extraction_status='incomplete' WHERE candidate_id=?",
                (json.dumps(payload, ensure_ascii=False), candidate_id),
            )
        else:
            conn.execute(
                "UPDATE candidate_observations SET payload_json=?,extraction_status='incomplete',"
                "provisional_class='',confirmed_class='',classification_status='unresolved',"
                "classification_basis='',classification_confidence='',classification_evidence_ids='[]',"
                "classification_locator='',classification_quote='',classification_rationale=? WHERE candidate_id=?",
                (json.dumps(payload, ensure_ascii=False), payload["invalid_sequence_reason"], candidate_id),
            )
        changed += 1
    return changed

def _backfill_score_totals(conn: sqlite3.Connection) -> None:
    """Populate normalized totals for score rows created before the release schema."""
    try:
        conn.execute(
            "UPDATE score_components SET total_score="
            "COALESCE(source_traceability,0)+COALESCE(identity_completeness,0)+COALESCE(association_certainty,0)+"
            "COALESCE(result_fidelity,0)+COALESCE(method_metadata_completeness,0)+COALESCE(independent_verification,0), "
            "truth_score=ROUND((COALESCE(source_traceability,0)+COALESCE(identity_completeness,0)+COALESCE(association_certainty,0)+"
            "COALESCE(result_fidelity,0)+COALESCE(method_metadata_completeness,0)+COALESCE(independent_verification,0))*100.0/18,2), "
            "truth_score_status=CASE WHEN review_status='published' THEN 'published' WHEN review_status='approved' THEN 'approved' ELSE COALESCE(NULLIF(truth_score_status,''),'candidate') END "
            "WHERE total_score IS NULL OR truth_score IS NULL"
        )
    except sqlite3.OperationalError:
        return

def _backfill_literature_processing_state(conn: sqlite3.Connection) -> None:
    """Map legacy whole-paper extraction status to the default profile once."""
    now = utc_now()
    conn.execute(
        """INSERT OR IGNORE INTO literature_processing_state
        (processing_id,candidate_id,data_profile,search_id,status,attempt_count,updated_at)
        SELECT 'litproc_' || c.candidate_id || '_tcr_pmhc', c.candidate_id, 'tcr_pmhc',
               c.search_id,
               CASE c.extraction_status
                 WHEN 'completed' THEN 'completed'
                 WHEN 'running' THEN 'pending'
                 WHEN 'error' THEN 'error'
                 WHEN 'skipped' THEN 'skipped'
                 ELSE 'pending'
               END,
               CASE WHEN c.extraction_status IN ('completed','error','skipped') THEN 1 ELSE 0 END,
               ?
        FROM literature_candidates c""",
        (now,),
    )

def sync_source_inventory(conn: sqlite3.Connection) -> None:
    if not SOURCE_INVENTORY.exists():
        return
    with SOURCE_INVENTORY.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            raw_path = str(row.get("path", "") or "").strip()
            if not raw_path:
                continue
            path = Path(raw_path)
            if not path.exists():
                # Inventory files created on the development machine contain
                # absolute paths. Rebase them to the packaged data directory
                # when the EXE is moved to another computer.
                parts = list(path.parts)
                lowered = [part.lower() for part in parts]
                if "data" in lowered:
                    data_index = lowered.index("data")
                    rebased = DATA_ROOT / Path(*parts[data_index:])
                    if rebased.exists():
                        path = rebased
                if not path.exists():
                    fallback = DATA_ROOT / "data" / "raw" / path.name
                    if fallback.exists():
                        path = fallback
            resolved_path = str(path)
            file_id = stable_id("file", raw_path)
            existing = conn.execute("SELECT file_id FROM source_files WHERE file_id=?", (file_id,)).fetchone()
            if existing:
                conn.execute(
                    "UPDATE source_files SET path=?,sha256=?,imported_at=? WHERE file_id=?",
                    (resolved_path, row.get("sha256", ""), utc_now(), file_id),
                )
            else:
                conn.execute(
                    "INSERT OR IGNORE INTO source_files(file_id,source_database,release,path,url,sha256,imported_at) VALUES (?,?,?,?,?,?,?)",
                    (file_id, "", "", resolved_path, "", row.get("sha256", ""), utc_now()),
                )

IMPORT_ALIASES = {
    "source_record_id": ("source_record_id", "record_id", "recordid", "id", "clone_id", "cloneid"),
    "tcr_alpha_cdr3": ("tcr_alpha_cdr3", "cdr3_alpha", "cdr3a", "tra_cdr3", "tra_cdr3a", "tcr_alpha"),
    "tcr_beta_cdr3": ("tcr_beta_cdr3", "cdr3_beta", "cdr3b", "trb_cdr3", "trb_cdr3b", "tcr_beta"),
    "peptide": ("peptide", "epitope", "antigen", "peptide_sequence", "peptide_seq"),
    "mhc_allele": ("mhc_allele", "mhc", "hla", "hla_allele", "mhc_class_i", "mhc_class_ii"),
    "binding_outcome_as_reported": ("binding_outcome_as_reported", "binding", "outcome", "result", "label", "response"),
    "source_reference": ("source_reference", "reference", "pmid", "doi", "publication"),
    "journal": ("journal", "journal_name", "journal_title", "venue", "source_journal", "publication_journal"),
    "source_type": ("source_type", "source_kind", "source_category", "data_source_type", "origin_type", "data_origin"),
    "source_database": ("source_database", "database_name", "repository", "source_db", "db_name"),
    "evidence_tags": ("evidence_tags", "evidence", "evidence_level", "source_evidence_level", "validation", "validation_type"),
    "antigen_class": ("antigen_class", "tumor_antigen_class", "tumour_antigen_class", "neoantigen_class", "antigen_origin", "tumor_antigen_origin", "source_antigen_class"),
    "antigen_description": ("antigen_description", "tumor_antigen_description", "tumour_antigen_description", "antigen_origin_description", "neoantigen_description", "description"),
    "antigen_evidence_tags": ("antigen_evidence_tags", "tumor_antigen_evidence", "tumour_antigen_evidence", "antigen_evidence", "tumor_specificity_evidence"),
}

def _normalise_peptide_classification(value: Any, origin_text: Any = "") -> str:
    """Normalize the v1 peptide-origin taxonomy without guessing conflicts.

    The classifier is deliberately conservative. A paper must provide an
    origin marker that distinguishes one of the five leaf classes. Generic
    labels such as ``tumor antigen`` and ``neoantigen`` remain unclassified.
    """
    raw_values = value if isinstance(value, list) else [value, origin_text]
    raw = " ".join(str(item or "") for item in raw_values).strip()
    if not raw:
        return ""
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, (list, dict)):
            raw = json.dumps(parsed, ensure_ascii=False)
    except (TypeError, ValueError, json.JSONDecodeError):
        pass
    lowered = raw.lower()
    # Read legacy values without allowing the old broad taxonomy to create a
    # new, more specific classification. The two unambiguous old labels can
    # be carried forward; mutation_derived must be resolved from the paper.
    for legacy_key, replacement in PEPTIDE_CLASSIFICATION_LEGACY_ALIASES.items():
        if legacy_key in lowered and not any(
            marker in lowered for marker in (
                "point_mutation", "point mutation", "snv", "missense", "single nucleotide",
                "single-nucleotide", "frameshift_mutation", "frameshift", "移码",
            )
        ):
            return replacement

    markers = {
        "point_mutation": (
            "point_mutation", "point mutation", "single nucleotide variant", "single nucleotide",
            "single-nucleotide variant", "single-nucleotide", "snv", "missense mutation",
            "missense", "amino acid substitution", "点突变", "单碱基突变", "氨基酸替换",
            "替换突变",
        ),
        "frameshift_mutation": (
            "frameshift_mutation", "frameshift mutation", "frameshift", "移码突变", "移码",
            "insertion/deletion causing a frameshift", "insertion deletion frameshift", "插入缺失导致移码",
        ),
        "protein_specific_modification": (
            "protein_specific_modification", "post-translational", "post translational", "ptm",
            "modified peptide", "phosphorylation", "phosphorylated", "glycosylation", "glycosylated",
            "citrullination", "citrullinated", "蛋白-specific modification", "protein-specific modification",
            "翻译后修饰", "蛋白质特异性修饰", "磷酸化", "糖基化", "瓜氨酸化",
        ),
        "noncoding_region_encoded": (
            "noncoding_region_encoded", "non-coding", "noncoding", "non coding", "cryptic translation",
            "alternative open reading frame", "alternative orf", "altorf", "lncrna-derived", "lncrna encoded",
            "noncoding region",
            "非编码区", "隐匿阅读框", "隐匿翻译", "替代阅读框", "非编码来源",
        ),
        "canonical_protein_derived": (
            "canonical_protein_derived", "canonical protein", "canonical coding", "protein-coding region",
            "protein coding region", "canonical open reading frame", "wild-type protein coding",
            "wild type protein coding", "wild-type peptide from", "wild type peptide from",
            "经典蛋白编码区", "经典蛋白来源", "野生型蛋白编码区", "野生型蛋白来源",
        ),
        "unclassified": ("unclassified", "unknown", "unclear", "other", "其他", "未分类", "尚未分类"),
    }
    for classification_key, aliases in PEPTIDE_CLASSIFICATION_SYNONYMS.items():
        markers[classification_key] = tuple(dict.fromkeys(
            tuple(markers.get(classification_key, ())) + tuple(aliases)
        ))
    matches = [
        key for key, terms in markers.items()
        if any(term.lower() in lowered for term in terms)
    ]
    # A frameshift is a mutation, but it is a distinct leaf and must win over
    # generic mutation wording. Conversely, a modification plus a mutation
    # is a conflict unless the paper explicitly supplies only one origin.
    if "frameshift_mutation" in matches:
        matches = [key for key in matches if key not in {"point_mutation", "unclassified"}]
    return matches[0] if len(matches) == 1 else ("unclassified" if len(matches) > 1 else "")

def canonical_peptide_classification(value: Any, origin_text: Any = "") -> str:
    """Return one controlled leaf key for equivalent human/model labels."""
    normalized = _normalise_peptide_classification(value, origin_text)
    return normalized if normalized in PEPTIDE_CLASSIFICATION_CLASSES else ""

def canonical_label_key(value: Any) -> str:
    """Canonicalize taxonomy labels while leaving unrelated labels unchanged."""
    raw = str(value or "").strip()
    normalized = canonical_peptide_classification(raw)
    if normalized and normalized != "unclassified":
        return normalized
    lowered = raw.lower()
    for parent, aliases in PEPTIDE_CLASSIFICATION_PARENT_SYNONYMS.items():
        if lowered == parent or any(lowered == str(alias).lower() for alias in aliases):
            return parent
    return LEGACY_LABEL_TO_BUILTIN.get(raw, raw)

MUTATION_EVIDENCE_SCOPES = {"per_peptide", "group_level", "unstated"}

# Only a per-peptide scope with its own evidence triad supports a
# "this peptide <- this mutation" claim.  A group_level or unstated origin
# description must never be counted as a per-peptide mapping, and records
# extracted before the scope field existed are treated as unscoped.
# A paper has exactly one EFFECTIVE extraction result.  Reruns replace it:
# older rows are archived as superseded (never deleted) and stop appearing in
# the review queue, statistics, funnel and export.  Physical rows are kept for
# audit so evidence provenance is never lost.
ACTIVE_RECORD_STATUS = "active"

SUPERSEDED_RECORD_STATUS = "superseded"

ACTIVE_RECORD_SQL = "COALESCE(record_status,'active')='active'"

EXTRACTION_ATTEMPT_TERMINAL_STATUSES = frozenset({"completed", "no_observation"})

MUTATION_MAPPING_ALLOWED_SCOPES = frozenset({"per_peptide"})

MUTATION_MAPPING_TRIAD_FIELDS = (
    "mutation_evidence_ids", "mutation_locator", "mutation_quote",
)

MUTATION_MAPPING_SQL_WHERE = (
    "COALESCE(mutation_evidence_scope,'')='per_peptide' "
    "AND COALESCE(mutation_evidence_ids,'') NOT IN ('','[]') "
    "AND TRIM(COALESCE(mutation_locator,''))<>'' "
    "AND TRIM(COALESCE(mutation_quote,''))<>''"
)

MUTATION_MAPPING_EXCLUSIONS = {
    "scope_missing": "未采集作用域（作用域字段引入前抽取）",
    "scope_group_level": "组级来源描述，未逐条对应",
    "scope_unstated": "原文未说明对应关系",
    "scope_invalid": "作用域取值非法",
    "triad_missing": "缺少逐条突变证据三要件",
    "eligible": "可进入逐条突变→肽分析",
}

VALIDATION_FLAGS = {
    "missing_tcr_alpha": "缺少 TCR α CDR3",
    "missing_tcr_beta": "缺少 TCR β CDR3",
    "missing_tcr": "缺少 TCR α/β CDR3",
    "missing_peptide": "缺少肽序列",
    "missing_mhc": "缺少 MHC/HLA",
    "missing_outcome": "缺少结果方向",
    "missing_reference": "缺少来源引用",
    "no_pair_key": "无法形成 pair_key",
}

LABEL_CONFIDENCE_LEVELS = ("weak", "medium", "strong")

LOCATOR_STATUSES = ("fulltext", "supplement", "abstract", "metadata", "missing")

LABEL_REVIEW_STATUSES = ("suggested", "confirmed", "confirmed_metadata", "rejected", "superseded")

_CANDIDATE_FIELD_ALIASES = {
    "tcr_alpha": "tcr_alpha_cdr3",
    "tcr_alpha_cdr3": "tcr_alpha_cdr3",
    "tra_cdr3": "tcr_alpha_cdr3",
    "tcr_beta": "tcr_beta_cdr3",
    "tcr_beta_cdr3": "tcr_beta_cdr3",
    "trb_cdr3": "tcr_beta_cdr3",
    "peptide": "peptide",
    "epitope": "peptide",
    "peptide_sequence": "peptide_sequence",
    "sequence": "peptide_sequence",
    "peptide_length": "peptide_length",
    "length": "peptide_length",
    "peptide_type": "peptide_type",
    "peptidetype": "peptide_type",
    "reported_peptide_type": "reported_peptide_type",
    "reportedpeptidetype": "reported_peptide_type",
    "extraction_status": "extraction_status",
    "research_use": "research_use",
    "researchuse": "research_use",
    "study_purpose": "study_purpose",
    "studypurpose": "study_purpose",
    "information_confidence": "information_confidence",
    "confidence": "information_confidence",
    "peptide_variant": "peptide_variant",
    "variant_peptide": "peptide_variant",
    "mutant_peptide": "peptide_variant",
    "wild_type_peptide": "wild_type_peptide",
    "wildtype_peptide": "wild_type_peptide",
    "wt_peptide": "wild_type_peptide",
    "source_gene": "source_gene",
    "gene": "source_gene",
    "source_protein": "source_protein",
    "protein": "source_protein",
    "source_transcript": "source_transcript",
    "transcript": "source_transcript",
    "genomic_origin": "genomic_origin",
    "genomic_source": "genomic_origin",
    "mutation": "mutation",
    "mutation_type": "mutation_type",
    "mutationevidencescope": "mutation_evidence_scope",
    "mutation_evidence_scope": "mutation_evidence_scope",
    "mutation_scope": "mutation_evidence_scope",
    "mutationevidenceids": "mutation_evidence_ids",
    "mutation_evidence_ids": "mutation_evidence_ids",
    "mutation_locator": "mutation_locator",
    "mutationevidence_locator": "mutation_locator",
    "mutation_quote": "mutation_quote",
    "mutationevidence_quote": "mutation_quote",
    "mutation_rationale": "mutation_rationale",
    "noncoding_region": "noncoding_region",
    "noncoding_origin": "noncoding_region",
    "post_translational_modification": "post_translational_modification",
    "ptm": "post_translational_modification",
    "mhc": "mhc_allele",
    "mhc_allele": "mhc_allele",
    "hla": "mhc_allele",
    "hla_allele": "mhc_allele",
    "mhc_class": "mhc_class",
    "mhc_restriction_evidence": "mhc_restriction_evidence",
    "presentation_evidence": "presentation_evidence",
    "outcome": "binding_outcome_as_reported",
    "binding_outcome": "binding_outcome_as_reported",
    "binding_outcome_as_reported": "binding_outcome_as_reported",
    "result": "binding_outcome_as_reported",
    "immunogenicity_result": "immunogenicity_result",
    "immunogenicity": "immunogenicity_result",
    "functional_result": "functional_result",
    "cytotoxicity_result": "cytotoxicity_result",
    "binding_affinity": "binding_affinity",
    "binding_measurement": "binding_measurement",
    "assay": "assay",
    "assay_method": "assay_method",
    "donor": "donor",
    "clone": "clone",
    "experiment": "experiment",
    "study": "study",
    "tumor_type": "tumor_type",
    "tumour_type": "tumor_type",
    "sample": "sample",
    "normal_tissue_expression": "normal_tissue_expression",
    "source_dataset": "source_dataset",
    "source_record_reference": "source_record_reference",
    "tumor_restricted_expression": "tumor_restricted_expression",
    "tumour_restricted_expression": "tumor_restricted_expression",
    "normal_tissue_exclusion": "normal_tissue_exclusion",
    "tumor_immunogenicity": "tumor_immunogenicity",
    "antigen_origin": "antigen_origin",
    "antigen_class": "antigen_class",
    "tumor_antigen_class": "antigen_class",
    "tumour_antigen_class": "antigen_class",
    "antigen_description": "antigen_description",
    "antigen_evidence_tags": "antigen_evidence_tags",
    "tumor_antigen_evidence": "antigen_evidence_tags",
    "classification": "provisional_class",
    "provisional_classification": "provisional_class",
    "confirmed_classification": "confirmed_class",
    "classification_parent": "classification_parent",
    "classification_basis": "classification_basis",
    "classification_confidence": "classification_confidence",
    "classification_evidence": "classification_evidence_ids",
    "classification_evidence_ids": "classification_evidence_ids",
    "classification_locator": "classification_locator",
    "classification_quote": "classification_quote",
    "classification_rationale": "classification_rationale",
    "origin_text": "original_origin_text",
    "original_origin_text": "original_origin_text",
    "field_uncertainty": "field_uncertainty",
}

def _register_peptide_observation_entity(conn: sqlite3.Connection, payload: dict[str, Any],
                                         candidate_id: str = "", run_id: str = "") -> None:
    """Register stable peptide and observation identities without merging data.

    The peptide sequence is the cross-source entity.  Study, HLA, donor,
    clone, assay and result fields remain on each observation payload.  A
    versioned link records every extraction run so reprocessing cannot erase
    provenance from an earlier run.
    """
    sequence = re.sub(r"\s+", "", str(payload.get("peptide") or payload.get("peptide_sequence") or "")).upper()
    if not sequence or sequence.lower() in {"NULL", "NONE", "UNKNOWN", "未提取", "未报告"}:
        return
    peptide_id = stable_id("peptide", sequence)
    now = utc_now()
    conn.execute(
        "INSERT INTO peptide_entities(peptide_id,sequence_normalized,sequence_display,peptide_length,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?) ON CONFLICT(sequence_normalized) DO UPDATE SET "
        "sequence_display=excluded.sequence_display, peptide_length=excluded.peptide_length, updated_at=excluded.updated_at",
        (peptide_id, sequence, str(payload.get("peptide") or sequence), len(sequence), now, now),
    )
    observation_key = str(payload.get("observation_key") or stable_id(
        "peptide_observation", f"{payload.get('study_id', '')}|{payload.get('entity_id', '')}"
    ))
    payload["peptide_id"] = peptide_id
    payload["observation_key"] = observation_key
    conn.execute(
        "INSERT INTO peptide_observation_entities(observation_key,peptide_id,study_id,data_profile,candidate_id,formal_observation_id,source_reference,run_id,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(observation_key) DO UPDATE SET "
        "peptide_id=excluded.peptide_id, study_id=excluded.study_id, data_profile=excluded.data_profile, "
        "source_reference=excluded.source_reference, updated_at=excluded.updated_at",
        (observation_key, peptide_id, str(payload.get("study_id") or ""),
         str(payload.get("data_profile") or "peptide_observation"), str(candidate_id or "") or None,
         None, str(payload.get("source_reference") or ""), str(run_id or ""), now, now),
    )
    link_id = stable_id("peptide_observation_link", f"{observation_key}|{candidate_id}|{run_id}")
    conn.execute(
        "INSERT OR IGNORE INTO peptide_observation_links(link_id,observation_key,candidate_id,formal_observation_id,run_id,relation_type,source_reference,created_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (link_id, observation_key, str(candidate_id or "") or None, None, str(run_id or "") or None,
         "source_observation", str(payload.get("source_reference") or ""), now),
    )

_LITERATURE_PROGRESS_DEFAULTS = {
    "pubmed_offset": 0,
    "europepmc_page": 1,
    "crossref_cursor": "*",
    "openalex_page": 1,
    "pubmed_exhausted": 0,
    "europepmc_exhausted": 0,
    "crossref_exhausted": 0,
    "openalex_exhausted": 0,
}

LITERATURE_FIELD_STATUS_LABELS = {
    "not_processed": "未处理",
    "not_accessible": "全文不可获取",
    "abstract_only": "仅摘要",
    "candidate_evidence": "已有候选证据",
    "not_found_in_processed_text": "正文未找到",
    "needs_review": "需人工核查",
    "failed": "处理失败",
}

def _literature_cache_dir() -> Path:
    """Return a writable cache for downloaded papers beside the database."""
    preferred = DATA_ROOT / "data" / "raw" / "literature_cache"
    try:
        preferred.mkdir(parents=True, exist_ok=True)
        probe = preferred / ".write_probe"
        probe.write_text("", encoding="ascii")
        probe.unlink(missing_ok=True)
        return preferred
    except (OSError, PermissionError):
        local_root = Path(os.getenv("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
        fallback = local_root / "TCR-pMHC-Workbench" / "literature_cache"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback

def _cleanup_literature_cache(record: dict[str, Any]) -> dict[str, Any]:
    """Remove only this candidate's downloaded cache after successful extraction.

    Evidence and source metadata are persisted in SQLite while the document is
    processed, so retaining the binary cache is unnecessary after completion.
    The guard deliberately accepts paths only from a directory named
    ``literature_cache`` and whose filename is owned by the candidate.  This
    prevents a malformed database path from deleting an arbitrary user file.
    """
    candidate_id = str(record.get("candidate_id") or "").strip()
    if not candidate_id:
        return {
            "download_status": "cleanup_failed",
            "cleanup_status": "failed",
            "deleted_paths": [],
            "cleanup_errors": ["缺少 candidate_id，无法安全清理缓存"],
            "downloaded_path": str(record.get("downloaded_path") or ""),
        }

    candidates: list[Path] = []
    stored_path = str(record.get("downloaded_path") or "").strip()
    if stored_path:
        candidates.append(Path(stored_path))
    try:
        active_cache = _literature_cache_dir()
        candidates.extend(active_cache.glob(f"{candidate_id}.*"))
    except (OSError, ValueError) as exc:
        # The stored path may still be removable even when the active cache
        # directory cannot be inspected.
        active_cache = None
        candidates_error = str(exc)
    else:
        candidates_error = ""

    # A frozen build can have moved since the document was downloaded.  Check
    # the known per-user fallback cache as well, without scanning outside it.
    local_root = Path(os.getenv("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    fallback_cache = local_root / "TCR-pMHC-Workbench" / "literature_cache"
    try:
        if fallback_cache != active_cache:
            candidates.extend(fallback_cache.glob(f"{candidate_id}.*"))
    except (OSError, ValueError):
        pass

    deleted: list[str] = []
    errors: list[str] = ([f"无法枚举活动缓存目录：{candidates_error}"] if candidates_error else [])
    seen: set[str] = set()
    for path in candidates:
        try:
            resolved = path.resolve(strict=False)
        except (OSError, RuntimeError):
            resolved = path
        key = str(resolved).lower()
        if key in seen:
            continue
        seen.add(key)
        # Do not follow arbitrary stored paths.  Only the application cache
        # directory and candidate-owned filenames are eligible for deletion.
        if resolved.parent.name.lower() != "literature_cache":
            errors.append(f"拒绝清理非文献缓存路径：{path}")
            continue
        if not (resolved.name == candidate_id or resolved.name.startswith(candidate_id + ".")):
            errors.append(f"拒绝清理非当前文献文件：{path}")
            continue
        try:
            if resolved.exists():
                if not resolved.is_file():
                    errors.append(f"缓存路径不是文件：{resolved}")
                    continue
                resolved.unlink()
                deleted.append(str(resolved))
        except OSError as exc:
            errors.append(f"删除缓存失败 {resolved}: {exc}")

    # A missing file is already in the desired post-extraction state.
    cleanup_failed = bool(errors)
    return {
        "download_status": "cleanup_failed" if cleanup_failed else "deleted",
        "cleanup_status": "failed" if cleanup_failed else "deleted",
        "deleted_paths": deleted,
        "cleanup_errors": errors,
        "downloaded_path": stored_path if cleanup_failed else "",
        "deleted_count": len(deleted),
    }

def _backfill_completed_literature_candidates(conn: sqlite3.Connection) -> int:
    """Repair legacy rows completed before profile-aware finalization existed."""
    rows = conn.execute(
        "SELECT c.* FROM literature_candidates c WHERE EXISTS ("
        "SELECT 1 FROM literature_processing_state p "
        "WHERE p.candidate_id=c.candidate_id AND p.status='completed') AND ("
        "c.status<>'extracted' OR c.extraction_status<>'completed' "
        "OR c.download_status<>'deleted' OR COALESCE(c.downloaded_path,'')<>'' "
        "OR COALESCE(c.downloaded_sha256,'')<>'' OR c.downloaded_bytes<>0 "
        "OR c.fulltext_status<>'processed' OR COALESCE(c.last_error,'')<>'')"
    ).fetchall()
    repaired = 0
    for row in rows:
        record = dict(row)
        cleanup = _cleanup_literature_cache(record)
        errors = "; ".join(
            str(item) for item in cleanup.get("cleanup_errors", []) if str(item).strip()
        )
        conn.execute(
            "UPDATE literature_candidates SET status='extracted',extraction_status='completed',"
            "download_status=?,downloaded_path=?,downloaded_sha256=?,downloaded_bytes=?,"
            "fulltext_status='processed',last_error=? WHERE candidate_id=?",
            (
                str(cleanup.get("download_status") or "deleted"),
                str(cleanup.get("downloaded_path") or ""),
                "" if not errors else str(record.get("downloaded_sha256") or ""),
                0 if not errors else int(record.get("downloaded_bytes") or 0),
                errors,
                str(record.get("candidate_id") or ""),
            ),
        )
        repaired += 1
    return repaired

_PEPTIDE_SEQUENCE_FALSE_VALUES = {
    "KIMMTRAK", "PRESENTED", "IDENTIFIED", "CANONICAL", "NONCANONICAL",
    "PROTEOME", "SEQUENCE", "PEPTIDE", "PEPTIDES", "SUPPLEMENT",
    "TRANSCRIPT", "TRANSCRIPTS", "PROTEIN", "IMMUNOPEPTIDOMICS",
    "SPECTROMETRY", "SPECTRAL", "STANDARD", "ANALYSIS", "RESULTS",
}

def _is_plausible_peptide_value(value: Any, context: Any = "") -> bool:
    """Reject obvious labels, nucleotide constructs, and receptor sequences."""
    raw = re.sub(r"\s+", "", str(value or "")).strip()
    if not raw or raw.upper() in _PEPTIDE_SEQUENCE_FALSE_VALUES:
        return False
    # Modified peptide notation may contain bracketed residue annotations,
    # for example ``RVA[pS]PTSGV``. Gene/variant names and construct labels
    # still contain digits or punctuation outside the modification token.
    residue_pattern = r"[ACDEFGHIKLMNPQRSTVWYUXBJZOacdefghiklmnpqrstvwyuxbjzop]"
    modified_match = re.fullmatch(
        residue_pattern + r"{2,15}\[[A-Za-z0-9+\-]+\]" + residue_pattern + r"{2,15}",
        raw,
    ) or re.fullmatch(
        residue_pattern + r"{2,15}\([A-Za-z0-9+\-]+\)" + residue_pattern + r"{2,15}",
        raw,
    )
    # Papers use both ``RVA[pS]PTSGV`` and ``EPR(pS)PSHSM``. Validate the
    # amino-acid backbone while retaining the original notation in the record.
    backbone = re.sub(r"\[[A-Za-z0-9+\-]+\]|\([A-Za-z0-9+\-]+\)", "", raw) if modified_match else raw
    if not 6 <= len(backbone) <= 40 or (not modified_match and re.search(r"[0-9\-+βγ*()/:]", raw)):
        return False
    if not re.fullmatch(
        r"[ACDEFGHIKLMNPQRSTVWYUXBJZOacdefghiklmnpqrstvwyuxbjzop_]+", backbone
    ):
        return False
    if len(re.findall(r"[ACDEFGHIKLMNPQRSTVWY]", backbone.upper())) < 6:
        return False
    nearby = str(context or "")
    if re.fullmatch(r"[ACGTN]+", backbone.upper()) and not re.search(
        r"\b(?:peptide|epitope|antigen|ligand|HLA|MHC)\b", nearby, re.IGNORECASE
    ):
        return False
    # CDR3 values and engineered tags are amino-acid strings too, but they are
    # not peptide observations for this workflow.
    if re.search(r"\b(?:CDR3|TCR(?:α|β|alpha|beta)?|TRAV\d|TRBV\d)\b", nearby, re.IGNORECASE):
        if not re.search(r"\b(?:peptide|epitope|antigen|ligand|HLA|MHC)\b", nearby, re.IGNORECASE):
            return False
    if re.search(r"\b(?:primer|amplicon|plasmid|linker|tag|biotinylation|guide RNA|gRNA)\b", nearby, re.IGNORECASE):
        if not re.search(r"\b(?:peptide|epitope|antigen|ligand)\b", nearby, re.IGNORECASE):
            return False
    return True

_PEPTIDE_ORIGIN_MARKERS = re.compile(
    r"point mutation|single[- ]nucleotide|\bSNV\b|missense|amino[- ]acid substitution|"
    r"frameshift|insertion[/ -]deletion|non[- ]coding|noncoding|lncRNA|"
    r"cryptic|alternative (?:open reading frame|ORF)|altORF|UTR|pseudogene|"
    r"canonical protein|canonical coding|wild[- ]type protein|protein[- ]coding region|"
    r"phosphorylat|glycosylat|citrullinat|post[- ]translational|"
    r"点突变|错义突变|移码|非编码|隐匿阅读框|替代阅读框|经典蛋白|野生型|翻译后修饰",
    re.IGNORECASE,
)

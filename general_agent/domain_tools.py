"""Tumor-antigen-peptide domain tools exposed as standard Agent tools."""

from __future__ import annotations

import csv
import json
import re
import sqlite3
import time
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any

from . import workspace


def _backend():
    # Allow the domain tools to be imported outside the desktop shell, e.g.
    # from evaluation scripts, without a pre-configured sys.path.
    import sys
    gui_dir = Path(__file__).resolve().parent.parent / "gui"
    if gui_dir.is_dir() and str(gui_dir) not in sys.path:
        sys.path.insert(0, str(gui_dir))
    from agent_backend import (
        _peptide_origin_classifier_artifact_dir,
        list_evidence,
        run_literature_pipeline,
        search_all_records,
    )
    from peptide_classifier import classifier_status
    return {
        "artifact_dir": _peptide_origin_classifier_artifact_dir,
        "list_evidence": list_evidence,
        "run_literature_pipeline": run_literature_pipeline,
        "search_all_records": search_all_records,
        "classifier_status": classifier_status,
    }


# Values a model commonly passes when it means "do not filter by source".
# The database filter is an exact match on ``source_database``, so a label
# such as "merged" would silently return zero rows even though the records
# exist in the CSV and literature layers.
SOURCE_ALL_ALIASES = {
    "", "all", "any", "*", "merged", "merge", "combined", "union", "both",
    "everything", "master", "all_sources", "全部", "全部来源", "所有来源", "联合", "合并",
}
CLASS_ALL_ALIASES = {"", "all", "any", "*", "全部", "全部分类", "全部类型", "未指定"}


def _normalise_filter(value: str) -> str:
    text = str(value or "").strip()
    return "" if text.lower() in SOURCE_ALL_ALIASES else text


def _normalise_class(value: str) -> str:
    text = str(value or "").strip()
    return "" if text.lower() in CLASS_ALL_ALIASES else text


def peptide_quick_search(query: str, limit: int = 50, antigen_class: str = "",
                         source: str = "") -> dict[str, Any]:
    term = str(query or "").strip()
    if not term:
        raise ValueError("peptide_quick_search 需要提供查询词")
    backend = _backend()
    source_filter = _normalise_filter(source)
    class_filter = _normalise_class(antigen_class)
    page_limit = max(1, min(int(limit or 50), 500))
    records = backend["search_all_records"](
        term,
        source_filter,
        page_limit,
        0,
        antigen_class=class_filter,
        antigen_evidence_tags=[],
    )
    records = list(records or [])
    note = "检索结果是候选记录，正式结论仍需证据核验。"
    if not records and source_filter:
        # An unrecognised source label must not masquerade as "no such
        # peptide". Retry across all sources and say so in the note.
        records = list(backend["search_all_records"](
            term, "", page_limit, 0,
            antigen_class=class_filter, antigen_evidence_tags=[],
        ) or [])
        if records:
            note = (
                f"指定的来源“{source_filter}”没有匹配记录，已改为在全部来源中检索；"
                "请核对来源标签。检索结果是候选记录，正式结论仍需证据核验。"
            )
    classes = Counter(
        str((item or {}).get("antigen_class") or (item or {}).get("provisional_class") or "未分类")
        for item in records
    )
    sources = Counter(
        str((item or {}).get("source_type") or (item or {}).get("source_database") or "未知来源")
        for item in records
    )
    return {
        "query": term,
        "count": len(records),
        "class_distribution": dict(classes),
        "source_distribution": dict(sources),
        "records": records,
        "note": note,
    }


# Row/entry numbers identify one record inside a table or supplement:
# "row 5", "Row #5", "line 12", "compound 12", "entry 7", "第3行", "编号 12".
ROW_ID_PATTERN = re.compile(
    r"(?:"
    r"(?:row|line|entry|compound|record|item|position)\s*[#:：]?\s*\d+"
    r"|第\s*\d+\s*[行条项个]"
    r"|(?:编号|序号|行号)\s*[#:：]?\s*\d+"
    r")",
    re.IGNORECASE,
)
# A table/figure reference alone ("Table S1", "Fig. 3", "附表 2") points at a
# container, not at one peptide row.  It is weaker than a row number and must
# not be reported as a wrong-evidence mismatch.
TABLE_FIGURE_PATTERN = re.compile(
    r"(?:supplementary\s+|supp\.?\s+|extended\s+data\s+)?"
    r"(?:table|tab\.?|fig(?:ure)?\.?|表|附图|图)\s*[S]?\s*\d+[A-Za-z]?",
    re.IGNORECASE,
)
# Peptides shorter than this are matched as whole tokens so that a sequence
# such as "LL" does not anchor on the "ll" inside "well".
WHOLE_TOKEN_MAX_LENGTH = 4

# A compact amino-acid run that, in a table row, is likely a peptide sequence.
# Used only to detect the "wrong row" case in classify_anchor, never to assert
# that a token is a real peptide.
_ROW_PEPTIDE_TOKEN = re.compile(r"\b[ACDEFGHIKLMNPQRSTVWY]{8,15}\b")
_ROW_TOKEN_STOPWORDS = {
    "PEPTIDE", "PEPTIDES", "ANTIGEN", "ANTIGENS", "SEQUENCE", "SEQUENCES",
    "PROTEIN", "TABLE", "FIGURE", "SUPPLEMENT", "METHODS", "RESULTS",
    "ANALYSIS", "EXPRESSION", "FRAGMENT", "TRANSCRIPT", "CONSTRUCT",
}


def _row_peptide_tokens(text: str) -> set[str]:
    tokens: set[str] = set()
    for match in _ROW_PEPTIDE_TOKEN.finditer(str(text or "").upper()):
        token = match.group(0)
        if token in _ROW_TOKEN_STOPWORDS:
            continue
        # Reject ordinary all-amino-acid English words and long non-peptide
        # runs; keep short 8-15mer runs typical of peptide tables.
        if sum(token.count(vowel) for vowel in "AEIOU") > 4:
            continue
        tokens.add(token)
    return tokens


def _peptide_in_text(peptide: str, text: str) -> bool:
    pep = str(peptide or "").strip()
    if not pep:
        return False
    if len(pep) > WHOLE_TOKEN_MAX_LENGTH:
        return pep.lower() in text.lower()
    pattern = r"(?<![A-Za-z0-9])" + re.escape(pep) + r"(?![A-Za-z0-9])"
    return re.search(pattern, text, re.IGNORECASE) is not None


def classify_anchor(peptide: str, quote: str, locator: str = "") -> str:
    """Classify how strongly one evidence quote supports one peptide.

    Four ordered tiers:

    ``anchored``
        The peptide sequence appears verbatim in the quote.
    ``row_id_only``
        No sequence, but a row/entry number (``row 5``, ``第3行``,
        ``compound 12``, ``编号 12``) locates one row inside the cited table.
    ``weak``
        Only a table/figure reference is available (``Table S1``, ``Fig. 3``)
        or nothing is cited at all.  A container reference cannot identify one
        peptide, so it stays in the review queue instead of being treated as
        an automatic pass.
    ``not_matched``
        A peptide was supplied and the evidence carries neither the sequence
        nor any locator, i.e. the quote may be attached to the wrong record.

    ``row_id_only`` and ``anchored`` may auto-pass; ``weak`` and
    ``not_matched`` require review.  The previous implementation returned
    ``not_matched`` for a bare "Table S1" locator, which reported correct
    evidence as mis-attached and inflated the manual review workload.
    """
    text = str(quote or "")
    locator_text = str(locator or "")
    pep = str(peptide or "").strip()
    if _peptide_in_text(pep, text):
        return "anchored"
    haystack = f"{text}\n{locator_text}"
    # A cited table row that actually lists a *different* peptide sequence is
    # a mis-attribution: the model attached this peptide to another row.  A
    # bare row number must not auto-pass such evidence, otherwise a wrong
    # peptide-HLA binding silently enters the dataset with no signal.  Route it
    # to review instead.
    if pep and ROW_ID_PATTERN.search(haystack):
        other_peptides = _row_peptide_tokens(text) - {pep.upper()}
        if other_peptides:
            return "not_matched"
        return "row_id_only"
    if TABLE_FIGURE_PATTERN.search(haystack):
        return "weak"
    if pep:
        return "not_matched"
    return "weak"


def verify_peptide_evidence(peptide: str = "", evidence_ids: list[str] | None = None,
                            study_id: str = "", limit: int = 1000) -> dict[str, Any]:
    backend = _backend()
    rows = backend["list_evidence"](str(study_id or ""), max(1, min(int(limit or 1000), 5000)), 0)
    rows = list(rows or [])
    wanted = {str(item).strip() for item in (evidence_ids or []) if str(item).strip()}
    if wanted:
        rows = [row for row in rows if str(row.get("evidence_id") or "") in wanted]
    peptide_text = str(peptide or "").strip()
    results = []
    for row in rows:
        quote = str(row.get("quote") or "")
        locator = str(row.get("locator") or "")
        anchor = classify_anchor(peptide_text, quote, locator)
        results.append({
            "evidence_id": str(row.get("evidence_id") or ""),
            "study_id": str(row.get("study_id") or ""),
            "locator": locator,
            "anchor": anchor,
            "quote": quote[:1200],
        })
    counts = Counter(item["anchor"] for item in results)
    return {
        "peptide": peptide_text,
        "evidence_count": len(results),
        "anchor_distribution": dict(counts),
        "auto_pass": counts.get("anchored", 0) + counts.get("row_id_only", 0),
        "needs_review": counts.get("weak", 0) + counts.get("not_matched", 0),
        "evidence": results,
    }


# ---------------------------------------------------------------------------
# Cross-paper entity aggregation
#
# A peptide entity is the stable identity ("SIINFEKL"); one entity may carry N
# observations from N papers.  The tools below expose that one-to-many shape
# directly instead of making the model stitch it together from loose record
# searches.  Conflicts are reported as-is: two papers disagreeing about the
# MHC allele is information, not an error to be merged away.
# ---------------------------------------------------------------------------

ENTITY_FIELD_LABELS = {
    "mhc_allele": "MHC/HLA",
    "source_protein": "来源蛋白",
    "peptide_type": "肽类型",
    "assay": "实验体系",
    "assay_method": "实验方法细节",
    "binding_outcome_as_reported": "结合结果（原文）",
    "binding_affinity": "结合亲和力",
    "functional_result": "功能结果",
    "research_use": "研究用途",
    "study_purpose": "研究目的",
    "provisional_class": "来源分类（模型提出）",
    "confirmed_class": "来源分类（人工确认）",
    "original_origin_text": "原文来源表述",
}

EMPTY_VALUES = {
    "", "-", "--", "na", "n/a", "none", "null", "unknown", "not reported",
    "not available", "未提供", "未知", "无", "未报告", "未说明",
}


def _connect():
    """Open the workbench database after making ``gui`` importable."""
    _backend()
    from agent_backend import connect
    return connect()


def _clean_value(value: Any) -> str:
    text = str(value or "").replace("\u3000", " ").strip()
    if text.lower() in EMPTY_VALUES:
        return ""
    return text


def _norm_value(value: Any) -> str:
    """Comparison key only: case, spacing, hyphens and slashes are noise."""
    text = _clean_value(value).lower()
    for char in (" ", "\t", "\r", "\n", "-", "_", "/", "　"):
        text = text.replace(char, "")
    return text


# Superscript letters appear in real HLA/H2 mentions ("H-2Kᵇ", "Kᵇ").  NFKC
# does not fold them, so a plain lower-case comparison would report the same
# allele as two conflicting values.
SUPERSCRIPT_TRANSLATION = str.maketrans({
    "ᵃ": "a", "ᵇ": "b", "ᶜ": "c", "ᵈ": "d", "ᵉ": "e", "ᶠ": "f", "ᵍ": "g",
    "ʰ": "h", "ⁱ": "i", "ʲ": "j", "ᵏ": "k", "ˡ": "l", "ᵐ": "m", "ⁿ": "n",
    "ᵒ": "o", "ᵖ": "p", "ʳ": "r", "ˢ": "s", "ᵗ": "t", "ᵘ": "u", "ᵛ": "v",
    "ʷ": "w", "ˣ": "x", "ʸ": "y", "ᶻ": "z",
    "⁰": "0", "¹": "1", "²": "2", "³": "3", "⁴": "4",
    "⁵": "5", "⁶": "6", "⁷": "7", "⁸": "8", "⁹": "9",
})

# Wording variants that describe the same MHC class.  Kept deliberately
# narrow: only forms that cannot mean anything else are folded together.
MHC_CLASS_SYNONYMS = (
    ("mhcclassi", "mhci"), ("mhcclass1", "mhci"), ("mhc-i", "mhci"),
    ("mhcclassii", "mhcii"), ("mhcclass2", "mhcii"), ("mhc-ii", "mhcii"),
)

PROTEIN_SYNONYMS = {"ova": "ovalbumin"}

MAX_VALUE_CHARS = 240

# Free-text fields: two papers saying the same thing in different words is a
# wording difference, not a data conflict.  Only structured fields can produce
# a real conflict.
DESCRIPTIVE_FIELDS = {
    "peptide_type", "assay", "assay_method", "research_use", "study_purpose",
    "binding_outcome_as_reported", "original_origin_text",
}

GENERIC_MHC_VALUES = {"mhci", "mhcii", "mhc", "mhcclass", "unknown", "unclassified"}

# "HLA-A*02:01" (allele) vs "HLA-A2" (serotype) name the same locus at two
# resolutions.  Decomposing the key lets that be reported as a granularity
# gap rather than a contradiction.
ALLELE_KEY_PATTERN = re.compile(r"^(?:hla)?([abcd]|dp|dq|dr)\*?(\d{1,3})(?::(\d{2,3}))?$")


def _allele_parts(key: str) -> tuple[str, str, str] | None:
    match = ALLELE_KEY_PATTERN.match(str(key or ""))
    if not match:
        return None
    return match.group(1), match.group(2), match.group(3)


def _has_granularity_gap(values: list[dict[str, Any]]) -> bool:
    """True when one side names a class/serotype and the other a specific allele."""
    keys = {str(value.get("key") or "") for value in values}
    generic = {key for key in keys if key in GENERIC_MHC_VALUES}
    specific = {key for key in keys if key and key not in GENERIC_MHC_VALUES}
    if generic and specific:
        return True
    parsed = [parts for parts in (_allele_parts(key) for key in keys) if parts]
    for index, left in enumerate(parsed):
        for right in parsed[index + 1:]:
            if left[0] == right[0] and (left[2] is None) != (right[2] is None):
                return True
    return False


def _fold_text(value: Any) -> str:
    text = _clean_value(value)
    return unicodedata.normalize("NFKC", text).translate(SUPERSCRIPT_TRANSLATION)


def _norm_value(value: Any) -> str:
    """Comparison key: unicode, case, punctuation and list order are noise."""
    text = _fold_text(value).lower()
    # Drop a short inline gloss such as "ovalbumin (OVA)".
    text = re.sub(r"[（(][^)）]{0,12}[)）]", " ", text)
    parts = [
        re.sub(r"[\s\-_/]+", "", part)
        for part in re.split(r"[;；、,，]", text)
    ]
    parts = [part for part in parts if part]
    if not parts:
        return ""
    if len(parts) > 1:
        # "A、B" and "B; A" are one combined label, not two values.
        return ";".join(sorted(parts))
    return re.sub(r"[\s\-_/]+", "", parts[0])


def _norm_field_value(field: str, value: Any) -> str:
    """Field-aware comparison key.  Only folds meanings that are unambiguous."""
    raw = _clean_value(value)
    key = _norm_value(raw)
    if not key:
        return ""
    if field == "mhc_allele":
        for source, target in MHC_CLASS_SYNONYMS:
            key = key.replace(source, target)
        # "Kᵇ"/"Db" alone is mouse H2 in this corpus; "H2-Kb" already says so.
        if re.fullmatch(r"[kdl][bd]", key) and re.fullmatch(r"[KDL]\s*[bBᵇ]", raw):
            key = "h2" + key
    elif field == "source_protein":
        key = PROTEIN_SYNONYMS.get(key, key)
        if key.endswith("protein") and len(key) > len("protein") + 3:
            key = key[: -len("protein")]
    return key


def _class_alias_map() -> dict[str, str]:
    from agent_backend import PEPTIDE_CLASSIFICATION_CLASSES
    mapping: dict[str, str] = {}
    for key, label in PEPTIDE_CLASSIFICATION_CLASSES.items():
        mapping[_norm_value(key)] = key
        mapping[_norm_value(label)] = key
    return mapping


def _norm_class(value: Any) -> str:
    text = _norm_value(value)
    if not text:
        return ""
    return _class_alias_map().get(text, text)


def _normalise_sequence(value: str) -> str:
    """Extract the peptide token from input such as "SIINFEKL (OVA)"."""
    text = str(value or "").strip()
    tokens = re.findall(r"[A-Za-z]{4,}", text)
    if tokens:
        return max(tokens, key=len).upper()
    return re.sub(r"[^A-Za-z]", "", text).upper()


def _resolve_entities(conn, peptide: str = "", entity_id: str = "",
                      limit: int = 6) -> tuple[list[Any], str]:
    """Resolve one entity by id, exact sequence, or sequence fragment."""
    wanted_id = str(entity_id or "").strip()
    if wanted_id:
        rows = conn.execute(
            "SELECT * FROM peptide_entities WHERE peptide_id = ?", (wanted_id,),
        ).fetchall()
        return list(rows), "entity_id"
    sequence = _normalise_sequence(peptide)
    if not sequence:
        raise ValueError("需要提供 peptide 序列或 entity_id")
    rows = conn.execute(
        "SELECT * FROM peptide_entities "
        "WHERE UPPER(sequence_normalized) = ? OR UPPER(sequence_display) = ?",
        (sequence, sequence),
    ).fetchall()
    if rows:
        return list(rows), "exact_sequence"
    if 3 <= len(sequence) <= 40:
        rows = conn.execute(
            "SELECT * FROM peptide_entities "
            "WHERE UPPER(sequence_normalized) LIKE ? LIMIT ?",
            (f"%{sequence}%", max(1, min(int(limit or 6), 20))),
        ).fetchall()
        return list(rows), "fragment"
    return [], "none"


def _study_index(conn, study_ids: set[str]) -> dict[str, dict[str, Any]]:
    wanted = [item for item in study_ids if item]
    if not wanted:
        return {}
    placeholders = ",".join("?" for _ in wanted)
    rows = conn.execute(
        f"SELECT study_id, title, journal, year, pmid, doi FROM studies "
        f"WHERE study_id IN ({placeholders})",
        wanted,
    ).fetchall()
    return {str(row["study_id"]): dict(row) for row in rows}


def _entity_observations(conn, peptide_id: str) -> list[dict[str, Any]]:
    """Collect candidate and formal observations attached to one entity."""
    candidate_rows = conn.execute(
        """
        SELECT e.observation_key, e.study_id, e.data_profile, e.candidate_id,
               e.formal_observation_id, e.source_reference,
               c.payload_json, c.evidence_ids, c.review_status, c.source_type,
               c.provisional_class, c.confirmed_class, c.classification_status
        FROM peptide_observation_entities e
        LEFT JOIN candidate_observations c ON c.candidate_id = e.candidate_id
        WHERE e.peptide_id = ?
        """,
        (peptide_id,),
    ).fetchall()
    formal_rows = conn.execute(
        """
        SELECT e.observation_key, e.study_id, e.formal_observation_id,
               o.payload_json, o.classification_evidence_ids AS evidence_ids,
               o.provisional_class, o.confirmed_class, o.classification_status
        FROM peptide_observation_entities e
        JOIN observations o ON o.observation_id = e.formal_observation_id
        WHERE e.peptide_id = ? AND e.formal_observation_id IS NOT NULL
        """,
        (peptide_id,),
    ).fetchall()
    formal_keys = {str(row["observation_key"]) for row in formal_rows}

    items: list[dict[str, Any]] = []
    for row in formal_rows:
        items.append(_observation_item(row, formal=True))
    for row in candidate_rows:
        if str(row["observation_key"]) in formal_keys:
            continue  # the published version of the same observation wins
        items.append(_observation_item(row, formal=False))
    return items


def _load_payload(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _observation_item(row: Any, *, formal: bool) -> dict[str, Any]:
    payload = _load_payload(row["payload_json"])
    raw_evidence = row["evidence_ids"]
    try:
        evidence_ids = json.loads(raw_evidence or "[]")
    except (TypeError, ValueError):
        # Older rows stored a delimited string instead of a JSON array.
        evidence_ids = re.split(r"[;,|]", str(raw_evidence or ""))
    if isinstance(evidence_ids, str):
        evidence_ids = [evidence_ids]
    if not isinstance(evidence_ids, list):
        evidence_ids = []
    confirmed = _clean_value(row["confirmed_class"]) if "confirmed_class" in row.keys() else ""
    provisional = _clean_value(row["provisional_class"]) if "provisional_class" in row.keys() else ""
    return {
        "observation_key": str(row["observation_key"] or ""),
        "study_id": str(row["study_id"] or payload.get("study_id") or ""),
        "data_profile": str((row["data_profile"] if "data_profile" in row.keys() else "") or payload.get("data_profile") or ""),
        "candidate_id": str((row["candidate_id"] if "candidate_id" in row.keys() else "") or ""),
        "formal_observation_id": str((row["formal_observation_id"] if "formal_observation_id" in row.keys() else "") or ""),
        "published": formal,
        "review_status": "published" if formal else str((row["review_status"] if "review_status" in row.keys() else "") or ""),
        "source_reference": str((row["source_reference"] if "source_reference" in row.keys() else "") or payload.get("source_reference") or ""),
        "title": _clean_value(payload.get("source_title") or payload.get("source_article")),
        "journal": _clean_value(payload.get("source_journal") or payload.get("journal")),
        "primary_class": confirmed or provisional,
        "class_status": "confirmed" if confirmed else ("provisional" if provisional else ""),
        "evidence_ids": [str(item) for item in evidence_ids if str(item).strip()],
        "payload": payload,
    }


def list_entity_observations(peptide: str = "", entity_id: str = "",
                             limit: int = 50) -> dict[str, Any]:
    """List every observation attached to one peptide entity across papers."""
    conn = _connect()
    try:
        rows, matched_by = _resolve_entities(conn, peptide, entity_id)
        if not rows:
            return {
                "matched": 0, "query": {"peptide": peptide, "entity_id": entity_id},
                "candidates": [],
                "note": "未找到该肽实体。可用 peptide 传入完整序列，或先用 peptide_quick_search 确认。",
            }
        if len(rows) > 1 and matched_by != "entity_id":
            candidates = []
            for row in rows[:20]:
                count = conn.execute(
                    "SELECT COUNT(*) AS c, COUNT(DISTINCT study_id) AS s "
                    "FROM peptide_observation_entities WHERE peptide_id = ?",
                    (row["peptide_id"],),
                ).fetchone()
                candidates.append({
                    "entity_id": row["peptide_id"],
                    "sequence": row["sequence_display"] or row["sequence_normalized"],
                    "length": row["peptide_length"],
                    "observation_count": int(count["c"] or 0),
                    "study_count": int(count["s"] or 0),
                })
            return {
                "matched": len(rows), "match_type": matched_by,
                "query": {"peptide": peptide, "entity_id": entity_id},
                "candidates": candidates,
                "note": "匹配到多个实体，请用 entity_id 指定其中一个后重新调用。",
            }
        entity = rows[0]
        observations = _entity_observations(conn, str(entity["peptide_id"]))
        studies = _study_index(conn, {item["study_id"] for item in observations})
        page = observations[: max(1, min(int(limit or 50), 200))]
        items = []
        for item in page:
            study = studies.get(item["study_id"], {})
            payload = item.pop("payload")
            item.update({
                "title": study.get("title") or item["title"],
                "journal": study.get("journal") or item["journal"],
                "year": str(study.get("year") or ""),
                "pmid": str(study.get("pmid") or ""),
                "doi": str(study.get("doi") or ""),
                "mhc_allele": _clean_value(payload.get("mhc_allele")),
                "peptide_type": _clean_value(payload.get("peptide_type")),
                "assay": _clean_value(payload.get("assay") or payload.get("assay_method")),
                "locator": _clean_value(payload.get("classification_locator")),
            })
            items.append(item)
        return {
            "matched": 1, "match_type": matched_by,
            "entity": {
                "entity_id": str(entity["peptide_id"]),
                "sequence": entity["sequence_display"] or entity["sequence_normalized"],
                "sequence_normalized": entity["sequence_normalized"],
                "length": entity["peptide_length"],
            },
            "observation_count": len(observations),
            "study_count": len({item["study_id"] for item in observations}),
            "returned": len(items),
            "observations": items,
            "note": "每个实体是稳定身份，观察是各篇论文/数据库的一次陈述；冲突需人工判定，不要自动合并。",
        }
    finally:
        conn.close()


def diff_entity_across_studies(peptide: str = "", entity_id: str = "",
                               fields: list[str] | None = None) -> dict[str, Any]:
    """Compare one peptide's fields across all papers and surface conflicts."""
    wanted_fields = [str(item) for item in (fields or []) if str(item).strip()]
    field_list = wanted_fields or list(ENTITY_FIELD_LABELS)
    conn = _connect()
    try:
        rows, matched_by = _resolve_entities(conn, peptide, entity_id)
        if not rows:
            return {
                "matched": 0, "query": {"peptide": peptide, "entity_id": entity_id},
                "note": "未找到该肽实体；请确认序列或先调用 list_entity_observations。",
            }
        if len(rows) > 1 and matched_by != "entity_id":
            return {
                "matched": len(rows), "match_type": "fragment",
                "candidates": [
                    {"entity_id": row["peptide_id"],
                     "sequence": row["sequence_display"] or row["sequence_normalized"]}
                    for row in rows[:20]
                ],
                "note": "匹配到多个实体，请用 entity_id 指定后再比较。",
            }
        entity = rows[0]
        observations = _entity_observations(conn, str(entity["peptide_id"]))
        studies = _study_index(conn, {item["study_id"] for item in observations})
        if not observations:
            return {
                "matched": 1,
                "entity": {"entity_id": str(entity["peptide_id"]), "sequence": entity["sequence_display"]},
                "observation_count": 0, "study_count": 0,
                "note": "该实体尚无关联观察。",
            }

        matrix: list[dict[str, Any]] = []
        conflicts: list[dict[str, Any]] = []
        for field in field_list:
            buckets: dict[str, dict[str, Any]] = {}
            missing = 0
            for item in observations:
                payload = item["payload"]
                raw = item.get(field)
                if raw is None or str(raw).strip() == "":
                    raw = payload.get(field, "")
                raw = _clean_value(raw)
                if not raw:
                    missing += 1
                    continue
                key = _norm_class(raw) if field.endswith("_class") else _norm_field_value(field, raw)
                if not key:
                    missing += 1
                    continue
                display = raw if len(raw) <= MAX_VALUE_CHARS else raw[:MAX_VALUE_CHARS].rstrip() + "…"
                bucket = buckets.setdefault(key, {
                    "key": key,
                    "value": display,
                    "value_truncated": len(raw) > MAX_VALUE_CHARS,
                    "count": 0, "studies": [], "evidence_ids": [],
                })
                bucket["count"] += 1
                study = studies.get(item["study_id"], {})
                study_label = item["study_id"] or "unknown"
                if len(bucket["studies"]) < 6 and study_label not in bucket["studies"]:
                    bucket["studies"].append(study_label)
                for evidence_id in item["evidence_ids"]:
                    if len(bucket["evidence_ids"]) < 8 and evidence_id not in bucket["evidence_ids"]:
                        bucket["evidence_ids"].append(evidence_id)
                if study.get("year") and not bucket.get("year"):
                    bucket["year"] = str(study.get("year"))
            if not buckets:
                matrix.append({"field": field, "label": ENTITY_FIELD_LABELS.get(field, field),
                               "status": "missing", "missing_count": missing, "values": []})
                continue
            values = sorted(buckets.values(), key=lambda value: value["count"], reverse=True)
            field_kind = "descriptive" if field in DESCRIPTIVE_FIELDS else "structured"
            if len(values) > 1:
                if field_kind == "descriptive":
                    # Free-text fields differ in wording even when the two
                    # papers agree on the finding; not a data conflict.
                    status = "varying"
                elif field == "mhc_allele" and _has_granularity_gap(values):
                    status = "granularity_gap"
                else:
                    status = "conflicting"
            elif values[0]["count"] > 1:
                status = "consistent"
            else:
                status = "single_source"
            entry = {
                "field": field,
                "label": ENTITY_FIELD_LABELS.get(field, field),
                "field_kind": field_kind,
                "status": status,
                "distinct_values": len(values),
                "covered_observations": sum(item["count"] for item in values),
                "missing_count": missing,
                "values": values[:5],
                "omitted_values": max(0, len(values) - 5),
            }
            if status == "granularity_gap":
                entry["note"] = (
                    "一方只给到 MHC 类别（如 MHC class I），另一方给到具体等位基因（如 H2-Kb）；"
                    "这不是矛盾，而是记录粒度不同，合并前需保留原文。"
                )
            matrix.append(entry)
            if status == "conflicting":
                conflicts.append(entry)

        study_ids = sorted({item["study_id"] for item in observations if item["study_id"]})
        return {
            "matched": 1, "match_type": matched_by,
            "entity": {
                "entity_id": str(entity["peptide_id"]),
                "sequence": entity["sequence_display"] or entity["sequence_normalized"],
                "length": entity["peptide_length"],
            },
            "observation_count": len(observations),
            "study_count": len(study_ids),
            "studies": [
                {
                    "study_id": study_id,
                    "title": studies.get(study_id, {}).get("title", ""),
                    "journal": studies.get(study_id, {}).get("journal", ""),
                    "year": str(studies.get(study_id, {}).get("year") or ""),
                }
                for study_id in study_ids[:30]
            ],
            "fields": matrix,
            "conflict_fields": [item["field"] for item in conflicts],
            "granularity_fields": [item["field"] for item in matrix if item["status"] == "granularity_gap"],
            "varying_fields": [item["field"] for item in matrix if item["status"] == "varying"],
            "consistent_fields": [item["field"] for item in matrix if item["status"] == "consistent"],
            "single_source_fields": [item["field"] for item in matrix if item["status"] == "single_source"],
            "missing_fields": [item["field"] for item in matrix if item["status"] == "missing"],
            "note": (
                "比较前已归一化大小写、空白、连字符、斜杠、上下标与短括号注释，分类值按受控词表别名归一。"
                "conflicting 指结构化字段取值不同，需保留并人工判定；granularity_gap 指一方只给类别、另一方给到等位基因；"
                "varying 指自由文本字段措辞不同，不等于结论冲突。"
            ),
        }
    finally:
        conn.close()


def classifier_status_tool() -> dict[str, Any]:
    backend = _backend()
    status = backend["classifier_status"](backend["artifact_dir"]())
    return {
        "artifact_dir": str(backend["artifact_dir"]()),
        "status": status,
    }


def peptide_literature_pipeline(query: str, sources: list[str] | None = None,
                                max_records: int = 200, provider: str = "openai",
                                model: str = "", base_url: str = "",
                                protocol: str = "auto", create_extraction_task: bool = True) -> dict[str, Any]:
    term = str(query or "").strip()
    if not term:
        raise ValueError("peptide_literature_pipeline 需要提供检索主题")
    backend = _backend()
    result = backend["run_literature_pipeline"](
        term,
        sources=list(sources or ["pubmed", "europepmc", "crossref", "openalex"]),
        search_id=None,
        data_profile="peptide_observation",
        download_open_access=True,
        create_extraction_task=bool(create_extraction_task),
        max_records=max(1, min(int(max_records or 1000), 1000)),
        processing_mode="unprocessed",
        candidate_ids=None,
        provider_name=str(provider or "openai"),
        model=str(model or "") or None,
        base_url=str(base_url or "") or None,
        protocol=str(protocol or "auto") or "auto",
        reasoning_effort=None,
        conversation_id="",
        parent_run_id="",
        progress_callback=None,
        pause_callback=None,
        cancel_callback=None,
    )
    return {"query": term, "result": result if isinstance(result, dict) else {"message": str(result)}}


def _load_cases(path: str) -> list[dict[str, Any]]:
    target = workspace.safe_path(path, must_exist=True)
    if target.suffix.lower() == ".jsonl":
        cases = []
        for line in target.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                value = json.loads(line)
            except Exception:
                continue
            if isinstance(value, dict):
                cases.append(value)
        return cases
    if target.suffix.lower() == ".json":
        value = json.loads(target.read_text(encoding="utf-8", errors="replace"))
        return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []
    if target.suffix.lower() == ".csv":
        with target.open("r", encoding="utf-8-sig", newline="") as handle:
            return [dict(row) for row in csv.DictReader(handle)]
    raise ValueError("评测文件仅支持 .jsonl、.json 或 .csv")


def _id_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str):
        return [item.strip() for item in re.split(r"[|;,]", value) if item.strip()]
    return []


def evaluate_domain_agent(cases_path: str, k: int = 5) -> dict[str, Any]:
    """Evaluate retrieval, extraction and evidence metrics from a case file."""
    cases = _load_cases(cases_path)
    retrieval_recall = []
    evidence_precision = []
    field_hits = []
    field_total = 0
    for case in cases:
        expected_records = _id_list(case.get("expected_record_ids") or case.get("expected_ids"))
        predicted_records = _id_list(case.get("predicted_record_ids") or case.get("predicted_ids"))
        if expected_records:
            hit = len(set(expected_records) & set(predicted_records[: max(1, int(k or 5))]))
            retrieval_recall.append(hit / len(expected_records))
        expected_evidence = _id_list(case.get("expected_evidence_ids"))
        predicted_evidence = _id_list(case.get("predicted_evidence_ids"))
        if predicted_evidence:
            hit = len(set(expected_evidence) & set(predicted_evidence))
            evidence_precision.append(hit / len(predicted_evidence))
        expected_fields = case.get("expected_fields")
        predicted_fields = case.get("predicted_fields")
        if isinstance(expected_fields, dict) and isinstance(predicted_fields, dict):
            for key, value in expected_fields.items():
                field_total += 1
                if str(predicted_fields.get(key) or "").strip() == str(value or "").strip():
                    field_hits.append(1)
                else:
                    field_hits.append(0)

    def mean(values: list[float]) -> float:
        return round(sum(values) / len(values), 4) if values else 0.0

    return {
        "cases": len(cases),
        "retrieval_recall_at_k": mean(retrieval_recall),
        "evidence_precision": mean(evidence_precision),
        "field_extraction_accuracy": mean([float(item) for item in field_hits]),
        "field_count": field_total,
        "note": "评测指标来自本地标注用例；字段为空的维度不参与平均。",
    }


# ---------------------------------------------------------------------------
# Full-text search over curated observations.
#
# The legacy quick search uses LIKE on a handful of columns, so a term such as
# "granzyme B" inside a payload note or a paper title is invisible.  A sidecar
# FTS5 index keeps the curation database untouched while giving substring,
# phrase and prefix search over every payload field plus study metadata.
# ---------------------------------------------------------------------------

SEARCH_INDEX_NAME = "gui_curation_search.sqlite"


def _search_db_path() -> Path:
    conn = _connect()
    try:
        rows = conn.execute("PRAGMA database_list").fetchall()
        for row in rows:
            name = str(row[1] or "")
            file_name = str(row[2] or "")
            if name == "main" and file_name:
                return Path(file_name).resolve().with_name(SEARCH_INDEX_NAME)
    finally:
        conn.close()
    raise FileNotFoundError("无法确定主数据库路径，无法建立全文索引")


def _flat_text(value: Any, prefix: str = "") -> list[str]:
    """Flatten nested payload values into searchable ``key: value`` strings."""
    parts: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            label = f"{prefix}.{key}" if prefix else str(key)
            parts.extend(_flat_text(item, label))
    elif isinstance(value, (list, tuple)):
        for item in value:
            parts.extend(_flat_text(item, prefix))
    else:
        text = _clean_value(value)
        if text:
            parts.append(f"{prefix}: {text}" if prefix else text)
    return parts


def ensure_fulltext_index(force: bool = False) -> dict[str, Any]:
    """Build or reuse the sidecar FTS5 index; return its build status."""
    db_path = _search_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS index_meta "
            "(key TEXT PRIMARY KEY, value TEXT)"
        )
        try:
            conn.execute(
                "CREATE VIRTUAL TABLE obs_fts USING fts5("
                "sequence, study, content, tokenize='trigram case_sensitive 0'"
                ")"
            )
        except sqlite3.OperationalError:
            pass  # already present
        conn.execute(
            "CREATE TABLE IF NOT EXISTS obs_meta ("
            "rowid INTEGER PRIMARY KEY, candidate_id TEXT, entity_id TEXT, "
            "sequence TEXT, study_id TEXT, primary_class TEXT, source TEXT, "
            "journal TEXT, source_reference TEXT, evidence_ids TEXT)"
        )
        source = _connect()
        try:
            fingerprint_rows = source.execute(
                "SELECT (SELECT count(*) FROM candidate_observations), "
                "(SELECT count(*) FROM peptide_entities), "
                "(SELECT count(*) FROM studies), "
                "(SELECT coalesce(max(created_at), '') FROM candidate_observations), "
                "(SELECT coalesce(max(updated_at), '') FROM peptide_entities)"
            ).fetchone()
            fingerprint = "|".join(str(item) for item in fingerprint_rows)
            if not force:
                row = conn.execute(
                    "SELECT value FROM index_meta WHERE key='fingerprint'"
                ).fetchone()
                count = conn.execute("SELECT count(*) FROM obs_fts").fetchone()[0]
                if row and str(row[0]) == fingerprint and count:
                    return {
                        "path": str(db_path), "rebuilt": False,
                        "documents": int(count), "fingerprint": fingerprint,
                    }
            rows = source.execute(
                "SELECT c.candidate_id, c.study_id, c.source_database, c.journal, "
                "c.source_reference, c.payload_json, c.provisional_class, "
                "c.confirmed_class, c.evidence_ids, "
                "coalesce(s.title, '') AS study_title, "
                "coalesce(s.journal, '') AS study_journal "
                "FROM candidate_observations c "
                "LEFT JOIN studies s ON s.study_id = c.study_id "
                "ORDER BY c.candidate_id"
            ).fetchall()
            sequences: dict[str, list[str]] = {}
            for entity_id, candidate_id, seq in source.execute(
                "SELECT e.peptide_id, e.candidate_id, "
                "coalesce(p.sequence_display, p.sequence_normalized, '') "
                "FROM peptide_observation_entities e "
                "LEFT JOIN peptide_entities p ON p.peptide_id=e.peptide_id "
                "WHERE e.candidate_id IS NOT NULL AND e.candidate_id <> ''"
            ):
                sequences.setdefault(str(candidate_id), []).append(str(seq or ""))
        finally:
            source.close()
        conn.execute("DELETE FROM obs_fts")
        conn.execute("DELETE FROM obs_meta")
        for row in rows:
            keys = row.keys() if hasattr(row, "keys") else []
            def cell(name: str, index: int) -> str:
                if keys and name in keys:
                    return str(row[name] or "")
                return str(row[index] or "")
            candidate_id = cell("candidate_id", 0)
            study_id = cell("study_id", 1)
            source_name = cell("source_database", 2)
            journal = cell("journal", 3) or cell("study_journal", 10)
            reference = cell("source_reference", 4)
            payload = _load_payload(cell("payload_json", 5))
            primary_class = cell("confirmed_class", 7) or cell("provisional_class", 6)
            evidence_ids = cell("evidence_ids", 8)
            study_title = cell("study_title", 9)
            seqs = [item for item in sequences.get(candidate_id, []) if item]
            payload_text = " | ".join(_flat_text(payload))
            searchable = " | ".join(filter(None, [
                " ".join(seqs), study_id, study_title, journal,
                source_name, reference, payload_text,
                primary_class, evidence_ids,
            ]))
            cursor = conn.execute(
                "INSERT INTO obs_fts(sequence, study, content) VALUES (?, ?, ?)",
                (" ".join(seqs), f"{study_id} {study_title} {journal}", searchable),
            )
            conn.execute(
                "INSERT INTO obs_meta(rowid, candidate_id, entity_id, sequence, "
                "study_id, primary_class, source, journal, source_reference, evidence_ids) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (cursor.lastrowid, candidate_id, "", " ".join(seqs), study_id,
                 primary_class, source_name, journal, reference, evidence_ids),
            )
        conn.execute(
            "INSERT OR REPLACE INTO index_meta(key, value) VALUES ('fingerprint', ?)",
            (fingerprint,),
        )
        conn.execute(
            "INSERT OR REPLACE INTO index_meta(key, value) VALUES ('built_at', ?)",
            (time.strftime("%Y-%m-%dT%H:%M:%S"),),
        )
        conn.commit()
        return {
            "path": str(db_path), "rebuilt": True,
            "documents": len(rows), "fingerprint": fingerprint,
        }
    finally:
        conn.close()


def _fts_expression(query: str, mode: str) -> tuple[str, str]:
    """Return (MATCH expression, fallback LIKE) for a user query."""
    # Keep allele punctuation (A*02:01) inside one token; splitting on ':'
    # would turn an exact HLA query into three unrelated words.
    tokens = [item for item in re.findall(r"[\w\u4e00-\u9fff*.:/\-]+", str(query or "")) if item]
    if not tokens:
        raise ValueError("search_peptides_fulltext 需要提供查询词")
    escaped = [item.replace('"', '""') for item in tokens]
    if mode == "prefix":
        expression = " AND ".join(f'"{item.rstrip("*")}"*' for item in escaped)
    elif mode == "any":
        expression = " OR ".join(f'"{item}"' for item in escaped)
    else:
        expression = '"' + " ".join(escaped) + '"'
    fallback = "%" + "%".join(tokens) + "%"
    return expression, fallback


def search_peptides_fulltext(query: str, limit: int = 50, mode: str = "phrase",
                             antigen_class: str = "", source: str = "") -> dict[str, Any]:
    """Search all payload fields, study metadata and peptide sequences.

    ``mode`` accepts ``phrase`` (default), ``any``, ``all`` and ``prefix``.
    Queries shorter than three characters use a LIKE fallback because the
    trigram tokenizer needs at least three characters for MATCH.
    """
    term = str(query or "").strip()
    if not term:
        raise ValueError("search_peptides_fulltext 需要提供查询词")
    method = str(mode or "phrase").strip().lower()
    if method not in {"phrase", "any", "all", "prefix"}:
        raise ValueError(f"不支持的检索模式：{method}")
    status = ensure_fulltext_index()
    expression, fallback = _fts_expression(term, method)
    conn = sqlite3.connect(str(_search_db_path()))
    conn.row_factory = sqlite3.Row
    try:
        min_limit = max(1, min(int(limit or 50), 500))
        params: list[Any] = []
        sql = (
            "SELECT f.rowid AS rowid, m.*, "
            "snippet(obs_fts, 2, '[', ']', ' … ', 14) AS snippet "
            "FROM obs_fts f JOIN obs_meta m ON m.rowid=f.rowid "
        )
        conditions = []
        if len(term) >= 3:
            conditions.append("obs_fts MATCH ?")
            params.append(expression)
        else:
            conditions.append("f.content LIKE ?")
            params.append(fallback)
        class_filter = _normalise_class(antigen_class)
        source_filter = _normalise_filter(source)
        if class_filter:
            conditions.append("m.primary_class LIKE ?")
            params.append(f"%{class_filter}%")
        if source_filter:
            conditions.append("(m.source LIKE ? OR m.journal LIKE ?)")
            params.extend([f"%{source_filter}%", f"%{source_filter}%"])
        if conditions:
            sql += " WHERE " + " AND ".join(conditions)
        sql += " LIMIT ?"
        params.append(min_limit)
        try:
            rows = conn.execute(sql, params).fetchall()
            used = "fts5" if len(term) >= 3 else "like_fallback"
        except sqlite3.OperationalError:
            # Some query syntaxes are not accepted by the trigram tokenizer;
            # degrade to substring search rather than failing the whole turn.
            rows = conn.execute(
                "SELECT f.rowid AS rowid, m.*, '' AS snippet "
                "FROM obs_fts f JOIN obs_meta m ON m.rowid=f.rowid "
                "WHERE f.content LIKE ? LIMIT ?",
                (fallback, min_limit),
            ).fetchall()
            used = "like_fallback"
        records = []
        for row in rows:
            evidence_ids = _id_list(row["evidence_ids"])
            records.append({
                "candidate_id": row["candidate_id"],
                "sequence": row["sequence"],
                "study_id": row["study_id"],
                "primary_class": row["primary_class"],
                "source": row["source"],
                "journal": row["journal"],
                "source_reference": row["source_reference"],
                "evidence_ids": evidence_ids,
                "snippet": _truncate_text(row["snippet"], 260),
            })
        return {
            "query": term, "mode": method, "engine": used,
            "count": len(records), "records": records,
            "index_documents": status["documents"],
            "note": (
                "全文索引覆盖 payload 全部字段、研究标题/期刊与肽序列；"
                "结果是候选观察，正式结论仍需证据核验。"
            ),
        }
    finally:
        conn.close()


def _id_list(raw: Any) -> list[str]:
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        value = re.split(r"[;,|]", str(raw or ""))
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if str(item).strip()]


def _truncate_text(text: Any, limit: int = 260) -> str:
    value = str(text or "")
    return value if len(value) <= limit else value[:limit] + "…"

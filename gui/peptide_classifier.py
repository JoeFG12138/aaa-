"""Train a weakly supervised, self-training peptide-origin classifier."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from collections import defaultdict
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any


CLASS_KEYS = (
    "point_mutation",
    "frameshift_mutation",
    "protein_specific_modification",
    "noncoding_region_encoded",
    "canonical_protein_derived",
)
CLASS_PARENTS = {
    "point_mutation": "gene_mutation_derived",
    "frameshift_mutation": "gene_mutation_derived",
    "protein_specific_modification": "non_gene_mutation_derived",
    "noncoding_region_encoded": "non_gene_mutation_derived",
    "canonical_protein_derived": "non_gene_mutation_derived",
}
CLASSIFIER_FORMAT_VERSION = 4
CLASSIFIER_NAME = "peptide-origin-agent-context-self-training"
CLASSIFIER_CONFIG_VERSION = "char2-5-c4"
MIN_EXAMPLES_PER_CLASS = 10
# Three independently reviewed papers is the current minimum for a leaf class.
# The readiness report exposes the threshold so the lower coverage of rare
# origins remains visible while additional source papers are collected.
MIN_PAPERS_PER_CLASS = 3
CV_FOLDS = 3
MIN_PROBABILITY = 0.70
MIN_PROBABILITY_MARGIN = 0.15
SELF_TRAINING_THRESHOLD = 0.90
SELF_TRAINING_MARGIN = 0.20
SELF_TRAINING_MAX_ITERATIONS = 8
SELF_TRAINING_MAX_PER_CLASS_PER_ITERATION = 50

_CLASS_OUTPUT_FIELDS = {
    "provisional_class", "confirmed_class", "classification_status",
    "classification_basis", "classification_confidence", "classification_rationale",
    "classification_parent", "antigen_source_class", "source_class", "origin_class",
    "peptide_origin_class", "classification", "antigen_class",
}

# Only extracted source, peptide, and experiment fields enter the model.
# Human/Agent class decisions and their rationales are deliberately excluded.
FEATURE_FIELDS = (
    # Keep the current entity identity available to evidence rules. Without
    # it, a broad quote can contribute a modification marker belonging to a
    # neighbouring peptide in the same paper.
    "peptide_sequence",
    "peptide",
    "peptide_type",
    "peptide_length",
    "research_use",
    "study_purpose",
    "information_confidence",
    "field_uncertainty",
    "source_gene",
    "source_protein",
    "source_transcript",
    "mutation",
    "mutation_type",
    "genomic_origin",
    "noncoding_region",
    "post_translational_modification",
    "peptide_variant",
    "wild_type_peptide",
    "antigen_description",
    "original_origin_text",
    "mhc_class",
    "mhc_allele",
    "assay",
    "assay_method",
    "experiment",
    "binding_outcome_as_reported",
    "binding_affinity",
    "immunogenicity_result",
    "functional_result",
    "cytotoxicity_result",
    # Candidate-specific source evidence is safe to use as a feature.  The
    # generated evidence_tags field is excluded because it can contain the
    # target class itself and would leak the label into training.
    "classification_quote",
)

SOURCE_RULE_PATTERNS = {
    "noncoding_region_encoded": re.compile(
        r"uPeptide|uORF|dORF|altORF|lncRNA|long non[- ]coding|non[- ]coding|"
        r"noncHLA|non-protein-coding|presumed non[- ]coding|antisense RNA|"
        r"LINE[/ -]L2|transposable element|LTR peptide|retroelement|HERV|"
        r"EVA003|MCPH1-AS1|HAGLROS|MIR205HG|MTCYBP18|ZNF271P|TMEM254-AS1|"
        r"alternative ORF|downstream ORF|cryptic ORF|5.?UTR|3.?UTR",
        re.IGNORECASE,
    ),
    "frameshift_mutation": re.compile(
        r"frameshift|frame[- ]?shift|\bFSP\b|microsatellite instability|"
        r"\bMSI[- ]?H\b|indel(?:s)?|\.[A-Z]\d+fs\b|"
        r"alternative[- ]reading[- ]frame|替代阅读框|移码",
        re.IGNORECASE,
    ),
    "protein_specific_modification": re.compile(
        r"(?<!non-)(?:phosphorylat(?:ed|ion)|phosphopeptide)|"
        r"phospho[- ]?(?:site|residue|[YST]\d*)\b|"
        r"glycosylat(?:ed|ion)|glycopeptide|citrullinat(?:ed|ion)|"
        r"acetylat(?:ed|ion)|methylat(?:ed|ion)|deamidat(?:ed|ion)|"
        r"oxidat(?:ed|ion)|post[- ]translational|\bPTM\b|"
        r"modified residue|modification|糖基化|糖基化肽|"
        r"瓜氨酸化|乙酰化|翻译后修饰|修饰残基|(?<!非)磷酸化|"
        r"(?:\([pP][STY]\)|\[[pP][STY]\])",
        re.IGNORECASE,
    ),
    "point_mutation": re.compile(
        r"point mutation|missense|somatic mutation|single[- ]nucleotide variant|"
        r"SNV[- ]?(?:derived|mutation)|substitution|"
        r"p\.[A-Z][0-9]+[A-Z]|"
        r"\b(?:KRAS|TP53|BRAF)[A-Z]?[0-9]+[A-Z]\b|\bmutant\b|突变肽|突变体",
        re.IGNORECASE,
    ),
}

_SOURCE_RULE_FIELDS = {
    "peptide_sequence",
    "peptide",
    "classification_quote",
    "source_gene",
    "source_protein",
    "source_transcript",
    "mutation",
    "mutation_type",
    "genomic_origin",
    "noncoding_region",
    "post_translational_modification",
    "peptide_variant",
    "wild_type_peptide",
    "peptide_type",
    "antigen_description",
    "source_evidence",
}


def _flatten(value: Any) -> str:
    if isinstance(value, dict):
        return " ".join(f"{key} {item}" for key, item in value.items() if item is not None)
    if isinstance(value, (list, tuple, set)):
        return " ".join(_flatten(item) for item in value if item is not None)
    if value is None:
        return ""
    return " ".join(str(value).split())


def _candidate_source_text(text: str) -> str:
    """Keep source-bearing fields tied to the current peptide.

    Agent context and ``original_origin_text`` can contain broad paper-level
    discussion.  Those passages are useful model features but are too broad
    for deterministic overrides, so source rules only inspect the candidate's
    extracted source fields and quoted evidence.
    """
    raw = str(text or "")
    kept: list[str] = []
    for line in raw.splitlines():
        field, separator, _ = line.partition(":")
        if separator and field.strip() in _SOURCE_RULE_FIELDS:
            kept.append(line)
    return "\n".join(kept) or raw


def _parse_source_fields(text: str) -> dict[str, list[str]]:
    """Parse wrapped candidate fields without losing continuation lines."""
    fields: dict[str, list[str]] = defaultdict(list)
    current_field = ""
    for line in str(text or "").splitlines():
        field, separator, value = line.partition(":")
        field_name = field.strip()
        if separator and field_name in (set(_SOURCE_RULE_FIELDS) | set(FEATURE_FIELDS) | {
            "original_origin_text", "agent_intermediate_understanding",
        }):
            current_field = field_name
            fields[current_field].append(value)
        elif current_field:
            fields[current_field][-1] += "\n" + line
    return fields


def source_rule_hits(text: str) -> dict[str, int]:
    """Count explicit origin markers in candidate-specific extracted text."""
    raw = str(text or "")
    fields = _parse_source_fields(raw)

    sequence = next(
        (item.strip() for field in ("peptide_sequence", "peptide")
         for item in fields.get(field, []) if item.strip()),
        "",
    )

    def localise_quote(value: str) -> str:
        """Keep only the source window around this candidate's sequence."""
        if not sequence or not value:
            return value
        variants = [re.sub(r"\s+", "", sequence)]
        bare = re.sub(r"\([^)]*\)|\[[^]]*\]|\{[^}]*\}", "", variants[0])
        bare = re.sub(r"[^A-Za-z]", "", bare)
        if bare and bare not in variants:
            variants.append(bare)
        for variant in variants:
            if not variant:
                continue
            match = re.search(
                r"(?<![A-Za-z])" + r"\s*".join(re.escape(char) for char in variant)
                + r"(?![A-Za-z])", value, flags=re.IGNORECASE,
            )
            if match:
                return value[max(0, match.start() - 180):min(len(value), match.end() + 320)]
        return value

    def joined(names: set[str], *, fallback: bool = True) -> str:
        pieces = []
        for field, values in fields.items():
            if field not in names:
                continue
            for item in values:
                pieces.append(localise_quote(item) if field == "classification_quote" else item)
        value = "\n".join(pieces)
        return value or (_candidate_source_text(raw) if fallback else "")

    values_by_class = {
        "noncoding_region_encoded": joined({
            "classification_quote", "genomic_origin", "noncoding_region",
            "source_transcript", "source_evidence", "mutation", "peptide_type",
            "antigen_description",
        }),
        "frameshift_mutation": joined({
            "classification_quote", "mutation", "mutation_type",
            "genomic_origin", "source_evidence", "peptide_variant",
            "wild_type_peptide", "peptide_type",
        }),
        "protein_specific_modification": joined({
            "classification_quote", "post_translational_modification",
            "source_evidence", "peptide_variant", "wild_type_peptide", "mutation",
            "peptide_type",
        }),
        "point_mutation": joined({
            "classification_quote", "source_evidence", "mutation", "peptide_type",
            "peptide_variant", "wild_type_peptide",
        }),
    }
    # A paper can discuss a modified epitope beside its unmodified control.
    # Modification rules require an entity-level marker, not a paper-level
    # word that happens to occur in the quote.
    explicit_modification = re.search(
        r"phosphorylat|phosphopeptide|phospho[- ]?(?:site|residue)|"
        r"glycosylat|glycopeptide|citrullinat|acetylat|methylat|deamidat|oxidat|"
        r"post[- ]translational|"
        r"modified residue|modification|\bPTM\b|翻译后修饰|修饰|磷酸化|"
        r"糖基化|瓜氨酸化|乙酰化|\([pP][STY]\)|\[[pP][STY]\]|"
        r"\((?:E7P|OSE|[A-Za-z]{1,3}P)\)|\[(?:E7P|OSE|[A-Za-z]{1,3}P)\]",
        "\n".join(
            item for field_name in (
                "peptide_type", "post_translational_modification",
                "peptide_variant", "mutation", "peptide_sequence", "peptide",
            ) for item in fields.get(field_name, [])
        ),
        flags=re.IGNORECASE,
    )
    explicit_unmodified = re.search(
        r"wild[- ]?type|unmodified|non[- ]?phosphorylated|nonphosphorylated|"
        r"dephosphorylat|(?<!non[- ])canonical|野生型|未修饰|未磷酸化|非磷酸化|经典蛋白",
        "\n".join(
            item for field_name in ("peptide_type", "peptide_variant", "wild_type_peptide")
            for item in fields.get(field_name, [])
        ),
        flags=re.IGNORECASE,
    )
    unmodified_entity = bool(explicit_unmodified and not re.search(
        r"\([pP][STY]\)|\[[pP][STY]\]|phospho|glyco|citrull|acetyl|修饰|磷酸|糖基|瓜氨酸|乙酰",
        sequence,
        flags=re.IGNORECASE,
    ))
    if unmodified_entity:
        explicit_modification = None
    if unmodified_entity:
        values_by_class["protein_specific_modification"] = ""
    elif not explicit_modification:
        values_by_class["protein_specific_modification"] = joined({
            "post_translational_modification", "peptide_variant", "peptide_type",
        }, fallback=False)
    hits = {
        label: len(pattern.findall(values_by_class.get(label, "")))
        for label, pattern in SOURCE_RULE_PATTERNS.items()
    }
    if explicit_modification and not unmodified_entity:
        # A candidate-level modification annotation such as ``(E7P)`` may be
        # present without the word phospho in the short local quote. Treat it
        # as two independent source markers for the deterministic override.
        hits["protein_specific_modification"] = max(
            hits.get("protein_specific_modification", 0), 2
        )
    return hits


def apply_evidence_source_rules(text: str, predicted: str) -> tuple[str, dict[str, int], str]:
    """Apply high-precision source rules after the statistical prediction.

    A single explicit noncoding marker is sufficient because this class is
    otherwise systematically swallowed by the canonical class.  Other source
    rules require two independent markers and never override a tied result.
    """
    hits = source_rule_hits(text)
    fields = _parse_source_fields(text)
    # Explicit WT/unmodified/canonical entity markers identify a canonical
    # control even when the same paper also contains mutant peptides. Do not
    # use ``wild_type_peptide`` alone here: mutant candidates commonly carry
    # the WT sequence as a comparison field.
    entity_fields = {
        "peptide_type", "peptide_variant", "antigen_description",
        "source_protein", "source_gene", "mutation", "mutation_type",
        "genomic_origin", "noncoding_region", "post_translational_modification",
    }
    entity_lines = [value for field, values in fields.items() if field in entity_fields for value in values]
    quote_lines = [value for field, values in fields.items()
                   if field in {"classification_quote", "source_evidence"}
                   for value in values]
    entity_text = "\n".join(entity_lines)
    # ``mutation_type`` is sometimes a generic field emitted by the Agent for
    # a protease-cleavage table.  It describes the table or experiment rather
    # than the current peptide's biological origin.  Keep it available in the
    # serialized evidence, but do not let it create a point-mutation label.
    mutation_origin_text = "\n".join(
        value for field, values in fields.items()
        if field in entity_fields and field != "mutation_type"
        for value in values
    )
    proteolytic_entity = bool(re.search(
        r"proteolytic|protease cleavage|cleavage product|酶切|蛋白酶切割|切割产物",
        entity_text,
        flags=re.IGNORECASE,
    ))
    # Classification quotes are the narrowest candidate-level evidence.  Use
    # only a bounded window around this sequence when a quote contains a
    # whole table, so neighbouring rows cannot donate a mutation marker.
    sequence_for_quote = next(
        (value.strip() for field, values in fields.items()
         if field in {"peptide_sequence", "peptide"}
         for value in values if value.strip()),
        "",
    )
    bare_sequence_for_quote = re.sub(r"[^A-Za-z]", "", sequence_for_quote)
    quote_entity_parts: list[str] = []
    if bare_sequence_for_quote:
        quote_pattern = re.compile(
            r"(?<![A-Za-z])" + r"\s*".join(
                re.escape(char) for char in bare_sequence_for_quote
            ) + r"(?![A-Za-z])",
            flags=re.IGNORECASE,
        )
        for quote in fields.get("classification_quote", []):
            matches = list(quote_pattern.finditer(quote))
            if matches:
                for match in matches[:3]:
                    quote_entity_parts.append(
                        quote[max(0, match.start() - 180):min(len(quote), match.end() + 240)]
                    )
            elif len(quote) < 1200:
                quote_entity_parts.append(quote)
    quote_entity_text = "\n".join(quote_entity_parts)
    mutation_origin_text_with_quote = "\n".join(
        part for part in (mutation_origin_text, quote_entity_text) if part
    )
    quoted_source_text = "\n".join(quote_lines)
    canonical_marker = re.search(
        r"wild[- ]?type|\bWT\b|unmodified|non[- ]?phosphorylated|"
        r"nonphosphorylated|dephosphorylated|(?<!non[- ])canonical(?: protein)?|"
        r"protein[- ]derived|antigen[- ]derived|source peptide|"
        r"melanoma[- ]associated antigen|野生型|未修饰|未磷酸化|非磷酸化|"
        r"经典蛋白|蛋白来源|蛋白衍生|来源肽|抗原来源肽|黑色素瘤相关抗原",
        entity_text,
        flags=re.IGNORECASE,
    )
    direct_noncoding_marker = re.search(
        r"non[- ]?coding|noncoding|lncRNA|d?ORF|altORF|"
        r"transposable element|retroelement|LTR peptide|非编码|隐匿阅读框|替代阅读框",
        entity_text,
        flags=re.IGNORECASE,
    )
    # Wrapped source evidence may contain the decisive origin phrase even
    # when the Agent stored it on a later line. Keep an explicit canonical
    # entity row from being overwritten by a neighbouring LTR/ORF discussion.
    if hits.get("noncoding_region_encoded", 0) >= 1 and (
        not canonical_marker or direct_noncoding_marker
    ):
        return "noncoding_region_encoded", hits, "noncoding_source_marker"
    # Some papers explain a source mutation in a figure or results passage
    # rather than repeating it in the table row. If the current entity is a
    # named neopeptide and its wrapped evidence contains multiple frameshift
    # markers, use that evidence. Controls such as CMV peptides share the
    # same paper-level passage and must remain unclassified.
    frameshift_entity = re.search(
        r"neo(?:antigen|peptide)|dNPM1|alternative[- ]reading[- ]frame|"
        r"移码|移码肽",
        entity_text,
        flags=re.IGNORECASE,
    )
    control_entity = re.search(
        r"\bCMV\b|control\s+(?:TCR|peptide)|positive\s+control|negative\s+control|"
        r"对照",
        entity_text,
        flags=re.IGNORECASE,
    )
    if hits.get("frameshift_mutation", 0) >= 2 and frameshift_entity and not control_entity:
        return "frameshift_mutation", hits, "frameshift_source_evidence"
    # Entity-level source markers take precedence over a low-confidence model
    # margin. This is especially important for frameshift tables where the
    # local row may contain only one literal ``frameshift`` token.
    if re.search(
        r"frameshift|frame[- ]?shift|\bFS(?:\s*[(-]|P\b)|\bindel\b|"
        r"microsatellite instability|\bMSI[- ]?H\b|移码|插入缺失",
        entity_text,
        flags=re.IGNORECASE,
    ) and not re.search(
        r"phospho|glyco|citrull|acetyl|non[- ]?coding|lncRNA|ORF|"
        r"磷酸|糖基|修饰|非编码|替代阅读框",
        entity_text,
        flags=re.IGNORECASE,
    ):
        return "frameshift_mutation", hits, "explicit_frameshift_marker"
    # A compact mutation notation is only decisive when it is tied to an
    # origin statement (``Q157R mutation``/``Y220C-derived``).  This avoids
    # treating TCR names such as ``A3V`` or a generic table field as peptide
    # mutations.  Proteolytic entities are explicitly excluded here.
    explicit_variant_context = re.search(
        r"(?:mutation|neoantigen|variant|突变|突变体|来源)"
        r"[^\n]{0,70}\b(?:p\.)?[A-Z][0-9]+[A-Z]\b|"
        r"\b(?:p\.)?[A-Z][0-9]+[A-Z]\b\s*(?:[- ]?derived|来源)|"
        r"\b(?:KRAS|TP53|BRAF|NRAS|IDH|U2AF1|POLE)[A-Za-z]?\s*"
        r"(?:p\.)?[A-Z][0-9]+[A-Z]\b",
        mutation_origin_text_with_quote,
        flags=re.IGNORECASE,
    )
    point_origin_marker = re.search(
        r"point mutation|missense|SNV|single[- ]nucleotide|substitution|"
        r"\b(?:KRAS|TP53|BRAF|NRAS|IDH)[A-Za-z]?\d+[A-Z]\b|"
        r"点突变|错义|突变肽|突变体",
        mutation_origin_text_with_quote,
        flags=re.IGNORECASE,
    ) or re.search(r"\bmutant\b", mutation_origin_text, flags=re.IGNORECASE) or explicit_variant_context
    if point_origin_marker and not proteolytic_entity and not re.search(
        r"frameshift|frame[- ]?shift|phospho|glyco|citrull|acetyl|"
        r"non[- ]?coding|lncRNA|ORF|移码|修饰|非编码|替代阅读框",
        mutation_origin_text,
        flags=re.IGNORECASE,
    ):
        return "point_mutation", hits, "explicit_point_marker"
    noncanonical_marker = re.search(
        r"mutant|mutation|missense|SNV|point|frameshift|indel|"
        r"phospho|glyco|citrull|acetyl|non[- ]?coding|lncRNA|ORF|"
        r"突变|移码|修饰|非编码|替代阅读框",
        entity_text,
        flags=re.IGNORECASE,
    )
    # ``non-phosphorylated`` contains the substring ``phospho`` but denotes
    # the unmodified control state. Remove explicit negations before testing
    # for a true modification marker.
    noncanonical_entity_text = re.sub(
        r"non[- ]?phosphorylated|nonphosphorylated|dephosphorylated|"
        r"非磷酸化|未磷酸化",
        "",
        entity_text,
        flags=re.IGNORECASE,
    )
    true_noncanonical_marker = re.search(
        r"mutant|mutation|missense|SNV|point|frameshift|indel|"
        r"phospho|glyco|citrull|acetyl|methyl|deamid|oxid|"
        r"non[- ]?coding|lncRNA|ORF|"
        r"突变|移码|修饰|磷酸|糖基|甲基|脱酰胺|氧化|非编码|替代阅读框",
        noncanonical_entity_text,
        flags=re.IGNORECASE,
    )
    if canonical_marker and not true_noncanonical_marker:
        return "canonical_protein_derived", hits, "explicit_canonical_marker"
    direct_source = any(
        separator and field.strip() in {"source_protein", "source_gene"} and value.strip()
        for line in str(text or "").splitlines()
        for field, separator, value in [line.partition(":")]
    )
    if direct_source and not true_noncanonical_marker:
        return "canonical_protein_derived", hits, "explicit_source_protein"
    # Mimetic peptides in a peptide table can still be derived from a normal
    # canonical protein. Use only the source label on the same quoted table
    # row, so a paper-level mention of a mimetic peptide cannot relabel an
    # unrelated mutant or modified entity.
    if re.search(r"mimetic\s+peptide|模拟肽", entity_text, flags=re.IGNORECASE):
        sequence = next(
            (value.strip() for field, separator, value in (
                line.partition(":") for line in str(text or "").splitlines()
            ) if separator and field.strip() in {"peptide_sequence", "peptide"} and value.strip()),
            "",
        )
        bare_sequence = re.sub(r"[^A-Za-z]", "", sequence)
        if bare_sequence and quoted_source_text:
            sequence_pattern = r"\s*".join(re.escape(char) for char in bare_sequence)
            row_match = re.search(sequence_pattern, quoted_source_text, flags=re.IGNORECASE)
            if row_match:
                row_window = quoted_source_text[max(0, row_match.start() - 48):row_match.start()]
                has_mutant_source = re.search(
                    r"(?:KRAS|TP53|BRAF|NRAS|IDH)[A-Za-z]?\d+[A-Za-z]|"
                    r"mutant|mutation|G12D|G12C|G12V|突变|突变体",
                    row_window,
                    flags=re.IGNORECASE,
                )
                has_protein_source = re.search(
                    r"\b[A-Z][A-Z0-9]{2,9}\b",
                    row_window,
                )
                if has_protein_source and not has_mutant_source:
                    return "canonical_protein_derived", hits, "mimetic_canonical_source_row"
    # A table may place the source mutation marker immediately before the
    # current sequence (for example ``FS(-1) ... AEGRWPCWLLRAH``).  Resolve
    # that local row before considering a neighbouring canonical source row.
    # The window is deliberately bounded so frameshift rows from other
    # peptides in the same table cannot relabel this entity.
    frameshift_quote_text = quoted_source_text
    if frameshift_quote_text:
        sequence = next(
            (value.strip() for field, separator, value in (
                line.partition(":") for line in str(text or "").splitlines()
            ) if separator and field.strip() in {"peptide_sequence", "peptide"} and value.strip()),
            "",
        )
        bare_sequence = re.sub(r"[^A-Za-z]", "", sequence)
        if bare_sequence:
            sequence_pattern = r"(?<![A-Za-z])" + r"\s*".join(
                re.escape(char) for char in bare_sequence
            ) + r"(?![A-Za-z])"
            for row_match in re.finditer(sequence_pattern, frameshift_quote_text, flags=re.IGNORECASE):
                row_window = frameshift_quote_text[
                    max(0, row_match.start() - 110):
                    min(len(frameshift_quote_text), row_match.end() + 110)
                ]
                if re.search(
                    r"FS\s*[（(]\s*[−-]?[12]\s*[）)]|"
                    r"frameshift|frame[- ]?shift|\bFSP\b|"
                    r"coding mononucleotide|cMNR|移码肽|移码",
                    row_window,
                    flags=re.IGNORECASE,
                ) and not re.search(
                    r"negative control|positive control|control peptide|阴性对照|阳性对照|对照肽",
                    row_window,
                    flags=re.IGNORECASE,
                ):
                    return "frameshift_mutation", hits, "frameshift_source_row"

    # A canonical source row can also be explicit in a table such as
    # ``DOT1L 998–1006 (LPASPAHQL)`` while neighbouring rows contain the
    # phosphorylated or mutated counterparts. Match the current sequence to
    # the same row and ignore rows whose source label is explicitly prefixed
    # with ``p`` (phosphorylated) or carries a mutation marker.
    if quoted_source_text:
        sequence = next(
            (value.strip() for field, separator, value in (
                line.partition(":") for line in str(text or "").splitlines()
            ) if separator and field.strip() in {"peptide_sequence", "peptide"} and value.strip()),
            "",
        )
        bare_sequence = re.sub(r"[^A-Za-z]", "", sequence)
        if bare_sequence:
            source_row_pattern = (
                r"\b([A-Z][A-Z0-9]{2,9})\s+\d{3,4}\s*[\u2013-]\s*\d{3,4}"
                r"\s*\(\s*" + r"\s*".join(re.escape(char) for char in bare_sequence)
            )
            source_row = re.search(source_row_pattern, quoted_source_text, flags=re.IGNORECASE)
            if source_row:
                source_name = source_row.group(1)
                source_prefix = quoted_source_text[max(0, source_row.start() - 12):source_row.start()]
                if not re.search(
                    r"p$|mutant|mutation|phospho|glyco|citrull|acetyl|修饰|突变",
                    source_prefix + source_name,
                    flags=re.IGNORECASE,
                ):
                    return "canonical_protein_derived", hits, "canonical_source_row"
    # Some source tables omit residue coordinates and use a compact row such
    # as ``MAGEA3 EVDPIGHLY``. Match the current sequence to that row, while
    # rejecting rows whose source token contains an explicit mutation or PTM.
    if quoted_source_text:
        sequence = next(
            (value.strip() for field, separator, value in (
                line.partition(":") for line in str(text or "").splitlines()
            ) if separator and field.strip() in {"peptide_sequence", "peptide"} and value.strip()),
            "",
        )
        bare_sequence = re.sub(r"[^A-Za-z]", "", sequence)
        if bare_sequence:
            sequence_pattern = r"(?<![A-Za-z])" + r"\s*".join(
                re.escape(char) for char in bare_sequence
            ) + r"(?![A-Za-z])"
            for row_match in re.finditer(sequence_pattern, quoted_source_text, flags=re.IGNORECASE):
                row_prefix = quoted_source_text[max(0, row_match.start() - 48):row_match.start()]
                source_token = re.search(r"([A-Z][A-Z0-9]{2,9})(?:p\.[A-Z]\d+[A-Z])?\s*$", row_prefix)
                if not source_token:
                    continue
                if re.search(
                    r"p\.[A-Z]\d+[A-Z]|\.[A-Z]\d+[A-Z]|mutant|mutation|"
                    r"frameshift|phospho|glyco|citrull|acetyl|methyl|修饰|突变|移码",
                    row_prefix,
                    flags=re.IGNORECASE,
                ):
                    continue
                return "canonical_protein_derived", hits, "canonical_sequence_source_row"
    # Paper-level mutation passages often sit beside an unrelated control
    # peptide. Do not let those shared markers override the control's model
    # result.
    if control_entity:
        return str(predicted or ""), hits, "model"
    ranked = sorted(
        ((label, count) for label, count in hits.items() if count),
        key=lambda item: item[1], reverse=True,
    )
    if ranked and ranked[0][1] >= 2 and (
        len(ranked) == 1 or ranked[0][1] > ranked[1][1]
    ):
        return ranked[0][0], hits, "source_marker_pair"
    return str(predicted or ""), hits, "model"


def _compact_agent_context(agent_context: str) -> str:
    """Keep Agent field interpretations while dropping repeated paper quotes."""
    lines: list[str] = []
    for raw_line in str(agent_context or "").splitlines():
        line = raw_line.split("; cited text:", 1)[0].strip()
        if line:
            lines.append(line)
    return " ".join(lines)


def _compact_evidence_text(record: dict[str, Any], evidence_text: str) -> str:
    """Return small evidence windows around the current peptide sequence."""
    raw = str(evidence_text or "")
    if not raw:
        return ""
    sequence = re.sub(r"\s+", "", str(
        record.get("peptide") or record.get("peptide_sequence") or "",
    )).upper()
    if not sequence:
        return raw[:1200]
    sequence_pattern = re.compile(
        r"(?i)" + r"\W*".join(re.escape(char) for char in sequence)
    )
    blocks = re.split(r"(?=\[ev_[^\]]+\])", raw)
    excerpts: list[str] = []
    for block in blocks:
        if not block.strip():
            continue
        matches = list(sequence_pattern.finditer(block))
        for match in matches[:3]:
            start = max(0, match.start() - 600)
            end = min(len(block), match.end() + 900)
            excerpts.append(block[start:end])
    return "\n".join(dict.fromkeys(excerpts))[:6000]


def build_agent_understanding_text(stages: dict[str, Any] | None) -> str:
    """Serialize structured Agent stage facts without exposing its class decision."""
    parts: list[str] = []
    if not isinstance(stages, dict):
        return ""
    for stage_key, stage_result in stages.items():
        if not isinstance(stage_result, dict):
            continue
        proposals = stage_result.get("proposals")
        if not isinstance(proposals, list):
            proposals = []
        stage_status = _flatten(stage_result.get("stage_status"))
        stage_note = _flatten(stage_result.get("stage_note"))
        provider_summary = _flatten(stage_result.get("reasoning_summary"))
        stage_parts: list[str] = []
        for proposal in proposals:
            if not isinstance(proposal, dict):
                continue
            field = str(proposal.get("field_name") or "").strip()
            if (
                not field
                or field in _CLASS_OUTPUT_FIELDS
                or field.startswith("classification_")
                or field == "evidence_tags"
                or field.endswith("_evidence_tags")
            ):
                continue
            value = _flatten(proposal.get("proposed_value"))
            rationale = _flatten(proposal.get("rationale"))
            quote = _flatten(proposal.get("quote"))
            locator = _flatten(proposal.get("locator"))
            if not any((value, rationale, quote)):
                continue
            line = f"{field}: {value}" if value else field
            if rationale:
                line += f"; Agent interpretation: {rationale}"
            if quote:
                line += f"; cited text: {quote}"
            if locator:
                line += f"; location: {locator}"
            stage_parts.append(line)
        # Stage notes are explicit Agent conclusions about coverage. They are
        # useful negative/uncertainty context even when a stage has no field
        # proposals, and are not hidden chain-of-thought.
        if stage_status or stage_note:
            status_line = f"stage status: {stage_status or 'unknown'}"
            if stage_note:
                status_line += f"; stage note: {stage_note}"
            stage_parts.insert(0, status_line)
        if provider_summary:
            stage_parts.insert(0, f"provider summary: {provider_summary}")
        if stage_parts:
            parts.append(f"Agent stage {stage_key}: " + "\n".join(stage_parts))
    return "\n".join(parts)


def build_feature_text(record: dict[str, Any], evidence_text: str = "",
                       agent_context: str = "") -> str:
    """Create features from extracted facts and candidate-specific evidence."""
    parts = []
    for field in FEATURE_FIELDS:
        value = _flatten(record.get(field))
        if value:
            parts.append(f"{field}: {value}")
    classification_quote = _flatten(record.get("classification_quote"))
    if classification_quote:
        parts.append(f"classification_quote: {classification_quote}")
    # Keep the exact local evidence window even when the Agent already saved
    # a classification quote.  The quote may be a shortened or OCR-damaged
    # excerpt that omits the source label on the same table row.
    quote = _compact_evidence_text(record, evidence_text)
    if quote:
        parts.append(f"source_evidence: {quote}")
    understanding = _compact_agent_context(agent_context)
    if understanding:
        parts.append(f"agent_intermediate_understanding: {understanding}")
    return "\n".join(parts)


def training_readiness(examples: list[dict[str, Any]]) -> dict[str, Any]:
    counts: dict[str, dict[str, Any]] = {
        key: {"examples": 0, "papers": 0, "human_confirmed": 0, "agent_weak": 0}
        for key in CLASS_KEYS
    }
    groups: dict[str, set[str]] = defaultdict(set)
    source_counts: dict[str, int] = defaultdict(int)
    unlabeled = 0
    for item in examples:
        label = str(item.get("label") or "")
        group = str(item.get("group") or "")
        if label not in counts:
            unlabeled += 1
            continue
        if not group:
            continue
        counts[label]["examples"] += 1
        groups[label].add(group)
        source = str(item.get("label_source") or "agent_weak")
        source_counts[source] += 1
        source_key = "human_confirmed" if source == "human_confirmed" else "agent_weak"
        counts[label][source_key] += 1
    missing = []
    for label in CLASS_KEYS:
        counts[label]["papers"] = len(groups[label])
        if counts[label]["examples"] < MIN_EXAMPLES_PER_CLASS:
            missing.append(
                f"{label}: 至少需要 {MIN_EXAMPLES_PER_CLASS} 条，当前 {counts[label]['examples']} 条"
            )
        if counts[label]["papers"] < MIN_PAPERS_PER_CLASS:
            missing.append(
                f"{label}: 至少需要 {MIN_PAPERS_PER_CLASS} 篇独立论文，当前 {counts[label]['papers']} 篇"
            )
    return {
        "ready": not missing,
        "class_counts": counts,
        "example_count": sum(value["examples"] for value in counts.values()),
        "label_source_counts": dict(source_counts),
        "unlabeled_examples": unlabeled,
        "paper_count": len({str(item.get("group") or "") for item in examples if item.get("group")}),
        "minimum_examples_per_class": MIN_EXAMPLES_PER_CLASS,
        "minimum_papers_per_class": MIN_PAPERS_PER_CLASS,
        "reasons": missing,
    }


def _new_vectorizer():
    from sklearn.feature_extraction.text import TfidfVectorizer

    return TfidfVectorizer(
        analyzer="char",
        ngram_range=(2, 5),
        min_df=1,
        max_features=50000,
        sublinear_tf=True,
    )


def _new_classifier():
    from sklearn.svm import LinearSVC

    return LinearSVC(
        C=4.0,
        class_weight="balanced",
        max_iter=4000,
        random_state=42,
    )


def _predict_probabilities(classifier: Any, features: Any):
    """Return comparable confidence scores for probabilistic and margin models."""
    import numpy as np

    predict_proba = getattr(classifier, "predict_proba", None)
    if callable(predict_proba):
        return predict_proba(features)
    decision = classifier.decision_function(features)
    scores = np.asarray(decision, dtype=float)
    if scores.ndim == 1:
        scores = np.column_stack((-scores, scores))
    scores -= scores.max(axis=1, keepdims=True)
    probabilities = np.exp(scores)
    return probabilities / probabilities.sum(axis=1, keepdims=True)


def _fit_semisupervised(labeled: list[dict[str, Any]],
                        unlabeled: list[dict[str, Any]]) -> tuple[Any, Any, dict[str, int]]:
    """Fit TF-IDF on all available Agent context, then self-train on confident rows."""
    if not labeled:
        raise ValueError("没有带来源标签的训练样本")
    labeled_texts = [str(item.get("text") or "") for item in labeled]
    unlabeled_texts = [str(item.get("text") or "") for item in unlabeled]
    all_texts = labeled_texts + unlabeled_texts
    vectorizer = _new_vectorizer()
    features = vectorizer.fit_transform(all_texts)
    labels = [str(item.get("label") or "") for item in labeled]
    weights = [2.0 if item.get("label_source") == "human_confirmed" else 1.0 for item in labeled]
    train_indices = list(range(len(labeled)))
    train_labels = list(labels)
    train_weights = list(weights)
    remaining = list(range(len(labeled), len(all_texts)))
    classifier = _new_classifier()
    classifier.fit(features[train_indices], train_labels, sample_weight=train_weights)
    accepted_total = 0
    iterations = 0

    for iteration in range(SELF_TRAINING_MAX_ITERATIONS):
        if not remaining:
            break
        probabilities = _predict_probabilities(classifier, features[remaining])
        classes = [str(value) for value in classifier.classes_]
        ranked = [
            sorted(zip(classes, row), key=lambda pair: pair[1], reverse=True)
            for row in probabilities
        ]
        by_class: dict[str, list[tuple[int, float]]] = defaultdict(list)
        for source_index, ranked_row in zip(remaining, ranked):
            top_class, top_probability = ranked_row[0]
            margin = float(top_probability - ranked_row[1][1]) if len(ranked_row) > 1 else float(top_probability)
            if top_probability >= SELF_TRAINING_THRESHOLD and margin >= SELF_TRAINING_MARGIN:
                by_class[top_class].append((source_index, float(top_probability)))
        selected: list[tuple[int, str, float]] = []
        for class_key, candidates in by_class.items():
            candidates.sort(key=lambda item: item[1], reverse=True)
            selected.extend(
                (source_index, class_key, probability)
                for source_index, probability in candidates[:SELF_TRAINING_MAX_PER_CLASS_PER_ITERATION]
            )
        if not selected:
            break
        selected_indices = {item[0] for item in selected}
        for source_index, class_key, probability in selected:
            train_indices.append(source_index)
            train_labels.append(class_key)
            train_weights.append(0.5 * probability)
        remaining = [index for index in remaining if index not in selected_indices]
        classifier.fit(features[train_indices], train_labels, sample_weight=train_weights)
        accepted_total += len(selected)
        iterations = iteration + 1

    return vectorizer, classifier, {
        "pseudo_labeled_unlabeled": accepted_total,
        "self_training_iterations": iterations,
        "remaining_unlabeled": len(remaining),
    }


def train_classifier(examples: list[dict[str, Any]], artifact_dir: str | Path) -> dict[str, Any]:
    """Evaluate against held-out Agent labels, then fit with unlabeled examples."""
    examples = [item for item in examples if str(item.get("text") or "").strip()]
    readiness = training_readiness(examples)
    if not readiness["ready"]:
        return {"status": "blocked", **readiness}

    try:
        from sklearn.metrics import accuracy_score, classification_report, f1_score
        from sklearn.model_selection import StratifiedGroupKFold
    except ImportError as exc:
        return {"status": "dependency_missing", "message": str(exc)}

    labeled = [item for item in examples if str(item.get("label") or "") in CLASS_KEYS]
    unlabeled = [item for item in examples if str(item.get("label") or "") not in CLASS_KEYS]
    texts = [str(item.get("text") or "") for item in labeled]
    labels = [str(item.get("label") or "") for item in labeled]
    groups = [str(item.get("group") or "") for item in labeled]

    cv = StratifiedGroupKFold(n_splits=CV_FOLDS, shuffle=True, random_state=42)
    out_of_fold = [""] * len(labeled)
    fold_metrics = []
    pseudo_training_totals = 0
    try:
        splits = list(cv.split(texts, labels, groups))
        for fold_number, (train_indices, test_indices) in enumerate(splits, start=1):
            train_labels = {labels[index] for index in train_indices}
            if train_labels != set(CLASS_KEYS):
                return {
                    "status": "blocked",
                    "message": "按论文隔离后，某个训练折缺少来源类别；需要更多覆盖该类别的独立论文。",
                    "fold": fold_number,
                    **readiness,
                }
            test_groups = {groups[index] for index in test_indices}
            fold_labeled = [labeled[index] for index in train_indices]
            fold_unlabeled = [item for item in unlabeled if str(item.get("group") or "") not in test_groups]
            fold_vectorizer, fold_classifier, fold_training = _fit_semisupervised(fold_labeled, fold_unlabeled)
            pseudo_training_totals += fold_training["pseudo_labeled_unlabeled"]
            model_predictions = fold_classifier.predict(
                fold_vectorizer.transform([texts[index] for index in test_indices])
            )
            predictions = []
            rule_sources = []
            for index, prediction in zip(test_indices, model_predictions):
                resolved, _, rule_source = apply_evidence_source_rules(
                    texts[index], str(prediction),
                )
                predictions.append(resolved)
                rule_sources.append(rule_source)
                out_of_fold[index] = resolved
            fold_metrics.append({
                "fold": fold_number,
                "train_papers": len({groups[index] for index in train_indices}),
                "test_papers": len({groups[index] for index in test_indices}),
                "accuracy": float(accuracy_score(
                    [labels[index] for index in test_indices], predictions,
                )),
                "macro_f1": float(f1_score(
                    [labels[index] for index in test_indices], predictions,
                    labels=list(CLASS_KEYS), average="macro", zero_division=0,
                )),
                "evidence_rule_overrides": sum(
                    source != "model" for source in rule_sources
                ),
                "agent_unlabeled_used": len(fold_unlabeled),
                "pseudo_labeled_unlabeled": fold_training["pseudo_labeled_unlabeled"],
            })
    except ValueError as exc:
        return {
            "status": "blocked",
            "message": f"按论文隔离验证无法建立有效折：{exc}",
            **readiness,
        }

    report = {
        "classifier": CLASSIFIER_NAME,
        "format_version": CLASSIFIER_FORMAT_VERSION,
        "cross_validation": {
            "method": "StratifiedGroupKFold",
            "folds": CV_FOLDS,
            "group": "study_id",
            "evaluation_target": "held-out stored labels; metrics measure label agreement, not independent biological truth",
            "accuracy": float(accuracy_score(labels, out_of_fold)),
            "macro_f1": float(f1_score(
                labels, out_of_fold, labels=list(CLASS_KEYS), average="macro", zero_division=0,
            )),
            "per_class": classification_report(
                labels, out_of_fold, labels=list(CLASS_KEYS), output_dict=True, zero_division=0,
            ),
            "fold_metrics": fold_metrics,
        },
        "training": readiness,
        "semi_supervised": {
            "method": "TF-IDF vocabulary from labeled and unlabeled Agent context with iterative self-training",
            "threshold": SELF_TRAINING_THRESHOLD,
            "minimum_probability_margin": SELF_TRAINING_MARGIN,
            "maximum_iterations": SELF_TRAINING_MAX_ITERATIONS,
            "cross_validation_pseudo_labels_added": pseudo_training_totals,
        },
        "estimator": "LinearSVC(C=4.0, class_weight=balanced) + evidence-backed source rules",
        "vectorizer": {
            "analyzer": "char",
            "ngram_range": [2, 5],
            "max_features": 50000,
            "sublinear_tf": True,
        },
        "confidence_method": "softmax(decision_function)",
        "prediction_policy": {
            "minimum_probability": MIN_PROBABILITY,
            "minimum_probability_margin": MIN_PROBABILITY_MARGIN,
            "auto_confirm": False,
        },
        "evidence_rule_policy": {
            "noncoding_marker_min_hits": 1,
            "other_marker_min_hits": 2,
            "tie_behavior": "keep_model_prediction",
            "label_leakage_guard": "exclude evidence_tags and classification decision fields",
        },
    }
    try:
        import sklearn
        report["sklearn_version"] = sklearn.__version__
    except Exception:
        report["sklearn_version"] = "unknown"

    dataset_digest = hashlib.sha256()
    for item in sorted(examples, key=lambda row: (str(row.get("group") or ""), str(row.get("label") or ""), str(row.get("sequence_key") or ""))):
        dataset_digest.update(json.dumps({
            "group": item.get("group"), "label": item.get("label"),
            "label_source": item.get("label_source"),
            "sequence_key": item.get("sequence_key"), "text": item.get("text"),
        }, ensure_ascii=False, sort_keys=True).encode("utf-8"))
    data_hash = dataset_digest.hexdigest()
    model_version = f"po-classifier-v4-{CLASSIFIER_CONFIG_VERSION}-{data_hash[:12]}"
    report.update({
        "model_version": model_version,
        "training_data_sha256": data_hash,
        "trained_at": datetime.now(timezone.utc).isoformat(),
    })

    vectorizer, model, full_training = _fit_semisupervised(labeled, unlabeled)
    report["semi_supervised"].update(full_training)
    directory = Path(artifact_dir)
    directory.mkdir(parents=True, exist_ok=True)
    artifact_path = directory / "peptide_origin_classifier.joblib"
    report_path = directory / "peptide_origin_classifier_report.json"
    try:
        import joblib
    except ImportError as exc:
        return {"status": "dependency_missing", "message": str(exc)}

    with tempfile.NamedTemporaryFile(prefix="peptide_classifier_", suffix=".joblib", dir=directory, delete=False) as handle:
        temporary_model = Path(handle.name)
    temporary_report = directory / "peptide_origin_classifier_report.json.tmp"
    try:
        joblib.dump({
            "format_version": CLASSIFIER_FORMAT_VERSION,
            "model_version": model_version,
            "training_data_sha256": data_hash,
            "classes": list(model.classes_),
            "vectorizer": vectorizer,
            "classifier": model,
            "prediction_policy": report["prediction_policy"],
        }, temporary_model, compress=3)
        temporary_report.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary_model, artifact_path)
        os.replace(temporary_report, report_path)
    finally:
        if temporary_model.exists():
            temporary_model.unlink()
        if temporary_report.exists():
            temporary_report.unlink()
    _load_artifact.cache_clear()
    return {"status": "trained", "artifact": str(artifact_path), "report": report, **readiness}


@lru_cache(maxsize=4)
def _load_artifact(path: str, modified_ns: int, size: int):
    import joblib

    artifact = joblib.load(path)
    if not isinstance(artifact, dict) or artifact.get("format_version") != CLASSIFIER_FORMAT_VERSION:
        raise ValueError("分类器文件版本不兼容")
    return artifact


def classifier_status(artifact_dir: str | Path) -> dict[str, Any]:
    directory = Path(artifact_dir)
    artifact_path = directory / "peptide_origin_classifier.joblib"
    report_path = directory / "peptide_origin_classifier_report.json"
    if not artifact_path.is_file():
        return {"status": "not_trained", "model_version": "", "report": {}}
    try:
        stat = artifact_path.stat()
        artifact = _load_artifact(str(artifact_path.resolve()), stat.st_mtime_ns, stat.st_size)
        try:
            report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.is_file() else {}
        except (OSError, ValueError, json.JSONDecodeError):
            report = {}
        return {
            "status": "ready",
            "model_version": str(artifact.get("model_version") or ""),
            "training_data_sha256": str(artifact.get("training_data_sha256") or ""),
            "report": report,
        }
    except Exception as exc:
        return {"status": "invalid", "model_version": "", "error": str(exc)[:500], "report": {}}


def predict(record: dict[str, Any], evidence_text: str, artifact_dir: str | Path,
            agent_context: str = "") -> dict[str, Any]:
    """Return a candidate suggestion or abstain; never confirms a class."""
    status = classifier_status(artifact_dir)
    if status.get("status") != "ready":
        return {
            "status": status.get("status") or "not_trained",
            "model_version": str(status.get("model_version") or ""),
            "error": str(status.get("error") or ""),
        }
    try:
        artifact_path = Path(artifact_dir) / "peptide_origin_classifier.joblib"
        stat = artifact_path.stat()
        artifact = _load_artifact(str(artifact_path.resolve()), stat.st_mtime_ns, stat.st_size)
        text = build_feature_text(record, evidence_text, agent_context)
        if not text.strip():
            return {"status": "abstained", "reason": "no_features", "model_version": status["model_version"]}
        classifier = artifact["classifier"]
        vectorizer = artifact["vectorizer"]
        probabilities = _predict_probabilities(classifier, vectorizer.transform([text]))[0]
        class_keys = [str(value) for value in classifier.classes_]
        ranked = sorted(zip(class_keys, probabilities), key=lambda item: item[1], reverse=True)
        model_top_key, model_top_probability = ranked[0]
        top_key, rule_hits, rule_source = apply_evidence_source_rules(
            text, model_top_key,
        )
        if rule_source != "model":
            # Preserve the model score for audit, while exposing a separate
            # bounded confidence for the explicit source rule decision.
            top_probability = max(float(model_top_probability), 0.90)
        else:
            top_probability = float(model_top_probability)
        margin = float(top_probability - ranked[1][1]) if len(ranked) > 1 else float(top_probability)
        accepted = top_probability >= MIN_PROBABILITY and margin >= MIN_PROBABILITY_MARGIN
        return {
            "status": "suggested" if accepted else "abstained",
            "top_class": top_key,
            "suggested_class": top_key if accepted else "",
            "parent_class": CLASS_PARENTS.get(top_key, ""),
            "probability": float(top_probability),
            "margin": margin,
            "probabilities": {key: float(value) for key, value in ranked},
            "model_top_class": model_top_key,
            "model_probability": float(model_top_probability),
            "decision_source": rule_source,
            "evidence_rule_hits": rule_hits,
            "model_version": str(artifact.get("model_version") or ""),
            "prediction_policy": {
                "minimum_probability": MIN_PROBABILITY,
                "minimum_probability_margin": MIN_PROBABILITY_MARGIN,
            },
        }
    except Exception as exc:
        return {
            "status": "error",
            "model_version": str(status.get("model_version") or ""),
            "error": str(exc)[:500],
        }

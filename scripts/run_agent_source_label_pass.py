"""Use a focused Agent pass to attach evidence-backed peptide origin labels."""

from __future__ import annotations

import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "gui"))
import agent_backend


CLASS_KEYS = (
    "point_mutation", "frameshift_mutation", "protein_specific_modification",
    "noncoding_region_encoded", "canonical_protein_derived",
)
MARKER = re.compile(
    r"point mutation|single[- ]nucleotide|\bSNV\b|missense|amino[- ]acid substitution|"
    r"frameshift|frame[- ]shift|insertion|deletion|indel|non[- ]coding|noncoding|"
    r"lncRNA|cryptic|alternative (?:open reading frame|ORF)|altORF|canonical|"
    r"wild[- ]type protein|protein[- ]coding|phosphorylat|glycosylat|citrullinat|"
    r"post[- ]translational|点突变|错义|移码|非编码|隐匿|替代阅读框|经典蛋白|"
    r"野生型|翻译后修饰",
    re.IGNORECASE,
)
SEQ = re.compile(r"(?<![A-Za-z])[ACDEFGHIKLMNPQRSTVWY]{6,30}(?![A-Za-z])")
SOURCE_RELATION = re.compile(
    r"derived\s+from|encoded\s+by|originat(?:e|ed|es|ing)\s+from|"
    r"mutation|mutant|frameshift|frame[- ]?shift|indel|dORF|altORF|"
    r"non[- ]?coding|lncRNA|cryptic|phospho|phosphorylat|pSer|pThr|pTyr|"
    r"glycosylat|citrullinat|post[- ]?translational|wild[- ]?type|canonical|"
    r"来源|来自|编码|突变|移码|非编码|磷酸化|翻译后修饰",
    re.IGNORECASE,
)


def _sequence_variants(sequence: str) -> list[str]:
    """Return raw and unmodified peptide forms for PDF/table matching."""
    raw = re.sub(r"\s+", "", str(sequence or "")).strip()
    if not raw:
        return []
    variants = [raw]
    # Modified peptide notation such as LPA(PS)PAHQL contains a sequence
    # token split by the modification annotation. Keep the annotated form
    # first, then try the bare amino-acid sequence as a PDF fallback.
    bare = re.sub(r"\([^)]*\)|\[[^]]*\]|\{[^}]*\}", "", raw)
    bare = re.sub(r"[^A-Za-z]", "", bare).upper()
    if bare and bare not in variants:
        variants.append(bare)
    return variants


def _sequence_span(text: str, sequence: str) -> tuple[int, int] | None:
    """Locate a sequence while tolerating PDF whitespace and modification marks."""
    source = str(text or "")
    if not source:
        return None
    variants = _sequence_variants(sequence)
    for variant in variants:
        pattern = r"(?<![A-Za-z])" + r"\s*".join(re.escape(char) for char in variant) + r"(?![A-Za-z])"
        match = re.search(pattern, source, flags=re.IGNORECASE)
        if match:
            return match.span()
    # Tables sometimes insert punctuation between residues. Use a compact
    # fallback only after the boundary-aware forms failed.
    bare = variants[-1] if variants else ""
    if not bare:
        return None
    compact_chars: list[str] = []
    original_positions: list[int] = []
    for index, char in enumerate(source.upper()):
        if "A" <= char <= "Z":
            compact_chars.append(char)
            original_positions.append(index)
    offset = "".join(compact_chars).find(bare)
    if offset < 0 or offset + len(bare) > len(original_positions):
        return None
    return original_positions[offset], original_positions[offset + len(bare) - 1] + 1


def _sequence_quote(text: str, sequence: str, *, left: int = 220, right: int = 420) -> str:
    """Create a short, source-verbatim quote centered on this peptide."""
    source = re.sub(r"\s+", " ", str(text or "")).strip()
    span = _sequence_span(source, sequence)
    if not span:
        return ""
    start, end = span
    return source[max(0, start - left):min(len(source), end + right)].strip()


def _configure_console_encoding() -> None:
    for stream in (getattr(sys, "stdout", None), getattr(sys, "stderr", None)):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def _load_ccswitch_profile() -> dict[str, str]:
    """Use the same active CCSwitch profile as the desktop and batch runner."""
    values: dict[str, str] = {}
    try:
        profile = agent_backend.load_ccswitch_profile()
        if profile.get("status") == "ok":
            for key, env_name in (
                ("provider", "CCSWITCH_PROVIDER"),
                ("model", "CCSWITCH_MODEL"),
                ("base_url", "CCSWITCH_BASE_URL"),
                ("protocol", "CCSWITCH_PROTOCOL"),
                ("reasoning_effort", "CCSWITCH_REASONING_EFFORT"),
                ("api_key", "CCSWITCH_API_KEY"),
            ):
                value = str(profile.get(key) or "").strip()
                if value:
                    os.environ[env_name] = value
                    values[key] = value
    except Exception:
        pass
    switch_key = str(os.getenv("CCSWITCH_API_KEY") or "").strip()
    if switch_key:
        os.environ["OPENAI_API_KEY"] = switch_key
    return values


def progress(event: dict) -> None:
    stamp = datetime.now().strftime("%H:%M:%S")
    print(f"[{stamp}] {event.get('title') or event.get('stage')}: {event.get('detail') or ''}", flush=True)


def _coerce_proposals(result: dict) -> list[dict]:
    """Recover structured proposals when a relay wraps them in ``answer``.

    Responses-compatible relays sometimes return the model JSON as a string
    under ``answer``.  A malformed quote field must not discard otherwise
    usable entity/class/evidence fields, so the fallback extracts only the
    fields needed below and leaves the evidence and class checks unchanged.
    """
    direct = result.get("proposals") if isinstance(result, dict) else None
    if isinstance(direct, list) and direct:
        return [item for item in direct if isinstance(item, dict)]
    texts = []
    if isinstance(result, dict):
        for key in ("answer", "output", "text", "raw_output"):
            value = result.get(key)
            if isinstance(value, str) and value.strip():
                texts.append(value.strip())
    for text in texts:
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.I)
        try:
            parsed = json.loads(cleaned)
        except (TypeError, ValueError, json.JSONDecodeError):
            parsed = None
        if isinstance(parsed, dict) and isinstance(parsed.get("proposals"), list):
            return [item for item in parsed["proposals"] if isinstance(item, dict)]
        match = re.search(r'"proposals"\s*:\s*\[', cleaned, flags=re.I)
        if not match:
            continue
        body = cleaned[match.end():]
        chunks = re.split(r'(?=\{\s*"entity_id"\s*:)', body, flags=re.I)
        recovered: list[dict] = []
        for chunk in chunks:
            if '"entity_id"' not in chunk:
                continue

            def _field(name: str) -> str:
                field_match = re.search(
                    rf'"{re.escape(name)}"\s*:\s*"([^"]*)"',
                    chunk,
                    flags=re.I | re.S,
                )
                return field_match.group(1).replace('\\"', '"') if field_match else ""

            entity_id = _field("entity_id")
            label = _field("proposed_value")
            field_name = _field("field_name")
            if not entity_id or not field_name or not label:
                continue
            evidence_match = re.search(
                r'"evidence_ids"\s*:\s*\[(.*?)]', chunk, flags=re.I | re.S
            )
            evidence_ids = re.findall(
                r'"(ev_[A-Za-z0-9_-]+)"', evidence_match.group(1) if evidence_match else ""
            )
            recovered.append({
                "entity_id": entity_id,
                "field_name": field_name,
                "proposed_value": label,
                "evidence_ids": evidence_ids,
                "locator": _field("locator"),
                "quote": _field("quote"),
                "rationale": _field("rationale"),
                "uncertainty": _field("uncertainty"),
            })
        if recovered:
            return recovered
    return []


def compact_evidence(conn, study_id: str, sequences: list[str] | None = None, limit: int = 9000):
    """Select evidence around the actual peptide strings.

    Large evidence blocks often place the sequence-to-source sentence well
    after the first 1200 characters.  Ranking and truncating only the front of
    each block silently removed the information needed for origin labels.
    """
    rows = conn.execute(
        "SELECT evidence_id,locator,quote FROM evidence_items WHERE study_id=? ORDER BY rowid",
        (study_id,),
    ).fetchall()
    sequence_tokens = [str(item or "").strip() for item in (sequences or []) if str(item or "").strip()]

    def _hits(text: str) -> list[int]:
        positions: list[int] = []
        lowered = text.lower()
        compact = re.sub(r"[^a-z0-9]", "", lowered)
        for token in sequence_tokens:
            raw = token.lower()
            for needle in (raw, re.sub(r"[^a-z0-9]", "", raw)):
                if len(needle) < 3:
                    continue
                cursor = 0
                while True:
                    found = lowered.find(needle, cursor) if needle == raw else compact.find(needle, cursor)
                    if found < 0:
                        break
                    if needle == raw:
                        positions.append(found)
                    else:
                        original_index = 0
                        compact_index = 0
                        while original_index < len(lowered) and compact_index < found:
                            if lowered[original_index].isalnum():
                                compact_index += 1
                            original_index += 1
                        positions.append(original_index)
                    cursor = found + max(1, len(needle))
        return sorted(set(positions))

    ranked = []
    for index, row in enumerate(rows):
        quote = re.sub(r"\s+", " ", str(row["quote"] or "")).strip()
        if not quote:
            continue
        hits = _hits(quote)
        # A paper-page evidence item can contain hundreds of unrelated
        # sequences.  Rank the occurrence whose local sentence actually
        # states the peptide's origin above a broad table/figure block.
        relation_hits = []
        for hit in hits:
            window_start = max(0, hit - 520)
            window_end = min(len(quote), hit + 720)
            local = quote[window_start:window_end]
            relation_hits.append((
                len(SOURCE_RELATION.findall(local)),
                -min(
                    (abs(m.start() - (hit - window_start)) for m in SOURCE_RELATION.finditer(local)),
                    default=9999,
                ),
                hit,
            ))
        relation_hits.sort(reverse=True)
        best_relation_count, best_relation_distance, best_hit = relation_hits[0] if relation_hits else (0, -9999, None)
        score = (
            len(MARKER.findall(quote)) * 3
            + len(SEQ.findall(quote)) * 2
            + len(hits) * 30
            + best_relation_count * 90
            + (max(0, 650 + best_relation_distance) // 20 if best_relation_count else 0)
        )
        locator = str(row["locator"] or "")
        score += 3 if re.search(r"table|figure|supplement|result|method|discussion", locator, re.I) else 0
        ranked.append((score, -index, str(row["evidence_id"]), locator, quote, hits, best_hit))
    ranked.sort(reverse=True)
    selected = []
    used = 0
    for _score, _index, evidence_id, locator, quote, hits, best_hit in ranked:
        if used >= limit:
            break
        remaining = limit - used
        if hits:
            focus = best_hit if best_hit is not None else min(hits)
            start = max(0, focus - 650)
            end = min(len(quote), focus + 1100)
            if end - start > min(2200, remaining):
                end = min(len(quote), start + min(2200, remaining))
            excerpt = quote[start:end]
        else:
            excerpt = quote[: min(1200, remaining)]
        if len(excerpt) < 80 and selected:
            continue
        selected.append({"evidence_id": evidence_id, "locator": locator, "quote": excerpt})
        used += len(excerpt)
    return selected


def main() -> int:
    _configure_console_encoding()
    profile = _load_ccswitch_profile()
    model = os.getenv("TCR_PMHC_AGENT_MODEL", "") or profile.get("model") or "gpt-6-astra"
    provider_name = os.getenv("CCSWITCH_PROVIDER", "") or profile.get("provider") or "codebestie"
    base_url = os.getenv("CCSWITCH_BASE_URL", "") or profile.get("base_url") or "https://api.codebestie.org"
    protocol = os.getenv("CCSWITCH_PROTOCOL", "") or profile.get("protocol") or "responses"
    # Source review is a bounded evidence-to-label pass. Keep hidden reasoning
    # off by default; operators can opt in for a difficult paper explicitly.
    reasoning_effort = os.getenv("TCR_PMHC_SOURCE_REASONING_EFFORT", "none").strip() or "none"
    conn = agent_backend.connect()
    study_filter = os.getenv("TCR_PMHC_SOURCE_STUDY", "").strip()
    candidate_filter = {
        item.strip() for item in os.getenv("TCR_PMHC_SOURCE_CANDIDATE_IDS", "").split(",")
        if item.strip()
    }
    only_unclassified = os.getenv("TCR_PMHC_SOURCE_ONLY_UNCLASSIFIED", "").strip().lower() in {
        "1", "true", "yes", "y",
    }
    studies = [dict(row) for row in conn.execute(
        "SELECT study_id,pmid,title,journal,year FROM studies "
        "WHERE study_id LIKE 'ARCHIVE:%' OR study_id='PMID:32157095' ORDER BY updated_at, study_id"
    ).fetchall()]
    if study_filter:
        studies = [row for row in studies if str(row.get("study_id") or "") == study_filter]
        if not studies:
            exact = conn.execute(
                "SELECT study_id,pmid,title,journal,year FROM studies WHERE study_id=?",
                (study_filter,),
            ).fetchone()
            if exact:
                studies = [dict(exact)]
            elif conn.execute(
                "SELECT 1 FROM candidate_observations WHERE study_id=? LIMIT 1",
                (study_filter,),
            ).fetchone():
                # Some local imports predate the studies metadata row but
                # already contain evidence and peptide observations.  A
                # targeted source pass can still audit that exact study.
                studies = [{
                    "study_id": study_filter,
                    "pmid": "",
                    "title": study_filter,
                    "journal": "",
                    "year": "",
                }]
    changed = []
    for study in studies:
        study_id = str(study["study_id"] or "")
        candidates = []
        seen_sequences = set()
        for row in conn.execute(
            "SELECT candidate_id,provisional_class,payload_json FROM candidate_observations "
            "WHERE study_id=? AND data_profile='peptide_observation' AND review_status<>'rejected'",
            (study_id,),
        ).fetchall():
            if candidate_filter and str(row["candidate_id"] or "") not in candidate_filter:
                continue
            try:
                payload = json.loads(row["payload_json"] or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                payload = {}
            existing_class = str(
                row["provisional_class"] if "provisional_class" in row.keys() else ""
            ).strip()
            existing_class = existing_class or str(payload.get("provisional_class") or "").strip()
            if only_unclassified and existing_class in CLASS_KEYS:
                continue
            sequence = str(payload.get("peptide_sequence") or payload.get("peptide") or "").strip()
            sequence_key = re.sub(r"\s+", "", sequence).upper()
            if sequence and sequence_key not in seen_sequences:
                seen_sequences.add(sequence_key)
                candidates.append({
                    "candidate_id": str(row["candidate_id"]),
                    "entity_id": str(payload.get("entity_id") or ""),
                    "peptide_sequence": sequence,
                    "peptide_type": str(payload.get("peptide_type") or ""),
                })
        if not candidates:
            continue
        try:
            evidence_limit = max(
                9000,
                min(
                    int(os.getenv("TCR_PMHC_SOURCE_EVIDENCE_CHARS", "18000")),
                    60000,
                ),
            )
        except (TypeError, ValueError):
            evidence_limit = 18000
        evidence = compact_evidence(
            conn,
            study_id,
            [item["peptide_sequence"] for item in candidates],
            limit=evidence_limit,
        )
        if not evidence:
            continue
        evidence_map = {item["evidence_id"]: item for item in evidence}
        instruction = (
            "你是肽来源证据审查 Agent。仅根据给定论文证据，为每条已有肽实体判断五类来源之一。"
            "类别定义：point_mutation=明确点突变/SNV/错义或单氨基酸替换；"
            "frameshift_mutation=明确移码或导致移码的插入缺失；"
            "protein_specific_modification=明确蛋白特异性翻译后修饰或非遗传性蛋白序列改变；"
            "noncoding_region_encoded=明确来自非编码区、隐匿/替代ORF、lncRNA或替代翻译；"
            "canonical_protein_derived=明确来自经典/野生型蛋白编码区。"
            "通用的tumor antigen、neoantigen、non-canonical或肽名称不能单独分类。"
            "来源证据分散时可以跨片段合并，但必须给出直接支持该肽的 evidence_id、locator 和原文 quote。"
            "特别注意：由氨基酸耗竭、密码子重分配、翻译旁路或错误掺入导致的W>F等替代，"
            "属于protein_specific_modification，不属于point_mutation；point_mutation必须有基因组或转录本点突变证据。"
            "只要证据明确把该序列标为 phosphopeptide/phosphorylated、pSer/pThr/pTyr 或其他蛋白翻译后修饰，"
            "即使来源蛋白名称没有写出 canonical，也将其归入 protein_specific_modification；"
            "对应的明确未修饰肽且证据写明 derived from 某蛋白时，可归入 canonical_protein_derived。"
            "证据不能把序列与来源对应时，provisional_class 必须为 unclassified。"
            "只返回 JSON 对象：{proposals:[...]}。每条 proposal 包含 entity_id、field_name=provisional_class、"
            "proposed_value、evidence_ids、locator、quote、rationale、uncertainty。"
        )
        context = {
            "scope": study_id,
            "study_id": study_id,
            "data_profile": "peptide_observation",
            "source_article": study.get("title") or "",
            "instruction": instruction,
            "instructions": instruction,
            "candidate_peptides": candidates,
            "evidence": evidence,
            "extraction_stage": "origin_review",
            "extraction_stage_label": "来源分类复核",
            "extraction_stage_fields": ["provisional_class"],
        }
        print(f"\nSOURCE_PASS {study_id} · {len(candidates)} peptides · {len(evidence)} evidence", flush=True)
        try:
            result = agent_backend.run_agent(
                task_type="extract_candidate_fields", context=context, mode="candidate",
                provider_name=provider_name, model=model, base_url=base_url,
                protocol=protocol, reasoning_effort=reasoning_effort, progress_callback=progress,
                allow_runtime_tools=False, persist_result=False,
            )
        except Exception as exc:
            print(f"SOURCE_PASS_FAILED {study_id}: {exc}", flush=True)
            # A 524 can mean the relay is still generating the previous
            # request. Do not submit another model request or write while that
            # request is in flight; the run remains resumable in the database.
            if "in flight" in str(exc).lower() or "still running" in str(exc).lower() or "524" in str(exc):
                break
            continue
        run_id = str(result.get("run_id") or "")
        proposals = _coerce_proposals(result)
        # Keep the recovered structured output in the durable run record.  The
        # classifier later uses the Agent's intermediate context as training
        # material; without this, a relay-wrapped ``answer`` would be visible
        # only to this process and disappear after the source pass.
        if run_id and proposals:
            run_row = conn.execute(
                "SELECT output_json FROM agent_runs WHERE run_id=?", (run_id,)
            ).fetchone()
            try:
                run_output = json.loads(run_row[0] or "{}") if run_row else {}
            except (TypeError, ValueError, json.JSONDecodeError):
                run_output = {}
            if not isinstance(run_output, dict):
                run_output = {}
            run_output["proposals"] = proposals
            conn.execute(
                "UPDATE agent_runs SET output_json=? WHERE run_id=?",
                (json.dumps(run_output, ensure_ascii=False), run_id),
            )
            conn.commit()
        by_entity = {item["entity_id"]: item for item in candidates}
        by_seq = {re.sub(r"\s+", "", item["peptide_sequence"]).upper(): item for item in candidates}
        paper_changed = 0
        for proposal in proposals:
            if not isinstance(proposal, dict):
                continue
            field = str(proposal.get("field_name") or "").strip()
            label = str(proposal.get("proposed_value") or "").strip()
            if field != "provisional_class" or label not in CLASS_KEYS:
                continue
            entity_id = str(proposal.get("entity_id") or "").strip()
            target = by_entity.get(entity_id)
            if target is None:
                sequence = re.sub(r"\s+", "", str(proposal.get("peptide_sequence") or "")).upper()
                target = by_seq.get(sequence)
            if target is None:
                continue
            evidence_ids = [str(value).strip() for value in (proposal.get("evidence_ids") or []) if str(value).strip()]
            evidence_ids = [value for value in evidence_ids if value in evidence_map]
            if not evidence_ids:
                continue
            evidence_item = evidence_map[evidence_ids[0]]
            # The Agent has already made the cross-evidence decision.  Do not
            # reclassify it against the full evidence block here: a paper-level
            # discussion of non-canonical ligands can sit beside a direct table
            # row for a canonical peptide and would otherwise override the
            # candidate-specific label.  The saved evidence/quote checks below
            # remain the audit gate; deterministic corrections belong in a
            # targeted evidence-correction pass.
            if label not in CLASS_KEYS:
                continue
            # Use a short exact substring from our saved evidence, centred on
            # the current peptide. Falling back to the front of a broad
            # evidence block makes unrelated source markers leak into the
            # classifier and breaks paper-level validation.
            model_quote = str(proposal.get("quote") or "").strip()
            quote = _sequence_quote(evidence_item["quote"], target["peptide_sequence"])
            if not quote and model_quote and model_quote in evidence_item["quote"] and len(model_quote) <= 900:
                quote = model_quote
            if not quote:
                # No sequence-local source evidence means this proposal is not
                # auditable. Leave the candidate unclassified for review.
                continue
            locator = str(proposal.get("locator") or evidence_item["locator"]).strip()
            rationale = str(proposal.get("rationale") or "").strip()
            uncertainty = str(proposal.get("uncertainty") or "").strip()
            row = conn.execute(
                "SELECT payload_json FROM candidate_observations WHERE candidate_id=?",
                (target["candidate_id"],),
            ).fetchone()
            try:
                payload = json.loads(row[0] or "{}") if row else {}
            except (TypeError, ValueError, json.JSONDecodeError):
                payload = {}
            if not isinstance(payload, dict):
                payload = {}
            payload.update({
                "provisional_class": label,
                "classification_status": "pending",
                "classification_basis": "direct",
                "classification_confidence": "medium",
                "classification_evidence_ids": evidence_ids,
                "classification_locator": locator,
                "classification_quote": quote,
                "classification_quote_agent_summary": model_quote if model_quote and model_quote != quote else "",
                "classification_rationale": rationale,
                "classification_version": "v2-agent-source-pass",
                "source_class_agent_run_id": run_id,
                "source_class_agent_uncertainty": uncertainty,
            })
            conn.execute(
                "UPDATE candidate_observations SET payload_json=?,provisional_class=?,classification_status=?,"
                "classification_basis=?,classification_confidence=?,classification_evidence_ids=?,"
                "classification_locator=?,classification_quote=?,classification_rationale=?,classification_version=? "
                "WHERE candidate_id=?",
                (
                    json.dumps(payload, ensure_ascii=False), label, "pending", "direct", "medium",
                    json.dumps(evidence_ids, ensure_ascii=False), locator, quote, rationale,
                    "v2-agent-source-pass", target["candidate_id"],
                ),
            )
            if run_id:
                conn.commit()
                agent_backend.save_proposal(
                    run_id, "peptide_observation", target["entity_id"] or target["candidate_id"],
                    "provisional_class", None, label, evidence_ids, rationale, uncertainty, "candidate", locator,
                )
            paper_changed += 1
        conn.commit()
        changed.append({"study_id": study_id, "run_id": run_id, "proposals": len(proposals), "labels_applied": paper_changed})
        print("SOURCE_PASS_RESULT " + json.dumps(changed[-1], ensure_ascii=False), flush=True)
    conn.close()
    print("SOURCE_PASS_SUMMARY " + json.dumps(changed, ensure_ascii=False, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Remove debug peptide rows and curate Chong et al. 2020 observations."""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import sqlite3
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "data" / "inventory" / "gui_curation.sqlite"
STUDY_ID = "LOCAL:Chong_2020_noncanonical_peptides_NatCommun.pdf"
DEBUG_STUDY_ID = "DEBUG_COMPACT_CODEBESTIE_20261029"
CANONICAL_RUN = "run_94137e204f1b7bc9"

FIG7_PEPTIDES = {
    "STYITKNFK": "RP11-566H8.3",
    "KINPLIKLI": "MTCYBP18",
    "KVLAGTVLFK": "HAGLROS",
    "VLAGTVLFK": "HAGLROS",
    "KFSLAPVSL": "LINC00649",
    "ILSSHATTRK": "RP11-398K22.12",
    "KAASKATPK": "TMEM254-AS1",
    "RLHSGPVTK": "ZNF271P",
    "SVMAHTVGPR": "MIR205HG",
    "AVISSAGLLSAK": "NSUN5P1",
}

FIG8_PEPTIDES = set(
    "AAFDRAVHF GSDFGGGGSY DVDIHKDLY SVASISLTK VTDQASHIY YTDEQNSSTTY "
    "YLATDHQKQLL KSDLSKPLSY PAALQKDVSL DPGLGVLRKTAL APKSSSGFSL IFLKKHFLF "
    "ATEHDKNSTNIY YLDPAQQNL YLDPAQQNLY MTDRHAGTY VVTKVNKEV MVAESPPRV "
    "EVAPGALGTR VAAAESHPL MLAEIHPKAGL MLAEIHPKA MTMSTILSKK RQTGLSRLY "
    "ETDIEMETRY KTFDKDFFM VSDEWENLKY"
    .split()
)

CANONICAL_PEPTIDES = {
    "HYYVSMDAL": ("TYR", "HYYVSMDAL and RLPSSADVEF peptides from tyrosinase (TYR)"),
    "RLPSSADVEF": ("TYR", "HYYVSMDAL and RLPSSADVEF peptides from tyrosinase (TYR)"),
    "RYNADISTF": ("TYRP1", "RYNADISTF from tyrosinase-related protein 1 (TYRP1)"),
    "YLEPGPVTA": ("PMEL", "YLEPGPVTA peptide from the promelanosome protein (PMEL)"),
}

OTHER_NONCODING = {
    "KYKDRTNILF": ("ABCB5", "One non-canonical peptide, KYKDRTNILF, derived from the downstream ORF (dORF) of the melanoma stem-cell marker ABCB5 gene"),
    "SYLRRHLDF": ("", "the translated ORF that generated the peptide was mapped back to two non-coding RNA transcripts"),
}

FIG8_KNOWN_SOURCES = {
    "AAFDRAVHF": ("LINE/L2 (chromosome 6)", "the shared presentation of the noncHLAIp AAFDRAVHF, derived from the family of LINEs (LINE/L2) on chromosome 6"),
    "VTDQASHIY": ("MCPH1-AS1", "VTDQASHIY, derived from microcephalin-1 antisense RNA (MCPH1-AS1)"),
    "KVLAGTVLFK": ("HAGLROS", "two noncHLAIp from the lncRNA HAGLROS (KVLAGTVLFK and VLAGTVLFK)"),
    "VLAGTVLFK": ("HAGLROS", "two noncHLAIp from the lncRNA HAGLROS (KVLAGTVLFK and VLAGTVLFK)"),
}

EVIDENCE = {
    "definition": "ev_e7c864ddab3bac7e",
    "fig7": "ev_abd9292f99981941",
    "fig8": "ev_fce335b3b27329fa",
    "fig8_caption": "ev_3c50e7832884fe10",
    "text_p9": "ev_525dc15e3295e4b2",
}


def parse_json(value: str | None, fallback):
    try:
        result = json.loads(value or "")
        return result
    except (TypeError, ValueError, json.JSONDecodeError):
        return fallback


def rows_for_profile(conn: sqlite3.Connection, study_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM candidate_observations WHERE data_profile='peptide_observation' AND study_id=?",
        (study_id,),
    ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["payload"] = parse_json(item.get("payload_json"), {})
        seq = item["payload"].get("peptide_sequence") or item["payload"].get("peptide") or ""
        item["sequence"] = "".join(str(seq).split()).upper()
        item["evidence"] = parse_json(item.get("evidence_ids"), [])
        result.append(item)
    return result


def classification_for(sequence: str) -> dict:
    if sequence in CANONICAL_PEPTIDES:
        gene, quote = CANONICAL_PEPTIDES[sequence]
        return {
            "class": "canonical_protein_derived",
            "parent": "non_gene_mutation_derived",
            "gene": gene,
            "type": "TAA-derived canonical HLA peptide (protHLAIp)",
            "evidence_ids": [EVIDENCE["text_p9"]],
            "locator": f"PDF 第9页正文；{gene} 与 {sequence} 的逐肽来源说明",
            "quote": quote,
            "rationale": "正文直接将该肽序列对应到经典蛋白编码基因，因此归入经典蛋白编码区来源。",
        }

    if sequence in FIG7_PEPTIDES:
        gene = FIG7_PEPTIDES[sequence]
        return {
            "class": "noncoding_region_encoded",
            "parent": "non_gene_mutation_derived",
            "gene": gene,
            "type": "non-canonical HLA-I peptide (noncHLAIp)",
            "evidence_ids": [EVIDENCE["fig7"], EVIDENCE["text_p9"], EVIDENCE["definition"]],
            "locator": f"PDF 第12页 Fig. 7b，同一行来源基因 {gene} / 肽序列 {sequence}；第4页给出 noncHLAIp 定义",
            "quote": f"Fig. 7b row: {gene} - {sequence}; tumor-specific noncHLAIp in lung cancer patient C3N-02289.",
            "rationale": "Fig. 7b 将肽序列与该非编码来源基因逐行对应；论文将该图所列项目标为 noncHLAIp。",
        }

    if sequence in OTHER_NONCODING:
        gene, quote = OTHER_NONCODING[sequence]
        ids = [EVIDENCE["text_p9"], EVIDENCE["definition"]] if sequence == "KYKDRTNILF" else [EVIDENCE["definition"]]
        if sequence == "KYKDRTNILF":
            ids.append(EVIDENCE["fig8_caption"])
        return {
            "class": "noncoding_region_encoded",
            "parent": "non_gene_mutation_derived",
            "gene": gene,
            "type": "non-canonical HLA-I peptide (noncHLAIp)",
            "evidence_ids": ids,
            "locator": "PDF 第9页正文" if sequence == "KYKDRTNILF" else "PDF 第4页正文，SYLRRHLDF 来源说明",
            "quote": quote,
            "rationale": "正文明确说明该肽来自替代/非编码阅读框或非编码 RNA 转录本。",
        }

    if sequence in FIG8_PEPTIDES:
        gene, quote = FIG8_KNOWN_SOURCES.get(sequence, ("", ""))
        evidence_ids = [EVIDENCE["fig8"], EVIDENCE["fig8_caption"], EVIDENCE["definition"]]
        if sequence in FIG8_KNOWN_SOURCES:
            evidence_ids.append(EVIDENCE["text_p9"])
        fig_quote = f"Fig. 8a peptide row: {sequence}; group label: noncHLAIp."
        if quote:
            fig_quote = f"{quote}; Fig. 8a row: {sequence} (noncHLAIp)."
        return {
            "class": "noncoding_region_encoded",
            "parent": "non_gene_mutation_derived",
            "gene": gene,
            "type": "non-canonical HLA-I peptide (noncHLAIp)",
            "evidence_ids": evidence_ids,
            "locator": f"PDF 第13页 Fig. 8a，{sequence} 行；第14页 Fig. 8 图注说明对应 presumed non-coding gene expression",
            "quote": fig_quote,
            "rationale": (
                "Fig. 8a 将该序列列在 noncHLAIp 行组，图注说明该面板显示对应的 presumed non-coding gene expression；"
                + ("正文另明确给出来源基因/来源家族。" if gene else "正文图表未给出此条目的逐肽基因名，故不补猜 source_gene。")
            ),
        }

    raise ValueError(f"No evidence-backed classification mapping for {sequence}")


def add_audit(conn, entity_type: str, entity_id: str, field_name: str,
              old_value: str, new_value: str, reason: str, evidence_ids: list[str] | None = None) -> None:
    audit_id = f"audit_chong2020_{entity_id}_{field_name}_{len(old_value)}_{len(new_value)}"
    conn.execute(
        "INSERT OR IGNORE INTO audit_log(audit_id,entity_type,entity_id,field_name,old_value,new_value,reason,evidence_ids,run_id,actor,created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (
            audit_id, entity_type, entity_id, field_name, old_value, new_value, reason,
            json.dumps(evidence_ids or [], ensure_ascii=False), CANONICAL_RUN, "Codex evidence curation",
            dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        ),
    )


def replace_ids_in_processing_state(conn, replacements: dict[str, str | None]) -> None:
    for row in conn.execute("SELECT processing_id,candidate_observation_ids FROM literature_processing_state").fetchall():
        ids = parse_json(row["candidate_observation_ids"], [])
        if not isinstance(ids, list):
            continue
        rewritten = []
        changed = False
        for value in ids:
            key = str(value)
            if key in replacements:
                changed = True
                target = replacements[key]
                if target and target not in rewritten:
                    rewritten.append(target)
            elif key not in rewritten:
                rewritten.append(key)
        if changed:
            conn.execute(
                "UPDATE literature_processing_state SET candidate_observation_ids=? WHERE processing_id=?",
                (json.dumps(rewritten, ensure_ascii=False), row["processing_id"]),
            )


def merge_duplicate(conn, keeper: dict, duplicate: dict) -> None:
    keep_id = keeper["candidate_id"]
    duplicate_id = duplicate["candidate_id"]
    keep_payload = keeper["payload"]
    duplicate_payload = duplicate["payload"]
    for key, value in duplicate_payload.items():
        if key in {"candidate_id", "run_id", "observation_key", "peptide_key", "peptide_id"}:
            continue
        if keep_payload.get(key) in (None, "", [], {}) and value not in (None, "", [], {}):
            keep_payload[key] = value

    evidence = list(dict.fromkeys([*keeper["evidence"], *duplicate["evidence"]]))
    keep_payload["evidence_ids"] = evidence
    conn.execute(
        "UPDATE candidate_observations SET payload_json=?,evidence_ids=? WHERE candidate_id=?",
        (json.dumps(keep_payload, ensure_ascii=False), json.dumps(evidence, ensure_ascii=False), keep_id),
    )

    keeper_entity = conn.execute(
        "SELECT observation_key FROM peptide_observation_entities WHERE candidate_id=?", (keep_id,),
    ).fetchone()
    duplicate_entity = conn.execute(
        "SELECT observation_key FROM peptide_observation_entities WHERE candidate_id=?", (duplicate_id,),
    ).fetchone()
    if keeper_entity and duplicate_entity:
        for link in conn.execute(
            "SELECT link_id FROM peptide_observation_links WHERE candidate_id=?", (duplicate_id,),
        ).fetchall():
            conn.execute(
                "UPDATE peptide_observation_links SET candidate_id=?,observation_key=? WHERE link_id=?",
                (keep_id, keeper_entity["observation_key"], link["link_id"]),
            )
        conn.execute("DELETE FROM peptide_observation_entities WHERE candidate_id=?", (duplicate_id,))

    conn.execute("UPDATE field_proposals SET entity_id=? WHERE entity_id=?", (keep_id, duplicate_id))
    conn.execute("UPDATE label_assignments SET subject_id=? WHERE subject_id=?", (keep_id, duplicate_id))
    conn.execute("UPDATE label_proposals SET subject_id=? WHERE subject_id=?", (keep_id, duplicate_id))
    replace_ids_in_processing_state(conn, {duplicate_id: keep_id})

    add_audit(
        conn, "candidate_observation", duplicate_id, "deduplication",
        json.dumps({"sequence": duplicate["sequence"], "payload": duplicate_payload, "evidence_ids": duplicate["evidence"]}, ensure_ascii=False),
        json.dumps({"merged_into": keep_id, "sequence": duplicate["sequence"]}, ensure_ascii=False),
        "同一论文、同一肽序列的重复抽取；证据与非空字段已合并到保留记录。",
        evidence,
    )
    conn.execute("DELETE FROM candidate_observations WHERE candidate_id=?", (duplicate_id,))


def curate_observation(conn, item: dict, classification: dict) -> None:
    candidate_id = item["candidate_id"]
    payload = item["payload"]
    seq = item["sequence"]
    all_evidence = list(dict.fromkeys([*item["evidence"], *classification["evidence_ids"]]))
    valid_evidence = {
        row[0]
        for row in conn.execute(
            f"SELECT evidence_id FROM evidence_items WHERE study_id=? AND evidence_id IN ({','.join('?' for _ in classification['evidence_ids'])})",
            (STUDY_ID, *classification["evidence_ids"]),
        ).fetchall()
    }
    if valid_evidence != set(classification["evidence_ids"]):
        raise ValueError(f"Invalid evidence IDs for {seq}: {set(classification['evidence_ids']) - valid_evidence}")

    classification["evidence_ids"] = list(dict.fromkeys(classification["evidence_ids"]))
    origin_text = classification["gene"] or (
        "presumed non-coding source; individual source-gene name not stated in the article body"
    )
    payload.update(
        {
            "peptide_sequence": seq,
            "peptide": seq,
            "peptide_length": len(seq),
            "peptide_type": classification["type"],
            "source_gene": classification["gene"],
            "source_gene_status": "reported" if classification["gene"] else "not_reported_in_article_body",
            "source_status": "confirmed" if classification["gene"] else "undetermined",
            "source_status_zh": "来源已确定" if classification["gene"] else "来源未确定",
            "source_gene_evidence_ids": classification["evidence_ids"] if classification["gene"] else [],
            "source_gene_locator": classification["locator"] if classification["gene"] else "",
            "source_gene_quote": classification["quote"] if classification["gene"] else "",
            "provisional_class": classification["class"],
            "confirmed_class": classification["class"],
            "classification_parent": classification["parent"],
            "classification_status": "approved",
            "classification_basis": "direct",
            "classification_confidence": "strong",
            "classification_evidence_ids": classification["evidence_ids"],
            "classification_locator": classification["locator"],
            "classification_quote": classification["quote"],
            "classification_rationale": classification["rationale"],
            "original_origin_text": origin_text,
            "classification_version": "v1",
            "extraction_status": "completed",
            "antigen_class": classification["class"],
            "evidence_ids": all_evidence,
        }
    )
    add_audit(
        conn, "candidate_observation", candidate_id, "classification",
        json.dumps({"provisional_class": item.get("provisional_class"), "confirmed_class": item.get("confirmed_class"), "classification_status": item.get("classification_status")}, ensure_ascii=False),
        json.dumps({"provisional_class": classification["class"], "confirmed_class": classification["class"], "classification_status": "approved", "source_gene": classification["gene"]}, ensure_ascii=False),
        classification["rationale"], classification["evidence_ids"],
    )
    conn.execute(
        "UPDATE candidate_observations SET extraction_status='completed',provisional_class=?,confirmed_class=?,classification_status='approved',"
        "classification_basis='direct',classification_confidence='strong',classification_evidence_ids=?,classification_locator=?,"
        "classification_quote=?,classification_rationale=?,original_origin_text=?,classification_version='v1',payload_json=?,evidence_ids=? "
        "WHERE candidate_id=?",
        (
            classification["class"], classification["class"],
            json.dumps(classification["evidence_ids"], ensure_ascii=False), classification["locator"],
            classification["quote"], classification["rationale"], origin_text,
            json.dumps(payload, ensure_ascii=False), json.dumps(all_evidence, ensure_ascii=False), candidate_id,
        ),
    )


def run(apply: bool) -> None:
    if not DB_PATH.exists():
        raise FileNotFoundError(DB_PATH)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=10000")

    debug_rows = conn.execute(
        "SELECT candidate_id,run_id,payload_json FROM candidate_observations WHERE data_profile='peptide_observation' AND study_id=?",
        (DEBUG_STUDY_ID,),
    ).fetchall()
    article_rows = rows_for_profile(conn, STUDY_ID)
    grouped: dict[str, list[dict]] = collections.defaultdict(list)
    for item in article_rows:
        grouped[item["sequence"]].append(item)
    duplicate_count = sum(len(items) - 1 for items in grouped.values())
    if len(debug_rows) != 40 or len(article_rows) != 47 or len(grouped) != 40 or duplicate_count != 7:
        raise RuntimeError(
            f"Database changed from expected baseline: debug={len(debug_rows)}, article={len(article_rows)}, "
            f"unique={len(grouped)}, duplicate_excess={duplicate_count}; refusing mutation."
        )

    classifications = {seq: classification_for(seq) for seq in grouped}
    counts = collections.Counter(value["class"] for value in classifications.values())
    if counts != {"noncoding_region_encoded": 36, "canonical_protein_derived": 4}:
        raise RuntimeError(f"Unexpected classification totals: {dict(counts)}")
    evidence_ids = sorted({
        evidence_id
        for classification in classifications.values()
        for evidence_id in classification["evidence_ids"]
    })
    evidence_rows = conn.execute(
        f"SELECT evidence_id FROM evidence_items WHERE study_id=? AND evidence_id IN ({','.join('?' for _ in evidence_ids)})",
        (STUDY_ID, *evidence_ids),
    ).fetchall()
    missing_evidence = set(evidence_ids) - {row[0] for row in evidence_rows}
    if missing_evidence:
        raise RuntimeError(f"Classification evidence is missing from the article evidence store: {sorted(missing_evidence)}")

    print(f"Database: {DB_PATH}")
    print(f"Debug observations to remove: {len(debug_rows)}")
    print(f"Article observations before deduplication: {len(article_rows)}")
    print(f"Duplicate article observations to merge: {duplicate_count}")
    print(f"Unique peptides after cleanup: {len(grouped)}")
    print(f"Classification totals: {dict(counts)}")
    print(f"Verified classification evidence references: {len(evidence_ids)}")
    if not apply:
        print("Dry run only. No database changes were made. Pass --apply to execute.")
        conn.close()
        return

    backup_path = DB_PATH.with_name(
        f"gui_curation.before_chong2020_cleanup_{dt.datetime.now().strftime('%Y%m%d_%H%M%S')}.sqlite"
    )
    backup_conn = sqlite3.connect(backup_path)
    conn.backup(backup_conn)
    backup_conn.close()
    print(f"Backup: {backup_path}")

    try:
        conn.execute("BEGIN IMMEDIATE")
        columns = {row[1] for row in conn.execute("PRAGMA table_info(candidate_observations)")}
        if "extraction_status" not in columns:
            conn.execute(
                "ALTER TABLE candidate_observations ADD COLUMN extraction_status TEXT NOT NULL DEFAULT 'completed'"
            )
        conn.execute(
            "UPDATE candidate_observations SET extraction_status=CASE "
            "WHEN COALESCE(json_extract(payload_json,'$.peptide_sequence'),json_extract(payload_json,'$.peptide'),'')='' "
            "THEN 'incomplete' ELSE 'completed' END WHERE data_profile='peptide_observation'"
        )

        # Merge repeated peptide records first, keeping the complete extraction run.
        id_replacements: dict[str, str | None] = {}
        for sequence, items in sorted(grouped.items()):
            ordered = sorted(
                items,
                key=lambda item: (
                    item["run_id"] == CANONICAL_RUN,
                    len(item["evidence"]),
                    sum(value not in (None, "", [], {}) for value in item["payload"].values()),
                ),
                reverse=True,
            )
            keeper = ordered[0]
            for duplicate in ordered[1:]:
                merge_duplicate(conn, keeper, duplicate)
                id_replacements[duplicate["candidate_id"]] = keeper["candidate_id"]

        # Remove synthetic debug observations and their run-scoped derived rows; retain source evidence and run logs.
        debug_ids = [row["candidate_id"] for row in debug_rows]
        debug_payloads = [parse_json(row["payload_json"], {}) for row in debug_rows]
        debug_entity_ids = list(dict.fromkeys(
            str(payload.get("entity_id")) for payload in debug_payloads if payload.get("entity_id")
        ))
        debug_peptide_ids = list(dict.fromkeys(
            str(payload.get("peptide_id")) for payload in debug_payloads if payload.get("peptide_id")
        ))
        for row in debug_rows:
            payload = parse_json(row["payload_json"], {})
            add_audit(
                conn, "candidate_observation", row["candidate_id"], "debug_record_removal",
                json.dumps({"study_id": DEBUG_STUDY_ID, "payload": payload}, ensure_ascii=False),
                "removed_from_active_candidate_observations",
                "合成调试运行记录，不属于文献观察；保留运行日志和来源证据。",
                parse_json(payload.get("evidence_ids"), []) if isinstance(payload.get("evidence_ids"), str) else payload.get("evidence_ids", []),
            )

        debug_placeholders = ",".join("?" for _ in debug_ids)
        conn.execute(f"DELETE FROM peptide_observation_links WHERE candidate_id IN ({debug_placeholders})", debug_ids)
        conn.execute(f"DELETE FROM peptide_observation_entities WHERE candidate_id IN ({debug_placeholders})", debug_ids)
        conn.execute("DELETE FROM field_proposals WHERE run_id=?", ("run_68ae3c04688f1174",))
        conn.execute("DELETE FROM label_assignments WHERE run_id=?", ("run_68ae3c04688f1174",))
        conn.execute("DELETE FROM label_proposals WHERE run_id=?", ("run_68ae3c04688f1174",))
        conn.execute("DELETE FROM score_components WHERE run_id=?", ("run_68ae3c04688f1174",))
        replace_ids_in_processing_state(conn, {item: None for item in debug_ids})
        conn.execute(f"DELETE FROM candidate_observations WHERE candidate_id IN ({debug_placeholders})", debug_ids)

        # Clear orphaned peptide identities created only by the debug run.
        for peptide_id in debug_peptide_ids:
            conn.execute(
                "DELETE FROM peptide_entities WHERE peptide_id=? AND NOT EXISTS "
                "(SELECT 1 FROM peptide_observation_entities e WHERE e.peptide_id=peptide_entities.peptide_id)",
                (peptide_id,),
            )

        # Re-read the retained records after merges, then apply evidence-backed classes.
        retained = rows_for_profile(conn, STUDY_ID)
        if len(retained) != 40 or len({row["sequence"] for row in retained}) != 40:
            raise RuntimeError("Post-deduplication candidate count or sequence uniqueness check failed")
        for item in retained:
            curate_observation(conn, item, classifications[item["sequence"]])

        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    print("Cleanup transaction committed.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="write changes after creating a SQLite backup")
    args = parser.parse_args()
    run(args.apply)

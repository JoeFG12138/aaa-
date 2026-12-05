"""Build the first-round evidence funnel and origin composition report.

Two deliberately different denominators:
  * Origin composition uses ALL peptide observations (group_level included).
  * Per-peptide mutation->peptide mapping uses ONLY the eligible cohort
    (per_peptide + full evidence triad), via mutation_mapping_funnel().
Mixing the two is the exact error the scope field was added to prevent.

Usage:
  python scripts/build_evidence_funnel.py            # print report
  python scripts/build_evidence_funnel.py --write   # also write JSON to data/inventory
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

REPO = Path("D:/AAA课题")
sys.path.insert(0, str(REPO / "gui"))
import agent_backend as ab  # noqa: E402


def composition(rows: list[dict]) -> dict[str, int]:
    counts: Counter[str] = Counter()
    for row in rows:
        payload = row.get("payload") or {}
        cls = str(row.get("provisional_class") or payload.get("provisional_class") or "unclassified")
        counts[cls] += 1
    return dict(counts.most_common())


def evidence_stages(rows: list[dict]) -> dict[str, int]:
    stages = Counter()
    for row in rows:
        payload = row.get("payload") or {}
        stages["observations"] += 1
        if row.get("evidence_ids") or payload.get("evidence_ids"):
            stages["with_evidence_ids"] += 1
        if payload.get("classification_evidence_ids") or row.get("classification_evidence_ids"):
            stages["with_classification_evidence"] += 1
        if str(row.get("classification_quote") or payload.get("classification_quote") or "").strip():
            stages["with_classification_quote"] += 1
        if str(row.get("mutation_evidence_scope") or payload.get("mutation_evidence_scope") or "").strip():
            stages["with_mutation_scope"] += 1
    return dict(stages)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()

    rows = ab.list_candidate_observations(limit=100000)
    funnel = ab.mutation_mapping_funnel()
    cohort = ab.list_mutation_mapping_observations(limit=100000)
    report = {
        "generated_at": ab.utc_now(),
        "database": str(ab.DB),
        "first_round_scope": {
            "species": "human", "mhc": "MHC-I", "evidence": "experimental",
            "cancer_types": "pan-cancer",
            "note": "Descriptive filter for first-round analysis, not yet applied to extraction.",
        },
        "origin_composition": {
            "denominator": "all candidate observations (scope NOT filtered)",
            "total": len(rows),
            "by_provisional_class": composition(rows),
        },
        "evidence_funnel": evidence_stages(rows),
        "per_peptide_mutation_mapping": {
            "rule": "only per_peptide + full mutation evidence triad",
            "funnel": funnel,
            "eligible_count": len(cohort),
            "eligible_peptides": [r["peptide"] for r in cohort],
        },
        "review_state": dict(Counter(
            str(r.get("review_status") or "pending") for r in rows
        )),
    }

    print("=== 来源构成（全量，不按作用域过滤） ===")
    print(f"候选观察总数: {len(rows)}")
    for cls, count in report["origin_composition"]["by_provisional_class"].items():
        print(f"  {cls:36s} {count}")
    print("\n=== 证据漏斗 ===")
    for stage, count in report["evidence_funnel"].items():
        print(f"  {stage:36s} {count}")
    print("\n=== 逐条突变→肽映射队列（严格排除组级） ===")
    cand = funnel["tables"]["candidate_observations"]
    print(f"  候选观察总数                {cand['total']}")
    for key, label in ab.MUTATION_MAPPING_EXCLUSIONS.items():
        print(f"  {label:30s} {cand['by_exclusion'][key]}")
    print(f"  合格（可进入逐条分析）        {cand['eligible']}")
    print(f"  合格肽: {', '.join(report['per_peptide_mutation_mapping']['eligible_peptides']) or '(无)'}")
    print("\n=== 审核状态 ===")
    for status, count in report["review_state"].items():
        print(f"  {status:36s} {count}")

    if args.write:
        out = REPO / "data/inventory" / f"evidence_funnel_{datetime.now():%Y%m%d}.json"
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nwritten: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

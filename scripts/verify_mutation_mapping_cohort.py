"""Verify the per-peptide mutation->peptide mapping cohort rule.

Rule: only ``mutation_evidence_scope="per_peptide"`` with its own evidence
triad may enter a per-peptide mapping analysis.  group_level / unstated /
missing / invalid scopes are always excluded, even when a triad is present.
Origin-composition statistics keep using the full observation set.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO = Path("D:/AAA课题")
sys.path.insert(0, str(REPO / "gui"))
import agent_backend as ab  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, condition: bool) -> None:
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"PASS  {name}")
    else:
        FAIL += 1
        print(f"FAIL  {name}")


def main() -> int:
    check("allowed scopes == per_peptide only",
          ab.MUTATION_MAPPING_ALLOWED_SCOPES == frozenset({"per_peptide"}))
    check("SQL filter pins per_peptide",
          "mutation_evidence_scope" in ab.MUTATION_MAPPING_SQL_WHERE
          and "'per_peptide'" in ab.MUTATION_MAPPING_SQL_WHERE)

    triad = {
        "mutation_evidence_ids": '["ev_1"]',
        "mutation_locator": "Table 1 row 25",
        "mutation_quote": "KRAS G12D peptide GADGVGKSAL",
    }
    cases = [
        ({}, "scope_missing"),
        ({"mutation_evidence_scope": ""}, "scope_missing"),
        ({"mutation_evidence_scope": "group_level", **triad}, "scope_group_level"),
        ({"mutation_evidence_scope": "unstated", **triad}, "scope_unstated"),
        ({"mutation_evidence_scope": "unknown_value"}, "scope_invalid"),
        ({"mutation_evidence_scope": "per_peptide"}, "triad_missing"),
        ({"mutation_evidence_scope": "per_peptide",
          "mutation_evidence_ids": "[]", "mutation_locator": "L",
          "mutation_quote": "Q"}, "triad_missing"),
        ({"mutation_evidence_scope": "per_peptide", **triad}, "eligible"),
        ({"payload": {"mutation_evidence_scope": "per_peptide",
                      "mutation_evidence_ids": ["ev_1"],
                      "mutation_locator": "L", "mutation_quote": "Q"}}, "eligible"),
    ]
    for index, (row, expected) in enumerate(cases, 1):
        got = ab.mutation_mapping_exclusion(row)
        check(f"exclusion case {index} -> {expected}", got == expected)

    funnel = ab.mutation_mapping_funnel()
    cand = funnel["tables"]["candidate_observations"]
    formal = funnel["tables"]["observations"]
    check("funnel reports both tables", cand["total"] > 0 and "total" in formal)
    check("group_level rows are excluded",
          cand["by_exclusion"]["scope_group_level"] >= 5)
    check("excluded + eligible == total",
          cand["excluded"] + cand["eligible"] == cand["total"])
    check("funnel totals agree",
          funnel["eligible_total"] == cand["eligible"] + formal["eligible"])

    cohort = ab.list_mutation_mapping_observations()
    check("cohort is non-empty", len(cohort) > 0)
    check("every cohort row is per_peptide",
          all(row["mutation_evidence_scope"] == "per_peptide" for row in cohort))
    check("no group_level row leaked into cohort",
          not any(row["mutation_evidence_scope"] == "group_level" for row in cohort))
    check("every cohort row has full triad",
          all(row["mutation_evidence_ids"] and row["mutation_locator"]
              and row["mutation_quote"] for row in cohort))
    check("KRAS per_peptide mapping is retained",
          any("GADGVGKSAL" in str(row["peptide"]) for row in cohort))

    # The full origin-composition view must NOT be filtered by scope.
    all_rows = ab.list_candidate_observations(limit=10000)
    check("origin-composition view stays unfiltered",
          len(all_rows) >= cand["total"])

    print(f"\n{PASS} passed, {FAIL} failed")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Verify mutation-origin scope fields are wired end to end.

Checks:
  1. field registration (profile / publishable / alias)
  2. scope normalisation (per_peptide requires its own evidence triad)
  3. prompt coverage for every extraction path
  4. schema columns on both staged and formal observation tables
"""

from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GUI = ROOT / "gui"
sys.path.insert(0, str(GUI))
os.environ.setdefault("TCR_PMHC_ROOT", str(ROOT))

import agent_backend as ab  # noqa: E402

SCOPE_FIELDS = (
    "mutation_evidence_scope",
    "mutation_evidence_ids",
    "mutation_locator",
    "mutation_quote",
    "mutation_rationale",
)

failures: list[str] = []
checks: list[str] = []


def check(label: str, condition: bool) -> None:
    checks.append(f"{'PASS' if condition else 'FAIL'}  {label}")
    if not condition:
        failures.append(label)


profile_fields = set(ab.literature_data_profile("peptide_observation")["fields"])
check("profile registers all mutation evidence fields", all(f in profile_fields for f in SCOPE_FIELDS))
check("all fields publishable", all(f in ab.PUBLISHABLE_FIELDS for f in SCOPE_FIELDS))
for alias in ("mutation_scope", "mutationevidencescope", "mutation_locator", "mutation_quote"):
    check(f"alias {alias} -> scope family", ab._candidate_payload_field(alias).startswith("mutation_"))

check("valid scope kept", ab._mutation_evidence_fields({
    "mutation_evidence_scope": "per_peptide",
    "mutation_evidence_ids": ["e1"], "mutation_locator": "Table 1 row 25",
    "mutation_quote": "G12D peptide",
})["mutation_evidence_scope"] == "per_peptide")
check("group scope kept", ab._mutation_evidence_fields({
    "mutation_evidence_scope": "group_level",
})["mutation_evidence_scope"] == "group_level")
check("unknown scope dropped", ab._mutation_evidence_fields({
    "mutation_evidence_scope": "invented",
})["mutation_evidence_scope"] == "")
check("per_peptide without triad downgraded", ab._mutation_evidence_fields({
    "mutation_evidence_scope": "per_peptide",
})["mutation_evidence_scope"] == "unstated")

# The backend was split into dependency-ordered modules; prompts now live in
# one of the ab_*.py modules rather than necessarily in the facade itself.
source = "\n".join(
    path.read_text(encoding="utf-8")
    for path in [GUI / "agent_backend.py", *sorted(GUI.glob("ab_*.py"))]
)
for marker in ("mutation_evidence_scope", "group_level", "per_peptide", "unstated"):
    check(f"prompt/source mentions {marker}", marker in source)

check("schema bootstrap opens DB", ab.connect() is not None)
real = sqlite3.connect(ab.DB)
for table in ("observations", "candidate_observations"):
    cols = {row[1] for row in real.execute(f"PRAGMA table_info({table})")}
    check(f"{table} has scope columns", all(f in cols for f in SCOPE_FIELDS))
real.close()

for item in checks:
    print(item)
if failures:
    print(f"\nFAILED: {len(failures)} check(s)")
    raise SystemExit(1)
print(f"\nAll {len(checks)} checks passed")

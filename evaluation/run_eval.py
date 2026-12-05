#!/usr/bin/env python
"""Deterministic offline evaluation for the general Agent.

The cases in ``cases.jsonl`` do not call a model: they check skill routing,
evidence anchoring, tool policy and runtime contracts.  That makes the same
run usable as a regression gate after changing prompts, skills or tool rules.

Usage:
    python evaluation/run_eval.py
    python evaluation/run_eval.py --min-score 0.95
    python evaluation/run_eval.py --json evaluation/reports/latest.json --md evaluation/reports/latest.md
    python evaluation/run_eval.py --with-metrics
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
for candidate in (ROOT, ROOT / "gui"):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

CASES_PATH = Path(__file__).with_name("cases.jsonl")


def load_cases(path: Path = CASES_PATH) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        value = json.loads(line)
        if isinstance(value, dict):
            rows.append(value)
    return rows


class Evaluator:
    def __init__(self) -> None:
        from agent_runtime import AgentRuntime, SkillRegistry
        from agent_tools import build_default_registry

        self.registry = build_default_registry()
        self.runtime = AgentRuntime(skill_registry=SkillRegistry(ROOT))
        self.schemas = self.registry.schemas()

    def evaluate(self, case: dict[str, Any]) -> dict[str, Any]:
        kind = str(case.get("kind") or "")
        handler = getattr(self, f"_eval_{kind}", None)
        if handler is None:
            return {"passed": False, "actual": "", "detail": f"未知用例类型：{kind}"}
        try:
            return handler(case)
        except Exception as exc:
            return {"passed": False, "actual": "", "detail": f"{type(exc).__name__}: {exc}"}

    def _eval_skill_routing(self, case: dict[str, Any]) -> dict[str, Any]:
        from general_agent.skills import choose_skill

        actual = choose_skill(str(case.get("input") or ""))
        return {"passed": actual == case.get("expected"), "actual": actual, "detail": ""}

    def _eval_evidence_anchor(self, case: dict[str, Any]) -> dict[str, Any]:
        from general_agent.domain_tools import classify_anchor

        actual = classify_anchor(
            str(case.get("peptide") or ""),
            str(case.get("quote") or ""),
            str(case.get("locator") or ""),
        )
        return {"passed": actual == case.get("expected"), "actual": actual, "detail": ""}

    def _eval_tool_policy(self, case: dict[str, Any]) -> dict[str, Any]:
        if case.get("skill"):
            skill = self.runtime.skills.get(str(case["skill"]))
            filtered, scope = self.runtime._filter_tools_for_skill(self.schemas, skill)
            names = {str(item.get("name") or "") for item in filtered}
            missing = [name for name in case.get("must_include", []) if name not in names]
            leaked = [name for name in case.get("must_exclude", []) if name in names]
            passed = not missing and not leaked and bool(scope.get("filtered"))
            return {
                "passed": passed,
                "actual": f"kept={len(names)}",
                "detail": f"missing={missing} leaked={leaked}",
            }
        from general_agent.permissions import permission_level, requires_approval

        tool = str(case.get("tool") or "")
        level = permission_level(tool)
        approval = requires_approval(tool)
        passed = level == case.get("expected_level") and approval == bool(case.get("expected_approval"))
        return {"passed": passed, "actual": f"{level}/approval={approval}", "detail": ""}

    def _eval_contract(self, case: dict[str, Any]) -> dict[str, Any]:
        check = str(case.get("check") or "")
        if check == "load_skill":
            from general_agent.skills import get_skill

            skill = get_skill(str(case.get("skill") or ""))
            text = str(skill.get("instructions") or "")
            needle = str(case.get("must_contain") or "")
            return {
                "passed": bool(text) and needle in text,
                "actual": f"{len(text)} chars",
                "detail": "",
            }
        if check == "signature_scope":
            from general_agent.permissions import tool_signature

            tool = str(case.get("tool") or "")
            arguments = case.get("arguments") or {}
            first = tool_signature(tool, arguments, scope="run-a")
            second = tool_signature(tool, arguments, scope="run-b")
            repeated = tool_signature(tool, arguments, scope="run-a")
            return {
                "passed": first != second and first == repeated,
                "actual": f"{first[:8]}/{second[:8]}",
                "detail": "",
            }
        return {"passed": False, "actual": "", "detail": f"未知 contract：{check}"}


def _write_json(path: Path, report: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


def _write_markdown(path: Path, report: dict[str, Any]) -> None:
    lines = [
        "# Agent 离线评测报告",
        "",
        f"- 用例数：{report['cases']}",
        f"- 通过：{report['passed']}",
        f"- 失败：{report['failed']}",
        f"- 得分：{report['score']}",
        "",
        "## 分类结果",
        "",
        "| 类型 | 通过 | 总数 |",
        "| --- | --- | --- |",
    ]
    for kind, stats in report["by_kind"].items():
        lines.append(f"| {kind} | {stats['passed']} | {stats['total']} |")
    lines.extend(["", "## 失败用例", ""])
    failed = [item for item in report["results"] if not item["passed"]]
    if not failed:
        lines.append("无失败用例。")
    else:
        lines.extend(["| 用例 | 类型 | 期望 | 实际 | 说明 |", "| --- | --- | --- | --- | --- |"])
        for item in failed:
            expected = item.get("expected") or item.get("expected_level") or item.get("check") or ""
            lines.append(
                f"| {item['id']} | {item['kind']} | {expected} | {item.get('actual') or ''} | {item.get('detail') or ''} |"
            )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the offline Agent evaluation.")
    parser.add_argument("--cases", default=str(CASES_PATH))
    parser.add_argument("--json", default="")
    parser.add_argument("--md", default="")
    parser.add_argument("--min-score", type=float, default=0.0)
    parser.add_argument("--with-metrics", action="store_true", help="also print trace metrics")
    args = parser.parse_args(argv)

    cases = load_cases(Path(args.cases))
    evaluator = Evaluator()
    results: list[dict[str, Any]] = []
    for case in cases:
        outcome = evaluator.evaluate(case)
        results.append({
            **case,
            "actual": outcome.get("actual"),
            "passed": bool(outcome.get("passed")),
            "detail": outcome.get("detail", ""),
        })

    total = len(results)
    passed = sum(1 for item in results if item["passed"])
    score = round(passed / total, 4) if total else 0.0
    by_kind: dict[str, dict[str, int]] = {}
    for kind in sorted({str(item.get("kind") or "") for item in results}):
        subset = [item for item in results if str(item.get("kind") or "") == kind]
        by_kind[kind] = {
            "total": len(subset),
            "passed": sum(1 for item in subset if item["passed"]),
        }
    report = {
        "cases": total,
        "passed": passed,
        "failed": total - passed,
        "score": score,
        "by_kind": by_kind,
        "results": results,
    }

    for item in results:
        mark = "PASS" if item["passed"] else "FAIL"
        expected = item.get("expected") or item.get("expected_level") or item.get("check") or ""
        suffix = f"  {item['detail']}" if item.get("detail") else ""
        print(f"[{mark}] {item['id']:<12} {item['kind']:<15} expected={expected} actual={item.get('actual')}{suffix}")
    print(f"\nSCORE {passed}/{total} = {score}")
    for kind, stats in by_kind.items():
        print(f"  {kind}: {stats['passed']}/{stats['total']}")

    if args.json:
        _write_json(Path(args.json), report)
        print(f"JSON -> {args.json}")
    if args.md:
        _write_markdown(Path(args.md), report)
        print(f"Markdown -> {args.md}")
    if args.with_metrics:
        try:
            from trace_metrics import collect, render_markdown

            metrics = collect()
            print("\n" + render_markdown(metrics))
        except Exception as exc:
            print(f"\nTrace metrics unavailable: {exc}")

    return 0 if score >= float(args.min_score) else 1


if __name__ == "__main__":
    raise SystemExit(main())

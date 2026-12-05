#!/usr/bin/env python
"""Aggregate run-level health metrics from the local SQLite audit store.

The workbench already persists every Agent run and every runtime event.  This
module turns that audit trail into a small number of comparable indicators:
completion rate, duration, tool failure rate, approval count and per-skill
usage.  No model call is involved, so it is cheap enough to run on every
change together with ``run_eval.py``.

Usage:
    python evaluation/trace_metrics.py
    python evaluation/trace_metrics.py --limit 200 --json evaluation/reports/metrics.json
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
for candidate in (ROOT, ROOT / "gui"):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))


def _connect():
    from agent_backend import connect

    return connect()


def _parse_time(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def _percentile(values: list[float], percent: float) -> float:
    if not values:
        return 0.0
    items = sorted(values)
    index = min(len(items) - 1, max(0, int(round((percent / 100.0) * (len(items) - 1)))))
    return round(items[index], 2)


def _mean(values: list[float]) -> float:
    return round(sum(values) / len(values), 2) if values else 0.0


def collect(limit_runs: int = 100) -> dict[str, Any]:
    """Return run, tool and approval indicators for the most recent runs."""
    limit = max(1, min(int(limit_runs or 100), 2000))
    connection = _connect()
    try:
        run_rows = connection.execute(
            "SELECT run_id, task_type, skill_id, status, started_at, finished_at, tool_round "
            "FROM agent_runs ORDER BY started_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        runs = [dict(row) for row in run_rows]
        run_ids = [str(item.get("run_id") or "") for item in runs if str(item.get("run_id") or "")]
        events: list[dict[str, Any]] = []
        if run_ids:
            placeholders = ",".join("?" for _ in run_ids)
            event_rows = connection.execute(
                f"SELECT run_id, stage, payload_json FROM agent_runtime_events WHERE run_id IN ({placeholders})",
                tuple(run_ids),
            ).fetchall()
            for row in event_rows:
                item = dict(row)
                try:
                    item["payload"] = json.loads(item.pop("payload_json") or "{}")
                except (TypeError, ValueError, json.JSONDecodeError):
                    item["payload"] = {}
                events.append(item)
    finally:
        connection.close()

    status_counts = Counter(str(item.get("status") or "unknown") for item in runs)
    durations: list[float] = []
    for item in runs:
        start = _parse_time(item.get("started_at"))
        end = _parse_time(item.get("finished_at"))
        if start and end:
            durations.append(max(0.0, (end - start).total_seconds()))

    tool_calls = 0
    tool_failed = 0
    approvals = 0
    rounds_by_run: dict[str, int] = defaultdict(int)
    for item in runs:
        try:
            rounds_by_run[str(item.get("run_id") or "")] = max(0, int(item.get("tool_round") or 0))
        except (TypeError, ValueError):
            continue
    for event in events:
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        stage = str(event.get("stage") or payload.get("stage") or "")
        lifecycle = str(payload.get("lifecycle") or "")
        status = str(payload.get("status") or "").strip().lower()
        # Older events predate the lifecycle field; treat a running tool
        # event as the start marker so the metric still counts them.
        is_started = lifecycle == "started" or (not lifecycle and status == "running")
        if stage == "tool" and is_started:
            tool_calls += 1
        if stage == "tool" and status == "failed":
            tool_failed += 1
        if stage == "approval":
            approvals += 1
        try:
            round_no = int(payload.get("tool_round") or 0)
        except (TypeError, ValueError):
            round_no = 0
        if round_no:
            run_id = str(event.get("run_id") or "")
            rounds_by_run[run_id] = max(rounds_by_run.get(run_id, 0), round_no)

    total = len(runs)
    by_skill: dict[str, dict[str, Any]] = {}
    for item in runs:
        skill = str(item.get("skill_id") or "unknown")
        bucket = by_skill.setdefault(skill, {"runs": 0, "completed": 0})
        bucket["runs"] += 1
        if str(item.get("status") or "") == "completed":
            bucket["completed"] += 1
    for bucket in by_skill.values():
        bucket["completion_rate"] = round(bucket["completed"] / bucket["runs"], 4) if bucket["runs"] else 0.0

    return {
        "window": {
            "limit_runs": limit,
            "runs_loaded": total,
            "newest": str(runs[0].get("started_at") or "") if runs else "",
            "oldest": str(runs[-1].get("started_at") or "") if runs else "",
        },
        "runs": {
            "total": total,
            "status_counts": dict(status_counts),
            "completion_rate": round((status_counts.get("completed", 0) / total), 4) if total else 0.0,
            "failure_rate": round((status_counts.get("failed", 0) / total), 4) if total else 0.0,
        },
        "duration_seconds": {
            "samples": len(durations),
            "avg": _mean(durations),
            "p50": _percentile(durations, 50),
            "p90": _percentile(durations, 90),
            "max": round(max(durations), 2) if durations else 0.0,
        },
        "tools": {
            "calls": tool_calls,
            "failed": tool_failed,
            "failure_rate": round(tool_failed / tool_calls, 4) if tool_calls else 0.0,
        },
        "approvals": {"count": approvals},
        "rounds": {
            "runs_with_tools": sum(1 for value in rounds_by_run.values() if value > 0),
            "avg": _mean([float(value) for value in rounds_by_run.values() if value > 0]),
            "max": max(rounds_by_run.values()) if rounds_by_run else 0,
        },
        "by_skill": dict(sorted(by_skill.items(), key=lambda item: item[1]["runs"], reverse=True)),
    }


def render_markdown(report: dict[str, Any]) -> str:
    runs = report.get("runs") or {}
    duration = report.get("duration_seconds") or {}
    tools = report.get("tools") or {}
    rounds = report.get("rounds") or {}
    window = report.get("window") or {}
    lines = [
        "# Agent 运行指标",
        "",
        f"统计窗口：最近 {window.get('limit_runs')} 个 run（实际 {window.get('runs_loaded')} 个）",
        "",
        "| 指标 | 数值 |",
        "| --- | --- |",
        f"| Run 总数 | {runs.get('total', 0)} |",
        f"| 完成率 | {runs.get('completion_rate', 0)} |",
        f"| 失败率 | {runs.get('failure_rate', 0)} |",
        f"| 平均耗时（秒） | {duration.get('avg', 0)} |",
        f"| 中位耗时（秒） | {duration.get('p50', 0)} |",
        f"| P90 耗时（秒） | {duration.get('p90', 0)} |",
        f"| 工具调用数 | {tools.get('calls', 0)} |",
        f"| 工具失败率 | {tools.get('failure_rate', 0)} |",
        f"| 审批次数 | {(report.get('approvals') or {}).get('count', 0)} |",
        f"| 使用工具的 Run | {rounds.get('runs_with_tools', 0)} |",
        f"| 平均工具轮次 | {rounds.get('avg', 0)} |",
        "",
        "## 状态分布",
        "",
    ]
    status_counts = runs.get("status_counts") or {}
    if status_counts:
        lines.extend(["| 状态 | 数量 |", "| --- | --- |"])
        for status, count in sorted(status_counts.items(), key=lambda item: -item[1]):
            lines.append(f"| {status} | {count} |")
    else:
        lines.append("暂无运行记录。")
    lines.extend(["", "## 按技能统计", ""])
    by_skill = report.get("by_skill") or {}
    if by_skill:
        lines.extend(["| 技能 | Run 数 | 完成数 | 完成率 |", "| --- | --- | --- | --- |"])
        for skill, bucket in by_skill.items():
            lines.append(
                f"| {skill} | {bucket['runs']} | {bucket['completed']} | {bucket['completion_rate']} |"
            )
    else:
        lines.append("暂无按技能统计。")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Aggregate Agent run metrics.")
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--json", default="")
    parser.add_argument("--md", default="")
    args = parser.parse_args(argv)

    report = collect(args.limit)
    print(render_markdown(report))
    if args.json:
        path = Path(args.json)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nJSON -> {args.json}")
    if args.md:
        path = Path(args.md)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(render_markdown(report) + "\n", encoding="utf-8")
        print(f"Markdown -> {args.md}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

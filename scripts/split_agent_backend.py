"""Generate dependency-ordered modules from gui/agent_backend.py.

The original file stays untouched until --apply is given.  With --apply the
script writes six domain modules plus a rewritten facade at the original path
(a git-tracked backup therefore remains available).

Cross-module references are resolved from an AST reference graph, so imports
are generated from actual usage rather than guessed from names.
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from analyze_backend_dependencies import ScopeCollector, _domain  # noqa: E402

SRC = ROOT / "gui" / "agent_backend.py"
REPORT = ROOT / "data" / "inventory" / "backend_dependency_report.json"
TARGET_MODULES = 6
TARGET_LINES = 3200


def _unit_start(node: ast.AST) -> int:
    start = node.lineno
    for dec in getattr(node, "decorator_list", []):
        start = min(start, dec.lineno)
    return start


def _collect() -> dict:
    src = SRC.read_text(encoding="utf-8")
    lines = src.splitlines()
    tree = ast.parse(src)
    report = json.loads(REPORT.read_text(encoding="utf-8"))

    units = []
    for node in tree.body:
        start = _unit_start(node)
        end = getattr(node, "end_lineno", node.lineno)
        while start > 1 and lines[start - 2].lstrip().startswith("#"):
            start -= 1
        units.append({
            "node": node,
            "name": getattr(node, "name", None),
            "start": start,
            "end": end,
            "text": "\n".join(lines[start - 1:end]),
            "is_def": isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)),
        })

    symbols = {}
    for u in units:
        if not u["is_def"]:
            continue
        node = u["node"]
        symbols[u["name"]] = {
            "size": u["end"] - u["start"] + 1,
            "domain": _domain(u["name"]),
            "unit": u,
            "refs": set(),
            "kind": "class" if isinstance(node, ast.ClassDef) else "function",
        }
    # Constants are dependency roots and must be visible to the reference collector.
    constants = {n for n, m in report["symbols"].items() if m["kind"] == "constant"}
    for name in constants:
        symbols[name] = {
            "size": report["symbols"][name]["size"],
            "domain": "state",
            "unit": None,
            "refs": set(),
            "kind": "constant",
        }
    module_symbols = set(symbols)

    for name, meta in list(symbols.items()):
        if meta["unit"] is None:
            continue
        node = meta["unit"]["node"]
        collector = ScopeCollector(module_symbols)
        for dec in getattr(node, "decorator_list", []):
            collector.visit(dec)
        if isinstance(node, ast.ClassDef):
            for base in node.bases:
                collector.visit(base)
            for kw in node.keywords:
                collector.visit(kw.value)
        else:
            for default in node.args.defaults:
                collector.visit(default)
            for default in node.args.kw_defaults:
                if default is not None:
                    collector.visit(default)
        for stmt in node.body:
            collector.visit(stmt)
        meta["refs"] = (collector.refs - {name}) & module_symbols

    seed = set(constants) | {
        "connect", "_initialize_database_connection", "utc_now", "stable_id",
        "_log_swallowed", "_backend_log_path",
    }
    # Header: docstring, future import, stdlib/third-party imports, tomllib fallback.
    header_nodes = {id(units[0]["node"])}
    header_end = 0
    for i, u in enumerate(units[1:], start=1):
        node = u["node"]
        if isinstance(node, ast.ImportFrom) and node.module == "__future__":
            header_nodes.add(id(node))
            header_end = i
            continue
        if header_end and isinstance(node, (ast.Import, ast.ImportFrom, ast.Try)):
            header_nodes.add(id(node))
            header_end = i
            continue
        break
    header = "\n".join(lines[units[1]["start"] - 1:units[header_end]["end"]]).strip("\n")

    # Module-level statements (e.g. DB = _select_persistent_database()) also
    # execute at import time and must keep their callees in the core module.
    module_level_refs = set()
    for u in units:
        if u["is_def"] or id(u["node"]) in header_nodes:
            continue
        collector = ScopeCollector(module_symbols)
        collector.visit(u["node"])
        module_level_refs |= collector.refs & module_symbols
    seed |= module_level_refs

    core = set(seed)
    changed = True
    while changed:
        changed = False
        for name in list(core):
            for ref in symbols.get(name, {}).get("refs", ()):
                if ref not in core:
                    core.add(ref)
                    changed = True

    return {
        "lines": lines,
        "units": units,
        "symbols": symbols,
        "constants": constants,
        "core": core,
        "header": header,
        "header_nodes": header_nodes,
        "docstring": units[0]["text"],
    }


def _topo_foundations_first(symbols: dict) -> list[str]:
    comps = json.loads(REPORT.read_text(encoding="utf-8"))["strongly_connected"]
    comp_of: dict[str, int] = {}
    for i, comp in enumerate(comps):
        for n in comp:
            if n in symbols:
                comp_of[n] = i
    groups: list[list[str]] = []
    for n in symbols:
        if n not in comp_of:
            comp_of[n] = len(groups)
            groups.append([n])
        else:
            while len(groups) <= comp_of[n]:
                groups.append([])
            groups[comp_of[n]].append(n)
    deps = defaultdict(set)
    indeg = Counter()
    for n, meta in symbols.items():
        for r in meta["refs"]:
            if r in symbols and comp_of[n] != comp_of[r]:
                deps[comp_of[n]].add(comp_of[r])
    for a, ds in deps.items():
        for d in ds:
            indeg[d] += 1
    ready = sorted(i for i in range(len(groups)) if not indeg[i])
    consumers_first = []
    while ready:
        i = ready.pop(0)
        consumers_first.append(i)
        for j in sorted(deps[i]):
            indeg[j] -= 1
            if indeg[j] == 0:
                ready.append(j)
    ordered = []
    for i in reversed(consumers_first):
        ordered.extend(sorted(groups[i]))
    return ordered


def _plan(data: dict) -> dict[str, set[str]]:
    symbols = data["symbols"]
    rest = [n for n in _topo_foundations_first(symbols) if n not in data["core"]]
    plan = {"ab_core": set(data["core"])}
    used_names = {"ab_core"}
    current: list[str] = []
    size = 0
    n_modules = 0

    def flush() -> None:
        nonlocal current, size, n_modules
        if not current:
            return
        n_modules += 1
        signatures = {
            "ab_modelio": {"_parse_model_json", "_normalise_agent_output", "OpenAIProvider",
                           "default_model_for_provider", "_merge_model_evidence_ids"},
            "ab_literature": {"download_literature_candidate", "list_literature_candidates",
                              "literature_processing_profile", "create_run", "finish_run"},
            "ab_documents": {"extract_candidate_fields_from_document", "_document_structural_units",
                             "save_execution_plan", "search_pubmed_articles"},
            "ab_curation": {"harvest_literature", "publish_candidate_observation",
                            "export_database_release", "run_approved_plan"},
            "ab_api": {"list_candidate_observations", "list_evidence", "get_review_status",
                       "import_source_file", "publish_all_approved_reviews", "mutation_mapping_funnel"},
            "ab_agent": {"run_natural_language_task", "_execute_review_action",
                         "list_agent_conversations", "get_agent_run_snapshot"},
        }
        in_chunk = set(current)
        scored = [(len(sig & in_chunk), mod) for mod, sig in signatures.items() if mod not in used_names]
        best = max(scored, default=(0, "ab_support"))
        dom = Counter(symbols[n]["domain"] for n in current).most_common(1)[0][0]
        base = best[1] if best[0] else {
            "literature": "ab_literature", "curation": "ab_curation",
            "agent_model": "ab_agent", "other": "ab_support",
        }.get(dom, "ab_support")
        while base in used_names:
            base = f"{base}_{n_modules}"
        name = base
        used_names.add(name)
        plan[name] = set(current)
        current = []
        size = 0

    for name in rest:
        current.append(name)
        size += symbols[name]["size"]
        if size >= TARGET_LINES and len(plan) < TARGET_MODULES:
            flush()
    flush()
    return plan


def _render(data: dict, plan: dict[str, set[str]]) -> dict[str, str]:
    symbols = data["symbols"]
    owner = {n: mod for mod, names in plan.items() for n in names}
    header = data["header"]
    outputs = {}

    for mod, names in plan.items():
        parts = [
            '"""Auto-extracted from agent_backend.py by scripts/split_agent_backend.py.',
            "",
            f"Domain module: {mod}. Import through gui.agent_backend for stability.",
            '"""',
            "",
            header,
        ]
        refs = defaultdict(set)
        for n in sorted(names):
            for r in symbols[n]["refs"]:
                target = owner.get(r)
                if target and target != mod:
                    refs[target].add(r)
        if refs:
            parts.append("")
            for target in sorted(refs):
                imported = ", ".join(sorted(refs[target]))
                parts.extend([
                    "if __package__:",
                    f"    from .{target} import {imported}",
                    "else:  # pragma: no cover - top-level module import",
                    f"    from {target} import {imported}",
                    "",
                ])
        if mod == "ab_core":
            # Preserve original ordering of module-level statements and core defs.
            for u in data["units"]:
                if id(u["node"]) in data["header_nodes"]:
                    continue
                if u["is_def"] and u["name"] not in names:
                    continue
                parts.extend([u["text"], ""])
        else:
            wanted = set(names)
            for u in sorted(data["units"], key=lambda x: x["start"]):
                if u["is_def"] and u["name"] in wanted:
                    parts.extend([u["text"], ""])
        outputs[mod] = "\n".join(parts).rstrip() + "\n"

    facade = [data["docstring"], "", header, "from types import ModuleType as _ModuleType", ""]
    for mod in sorted(plan):
        exported = ", ".join(sorted(plan[mod]))
        facade.extend([
            "if __package__:",
            f"    from .{mod} import {exported}",
            "else:  # pragma: no cover - top-level module import",
            f"    from {mod} import {exported}",
            "",
        ])
    all_names = sorted(owner)
    facade.append("__all__ = [")
    for i in range(0, len(all_names), 8):
        facade.append("    " + ", ".join(repr(n) for n in all_names[i:i + 8]) + ",")
    facade.extend(["]", ""])
    # Preserve the old single-module behaviour: assigning backend.X = value
    # (used by audit/recovery scripts to patch DB or run_agent) must also
    # update every submodule that imported X.
    facade.extend([
        "_BACKEND_MODULES = frozenset({",
        "    " + ", ".join(repr(m) for m in sorted(set(plan) | {"agent_backend"})) + ",",
        "})",
        "_OWNED_NAMES = frozenset(" + repr(tuple(all_names)) + ")",
        "",
        "",
        "class _FacadeModule(_ModuleType):",
        "    def __setattr__(self, name, value):",
        "        _ModuleType.__setattr__(self, name, value)",
        "        if name not in _OWNED_NAMES:",
        "            return",
        "        for _mod_name, _mod in list(sys.modules.items()):",
        "            if _mod_name.split('.')[-1] not in _BACKEND_MODULES:",
        "                continue",
        "            if _mod is self or not hasattr(_mod, name):",
        "                continue",
        "            try:",
        "                setattr(_mod, name, value)",
        "            except Exception:",
        "                pass",
        "",
        "",
        "sys.modules[__name__].__class__ = _FacadeModule",
        "",
    ])
    outputs["agent_backend"] = "\n".join(facade)
    return outputs


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="Write files (default: dry-run)")
    args = ap.parse_args()

    data = _collect()
    plan = _plan(data)
    outputs = _render(data, plan)

    print(f"source lines={len(data['lines'])} symbols={len(data['symbols'])}")
    for mod, names in plan.items():
        lines = sum(data["symbols"][n]["size"] for n in names)
        print(f"  {mod:18} {len(names):4} symbols  ~{lines:5} lines")
    if not args.apply:
        print("\nDRY RUN only. Pass --apply to write modules.")
        return

    for mod, text in outputs.items():
        path = ROOT / "gui" / f"{mod}.py"
        path.write_text(text, encoding="utf-8")
        print(f"wrote {path.relative_to(ROOT)} ({len(text.splitlines())} lines)")


if __name__ == "__main__":
    main()

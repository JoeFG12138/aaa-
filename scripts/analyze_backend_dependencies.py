"""Read-only AST dependency analysis for gui/agent_backend.py.

Builds a scope-aware reference graph between top-level symbols, finds strongly
connected components and topological layers, and reports candidate module
boundaries.  No project code or data is modified.

Usage:
    python scripts/analyze_backend_dependencies.py
"""

from __future__ import annotations

import ast
import json
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "gui" / "agent_backend.py"
OUT_DIR = ROOT / "data" / "inventory"
OUT_JSON = OUT_DIR / "backend_dependency_report.json"
OUT_MD = OUT_DIR / "backend_dependency_report.md"


def _bind_target(node: ast.AST, scope: set[str]) -> None:
    if isinstance(node, ast.Name):
        scope.add(node.id)
    elif isinstance(node, (ast.Tuple, ast.List)):
        for item in node.elts:
            _bind_target(item, scope)
    elif isinstance(node, ast.Starred):
        _bind_target(node.value, scope)


class ScopeCollector(ast.NodeVisitor):
    """Collect references to module-level names, respecting Python scopes."""

    def __init__(self, module_symbols: set[str]) -> None:
        self.module_symbols = module_symbols
        self.scopes: list[set[str]] = [set()]
        self.refs: set[str] = set()
        self.global_writes: set[str] = set()
        self.nonlocal_names: set[str] = set()

    def _bound(self, name: str) -> bool:
        return any(name in scope for scope in self.scopes)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Load):
            if node.id in self.global_writes or node.id in self.nonlocal_names:
                self.refs.add(node.id)
            elif not self._bound(node.id) and node.id in self.module_symbols:
                self.refs.add(node.id)
        elif isinstance(node.ctx, (ast.Store, ast.Del)):
            self.scopes[-1].add(node.id)
        self.generic_visit(node)

    def _visit_function(self, node: ast.AST, args: ast.arguments) -> None:
        # Decorators and defaults are evaluated in the enclosing scope.
        for dec in getattr(node, "decorator_list", []):
            self.visit(dec)
        defaults = list(getattr(args, "defaults", []))
        defaults += [d for d in getattr(args, "kw_defaults", []) if d is not None]
        for d in defaults:
            self.visit(d)

        local = set()
        for a in (
            list(getattr(args, "posonlyargs", []))
            + list(getattr(args, "args", []))
            + list(getattr(args, "kwonlyargs", []))
        ):
            local.add(a.arg)
        for a in (getattr(args, "vararg", None), getattr(args, "kwarg", None)):
            if a is not None:
                local.add(a.arg)
        self.scopes.append(local)
        for stmt in getattr(node, "body", []):
            self.visit(stmt)
        self.scopes.pop()
        # Rebind the function name in the enclosing scope.
        if getattr(node, "name", None):
            self.scopes[-1].add(node.name)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_function(node, node.args)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_function(node, node.args)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        for default in node.args.defaults:
            self.visit(default)
        local = {a.arg for a in node.args.posonlyargs + node.args.args + node.args.kwonlyargs}
        for a in (node.args.vararg, node.args.kwarg):
            if a is not None:
                local.add(a.arg)
        self.scopes.append(local)
        self.visit(node.body)
        self.scopes.pop()

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        for base in node.bases:
            self.visit(base)
        for kw in node.keywords:
            self.visit(kw.value)
        for dec in node.decorator_list:
            self.visit(dec)
        self.scopes.append(set())
        for stmt in node.body:
            self.visit(stmt)
        self.scopes.pop()
        self.scopes[-1].add(node.name)

    def visit_Global(self, node: ast.Global) -> None:
        self.global_writes.update(node.names)

    def visit_Nonlocal(self, node: ast.Nonlocal) -> None:
        self.nonlocal_names.update(node.names)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self.scopes[-1].add(alias.asname or alias.name.split(".")[0])

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        for alias in node.names:
            self.scopes[-1].add(alias.asname or alias.name)

    def visit_Assign(self, node: ast.Assign) -> None:
        self.visit(node.value)
        for target in node.targets:
            self.visit(target)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.value is not None:
            self.visit(node.value)
        if node.annotation is not None:
            self.visit(node.annotation)
        self.visit(node.target)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        self.visit(node.value)
        self.visit(node.target)

    def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
        self.visit(node.value)
        self.visit(node.target)

    def visit_For(self, node: ast.For) -> None:
        self.visit(node.iter)
        _bind_target(node.target, self.scopes[-1])
        for stmt in node.body + node.orelse:
            self.visit(stmt)

    visit_AsyncFor = visit_For

    def visit_comprehension(self, node: ast.comprehension) -> None:
        self.visit(node.iter)
        _bind_target(node.target, self.scopes[-1])
        for cond in node.ifs:
            self.visit(cond)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.type is not None:
            self.visit(node.type)
        if node.name:
            self.scopes[-1].add(node.name)
        for stmt in node.body:
            self.visit(stmt)

    def visit_With(self, node: ast.With) -> None:
        for item in node.items:
            self.visit(item.context_expr)
            if item.optional_vars is not None:
                _bind_target(item.optional_vars, self.scopes[-1])
        for stmt in node.body:
            self.visit(stmt)

    visit_AsyncWith = visit_With


def _domain(name: str) -> str:
    n = name.lower()
    if name.isupper() or n.startswith(("_db_", "_data_root", "_schema", "_lock", "_cache")):
        return "state"
    if n.startswith(("_normalise", "normalise", "_normalize", "normalize", "canonical", "stable_id", "_stable_", "_slug")):
        return "normalize"
    if any(k in n for k in ("connect", "schema", "migrat", "backfill", "ensure_column", "vacuum", "integrity")):
        return "db"
    if any(k in n for k in ("literature", "harvest", "fulltext", "fetch_article", "extraction", "extract_", "search_id", "pubmed", "crossref", "openalex")):
        return "literature"
    if any(k in n for k in ("candidate", "review", "label", "evidence", "classif", "publish", "observation", "supersede", "dedup", "funnel", "mapping")):
        return "curation"
    if any(k in n for k in ("agent_", "run_", "plan", "model", "llm", "chat", "stream", "ccswitch", "tool_")):
        return "agent_model"
    return "other"


def _tarjan(nodes: list[str], edges: dict[str, set[str]]) -> list[list[str]]:
    index = 0
    stack: list[str] = []
    on_stack: set[str] = set()
    indices: dict[str, int] = {}
    low: dict[str, int] = {}
    components: list[list[str]] = []

    def strongconnect(v: str) -> None:
        nonlocal index
        indices[v] = low[v] = index
        index += 1
        stack.append(v)
        on_stack.add(v)
        for w in sorted(edges.get(v, ())):
            if w not in indices:
                strongconnect(w)
                low[v] = min(low[v], low[w])
            elif w in on_stack:
                low[v] = min(low[v], indices[w])
        if low[v] == indices[v]:
            comp: list[str] = []
            while True:
                w = stack.pop()
                on_stack.discard(w)
                comp.append(w)
                if w == v:
                    break
            components.append(sorted(comp))

    for node in nodes:
        if node not in indices:
            strongconnect(node)
    return components


def main() -> None:
    src = TARGET.read_text(encoding="utf-8")
    tree = ast.parse(src)
    lines = src.splitlines()

    symbols: dict[str, dict] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            kind = "class" if isinstance(node, ast.ClassDef) else "function"
            symbols[node.name] = {
                "kind": kind,
                "line": node.lineno,
                "end_line": node.end_lineno,
                "size": node.end_lineno - node.lineno + 1,
                "node": node,
            }
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    symbols.setdefault(target.id, {
                        "kind": "constant", "line": node.lineno, "end_line": node.end_lineno,
                        "size": node.end_lineno - node.lineno + 1, "node": node,
                    })
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            symbols.setdefault(node.target.id, {
                "kind": "constant", "line": node.lineno, "end_line": node.end_lineno,
                "size": node.end_lineno - node.lineno + 1, "node": node,
            })

    module_symbols = set(symbols)
    if "__all__" in module_symbols and len(symbols) < 50:
        raise SystemExit(
            "gui/agent_backend.py is already the generated facade; point this "
            "analyzer at the pre-split source (git show HEAD~1:gui/agent_backend.py)."
        )
    edges: dict[str, set[str]] = {name: set() for name in symbols}
    global_writes: dict[str, set[str]] = {}
    for name, meta in symbols.items():
        if meta["kind"] == "constant":
            continue
        collector = ScopeCollector(module_symbols)
        node = meta["node"]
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
        edges[name] = collector.refs - {name}
        global_writes[name] = collector.global_writes

    # Module-level global writes (assignments to a name declared `global` inside functions)
    components = _tarjan(sorted(module_symbols), edges)
    comp_index: dict[str, int] = {}
    for i, comp in enumerate(components):
        for name in comp:
            comp_index[name] = i
    cond_edges: dict[int, set[int]] = defaultdict(set)
    for name, refs in edges.items():
        for ref in refs:
            if comp_index[name] != comp_index[ref]:
                cond_edges[comp_index[name]].add(comp_index[ref])

    indegree = Counter()
    for src_i, dsts in cond_edges.items():
        for dst in dsts:
            indegree[dst] += 1
    layers: dict[int, list[int]] = defaultdict(list)
    for i in range(len(components)):
        layers[indegree[i]].append(i)

    # Domain grouping stats
    domains: dict[str, list[str]] = defaultdict(list)
    for name in module_symbols:
        domains[_domain(name)].append(name)
    domain_stats = {}
    for domain, names in sorted(domains.items()):
        name_set = set(names)
        internal = sum(1 for n in names for r in edges.get(n, ()) if r in name_set)
        deps = Counter()
        dependents = Counter()
        for n in names:
            for r in edges.get(n, ()):
                if r not in name_set:
                    deps[r] += 1
        for n in module_symbols:
            if n in name_set:
                continue
            for r in edges.get(n, ()):
                if r in name_set:
                    dependents[n] += 1
        domain_stats[domain] = {
            "symbols": len(names),
            "lines": sum(symbols[n]["size"] for n in names),
            "internal_edges": internal,
            "external_deps": deps.most_common(20),
            "external_dependents": dependents.most_common(20),
        }

    pure_names = {
        n for n in module_symbols
        if symbols[n]["kind"] != "constant"
        and _domain(n) == "normalize"
        and not global_writes.get(n)
    }
    # Expand pure closure: only references to pure names or module constants.
    changed = True
    while changed:
        changed = False
        for n in list(pure_names):
            if any(r not in pure_names and symbols.get(r, {}).get("kind") != "constant" for r in edges[n]):
                pure_names.discard(n)
                changed = True

    big_cc = [c for c in components if len(c) > 1]
    payload = {
        "source": str(TARGET.relative_to(ROOT)).replace("\\", "/"),
        "total_lines": len(lines),
        "symbol_count": len(symbols),
        "function_count": sum(1 for x in symbols.values() if x["kind"] == "function"),
        "class_count": sum(1 for x in symbols.values() if x["kind"] == "class"),
        "constant_count": sum(1 for x in symbols.values() if x["kind"] == "constant"),
        "edge_count": sum(len(v) for v in edges.values()),
        "global_writers": {k: sorted(v) for k, v in global_writes.items() if v},
        "strongly_connected": big_cc,
        "layer_counts": {str(k): len(v) for k, v in sorted(layers.items())},
        "domains": domain_stats,
        "pure_closure": sorted(pure_names),
        "symbols": {
            n: {
                "kind": symbols[n]["kind"],
                "line": symbols[n]["line"],
                "size": symbols[n]["size"],
                "domain": _domain(n),
                "refs": sorted(edges.get(n, ())),
            }
            for n in sorted(module_symbols)
        },
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    md: list[str] = [
        "# agent_backend.py AST 依赖分析",
        "",
        f"- 源文件：`{payload['source']}`（{payload['total_lines']} 行）",
        f"- 顶层符号：{payload['symbol_count']}（函数 {payload['function_count']} / 类 {payload['class_count']} / 常量 {payload['constant_count']}）",
        f"- 符号间引用边：{payload['edge_count']}",
        f"- 强连通分量（大小>1）：{len(big_cc)}，最大 {max((len(c) for c in big_cc), default=0)}",
        "",
        "## 按域分组（启发式，需结合依赖判断）",
        "",
        "| 域 | 符号数 | 行数 | 内部边 | 外部依赖 TOP | 被依赖 TOP |",
        "| --- | ---: | ---: | ---: | --- | --- |",
    ]
    for domain, st in sorted(domain_stats.items(), key=lambda kv: -kv[1]["lines"]):
        deps = ", ".join(f"{n}({c})" for n, c in st["external_deps"][:6]) or "-"
        used = ", ".join(f"{n}({c})" for n, c in st["external_dependents"][:6]) or "-"
        md.append(f"| {domain} | {st['symbols']} | {st['lines']} | {st['internal_edges']} | {deps} | {used} |")
    md += ["", "## 最大的强连通分量", ""]
    for comp in sorted(big_cc, key=len, reverse=True)[:12]:
        md.append(f"- ({len(comp)}) {', '.join(comp[:14])}{' ...' if len(comp) > 14 else ''}")
    md += ["", "## 写全局状态的顶层函数", ""]
    for k, v in sorted(payload["global_writers"].items()):
        md.append(f"- `{k}`: {', '.join(v)}")
    md += ["", "## 可安全优先抽取的纯函数闭包", ""]
    md.append(f"- 共 {len(pure_names)} 个符号：" + ", ".join(sorted(pure_names)[:60]))
    md += ["", "## 拓扑层（入度 → 该层 SCC 数）", ""]
    md.append("- " + ", ".join(f"{k}: {v}" for k, v in sorted(payload["layer_counts"].items(), key=lambda x: int(x[0]))))
    md += ["", "完整逐符号引用见 `backend_dependency_report.json`。", ""]
    OUT_MD.write_text("\n".join(md), encoding="utf-8")

    print(f"symbols={payload['symbol_count']} edges={payload['edge_count']} scc>1={len(big_cc)}")
    print(f"report: {OUT_MD.relative_to(ROOT)}")
    print(f"json:   {OUT_JSON.relative_to(ROOT)}")
    print("domains by lines:")
    for domain, st in sorted(domain_stats.items(), key=lambda kv: -kv[1]["lines"]):
        print(f"  {domain:14} {st['symbols']:4} symbols {st['lines']:6} lines")


if __name__ == "__main__":
    main()

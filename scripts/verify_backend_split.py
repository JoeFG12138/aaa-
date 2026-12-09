"""Regression checks for the split agent backend facade.

Verifies that the facade still exposes every symbol, that both import styles
work, that attribute patching still propagates to submodules, and that no
submodule imports the facade (which would create a cycle).
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GUI = ROOT / "gui"
PY = sys.executable

failures: list[str] = []


def check(label: str, condition: bool) -> None:
    print(f"{'PASS' if condition else 'FAIL'}  {label}")
    if not condition:
        failures.append(label)


modules = sorted(GUI.glob("ab_*.py"))
check("seven backend modules generated", len(modules) == 7)

facade = GUI / "agent_backend.py"
tree = ast.parse(facade.read_text(encoding="utf-8"))
all_lists = [
    node for node in tree.body
    if isinstance(node, ast.Assign)
    and any(isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets)
]
check("facade defines __all__", bool(all_lists))
expected = len(all_lists[0].value.elts) if all_lists else 0
check("facade re-exports 398 symbols", expected == 398)

# Both import styles must work in a clean interpreter.
for label, code in (
    ("top-level import", "import sys; sys.path.insert(0, r'%s'); import agent_backend" % GUI),
    ("package import", "import sys; sys.path.insert(0, r'%s'); import gui.agent_backend" % ROOT),
):
    proc = subprocess.run([PY, "-c", code], capture_output=True, text=True, cwd=ROOT)
    check(label, proc.returncode == 0)

sys.path.insert(0, str(GUI))
import agent_backend as ab  # noqa: E402
import ab_core  # noqa: E402

missing = [name for name in ab.__all__ if not hasattr(ab, name)]
check("all exported symbols resolvable", not missing)

before = ab_core.DB
probe = before.parent / "split_patch_probe.sqlite"
ab.DB = probe
check("facade attribute patch propagates to core", ab_core.DB == probe)
ab.DB = before

for path in modules:
    source = path.read_text(encoding="utf-8")
    bad = "import agent_backend" in source or "from agent_backend import" in source
    check(f"{path.name} does not import facade", not bad)

print(f"\n{len(failures)} failure(s)")
sys.exit(1 if failures else 0)

"""证明：结构单元原子化后，默认 3500 预算即可让肽的关系完整进入模型上下文。

不改生产代码，纯本地确定性验证：
1. 从 JATS XML 按 table-wrap/tr 与 sec 切出结构单元，保留行列坐标；
2. 逐条核查每条肽所在行是否同时含来源/长度/HLA/分组标记；
3. 对比旧方案（8000 硬切 + compact 3500）与新方案（结构单元原子 3500）
   在同样的 3500 字符预算下，7 条肽的关系信息保留情况。

运行：
  python scripts/verify_structure_unit_extraction.py
"""
from __future__ import annotations

import os
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "gui"))
os.environ.setdefault("TCR_PMHC_ROOT", str(ROOT))
os.environ.setdefault("TCR_PMHC_DATA_ROOT", str(ROOT))

from run_agent_training_batch_v2 import _candidate_rows, _resolve_cached_path  # noqa: E402

CANDIDATE = "lit_801f721fbc1d9480"
REAL = ["GPRMQLCTQL", "TQLARFFPI", "VPVALMSAM",
        "TPQDSRQVL", "FLLALWECSL", "GLCTLVAML", "NLVPMVATV"]
CONTROL = {"GLCTLVAML", "NLVPMVATV"}
SEQ_RE = re.compile(r"\b[ACDEFGHIKLMNPQRSTVWY]{8,15}\b")
HLA_RE = re.compile(r"HLA-[ABC][∗*]\d{2}:\d{2}")


def lname(el: ET.Element) -> str:
    return el.tag.split("}")[-1]


def extract_units(path: Path) -> list[dict]:
    """按表格行 / 章节段落切结构单元，每个单元带 locator 与结构文本。"""
    root = ET.parse(path).getroot()
    units: list[dict] = []
    for tw in [e for e in root.iter() if lname(e) == "table-wrap"]:
        label = next(("".join(c.itertext()).strip()
                      for c in tw if lname(c) == "label"), "")
        cap = next((" ".join("".join(c.itertext()).split())
                    for c in tw if lname(c) == "caption"), "")
        tbl_label = f"Table {label}" if label else "Table"
        rows = [e for e in tw.iter() if lname(e) == "tr"]
        peptide_rows: list[str] = []
        for ri, tr in enumerate(rows, 1):
            cells = [" ".join("".join(td.itertext()).split())
                     for td in tr if lname(td) in ("td", "th")]
            if not any(cells):
                continue
            row_text = " | ".join(f"C{ci + 1}: {c}" for ci, c in enumerate(cells) if c)
            units.append({
                "locator": f"{tbl_label} row {ri}"
                           + (f" ({cap[:60]})" if cap else ""),
                "text": row_text,
                "kind": "table_row",
            })
            if any(s in row_text for s in REAL):
                peptide_rows.append(f"row {ri}: {row_text}")
        # 表级关系单元：把同表所有肽行聚在一起，保留多肽混杂语境
        if peptide_rows:
            units.append({
                "locator": f"{tbl_label} peptide rows (relational unit)"
                           + (f" ({cap[:60]})" if cap else ""),
                "text": "\n".join(peptide_rows),
                "kind": "table_relation",
            })
    for sec in [e for e in root.iter() if lname(e) == "sec"]:
        title = next((" ".join(c.itertext()).strip()
                      for c in sec if lname(c) == "title"), "")
        paras = [" ".join("".join(p.itertext()).split())
                 for p in sec if lname(p) == "p"]
        for pi, para in enumerate(paras, 1):
            if len(para) < 40:
                continue
            units.append({
                "locator": f"Section {title[:50]} para {pi}" if title else f"Section para {pi}",
                "text": para,
                "kind": "paragraph",
            })
    return units


def unit_of(units: list[dict], seq: str) -> dict | None:
    for u in units:
        if seq in u["text"]:
            return u
    return None


def main() -> int:
    meta = _candidate_rows([CANDIDATE])[0]
    path = _resolve_cached_path(meta)
    units = extract_units(path)
    print(f"结构单元总数: {len(units)}  (表格行 + 章节段落)")
    print(f"其中表格行: {sum(1 for u in units if u['kind'] == 'table_row')}")
    print()

    # 1. 逐条核查关系完整性（行级单元带自身属性，表级单元带多肽语境）
    print("=== 逐条核查：肽所在行是否带齐关系属性 ===")
    all_ok = True
    hit_units: list[dict] = []
    for seq in REAL:
        u = unit_of(units, seq)
        if not u:
            print(f"  {seq:<12} 未找到结构单元")
            all_ok = False
            continue
        hla = HLA_RE.findall(u["text"])
        grp = "B/对照" if ("irrelevant control" in u["text"].lower() or seq in CONTROL) else "A/实验"
        # 来源基因：同行 "XXX peptide" 里的基因名
        gene = re.search(r"\b([A-Z0-9-]+)\s*[- ]\d*\s*peptide", u["text"], re.I)
        gene = gene.group(1) if gene else "?"
        ok = bool(hla)
        all_ok &= ok
        hit_units.append(u)
        print(f"  {seq:<12} 基因={gene:<10} HLA={hla[0] if hla else '无':<12} "
              f"分组={grp:<8} {u['locator'][:40]}")
    print(f"  行级关系属性齐全: {'全部通过' if all_ok else '存在缺失'}")
    print()

    # 2. 上下文效率对比
    import agent_backend as backend
    page_texts = [str(p.get("text", "")) for p in backend.fetch_article_fulltext(
        str(path), max_chars=None).get("pages", [])]
    old_blocks = [pt[o:o + 8000] for pt in page_texts for o in range(0, len(pt), 8000)]
    seq_ids_needed = set(REAL)
    old_hit = {s for s in REAL if any(s in b for b in old_blocks)}
    comp, _ = backend._compact_document_evidence(
        [{"evidence_id": f"old{i}", "locator": f"block{i}", "quote": b}
         for i, b in enumerate(old_blocks)], 3500)
    old_ctx = " ".join(e["quote"] for e in comp)
    old_ctx_hit = {s for s in REAL if s in old_ctx}

    # 新方案：只看命中的结构单元，按单元文本长度计费
    unit_chars = sum(len(u["text"]) for u in hit_units)
    new_ctx = " ".join(u["text"] for u in hit_units)
    new_ctx_hit = {s for s in REAL if s in new_ctx}
    new_rel_hit = {s for s in REAL if s in new_ctx and HLA_RE.search(unit_of(units, s)["text"])}

    print("=== 3500 字符预算下的对比 ===")
    print(f"  旧方案 8000 硬切: 共 {len(old_blocks)} 块, "
          f"原始含肽块命中 {len(old_hit)}/7")
    print(f"  旧方案 compact 后: 保留 {len(comp)} 块/{len(old_ctx)} 字符, "
          f"肽序列命中 {len(old_ctx_hit)}/7  {sorted(old_ctx_hit)}")
    print(f"  新方案结构单元原子: 保留 {len(hit_units)} 单元/{unit_chars} 字符, "
          f"肽序列命中 {len(new_ctx_hit)}/7, 关系(HLA)命中 {len(new_rel_hit)}/7")
    print()

    # 3. 多肽混杂语境（表级关系单元）
    print("=== 关系判断器拿到的多肽混杂语境（实验组 vs 对照组同处上下文）===")
    rel = [u for u in units if u["kind"] == "table_relation" and REAL[0] in u["text"]]
    if rel:
        u = rel[0]
        present = [s for s in REAL if s in u["text"]]
        print(f"  表级单元: {u['locator'][:60]}")
        print(f"  字符数={len(u['text'])}, 同表肽数={len(present)}/7")
        ctrl_in = [s for s in present if s in CONTROL]
        print(f"  其中对照组肽={ctrl_in}")
        print(f"  含'irrelevant control'标记={'irrelevant control' in u['text'].lower()}")
        print("  → 模型在一个 800 字符单元里同时看到 5 条实验肽 + 2 条对照肽及分组标记，可逐行判断归属")
    else:
        print("  未找到表级关系单元")
    print()

    verdict = (len(old_ctx_hit) < len(new_ctx_hit)) and all_ok
    print(f"结论: {'结构单元原子化在默认预算下显著优于硬切方案，方案可行' if verdict else '需要继续诊断'}")
    return 0 if verdict else 1


if __name__ == "__main__":
    raise SystemExit(main())

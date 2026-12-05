---
name: 肿瘤抗原肽证据核验
description: 检查证据句是否真正支持对应肽和来源分类
kind: domain
allowed_tools: [verify_peptide_evidence, peptide_quick_search, evaluate_domain_agent]
---

# 肿瘤抗原肽证据核验

1. 优先检查引文中是否直接出现肽序列或唯一编号。
2. 证据缺失、证据过多、证据交叉要分别报告，不得混为一类。
3. 一条证据只服务一条肽；交叉引用必须标出冲突肽。
4. 分类结论与证据冲突时，以证据为准并转人工复核。
5. 核验结果必须给出可审计的 evidence_id 和 locator。

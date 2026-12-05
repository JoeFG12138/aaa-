---
name: 肿瘤抗原肽文献抽取
description: 从论文全文抽取肽字段、来源分类和带定位的证据提案
kind: domain
allowed_tools: [peptide_literature_pipeline, peptide_quick_search, verify_peptide_evidence, list_evidence]
---

# 肿瘤抗原肽文献抽取

1. 先按论文标题、PMID 或 DOI 锁定唯一研究，不得跨论文混用证据。
2. 每条肽信息必须绑定 evidence_ids、locator 和 quote。
3. 引文中直接出现肽序列记为 anchored；只有唯一编号记为 row_id_only；其余只能记为 weak。
4. weak 证据不得进入自动发布通道。
5. 来源分类必须遵守：点突变、移码、修饰、非编码区、经典蛋白编码区、未分类。
6. 输出为候选提案，发布前必须经人工确认。

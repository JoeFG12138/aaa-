---
name: 肿瘤抗原肽联合检索
description: 在 CSV 主表、SQLite 文献层与证据层之间做联合检索与结果解释
kind: domain
allowed_tools: [peptide_quick_search, verify_peptide_evidence, classifier_status_tool]
---

# 肿瘤抗原肽联合检索

1. 默认检索范围是 CSV 主表与 SQLite 文献层的合并视图。
2. 先按肽序列、基因、MHC、来源类型或疾病关键词缩小范围。
3. 返回记录时必须保留来源类型、来源引用和证据定位。
4. 检索结果只能说明“候选记录”，不能直接宣称实验事实。
5. 需要证据核验时继续调用证据验证工具。

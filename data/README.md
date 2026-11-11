# TCR-pMHC 初始数据收集

本阶段的“抽取”仅指从公开数据库文件中读取、整理和映射字段，不是统计学抽样。原则是：凡是能够从已下载的公开文件中读取的记录，全部保留；不因 TCR、肽或 MHC 字段缺失而删除。后续再单独做去重、字段审计、文献回溯和真实性评分。

## 目录

- `raw/`: 从公开来源下载的原始压缩包、Excel、JSON 和 TRAIT 导出文件，保持原样。
- `extracted/`: VDJdb、NeoTCR 及其他压缩包的解压内容。
- `inventory/source_inventory.json`: 文件大小、SHA-256、表名、列名和结构行数。
- `inventory/source_inventory.csv`: 便于表格查看的来源结构清单。
- `inventory/collection_register.csv`: 来源、版本、下载 URL、原始文件和全量收集数量。
- `inventory/tcr_pmhc_all_records.csv`: 当前正式全量统一表，共 845,897 条记录。
- `inventory/tcr_pmhc_pilot_sample.csv`: 早期 856 条字段映射试样，仅用于开发检查，不代表正式数据规模。
- `inventory/dedup_audit.sqlite`: 逐条记录的归一化 pair 键和来源索引。
- `inventory/dedup_collision_groups.csv`: 跨数据库重复候选和结果冲突分组。
- `inventory/confidence_readiness_by_source.csv`: 各来源的来源字段覆盖率和真实性评分准备度。
- `inventory/tcr_pmhc_all_records_v1_scored.csv`: 六个真实性分项初始化为 1 的全量表，最终总分暂不填写。
- `inventory/tcr_pmhc_all_records_v1_labeled_candidates.csv`: 在不修改原始全量表的前提下补充的候选标签层；来源类型、证据标签和肿瘤抗原分类均标记为待人工审核，期刊等待 PMID 查询。
- `inventory/label_supplement_summary.json`: 候选标签补充的行数、来源分布和字段状态摘要。

候选标签分为两层：`provenance_tags` 表示“数据库整理来源”等来源属性，`evidence_tags` 表示从来源记录中的方法、验证、PDB 或表格定位字段提取出的候选证据。`source_method_candidate` 只代表来源字段提示，必须回到论文、图表或补充材料核查后才能作为正式真实性证据；`source_only_pending_paper` 表示当前没有足够的来源方法字段，不能解释为已完成实验验证。

论文抽取还会写入 SQLite 的 `literature_field_status`。每个数据类型的字段分别记录为：`candidate_evidence`、`abstract_only`、`not_accessible`、`not_found_in_processed_text`、`needs_review` 或 `failed`。论文列表中的“证据覆盖”只表示当前处理范围内的字段覆盖情况，不代表正式数据库已经发布。
- `inventory/conflict_review_register_v2.csv`: 369 个结果冲突候选组的语义分类和回溯状态。
- `inventory/cross_source_overlap_register_v2.csv`: 23,362 个跨数据库重叠组的处理状态。
- `inventory/conflict_classification_summary.json`: 369 个结果冲突候选组的语义分类摘要。
- `inventory/cross_source_overlap_processing_summary.json`: 跨来源重叠组的分类摘要。

## 当前全量收集结果

| 来源 | 版本/视图 | 全量记录数 | 说明 |
|---|---|---:|---|
| VDJdb | 2026-06-03 | 192,753 | 通用 TCR antigen-specificity 数据；`vdjdb.score` 仅作为来源字段保留 |
| NeoTCR | data-20221220 | 988 | 肿瘤新抗原特异性 TCR；保留 HLA、肿瘤、抗原和 PubMed 字段 |
| CROSSTCR | v1.4.0 TCR-centered | 21,189 | TCR 中心的交叉反应视图 |
| CROSSTCR | v1.4.0 pMHC-centered | 26,393 | pMHC 中心的补充视图，与 TCR-centered 分开保存 |
| TRAIT | 下载页上的 9 个癌症 pMHC 正负包 | 604,574 | 肿瘤相关 pMHC 的正、负导出文件；负数据占多数 |
| **合计** |  | **845,897** | 所有可读取记录均纳入 |

统一表中的 `record_scope` 当前统计为：`paired_alpha_beta` 746,404 条，`partial_or_single_chain` 99,493 条。这个字段用于描述记录完整度，不用于删除记录。

## TCR-pMHC 核心字段覆盖

当前 845,897 条记录均包含：至少一条 TCR CDR3 链、肽序列和 MHC 等位基因。其中特别需要区分：746,404 条同时有 TCRα 和 TCRβ CDR3；99,493 条只有单链或链信息不完整。因此，“包含 TCR-pMHC”不等于每条记录都包含完整的 αβ 配对 TCR。

## 评分和证据边界

1. `source_*` 字段保留原数据库已有的证据、评分和来源信息。
2. `truth_score` 暂时为空，等待回溯原始论文、图表、补充材料或原始实验数据后再评分。
3. `source_specificity_score`、`source_evidence_level`、`source_binding_score` 和 `binding_outcome_as_reported` 不等同于本项目的真实性评分；真实性评分只评价数据是否真实存在、来源是否可核查、字段是否与原始证据一致。
4. Binding、functional response、presentation、structure 和 clinical evidence 后续分开编码，不能用一个字段替代。
5. CROSSTCR 的两个公开视图暂不合并，以免同一关系被静默重复计数；后续通过稳定键和来源记录做显式去重。
6. TRAIT 导出文件中的 `Binding` 是来源库结果字段，不能直接当作真实性评分；导出文件缺少逐条 PMID/图表定位，需要后续回溯 TRAIT 对应文献或原始数据。

去重、来源追踪和评分规则详见 [TCR_pMHC_dedup_provenance_confidence_rules_v1.md](../TCR_pMHC_dedup_provenance_confidence_rules_v1.md)。当前审计识别的是候选重复，不删除任何记录；最终真实性分数需完成原始证据回溯和人工复核后填写。

当前 369 个结果冲突候选组中，360 个是 `binding`/`positive` 等阳性标签差异，9 个同时出现阳性和阴性方向。后 9 个已定位到具体数据库、视图、原始文件和行号，但由于 TRAIT 导出本身缺少逐条原始实验定位，仍标记为待原始实验条件回溯。

## 复现

```powershell
python scripts\inspect_tcr_sources.py
python scripts\build_collection_register.py
```

脚本会重新生成来源结构清单、来源登记表和正式全量统一表。原始下载文件不会被脚本修改。

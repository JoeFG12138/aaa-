"""Generate a human-annotation priority report from the working curation DB.

The report combines the stored classifier cross-validation report with the
current distribution of candidate observations and lists the candidates that
are most useful to confirm next. It is read-only with respect to the database.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

DB_PATH = Path(r"D:\AAA课题\data\inventory\gui_curation.sqlite")
MODEL_REPORT = Path(r"D:\AAA课题\data\inventory\models\peptide_origin\peptide_origin_classifier_report.json")
OUTPUT_PATH = Path(r"D:\AAA课题\data\inventory\annotation_priority_20261126.md")

PRIORITY_CLASSES = [
    "protein_specific_modification",
    "frameshift_mutation",
    "noncoding_region_encoded",
]
CLASS_LABELS = {
    "point_mutation": "点突变",
    "frameshift_mutation": "移码突变",
    "protein_specific_modification": "翻译后修饰",
    "noncoding_region_encoded": "非编码区来源",
    "canonical_protein_derived": "经典蛋白编码区",
    "unclassified": "未分类",
}


def decode_list(value: object) -> list[str]:
    if not value:
        return []
    if isinstance(value, list):
        return [str(v) for v in value if str(v).strip()]
    try:
        loaded = json.loads(str(value))
    except (TypeError, ValueError, json.JSONDecodeError):
        return []
    return [str(v) for v in loaded if str(v).strip()] if isinstance(loaded, list) else []


def confidence_score(value: object) -> float:
    text = str(value or "").strip().lower()
    mapping = {"high": 3.0, "medium": 2.0, "low": 1.0, "weak": 0.5}
    if text in mapping:
        return mapping[text]
    try:
        return float(text)
    except (TypeError, ValueError):
        return 0.0


def main() -> None:
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT candidate_id, study_id, data_profile, review_status,
                   provisional_class, confirmed_class, classification_status,
                   classification_confidence, classification_evidence_ids,
                   classification_locator, classification_quote
            FROM candidate_observations
            WHERE data_profile='peptide_observation'
            """
        ).fetchall()
    finally:
        conn.close()

    if not MODEL_REPORT.exists():
        raise FileNotFoundError(MODEL_REPORT)
    report = json.loads(MODEL_REPORT.read_text(encoding="utf-8"))
    cv = report.get("cross_validation") or {}
    per_class = cv.get("per_class") or {}
    training = report.get("training") or {}

    class_counts = Counter(str(r["provisional_class"] or "unclassified") for r in rows)
    status_counts = Counter(str(r["classification_status"] or "") for r in rows)
    review_counts = Counter(str(r["review_status"] or "") for r in rows)

    pending_priority: list[sqlite3.Row] = []
    for row in rows:
        if str(row["classification_status"]) != "pending":
            continue
        if str(row["review_status"]) != "pending":
            continue
        cls = str(row["provisional_class"] or "")
        evidence = decode_list(row["classification_evidence_ids"])
        locator = str(row["classification_locator"] or "")
        if cls in PRIORITY_CLASSES and evidence and locator:
            pending_priority.append(row)
    rank = {cls: idx for idx, cls in enumerate(PRIORITY_CLASSES)}
    pending_priority.sort(
        key=lambda r: (
            rank.get(str(r["provisional_class"]), 99),
            -confidence_score(r["classification_confidence"]),
            str(r["candidate_id"]),
        )
    )

    unresolved_no_evidence = [
        r for r in rows
        if str(r["classification_status"]) in {"unresolved", "pending"}
        and not decode_list(r["classification_evidence_ids"])
    ]

    lines: list[str] = []
    lines.append("# 肿瘤抗原肽来源分类：标注优先级报告")
    lines.append("")
    lines.append(f"- 生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}")
    lines.append(f"- 数据库：`{DB_PATH}`")
    lines.append(f"- 模型版本：`{report.get('model_version', '')}`")
    lines.append(f"- 模型训练时间：{report.get('trained_at', '')}")
    lines.append("")
    lines.append("## 1. 分类器当前表现")
    lines.append("")
    lines.append(f"- 交叉验证方法：{cv.get('method', '')}（{cv.get('folds', '')} 折，按 `{cv.get('group', '')}` 分组）")
    lines.append(f"- 准确率：{float(cv.get('accuracy', 0)):.3f}")
    lines.append(f"- 宏平均 F1：{float(cv.get('macro_f1', 0)):.3f}")
    lines.append(f"- 训练样本：{training.get('example_count', 0)} 条，来自 {training.get('paper_count', 0)} 篇论文")
    lines.append("- 注意：指标衡量的是与已存储标签的一致性，不是独立生物学真值；所有标签均来自 Agent 弱标注。")
    lines.append("")
    lines.append("| 类别 | 中文 | 样本数 | 论文数 | 精确率 | 召回率 | F1 |")
    lines.append("|---|---|---:|---:|---:|---:|---:|")
    counts_by_class = training.get("class_counts") or {}
    for cls, label in CLASS_LABELS.items():
        if cls == "unclassified":
            continue
        detail = per_class.get(cls, {})
        train_info = counts_by_class.get(cls, {})
        lines.append(
            f"| {cls} | {label} | {train_info.get('examples', 0)} | {train_info.get('papers', 0)} | "
            f"{float(detail.get('precision', 0)):.3f} | {float(detail.get('recall', 0)):.3f} | "
            f"{float(detail.get('f1-score', 0)):.3f} |"
        )
    lines.append("")
    lines.append("**薄弱点**：翻译后修饰类召回率明显低于其他类别，下一步应优先补充该类的人工确认样本。")
    lines.append("")

    lines.append("## 2. 候选观察分布")
    lines.append("")
    lines.append("| 暂定分类 | 中文 | 数量 |")
    lines.append("|---|---|---:|")
    for cls, count in class_counts.most_common():
        lines.append(f"| {cls} | {CLASS_LABELS.get(cls, cls)} | {count} |")
    lines.append("")
    lines.append("| 分类状态 | 数量 |")
    lines.append("|---|---:|")
    for status, count in status_counts.most_common():
        lines.append(f"| {status or '(空)'} | {count} |")
    lines.append("")
    lines.append("| 审核状态 | 数量 |")
    lines.append("|---|---:|")
    for status, count in review_counts.most_common():
        lines.append(f"| {status or '(空)'} | {count} |")
    lines.append("")

    lines.append("## 3. 建议优先人工确认的候选（前 25 条）")
    lines.append("")
    lines.append("筛选条件：暂定分类属于薄弱类别、有证据 ID、有 locator、状态为 pending。")
    lines.append("")
    lines.append("| 序号 | candidate_id | study_id | 暂定分类 | 置信度 | 证据数 |")
    lines.append("|---:|---|---|---|---:|---:|")
    for idx, row in enumerate(pending_priority[:25], start=1):
        lines.append(
            f"| {idx} | `{row['candidate_id']}` | {row['study_id']} | "
            f"{CLASS_LABELS.get(str(row['provisional_class']), row['provisional_class'])} | "
            f"{str(row['classification_confidence'] or '(空)')} | "
            f"{len(decode_list(row['classification_evidence_ids']))} |"
        )
    lines.append("")
    lines.append(f"符合条件的候选共 {len(pending_priority)} 条。")
    lines.append("")

    lines.append("## 4. 缺少分类证据的候选")
    lines.append("")
    lines.append(f"共 {len(unresolved_no_evidence)} 条候选没有 classification_evidence_ids，不能进入正式库，需重新抽取或人工补充证据。")
    lines.append("")
    lines.append("| candidate_id | study_id | 暂定分类 | 分类状态 |")
    lines.append("|---|---|---|---|")
    for row in unresolved_no_evidence[:20]:
        lines.append(
            f"| `{row['candidate_id']}` | {row['study_id']} | "
            f"{CLASS_LABELS.get(str(row['provisional_class'] or ''), str(row['provisional_class'] or '(空)'))} | "
            f"{row['classification_status']} |"
        )
    lines.append("")

    OUTPUT_PATH.write_text("\n".join(lines), encoding="utf-8")
    print(f"output={OUTPUT_PATH} priority_candidates={len(pending_priority)} no_evidence={len(unresolved_no_evidence)}")


if __name__ == "__main__":
    main()

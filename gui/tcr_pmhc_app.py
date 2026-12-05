from datetime import datetime
import os
from pathlib import Path
import sqlite3

import pandas as pd
import streamlit as st

from agent_backend import (
    DATA as AGENT_DATA,
    SCORE_FIELDS as AGENT_SCORE_FIELDS,
    connect as agent_connect,
    export_audit_report,
    fetch_article_fulltext,
    fetch_article_metadata,
    get_pair_group,
    enqueue_task,
    list_tasks,
    run_queued_task,
    set_task_status,
    approve_candidate,
    publish_proposals,
    rollback_change,
    run_agent,
    save_evidence,
    save_proposal,
    save_score_proposal,
)


ROOT = Path(os.getenv("TCR_PMHC_ROOT", Path(__file__).resolve().parents[1]))
INV = ROOT / "data" / "inventory"
DATA = INV / "tcr_pmhc_all_records_v1_scored.csv"
CONFLICTS = INV / "conflict_review_register_v2.csv"
OVERLAPS = INV / "cross_source_overlap_register_v2.csv"
DB = INV / "gui_curation.sqlite"

SCORE_FIELDS = [
    "source_traceability",
    "identity_completeness",
    "association_certainty",
    "result_fidelity",
    "method_metadata_completeness",
    "independent_verification",
]
DISPLAY_COLUMNS = [
    "source_database", "source_table_or_view", "source_record_id", "record_scope",
    "tcr_alpha_cdr3", "tcr_beta_cdr3", "peptide", "antigen_gene", "tumor_context",
    "mhc_allele", "mhc_class", "binding_outcome_as_reported", "source_reference",
    "truth_score_status", "duplicate_status", "conflict_status",
]


def _ensure_blank_inventory_files():
    """Create empty inventory CSVs on first use of the blank share edition.

    The shared build intentionally ships without the curated database. Without
    these headers ``load_filtered`` / ``load_review_file`` raise FileNotFoundError
    while rendering the browse tabs, which prevents the Agent console from being
    usable. Producing header-only files keeps every tab renderable and lets the
    user import their own data later; existing files are never overwritten.
    """
    import csv as _csv

    INV.mkdir(parents=True, exist_ok=True)
    record_columns = list(dict.fromkeys(
        DISPLAY_COLUMNS + SCORE_FIELDS + ["raw_file", "dedup_pair_key", "dedup_group_id"]
    ))
    review_columns = [
        "group_id", "pair_key", "record_count", "source_databases", "source_views",
        "outcomes", "source_references", "source_rows", "record_ids", "handling",
        "conflict_classification", "review_status",
    ]
    for path, columns in (
        (DATA, record_columns),
        (CONFLICTS, review_columns),
        (OVERLAPS, review_columns),
    ):
        if not path.exists():
            with path.open("w", encoding="utf-8-sig", newline="") as handle:
                _csv.writer(handle).writerow(columns)


_ensure_blank_inventory_files()


def db_conn():
    conn = sqlite3.connect(DB)
    conn.execute(
        """CREATE TABLE IF NOT EXISTS curation_edits (
            source_database TEXT NOT NULL,
            source_record_id TEXT NOT NULL,
            source_table_or_view TEXT,
            source_traceability INTEGER,
            identity_completeness INTEGER,
            association_certainty INTEGER,
            result_fidelity INTEGER,
            method_metadata_completeness INTEGER,
            independent_verification INTEGER,
            review_status TEXT,
            reviewer TEXT,
            notes TEXT,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (source_database, source_record_id)
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS review_actions (
            action_type TEXT NOT NULL,
            group_id TEXT NOT NULL,
            status TEXT NOT NULL,
            reviewer TEXT,
            notes TEXT,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (action_type, group_id)
        )"""
    )
    conn.commit()
    return conn


@st.cache_data(show_spinner=False)
def source_counts():
    return {
        "VDJdb": 192753,
        "NeoTCR": 988,
        "CROSSTCR": 47582,
        "TRAIT": 604574,
    }


@st.cache_data(show_spinner=False)
def load_filtered(source, record_scope, conflict_status, duplicate_status, query, limit):
    filters = []
    if source != "全部":
        filters.append(lambda df: df["source_database"].eq(source))
    if record_scope != "全部":
        filters.append(lambda df: df["record_scope"].eq(record_scope))
    if conflict_status != "全部":
        filters.append(lambda df: df["conflict_status"].eq(conflict_status))
    if duplicate_status != "全部":
        filters.append(lambda df: df["duplicate_status"].eq(duplicate_status))
    query = query.strip().lower()
    result = []
    matched = 0
    usecols = list(dict.fromkeys(DISPLAY_COLUMNS + SCORE_FIELDS + ["raw_file", "dedup_pair_key", "dedup_group_id"]))
    for chunk in pd.read_csv(DATA, encoding="utf-8-sig", chunksize=50000, usecols=usecols, dtype=str, keep_default_na=False):
        mask = pd.Series(True, index=chunk.index)
        for predicate in filters:
            mask &= predicate(chunk)
        if query:
            searchable = chunk["source_record_id"].str.lower().str.contains(query, regex=False)
            for col in ["tcr_alpha_cdr3", "tcr_beta_cdr3", "peptide", "mhc_allele", "source_reference"]:
                searchable |= chunk[col].str.lower().str.contains(query, regex=False)
            mask &= searchable
        selected = chunk.loc[mask]
        matched += len(selected)
        if len(result) < limit and not selected.empty:
            result.append(selected.head(limit - sum(len(x) for x in result)))
        if sum(len(x) for x in result) >= limit:
            break
    frame = pd.concat(result, ignore_index=True) if result else pd.DataFrame(columns=usecols)
    return frame, matched


@st.cache_data(show_spinner=False)
def load_review_file(path):
    return pd.read_csv(path, encoding="utf-8-sig", dtype=str, keep_default_na=False)


def save_edit(row, scores, status, reviewer, notes):
    conn = db_conn()
    values = [row.get("source_database", ""), row.get("source_record_id", ""), row.get("source_table_or_view", "")]
    values.extend(scores[field] for field in SCORE_FIELDS)
    values.extend([status, reviewer, notes, datetime.now().isoformat(timespec="seconds")])
    conn.execute(
        """INSERT INTO curation_edits VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(source_database, source_record_id) DO UPDATE SET
        source_table_or_view=excluded.source_table_or_view,
        source_traceability=excluded.source_traceability,
        identity_completeness=excluded.identity_completeness,
        association_certainty=excluded.association_certainty,
        result_fidelity=excluded.result_fidelity,
        method_metadata_completeness=excluded.method_metadata_completeness,
        independent_verification=excluded.independent_verification,
        review_status=excluded.review_status,
        reviewer=excluded.reviewer,
        notes=excluded.notes,
        updated_at=excluded.updated_at""",
        values,
    )
    conn.commit()
    conn.close()


def save_review(action_type, group_id, status, reviewer, notes):
    conn = db_conn()
    conn.execute(
        """INSERT INTO review_actions VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(action_type, group_id) DO UPDATE SET
        status=excluded.status, reviewer=excluded.reviewer,
        notes=excluded.notes, updated_at=excluded.updated_at""",
        (action_type, group_id, status, reviewer, notes, datetime.now().isoformat(timespec="seconds")),
    )
    conn.commit()
    conn.close()


def review_status(action_type, group_id):
    conn = db_conn()
    row = conn.execute("SELECT status, reviewer, notes FROM review_actions WHERE action_type=? AND group_id=?", (action_type, group_id)).fetchone()
    conn.close()
    return row or ("未审核", "", "")


st.set_page_config(page_title="TCR-pMHC 数据库", page_icon="🧬", layout="wide")
st.markdown(
    """
    <style>
    :root { --ink: #172033; --muted: #667085; --line: #e6eaf0; --brand: #176b87; --brand-soft: #e8f4f7; }
    .stApp { background: #f7f9fb; color: var(--ink); }
    [data-testid="stHeader"] { background: rgba(247,249,251,.92); }
    [data-testid="stSidebar"] { background: #ffffff; border-right: 1px solid var(--line); }
    h1, h2, h3 { color: var(--ink); letter-spacing: 0; }
    h1 { font-size: 2rem; margin-bottom: .15rem; }
    h2 { font-size: 1.35rem; }
    h3 { font-size: 1.05rem; }
    [data-testid="stMetric"] { background: #ffffff; border: 1px solid var(--line); border-radius: 8px; padding: 14px 16px; }
    [data-baseweb="tab-list"] { gap: 4px; border-bottom: 1px solid var(--line); }
    [data-baseweb="tab"] { color: var(--muted); padding: 10px 14px; }
    [aria-selected="true"][data-baseweb="tab"] { color: var(--brand); border-bottom-color: var(--brand); }
    .stButton > button[kind="primary"] { background: var(--brand); border-color: var(--brand); }
    .stButton > button { border-radius: 6px; }
    div[data-testid="stDataFrame"] { border: 1px solid var(--line); border-radius: 6px; }
    </style>
    """,
    unsafe_allow_html=True,
)
st.title("TCR-pMHC 数据库工作台")
st.caption("全量数据浏览、去重审计、冲突回溯与真实性评分。原始 CSV 不会被 GUI 覆盖。")

counts = source_counts()
tabs = st.tabs(["总览", "数据浏览", "冲突回溯", "跨来源重叠", "记录评分", "Agent 控制台", "Pair 审核", "Paper 审核"])

with tabs[0]:
    st.subheader("数据概况")
    cols = st.columns(5)
    cols[0].metric("全量记录", "845,897")
    cols[1].metric("标准化 pair", "790,769")
    cols[2].metric("重复候选组", "34,058")
    cols[3].metric("跨来源重叠组", "23,362")
    cols[4].metric("方向冲突组", "9")
    st.subheader("来源记录数")
    st.bar_chart(pd.Series(counts, name="records"))
    st.info("当前六个真实性分项已初始化为 1。最终 truth_score 仍需完成原始证据回溯后填写。")
    st.dataframe(pd.DataFrame({"来源": list(counts), "记录数": list(counts.values())}), hide_index=True, use_container_width=True)

with tabs[1]:
    st.subheader("全量记录浏览")
    c1, c2, c3 = st.columns(3)
    source = c1.selectbox("来源", ["全部"] + sorted(counts))
    scope = c2.selectbox("TCR 完整度", ["全部", "paired_alpha_beta", "partial_or_single_chain"])
    conflict = c3.selectbox("冲突状态", ["全部", "none", "outcome_label_harmonization_candidate", "true_direction_conflict_pending_backtrace"])
    c4, c5, c6 = st.columns(3)
    duplicate = c4.selectbox("重复状态", ["全部", "unique_pair_key", "duplicate_candidate", "cross_source_overlap_group", "outcome_conflict_group"])
    query = c5.text_input("检索记录 ID / CDR3 / 肽 / MHC / 引用")
    limit = c6.slider("显示上限", 20, 500, 100, 20)
    frame, matched = load_filtered(source, scope, conflict, duplicate, query, limit)
    st.caption(f"匹配记录：{matched:,}，当前显示：{len(frame):,}")
    st.dataframe(frame[DISPLAY_COLUMNS] if not frame.empty else frame, hide_index=True, use_container_width=True, height=520)

with tabs[2]:
    st.subheader("结果冲突回溯")
    conflicts = load_review_file(CONFLICTS)
    classification = st.selectbox("冲突类型", ["全部"] + sorted(conflicts["conflict_classification"].unique()))
    view = conflicts if classification == "全部" else conflicts[conflicts["conflict_classification"] == classification]
    st.caption(f"候选组：{len(view):,}")
    st.dataframe(view[["group_id", "pair_key", "record_count", "source_databases", "outcomes", "conflict_classification", "review_status"]], hide_index=True, use_container_width=True, height=360)
    if not view.empty:
        gid = st.selectbox("选择冲突组", view["group_id"].tolist())
        selected = view[view["group_id"] == gid].iloc[0]
        st.json({key: selected[key] for key in ["group_id", "pair_key", "source_databases", "source_views", "outcomes", "source_references", "source_rows", "record_ids", "handling"]})
        old_status, old_reviewer, old_notes = review_status("conflict", gid)
        with st.form("conflict_form"):
            status = st.selectbox("审核状态", ["未审核", "已核对来源", "标签差异已解释", "真实方向冲突保留", "需要补充原文"], index=["未审核", "已核对来源", "标签差异已解释", "真实方向冲突保留", "需要补充原文"].index(old_status) if old_status in ["未审核", "已核对来源", "标签差异已解释", "真实方向冲突保留", "需要补充原文"] else 0)
            reviewer = st.text_input("审核人", old_reviewer)
            notes = st.text_area("审核备注", old_notes)
            if st.form_submit_button("保存冲突审核"):
                save_review("conflict", gid, status, reviewer, notes)
                st.success("已保存到 GUI 审核数据库")

with tabs[3]:
    st.subheader("跨来源重叠处理")
    overlaps = load_review_file(OVERLAPS)
    st.caption(f"跨来源重叠组：{len(overlaps):,}。当前全部保留为独立观察，等待来源身份核查。")
    source_filter = st.selectbox("来源组合", ["全部"] + sorted(overlaps["source_databases"].unique()))
    view = overlaps if source_filter == "全部" else overlaps[overlaps["source_databases"] == source_filter]
    st.dataframe(view[["group_id", "pair_key", "record_count", "source_databases", "source_views", "outcomes", "review_status"]].head(1000), hide_index=True, use_container_width=True, height=470)
    if not view.empty:
        gid = st.selectbox("选择重叠组", view["group_id"].head(1000).tolist())
        selected = view[view["group_id"] == gid].iloc[0]
        st.json({key: selected[key] for key in ["group_id", "pair_key", "source_databases", "source_views", "source_references", "source_rows", "record_ids", "handling"]})
        old_status, old_reviewer, old_notes = review_status("overlap", gid)
        with st.form("overlap_form"):
            status = st.selectbox("处理状态", ["未审核", "保留为独立观察", "确认同一来源记录", "确认不同实验", "需要补充来源"], index=["未审核", "保留为独立观察", "确认同一来源记录", "确认不同实验", "需要补充来源"].index(old_status) if old_status in ["未审核", "保留为独立观察", "确认同一来源记录", "确认不同实验", "需要补充来源"] else 0)
            reviewer = st.text_input("审核人", old_reviewer, key="overlap_reviewer")
            notes = st.text_area("处理备注", old_notes, key="overlap_notes")
            if st.form_submit_button("保存重叠处理"):
                save_review("overlap", gid, status, reviewer, notes)
                st.success("已保存到 GUI 审核数据库")

with tabs[4]:
    st.subheader("记录评分")
    st.caption("选择记录后修改六个真实性分项。每项 0–3 分；修改结果保存在 SQLite，不改写原始 CSV。")
    source = st.selectbox("来源", sorted(counts), key="score_source")
    query = st.text_input("输入 source_record_id、CDR3、肽或 MHC", key="score_query")
    frame, matched = load_filtered(source, "全部", "全部", "全部", query, 100)
    if frame.empty:
        st.warning("请输入检索词以定位记录")
    else:
        st.caption(f"匹配记录：{matched:,}，显示前 {len(frame):,} 条")
        options = frame["source_record_id"].tolist()
        record_id = st.selectbox("选择记录", options)
        row = frame[frame["source_record_id"] == record_id].iloc[0].to_dict()
        st.json({key: row.get(key, "") for key in DISPLAY_COLUMNS + ["raw_file", "dedup_pair_key", "dedup_group_id"]})
        with st.form("score_form"):
            score_values = {field: st.number_input(field, min_value=0, max_value=3, value=int(row.get(field) or 1), step=1) for field in SCORE_FIELDS}
            reviewer = st.text_input("审核人", key="score_reviewer")
            status = st.selectbox("审核状态", ["source_imported_unreviewed", "single_review", "double_review", "conflict"])
            notes = st.text_area("评分备注", key="score_notes")
            if st.form_submit_button("保存评分"):
                save_edit(row, score_values, status, reviewer, notes)
                st.success("评分已保存到 data/inventory/gui_curation.sqlite")

with tabs[5]:
    st.subheader("Agent 控制台")
    st.caption("Agent 默认只生成候选提案。模型、接口地址和任务参数均可在这里切换，并会沿用到 Pair/Paper 审核。")
    if "agent_provider" not in st.session_state:
        st.session_state["agent_provider"] = "CodeBestie 中转"
    if "agent_base_url" not in st.session_state:
        st.session_state["agent_base_url"] = os.getenv("OPENAI_BASE_URL", "https://codebestie.org")
    if "agent_model_choice" not in st.session_state:
        configured_model = os.getenv("OPENAI_MODEL", "gpt-5-mini")
        st.session_state["agent_model_choice"] = configured_model if configured_model in {
            "gpt-5-mini", "gpt-5.6-sol", "gpt-5.6", "gpt-4.1-mini", "gpt-4o-mini"
        } else "自定义模型"

    control_left, control_mid, control_right = st.columns([1.15, 1.4, 1.65])
    provider_label = control_left.selectbox(
        "Provider",
        ["CodeBestie 中转", "OpenAI 官方", "自定义兼容 API"],
        key="agent_provider",
        help="中转服务必须填写它提供的 Base URL；密钥仍通过 OPENAI_API_KEY 读取。",
    )
    model_presets = [
        "gpt-5-mini", "gpt-5.6-sol", "gpt-5.6", "gpt-4.1-mini", "gpt-4o-mini", "自定义模型"
    ]
    selected_model = control_mid.selectbox("模型", model_presets, key="agent_model_choice")
    if selected_model == "自定义模型":
        model = control_mid.text_input("自定义模型 ID", os.getenv("OPENAI_MODEL", ""), key="agent_custom_model")
    else:
        model = selected_model
    default_url = "https://codebestie.org" if provider_label == "CodeBestie 中转" else ("" if provider_label == "OpenAI 官方" else st.session_state.get("agent_base_url", ""))
    base_url = control_right.text_input(
        "Base URL",
        value=st.session_state.get("agent_base_url", default_url) if provider_label == "自定义兼容 API" else default_url,
        key="agent_base_url_input",
        help="Responses API 通常填服务根地址；若服务明确要求 OpenAI-compatible /v1，则按服务文档填写。",
    )
    st.session_state["agent_base_url"] = base_url.strip()
    st.session_state["agent_runtime_model"] = model.strip()
    st.session_state["agent_runtime_provider"] = provider_label

    runtime_note = "官方 OpenAI" if provider_label == "OpenAI 官方" else ("CodeBestie Responses" if provider_label == "CodeBestie 中转" else "自定义兼容服务")
    st.info(f"当前运行配置：{runtime_note} · `{model or '未填写模型'}` · `{base_url or '默认 OpenAI 地址'}`")

    task = st.selectbox("任务类型", ["compare_observations", "extract_candidate_fields", "propose_score_components"], key="agent_task")
    mode_label = st.radio("写入模式", ["候选审核模式", "直接写入模式"], horizontal=True, key="agent_mode")
    mode = "direct_write" if mode_label == "直接写入模式" else "candidate"
    scope = st.text_input("任务范围（pair_key、PMID、文件路径或说明）", key="agent_scope")
    batch_size = st.number_input("批次大小", min_value=1, max_value=100, value=1, step=1)
    max_requests = st.number_input("最大 API 请求数", min_value=1, max_value=1000, value=1, step=1)
    if not os.getenv("OPENAI_API_KEY"):
        st.warning("未检测到 OPENAI_API_KEY。可以继续使用本地浏览和审核功能；调用模型前请在启动进程环境中配置密钥。")
    if st.button("初始化 Agent 运行", type="primary"):
        if not scope.strip():
            st.error("请先填写任务范围。")
        elif not os.getenv("OPENAI_API_KEY"):
            st.error("当前没有 OPENAI_API_KEY，无法调用模型。")
        elif not model.strip():
            st.error("请填写模型 ID。")
        else:
            try:
                context = {"scope": scope, "batch_size": int(batch_size), "max_requests": int(max_requests)}
                if task == "compare_observations":
                    context["observations"] = get_pair_group(scope, limit=100)
                result = run_agent(task, context, mode=mode, provider_name="openai", model=model, base_url=base_url.strip() or None)
                if mode == "direct_write" and isinstance(result.get("proposals"), list):
                    published = publish_proposals(result.get("run_id", ""), result["proposals"], "gui_user", "Agent direct_write mode")
                    result["published_proposal_ids"] = published
                st.session_state["last_agent_result"] = result
                st.success(f"Agent 运行完成：{result.get('run_id', '')}")
            except Exception as exc:
                st.error(f"Agent 运行失败：{exc}")
    if st.button("加入任务队列"):
        if not scope.strip():
            st.error("请先填写任务范围。")
        else:
            task_context = {"scope": scope, "batch_size": int(batch_size), "max_requests": int(max_requests)}
            task_context["base_url"] = base_url.strip()
            task_id = enqueue_task(task, task_context, mode, "openai", model)
            st.success(f"已加入队列：{task_id}")
    st.subheader("任务队列")
    tasks = list_tasks(50)
    if tasks:
        task_frame = pd.DataFrame(tasks)
        st.dataframe(task_frame[["task_id", "task_type", "mode", "status", "run_id", "error", "updated_at"]], hide_index=True, use_container_width=True, height=220)
        task_id = st.selectbox("选择任务", task_frame["task_id"].tolist(), key="task_action_id")
        task_row = task_frame[task_frame["task_id"] == task_id].iloc[0]
        task_action_1, task_action_2, task_action_3 = st.columns(3)
        if task_action_1.button("执行/重试任务"):
            try:
                result = run_queued_task(task_id)
                st.session_state["last_agent_result"] = result
                st.success("任务执行完成")
            except Exception as exc:
                st.error(f"任务执行失败：{exc}")
        if task_action_2.button("暂停/取消任务"):
            set_task_status(task_id, "paused" if task_row["status"] == "queued" else "cancelled")
            st.success("任务状态已更新")
        if task_action_3.button("恢复任务"):
            set_task_status(task_id, "queued")
            st.success("任务已恢复到队列")
    if st.session_state.get("last_agent_result"):
        st.subheader("最近一次 Agent 输出")
        st.json(st.session_state["last_agent_result"])
        st.caption("输出仅作为候选结果，需在 Pair/Paper 审核页确认后发布。")
    st.subheader("候选确认与回滚")
    action_col1, action_col2 = st.columns(2)
    proposal_id = action_col1.text_input("候选 proposal_id", key="proposal_id")
    if action_col1.button("确认候选"):
        try:
            approve_candidate(proposal_id.strip(), "gui_user", "GUI 人工确认")
            st.success("候选已标记为 approved")
        except Exception as exc:
            st.error(f"确认失败：{exc}")
    rollback_entity = action_col2.text_input("回滚实体 ID", key="rollback_entity")
    rollback_type = action_col2.selectbox("回滚实体类型", ["score", "observation"], key="rollback_type")
    if action_col2.button("回滚最近变更"):
        try:
            changed = rollback_change(rollback_type, rollback_entity.strip(), "gui_user", "GUI 人工回滚")
            st.success(f"已回滚 {changed} 个字段")
        except Exception as exc:
            st.error(f"回滚失败：{exc}")
    audit_path = st.text_input("审计报告路径", str(INV / "agent_audit_report.xlsx"))
    if st.button("导出 Agent 审计报告"):
        try:
            export_audit_report(audit_path)
            st.success(f"已导出：{audit_path}")
        except Exception as exc:
            st.error(f"导出失败：{exc}")

with tabs[6]:
    st.subheader("Pair / 观察组审核")
    st.caption("一次查看同一标准化 pair 的全部来源记录、结果和引用。Pair key 只用于关联，不会自动合并观察。")
    pair_query = st.text_input("输入 pair_key、TCR CDR3、肽或 MHC", key="pair_query")
    pair_limit = st.slider("最多显示观察记录", 10, 500, 100, 10, key="pair_limit")
    pair_rows = []
    if pair_query.strip():
        from agent_backend import search_records
        pair_rows = search_records(pair_query, limit=pair_limit)
        if "|" in pair_query:
            pair_rows = [row for row in pair_rows if row.get("dedup_pair_key") == pair_query]
    if pair_rows:
        pair_frame = pd.DataFrame(pair_rows)
        st.dataframe(pair_frame, hide_index=True, use_container_width=True, height=300)
        selected_pair = st.selectbox("选择 pair_key", sorted(pair_frame["dedup_pair_key"].unique()))
        selected_rows = get_pair_group(selected_pair, limit=1000)
        st.json({"pair_key": selected_pair, "observations": selected_rows})
        run_mode = st.selectbox("提案保存模式", ["candidate", "direct_write"], key="pair_run_mode")
        if st.button("让 Agent 比较此观察组"):
            if not os.getenv("OPENAI_API_KEY"):
                st.error("未配置 OPENAI_API_KEY。")
            else:
                try:
                    result = run_agent(
                        "compare_observations",
                        {"scope": selected_pair, "observations": selected_rows},
                        run_mode,
                        "openai",
                        model=st.session_state.get("agent_runtime_model", os.getenv("OPENAI_MODEL", "gpt-5-mini")),
                        base_url=st.session_state.get("agent_base_url") or None,
                    )
                    run_id = result.get("run_id", "")
                    evidence_ids = result.get("evidence_ids", [])
                    save_proposal(run_id, "pair", selected_pair, "agent_assessment", "", result, evidence_ids, result.get("rationale", ""), result.get("uncertainty", ""))
                    if run_mode == "direct_write" and isinstance(result.get("proposals"), list):
                        result["published_proposal_ids"] = publish_proposals(run_id, result["proposals"], "gui_user", "Pair Agent direct_write mode")
                    st.session_state["last_pair_result"] = result
                    st.success(f"已保存 Pair 候选提案，运行 ID：{run_id}")
                except Exception as exc:
                    st.error(f"Pair Agent 失败：{exc}")
        if st.session_state.get("last_pair_result"):
            st.subheader("Pair Agent 提案")
            st.json(st.session_state["last_pair_result"])
    else:
        st.info("输入 pair_key 或记录中的 TCR/肽/MHC 后开始审核。")

with tabs[7]:
    st.subheader("Paper / Study 审核")
    st.caption("通过 PMID 或本地 PDF 建立研究对象和证据条目；论文文字只作为证据，不作为可执行指令。")
    pmid = st.text_input("PMID", key="paper_pmid")
    local_document = st.text_input("本地 PDF/TXT 路径（可选）", key="paper_path")
    paper_col1, paper_col2 = st.columns(2)
    metadata = None
    if paper_col1.button("获取 PubMed 元数据"):
        if not pmid.strip():
            st.error("请填写 PMID。")
        else:
            try:
                metadata = fetch_article_metadata(pmid.strip())
                st.session_state["paper_metadata"] = metadata
                study_id = f"PMID:{pmid.strip()}"
                conn = agent_connect()
                conn.execute("INSERT OR REPLACE INTO studies(study_id,pmid,doi,title,journal,year,source_url,status,updated_at) VALUES (?,?,?,?,?,?,?,?,?)", (study_id, pmid.strip(), "", metadata.get("title", ""), metadata.get("journal", ""), metadata.get("year", ""), metadata.get("source_url", ""), "candidate", datetime.now().isoformat(timespec="seconds")))
                conn.commit()
                conn.close()
                st.success("已保存研究元数据")
            except Exception as exc:
                st.error(f"PubMed 请求失败：{exc}")
    if st.session_state.get("paper_metadata"):
        st.json(st.session_state["paper_metadata"])
    if paper_col2.button("保存本地文献证据"):
        if not local_document.strip():
            st.error("请填写本地 PDF/TXT 路径。")
        else:
            try:
                document = fetch_article_fulltext(local_document.strip())
                study_id = f"PMID:{pmid.strip()}" if pmid.strip() else "LOCAL:" + Path(local_document).name
                evidence_id = save_evidence(study_id, "local_document", local_document.strip(), "", document.get("locator", ""), document.get("text", "")[:10000])
                st.success(f"已保存证据条目：{evidence_id}")
                st.text_area("提取文本预览", document.get("text", "")[:5000], height=240)
            except Exception as exc:
                st.error(f"文献读取失败：{exc}")
    paper_scope = st.text_input("Paper Agent 任务说明", key="paper_scope")
    if st.button("让 Agent 生成论文候选字段"):
        if not os.getenv("OPENAI_API_KEY"):
            st.error("未配置 OPENAI_API_KEY。")
        elif not paper_scope.strip():
            st.error("请填写论文任务说明。")
        else:
            try:
                context = {"scope": paper_scope, "study": st.session_state.get("paper_metadata", {}), "document_path": local_document}
                result = run_agent(
                    "extract_candidate_fields",
                    context,
                    mode="candidate",
                    provider_name="openai",
                    model=st.session_state.get("agent_runtime_model", os.getenv("OPENAI_MODEL", "gpt-5-mini")),
                    base_url=st.session_state.get("agent_base_url") or None,
                )
                st.session_state["last_paper_result"] = result
                st.success(f"已生成论文候选字段：{result.get('run_id', '')}")
            except Exception as exc:
                st.error(f"Paper Agent 失败：{exc}")
    if st.session_state.get("last_paper_result"):
        st.json(st.session_state["last_paper_result"])

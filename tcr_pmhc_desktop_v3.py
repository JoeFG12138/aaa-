from __future__ import annotations

import json
import base64
import csv
import ctypes
import difflib
import hashlib
import html
import inspect
import os
import queue
import re
import shutil
import sys
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone
from collections import Counter
from pathlib import Path
from ctypes import wintypes

from PyQt5.QtCore import QEvent, QSettings, QThread, QLockFile, pyqtSignal, QSignalBlocker, Qt, QTimer, QSize, QUrl
from PyQt5.QtGui import QFont, QDesktopServices
from PyQt5.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFileDialog, QFormLayout, QGridLayout, QGroupBox,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QMainWindow, QMessageBox, QInputDialog,
    QPushButton, QPlainTextEdit, QProgressBar, QSpinBox, QSplitter, QStatusBar,
    QTabWidget, QStackedWidget, QTableWidget, QTableWidgetItem, QTextEdit, QVBoxLayout, QWidget,
    QAbstractItemView, QScrollArea, QTextBrowser, QFrame, QToolButton, QSizePolicy, QButtonGroup, QListWidgetItem,
    QDialog, QDialogButtonBox, QMenu, QAction, QShortcut,
)
from PyQt5.QtGui import QKeySequence, QClipboard, QColor

# In a PyInstaller build the application data lives beside the executable.
# During source runs it lives at the repository root.
if os.getenv("TCR_PMHC_ROOT"):
    ROOT = Path(os.environ["TCR_PMHC_ROOT"]).resolve()
elif getattr(sys, "frozen", False):
    ROOT = Path(sys.executable).resolve().parent
else:
    ROOT = Path(__file__).resolve().parents[1]
GUI_DIR = ROOT / "gui"
sys.path.insert(0, str(GUI_DIR))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from general_agent import workspace, domain_tools, general_tools
from general_agent.permissions import tool_signature
from general_agent.skills import load_skills

# Local data may live in a different checkout than the (patched) code.
DATA_ROOT = Path(os.getenv("TCR_PMHC_DATA_ROOT", str(ROOT))).resolve()


def _protect_api_key(value: str) -> str:
    """Encrypt a user-entered API key with the current Windows account."""
    secret = str(value or "").encode("utf-8")
    if not secret or os.name != "nt":
        return ""
    try:
        class _DataBlob(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        source = ctypes.create_string_buffer(secret)
        input_blob = _DataBlob(len(secret), ctypes.cast(source, ctypes.POINTER(ctypes.c_ubyte)))
        output_blob = _DataBlob()
        crypt32.CryptProtectData.argtypes = [
            ctypes.POINTER(_DataBlob), wintypes.LPCWSTR, ctypes.POINTER(_DataBlob),
            wintypes.LPVOID, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(_DataBlob),
        ]
        crypt32.CryptProtectData.restype = wintypes.BOOL
        if not crypt32.CryptProtectData(
            ctypes.byref(input_blob), "TCR-pMHC Workbench API key", None,
            None, None, 5, ctypes.byref(output_blob),
        ):
            return ""
        try:
            encrypted = ctypes.string_at(output_blob.pbData, output_blob.cbData)
            return base64.b64encode(encrypted).decode("ascii")
        finally:
            if output_blob.pbData:
                kernel32.LocalFree(output_blob.pbData)
    except Exception:
        return ""


def _unprotect_api_key(value: str) -> str:
    """Decrypt a DPAPI value saved for this Windows user."""
    if not value or os.name != "nt":
        return ""
    try:
        encrypted = base64.b64decode(str(value).encode("ascii"), validate=True)
        if not encrypted:
            return ""

        class _DataBlob(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        source = ctypes.create_string_buffer(encrypted)
        input_blob = _DataBlob(len(encrypted), ctypes.cast(source, ctypes.POINTER(ctypes.c_ubyte)))
        output_blob = _DataBlob()
        crypt32.CryptUnprotectData.argtypes = [
            ctypes.POINTER(_DataBlob), ctypes.POINTER(wintypes.LPWSTR), ctypes.POINTER(_DataBlob),
            wintypes.LPVOID, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(_DataBlob),
        ]
        crypt32.CryptUnprotectData.restype = wintypes.BOOL
        if not crypt32.CryptUnprotectData(
            ctypes.byref(input_blob), None, None, None, None, 1, ctypes.byref(output_blob),
        ):
            return ""
        try:
            return ctypes.string_at(output_blob.pbData, output_blob.cbData).decode("utf-8")
        finally:
            if output_blob.pbData:
                kernel32.LocalFree(output_blob.pbData)
    except Exception:
        return ""


def _load_saved_api_key(settings: QSettings) -> str:
    """Restore the encrypted key into this process without exposing it in the UI."""
    if os.getenv("OPENAI_API_KEY"):
        return ""
    key = _unprotect_api_key(str(settings.value("agent/api_key_dpapi", "") or ""))
    if key:
        os.environ["OPENAI_API_KEY"] = key
    return key

from agent_backend import (  # noqa: E402
    SCORE_FIELDS,
    EVIDENCE_TAGS,
    ANTIGEN_CLASSES,
    ANTIGEN_EVIDENCE_TAGS,
    PEPTIDE_CLASSIFICATION_CLASSES,
    PEPTIDE_CLASSIFICATION_PARENTS,
    PEPTIDE_CLASSIFICATION_TREE,
    canonical_peptide_classification,
    LABEL_GROUPS,
    BUILTIN_LABEL_DEFINITIONS,
    LITERATURE_DATA_PROFILES,
    VALIDATION_FLAGS,
    SOURCE_TYPES,
    enqueue_task,
    extract_candidate_fields_from_document,
    fetch_article_metadata,
    pubmed_abstract_url,
    search_pubmed_articles,
    search_unprocessed_pubmed_articles,
    search_openalex_articles,
    harvest_literature,
    save_literature_article_batch,
    download_literature_candidates,
    bind_literature_document,
    is_literature_search_request,
    list_literature_candidates,
    list_literature_searches,
    get_latest_literature_search,
    load_literature_search,
    list_literature_candidates_for_processing,
    list_unprocessed_literature_candidates,
    list_completed_literature_candidates,
    filter_unprocessed_literature_items,
    get_literature_processing_states,
    get_literature_field_status,
    summarize_literature_processing,
    recover_interrupted_literature_processing,
    suggest_literature_labels,
    filter_literature_candidates,
    list_label_definitions,
    save_label_assignment,
    save_label_definition,
    set_label_definition_active,
    list_label_assignments,
    list_label_proposals,
    review_new_label_proposal,
    review_label_assignment,
    supersede_label_assignment,
    queue_literature_candidates,
    extract_literature_candidates,
    simplify_literature_query,
    get_agent_tool_schemas,
    get_pair_group,
    merge_pair_evidence,
    get_review_status,
    import_source_file,
    list_audit_log,
    count_evidence,
    list_evidence,
    list_proposals,
    list_proposals_for_study,
    get_latest_document_run,
    list_candidate_observations,
    get_peptide_origin_classifier_status,
    train_peptide_origin_classifier,
    list_candidate_field_proposals,
    peptide_information,
    list_review_statuses,
    list_score_components,
    list_import_batches,
    list_import_records,
    get_import_review_stats,
    list_studies,
    list_mapping_templates,
    publish_import_record,
    list_tasks,
    run_agent,
    run_natural_language_task,
    run_natural_language_plan,
    run_approved_plan,
    infer_local_route,
    list_execution_plans,
    recover_stale_execution_plans,
    list_plan_steps,
    request_plan_pause,
    cancel_plan,
    resume_plan,
    run_queued_task,
    test_provider_connection,
    list_provider_models,
    load_ccswitch_profile,
    normalize_openai_base_url,
    normalize_reasoning_effort,
    default_model_for_provider,
    save_score_proposal,
    save_review,
    search_records,
    search_local_data_page,
    search_imported_records,
    search_observations,
    search_all_records,
    set_task_status,
    approve_agent_task,
    recover_interrupted_task,
    recover_stale_tasks,
    preview_source_file,
    review_import_record,
    review_candidate_observation,
    save_mapping_template,
    approve_all_pending_reviews,
    publish_all_approved_reviews,
    approve_score,
    publish_candidate_observation,
    review_candidate_classification,
    publish_score,
    rollback_change,
    export_audit_report,
    export_database_release,
    create_agent_conversation,
    list_agent_conversations,
    get_agent_conversation,
    get_agent_run_snapshot,
    save_agent_session_checkpoint,
    get_database_path,
    update_agent_conversation,
    save_agent_message,
    archive_agent_conversation,
)

VALIDATION_FLAG_LABELS = VALIDATION_FLAGS

# Backend field keys and review states remain stable English identifiers for
# storage and publishing.  The desktop UI should show their Chinese meaning
# so users do not need to interpret model/schema names.
PROPOSAL_FIELD_LABELS = {
    "peptide_id": "肽 ID",
    "peptide": "肽序列",
    "peptide_sequence": "肽序列",
    "peptide_length": "肽长度",
    "peptide_type": "肽类型",
    "research_use": "研究用途",
    "study_purpose": "研究用途",
    "information_completeness": "信息完整度",
    "information_confidence": "信息置信度",
    "evidence_locator": "证据位置",
    "peptide_variant": "肽变体",
    "wild_type_peptide": "野生型肽",
    "mutant_peptide": "突变肽",
    "genomic_origin": "基因组来源",
    "mutation": "突变",
    "mutation_type": "突变类型",
    "mutation_evidence_scope": "突变对应作用域",
    "mutation_evidence_ids": "突变证据 ID",
    "mutation_locator": "突变证据定位",
    "mutation_quote": "突变原文摘录",
    "mutation_rationale": "突变判定理由",
    "noncoding_region": "非编码区来源",
    "post_translational_modification": "翻译后修饰",
    "provisional_class": "候选主分类",
    "confirmed_class": "正式主分类",
    "classification_parent": "分类父类",
    "classification_status": "分类审核状态",
    "classification_basis": "分类依据",
    "classification_confidence": "分类置信度",
    "classification_evidence_ids": "分类证据 ID",
    "classification_locator": "分类证据定位",
    "classification_quote": "分类原文摘录",
    "classification_rationale": "分类判定理由",
    "antigen_class": "抗原类别",
    "antigen_source": "抗原来源",
    "antigen_description": "抗原说明",
    "antigen_origin": "抗原来源",
    "antigen_evidence_tags": "抗原证据标签",
    "source_gene": "来源基因",
    "source_protein": "来源蛋白",
    "source_transcript": "来源转录本",
    "tumor_type": "肿瘤类型",
    "tumor_restricted_expression": "肿瘤限制性表达",
    "normal_tissue_exclusion": "正常组织排除",
    "normal_tissue_expression": "正常组织表达",
    "tumor_immunogenicity": "肿瘤免疫原性",
    "sample": "样本",
    "donor": "供体",
    "clone": "克隆",
    "experiment": "实验",
    "assay": "检测方法",
    "assay_method": "实验方法",
    "binding_outcome_as_reported": "结合结果（原文）",
    "functional_outcome_as_reported": "功能结果（原文）",
    "immunogenicity": "免疫原性",
    "tcr_alpha_cdr3": "TCR α 链 CDR3",
    "tcr_beta_cdr3": "TCR β 链 CDR3",
    "mhc_allele": "MHC/HLA 等位基因",
    "hla_allele": "HLA 等位基因",
    "mhc_class": "MHC 类别",
    "mhc_restriction_evidence": "MHC 限制性证据",
    "presentation_evidence": "抗原呈递证据",
    "result": "结果",
    "result_direction": "结果方向",
    "immunogenicity_result": "免疫原性结果",
    "functional_result": "功能结果",
    "cytotoxicity_result": "细胞毒性结果",
    "binding_affinity": "结合亲和力",
    "binding_measurement": "结合测量值",
    "binding_assay": "结合实验",
    "tetramer_staining": "四聚体/多聚体染色",
    "functional_assay": "功能实验",
    "structural_validation": "结构验证",
    "independent_replication": "独立重复验证",
    "paper_table_or_supplement": "论文表格/补充材料",
    "explicit_experimental_validation": "明确实验验证",
    "method_metadata": "方法元数据",
    "replication_details": "重复验证信息",
    "source_dataset": "来源数据集",
    "source_record_reference": "来源记录引用",
    "source_reference": "论文/来源引用",
    "source_type": "来源类型",
    "journal": "期刊",
    "study": "研究说明",
    "method_metadata": "方法信息",
    "replication_details": "重复验证信息",
    "explicit_experimental_validation": "明确实验验证",
    "mutation_derived": "突变来源",
    "noncoding_derived": "非编码区来源",
    "post_translationally_modified": "翻译后修饰来源",
    "evidence_id": "证据编号",
    "evidence_tags": "证据标签",
}

PROPOSAL_STATUS_LABELS = {
    "candidate": "候选",
    "pending": "待审核",
    "suggested": "待确认建议",
    "approved": "已确认",
    "published": "已发布",
    "rejected": "已拒绝",
    "superseded": "已被新版本替代",
    "failed": "失败",
    "needs_review": "需人工核查",
    "no_change": "无变化",
    "running": "进行中",
    "completed": "已完成",
    "paused": "已暂停",
    "cancelled": "已取消",
}

CLASSIFICATION_STATUS_LABELS = {
    "pending": "来源分类待确认",
    "approved": "来源分类已确认",
    "rejected": "来源分类已拒绝",
    "unresolved": "来源未确定",
}

CONFIDENCE_LABELS = {
    "weak": "弱",
    "medium": "中",
    "strong": "强",
    "unknown": "未知",
}

LOCATOR_LABELS = {
    "fulltext": "正文",
    "supplement": "补充材料",
    "abstract": "摘要",
    "metadata": "元数据",
    "missing": "未定位",
}

EVIDENCE_TYPE_LABELS = {
    "paper_page": "论文页面",
    "abstract": "摘要",
    "fulltext": "正文",
    "supplement": "补充材料",
    "metadata": "元数据",
    "manual": "人工补充",
}


def proposal_field_label(value: str) -> str:
    key = str(value or "").strip()
    if key in PROPOSAL_FIELD_LABELS:
        return PROPOSAL_FIELD_LABELS[key]
    # Keep unknown fields readable while still making snake_case output
    # understandable; the underlying English key remains in the detail view.
    return key.replace("_", " ") if key else "未命名字段"


def peptide_classification_label(value: str) -> str:
    """Render a leaf classification with its taxonomy parent for review."""
    raw = str(value or "").strip()
    key = canonical_peptide_classification(raw) or raw
    if not key:
        return "未分类"
    if key in PEPTIDE_CLASSIFICATION_TREE:
        node = PEPTIDE_CLASSIFICATION_TREE[key]
        return f"{node.get('label', key)}（{key}）"
    leaf_label = PEPTIDE_CLASSIFICATION_CLASSES.get(key, key)
    parent_key = PEPTIDE_CLASSIFICATION_PARENTS.get(key)
    parent = PEPTIDE_CLASSIFICATION_TREE.get(parent_key or "")
    if parent:
        return f"{parent.get('label', parent_key)} / {leaf_label}（{key}）"
    return f"{leaf_label}（{key}）"


def antigen_class_label(value: str) -> str:
    """Display legacy and canonical origin labels through one vocabulary."""
    key = canonical_peptide_classification(value) or str(value or "").strip()
    if key in PEPTIDE_CLASSIFICATION_CLASSES:
        return peptide_classification_label(key)
    return ANTIGEN_CLASSES.get(key, key or "未分类")


def controlled_classification_keys(include_parents: bool = True) -> list[str]:
    """Return taxonomy nodes once, in parent then leaf order."""
    keys: list[str] = []
    for parent, node in PEPTIDE_CLASSIFICATION_TREE.items():
        if include_parents:
            keys.append(parent)
        keys.extend(str(child) for child in node.get("children", ()) if child in PEPTIDE_CLASSIFICATION_CLASSES)
    return keys


def proposal_status_label(value: str) -> str:
    key = str(value or "").strip().lower()
    return PROPOSAL_STATUS_LABELS.get(key, key or "未知状态")


def classification_status_label(value: str) -> str:
    key = str(value or "").strip().lower()
    return CLASSIFICATION_STATUS_LABELS.get(key, key or "来源分类状态未知")


def extraction_status_label(value: str) -> str:
    key = str(value or "").strip().lower()
    if key in {"completed", "complete", "done", "已完成", "抽取完成"}:
        return "抽取完成"
    if key in {"incomplete", "unfinished", "未完成", "抽取未完成"}:
        return "抽取未完成"
    return "抽取状态未知"


def confidence_label(value: str) -> str:
    key = str(value or "").strip().lower()
    return CONFIDENCE_LABELS.get(key, key or "未知")


def locator_label(value: str) -> str:
    key = str(value or "").strip().lower()
    return LOCATOR_LABELS.get(key, key or "未定位")


def evidence_type_label(value: str) -> str:
    key = str(value or "").strip().lower()
    return EVIDENCE_TYPE_LABELS.get(key, key or "未标注")


class Worker(QThread):
    completed = pyqtSignal(object)
    failed = pyqtSignal(str)
    progress = pyqtSignal(object)
    event = pyqtSignal(object)
    def __init__(self, fn, *args, **kwargs):
        super().__init__()
        self.fn = fn
        self.args = args
        # Selected long-running backend functions can emit structured progress
        # events without changing the call shape of the other workers.
        self.emit_progress = bool(kwargs.pop("_emit_progress", False))
        self.emit_event = bool(kwargs.pop("_emit_event", False))
        self.control_callbacks = bool(kwargs.pop("_control_callbacks", False))
        self.pause_event = threading.Event()
        self.cancel_event = threading.Event()
        self.kwargs = kwargs

    def request_pause(self):
        self.pause_event.set()

    def request_cancel(self):
        self.cancel_event.set()
        self.requestInterruption()

    def clear_pause(self):
        self.pause_event.clear()

    def run(self):
        try:
            kwargs = dict(self.kwargs)
            if self.emit_progress:
                kwargs["progress_callback"] = self._emit_progress_if_active
            elif self.emit_event:
                kwargs["progress_callback"] = self._emit_event_if_active
            if self.control_callbacks:
                kwargs["pause_callback"] = self.pause_event.is_set
                kwargs["cancel_callback"] = self.cancel_event.is_set
                # Keep this Qt worker responsive while an SDK socket ignores
                # a close or cancellation callback. The helper is daemonized;
                # the worker itself returns immediately after user stop.
                result_queue: queue.Queue[tuple[str, object]] = queue.Queue(maxsize=1)

                def invoke():
                    try:
                        result_queue.put(("ok", self.fn(*self.args, **kwargs)))
                    except BaseException as exc:
                        result_queue.put(("error", exc))

                threading.Thread(target=invoke, daemon=True, name="tcr-worker-call").start()
                while True:
                    try:
                        status, value = result_queue.get(timeout=0.05)
                    except queue.Empty:
                        if self.cancel_event.is_set():
                            self.failed.emit("用户请求停止：已结束当前后台任务，未完成结果不会写入正式数据库。")
                            return
                        continue
                    if self.cancel_event.is_set():
                        self.failed.emit("用户请求停止：已结束当前后台任务，未完成结果不会写入正式数据库。")
                    elif status == "ok":
                        self.completed.emit(value)
                    else:
                        self.failed.emit(str(value))
                    return
            else:
                self.completed.emit(self.fn(*self.args, **kwargs))
        except Exception as exc:
            self.failed.emit(str(exc))

    def _emit_progress_if_active(self, event):
        if not self.cancel_event.is_set():
            self.progress.emit(event)

    def _emit_event_if_active(self, event):
        if not self.cancel_event.is_set():
            self.event.emit(event)


class ChatTranscript(QTextBrowser):
    """Codex-like conversation surface used by the desktop Agent page."""

    link_clicked = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.message_added_callback = None
        self._messages = []
        self._live_execution = None
        self.setOpenExternalLinks(False)
        # This browser contains application-owned ``agent://`` and ``file://``
        # links.  Letting QTextBrowser open links automatically makes it try
        # to navigate to the custom ``agent://`` URL after ``anchorClicked``
        # runs, which replaces the transcript with an empty document.  The
        # Agent page handles both schemes explicitly instead.
        self.setOpenLinks(False)
        self.anchorClicked.connect(lambda url: self.link_clicked.emit(url.toString()))
        self.setReadOnly(True)
        self.setUndoRedoEnabled(False)
        self.document().setDefaultStyleSheet(
            "body { font-family: 'Segoe UI', 'Microsoft YaHei'; color: #1f2937; font-size: 14px; } "
            ".row { margin: 9px 0; } "
            ".bubble { padding: 10px 14px; border-radius: 14px; white-space: pre-wrap; } "
            ".user .bubble { background: #e9f3ed; border: 1px solid #d3e7da; border-bottom-right-radius: 4px; } "
            ".assistant .bubble { background: #ffffff; border: 1px solid #e6ecf0; border-bottom-left-radius: 4px; } "
            ".system .bubble { background: #fff9eb; border: 1px solid #f0dfad; color: #8a6d1f; } "
            ".who { font-size: 11px; color: #8a949e; padding: 0 2px 3px 2px; } "
            ".message-status { margin-left: 8px; color: #1769aa; font-weight: 600; } "
            ".msg-actions { font-size: 11px; color: #98a2ac; padding: 3px 2px 0 2px; } "
            ".msg-actions a { color: #98a2ac; text-decoration: none; } "
            ".role { font-weight: 700; color: #557084; font-size: 12px; } "
            "a { color: #267b58; }"
        )

    def _language(self) -> str:
        language = "zh"
        node = self.parentWidget()
        while node is not None:
            if hasattr(node, "language"):
                language = str(getattr(node, "language") or "zh")
                break
            node = node.parentWidget()
        return language

    def _format_message_html(self, role: str, text: str, status: str = "",
                             index: int | None = None,
                             show_actions: bool = True) -> str:
        role_key = role.lower()
        language = self._language()
        role_label = ({"user": "You", "assistant": "Assistant", "system": "System"}
                      if language == "en" else
                      {"user": "你", "assistant": "智能助手", "system": "系统"}).get(role_key, role)
        safe = html.escape(str(text or "")).replace("\n", "<br>")
        # Keep the conversation text escaped, but allow the Agent to expose
        # explicit internal/file links in summaries. Only application-owned
        # route/result/file schemes are converted to anchors.
        safe = re.sub(
            r"\[([^\]]+)\]\((data://[^)]+|agent://[^)]+|app://[^)]+|file://[^)]+)\)",
            lambda match: (
                f'<a href="{html.escape(match.group(2), quote=True)}">'
                f'{match.group(1)}</a>'
            ),
            safe,
        )
        # Older persisted summaries used plain text for the approval
        # destination. Make those messages actionable after an upgrade too.
        if role_key == "assistant" and "app://route/agent" not in safe:
            safe = safe.replace(
                "Agent 控制台（任务确认）",
                '<a href="app://route/agent">Agent 控制台（任务确认）</a>',
            )
            safe = safe.replace(
                "Agent console (task approval)",
                '<a href="app://route/agent">Agent console (task approval)</a>',
            )
        status_html = f'<span class="message-status">{html.escape(status)}</span>' if status else ""
        who = f'<div class="who">{html.escape(role_label)}{status_html}</div>'

        # Mainstream chat layout: user bubbles flush right, assistant/system
        # bubbles flush left.  A width-limited table keeps long blocks readable
        # while text stays left-aligned inside the bubble.
        if role_key == "user":
            return (
                '<table class="row" width="100%" cellpadding="0" cellspacing="0"><tr>'
                '<td width="14%"></td><td align="right" width="86%">'
                f'<div class="message user"><div class="bubble">{safe}</div></div>'
                '</td></tr></table>'
            )
        actions = ""
        if show_actions and role_key == "assistant" and index is not None:
            copy_label = "复制" if language != "en" else "Copy"
            retry_label = "重新生成" if language != "en" else "Regenerate"
            actions = (
                '<div class="msg-actions">'
                f'<a href="agent://copy/{index}">{copy_label}</a>'
                f' &nbsp;·&nbsp; <a href="agent://regen/{index}">{retry_label}</a>'
                '</div>'
            )
        return (
            '<table class="row" width="100%" cellpadding="0" cellspacing="0"><tr>'
            '<td align="left" width="86%">'
            f'<div class="message {html.escape(role_key)}">{who}'
            f'<div class="bubble">{safe}</div>{actions}</div>'
            '</td><td width="14%"></td></tr></table>'
        )

    def _render_messages(self) -> None:
        blocks = [
            self._format_message_html(item["role"], item["text"], index=i)
            for i, item in enumerate(self._messages)
        ]
        if isinstance(self._live_execution, dict):
            blocks.append(self._format_message_html(
                "assistant",
                str(self._live_execution.get("text") or "正在处理……"),
                str(self._live_execution.get("status") or "处理中"),
                show_actions=False,
            ))
        self.setHtml("".join(blocks))
        self.verticalScrollBar().setValue(self.verticalScrollBar().maximum())

    def clear(self) -> None:
        self._messages = []
        self._live_execution = None
        super().clear()

    def add_message(self, role: str, text: str, *, notify: bool = True) -> None:
        role_key = str(role or "assistant").lower()
        content = str(text or "")
        self._messages.append({"role": role_key, "text": content})
        self._render_messages()
        self.verticalScrollBar().setValue(self.verticalScrollBar().maximum())
        if notify:
            callback = getattr(self, "message_added_callback", None)
            if callable(callback):
                callback(role_key, content)

    def update_live_execution(self, text: str, status: str = "处理中") -> None:
        """Update one in-flight assistant item without creating a chat turn."""
        self._live_execution = {"text": str(text or "正在处理……"), "status": str(status or "处理中")}
        self._render_messages()

    def clear_live_execution(self) -> None:
        if self._live_execution is None:
            return
        self._live_execution = None
        self._render_messages()

    def setPlainText(self, text: str) -> None:
        # Existing page actions write results through setPlainText. Treat them
        # as assistant messages so diagnostics also remain in the conversation.
        self.add_message("assistant", text)

    def message_text(self, index: int) -> str:
        if 0 <= index < len(self._messages):
            return str(self._messages[index].get("text") or "")
        return ""

    def last_user_text_before(self, index: int) -> str:
        """Return the most recent user prompt at or before an assistant message."""
        upper = min(index, len(self._messages) - 1)
        for i in range(upper, -1, -1):
            if self._messages[i].get("role") == "user":
                return str(self._messages[i].get("text") or "")
        return ""


def _ui_error_log_path() -> Path:
    path = DATA_ROOT / "data" / "logs" / "workbench_errors.log"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return path


def _record_ui_error(context: str, exc: BaseException) -> str:
    """Persist a GUI callback failure so windowed EXE errors are diagnosable."""
    detail = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    entry = f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] {context}\n{detail}"
    path = _ui_error_log_path()
    try:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(entry)
    except OSError:
        pass
    return str(path)


def _show_ui_error(context: str, exc: BaseException):
    log_path = _record_ui_error(context, exc)
    app = QApplication.instance()
    parent = app.activeWindow() if app is not None else None
    message = (
        f"操作“{context}”未完成，软件没有退出。\n\n"
        f"错误：{exc}\n\n"
        f"详细日志：{log_path}"
    )
    if app is not None:
        QMessageBox.warning(parent, "操作失败", message)


def _safe_button_slot(slot):
    def wrapped(*args, **kwargs):
        try:
            # QPushButton.clicked emits a boolean even for handlers that do
            # not declare an argument.  Match Qt's normal signal adaptation
            # instead of forwarding that value into zero-argument methods.
            try:
                inspect.signature(slot).bind(*args, **kwargs)
            except TypeError:
                return slot()
            return slot(*args, **kwargs)
        except Exception as exc:  # Keep a windowed EXE alive on UI failures.
            _show_ui_error(getattr(slot, "__name__", "按钮操作"), exc)
            return None
    return wrapped


def button(text, slot):
    widget = QPushButton(text)
    widget.clicked.connect(_safe_button_slot(slot))
    return widget


def show_skill_detail(parent, skill):
    """Show one available skill's metadata and full instructions."""
    name = str(skill.get("name") or skill.get("skill_id") or "技能")
    skill_id = str(skill.get("skill_id") or "")
    kind = str(skill.get("kind") or "workflow")
    description = str(skill.get("description") or "")
    tools = skill.get("allowed_tools") or []
    tool_text = ", ".join(str(item) for item in tools) if isinstance(tools, list) else str(tools)
    path = str(skill.get("path") or "")

    dialog = QMessageBox(parent)
    dialog.setWindowTitle(f"技能详情 · {name}")
    dialog.setIcon(QMessageBox.Information)
    dialog.setText(
        f"<b>{html.escape(name)}</b><br>"
        f"技能 ID：{html.escape(skill_id)}　类型：{html.escape(kind)}<br>"
        f"说明：{html.escape(description)}"
    )
    dialog.setDetailedText(
        f"允许工具：{tool_text or '（未声明）'}\n"
        f"技能文件：{path}\n\n"
        f"{skill.get('instructions') or ''}"
    )
    dialog.exec_()


def _workspace_file_exists(path):
    try:
        target = workspace.safe_path(str(path or ""))
        return target.exists() and target.is_file()
    except Exception:
        return False


def _workspace_preview_text(path):
    try:
        target = workspace.safe_path(str(path or ""))
        if not target.exists() or not target.is_file():
            return ""
        if target.stat().st_size > 2 * 1024 * 1024:
            return ""
        return target.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return ""


def _build_unified_diff(old_text, new_text, path):
    old_lines = str(old_text or "").splitlines()
    new_lines = str(new_text or "").splitlines()
    diff_lines = list(difflib.unified_diff(
        old_lines, new_lines, fromfile=f"a/{path}", tofile=f"b/{path}", lineterm="",
    ))
    added = sum(1 for line in diff_lines if line.startswith("+") and not line.startswith("+++"))
    removed = sum(1 for line in diff_lines if line.startswith("-") and not line.startswith("---"))
    text = "\n".join(diff_lines)
    truncated = False
    if len(text) > 12000:
        text = text[:12000] + "\n...（diff 已截断，完整内容见下方参数）"
        truncated = True
    return {"diff": text, "stats": {"added": added, "removed": removed, "truncated": truncated}}


def build_tool_change_preview(name, arguments):
    """Describe what an approval-gated tool call will change on disk."""
    tool = str(name or "")
    args = arguments if isinstance(arguments, dict) else {}
    preview = {"available": False, "diff": "", "note": "", "path": "", "stats": {}}
    if tool == "write_file":
        path = str(args.get("path") or "")
        new_text = str(args.get("content") or "")
        old_text = _workspace_preview_text(path)
        preview["path"] = path
        preview["note"] = (
            "覆盖已有文件；原内容会进入工作区快照，可撤销。"
            if _workspace_file_exists(path) else "新建文件；写入后会登记为工作区产物。"
        )
        preview.update(_build_unified_diff(old_text, new_text, path))
        preview["available"] = True
        return preview
    if tool == "apply_patch":
        path = str(args.get("path") or "")
        old_text = _workspace_preview_text(path)
        search = str(args.get("search") or "")
        replace = str(args.get("replace") or "")
        preview["path"] = path
        if not old_text:
            preview["note"] = "目标文件不存在或无法读取，当前无法生成 diff。"
            return preview
        count = old_text.count(search) if search else 0
        try:
            occurrence = int(args.get("occurrence", 0) or 0)
        except (TypeError, ValueError):
            occurrence = 0
        if not search or count <= 0 or occurrence < 0 or occurrence >= count:
            preview["note"] = f"无法预览：search 匹配 {count} 处，occurrence={occurrence}。"
            return preview
        parts = old_text.split(search)
        new_text = search.join(parts[: occurrence + 1]) + replace + search.join(parts[occurrence + 1:])
        preview["note"] = f"匹配 {count} 处，将替换第 {occurrence + 1} 处。"
        preview.update(_build_unified_diff(old_text, new_text, path))
        preview["available"] = True
        return preview
    if tool == "move_file":
        preview["path"] = str(args.get("source") or "")
        preview["note"] = f"移动：{preview['path']} → {args.get('destination') or ''}"
        preview["available"] = True
        return preview
    if tool == "delete_file":
        preview["path"] = str(args.get("path") or "")
        preview["note"] = "文件将移入工作区回收站 .trash，可手动恢复。"
        preview["available"] = True
        return preview
    if tool == "undo_last_change":
        preview["path"] = str(args.get("path") or "")
        preview["note"] = "将把最近一次修改前的快照恢复到工作区。"
        preview["available"] = True
        return preview
    return preview


class ToolApprovalDialog(QDialog):
    """Approval dialog that shows the actual change before it is applied."""

    def __init__(self, parent, name, level, arguments, preview):
        super().__init__(parent)
        self.setWindowTitle("工具审批")
        self.resize(780, 580)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)

        heading = QLabel(f"<b>{html.escape(str(name))}</b>　权限级别：{html.escape(str(level))}")
        layout.addWidget(heading)
        if preview.get("note"):
            note = QLabel(str(preview.get("note")))
            note.setWordWrap(True)
            note.setObjectName("muted")
            layout.addWidget(note)
        if preview.get("available") and preview.get("diff"):
            stats = preview.get("stats") or {}
            layout.addWidget(QLabel(
                f"变更预览（+{int(stats.get('added') or 0)} / -{int(stats.get('removed') or 0)}）"
            ))
            diff_view = QPlainTextEdit()
            diff_view.setReadOnly(True)
            diff_view.setLineWrapMode(QPlainTextEdit.NoWrap)
            diff_view.setFont(QFont("Consolas", 9))
            diff_view.setPlainText(str(preview.get("diff") or ""))
            layout.addWidget(diff_view, 3)
        layout.addWidget(QLabel("完整参数"))
        args_view = QPlainTextEdit()
        args_view.setReadOnly(True)
        args_view.setLineWrapMode(QPlainTextEdit.NoWrap)
        args_view.setFont(QFont("Consolas", 9))
        args_view.setPlainText(
            json.dumps(arguments, ensure_ascii=False, indent=2, default=str)[:6000]
        )
        layout.addWidget(args_view, 2)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("批准执行")
        buttons.button(QDialogButtonBox.Cancel).setText("拒绝")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


def skills_root():
    """The skill directory used by the runtime for this installation."""
    return ROOT / "skills"


# Display-only translations. Internal values such as task types, source keys,
# and review statuses remain stable so changing the language cannot change
# application behavior.
UI_TRANSLATIONS = {
    "肿瘤抗原肽数据库智能工作台": ("肿瘤抗原肽数据库智能工作台", "Tumor Antigen Peptide Database Workbench"),
    "肿瘤抗原肽数据库": ("肿瘤抗原肽数据库", "Tumor Antigen Peptide Database"),
    "对话": ("对话", "Conversation"),
    "TCR-pMHC Agent 工作台": ("肿瘤抗原肽数据库智能工作台", "Tumor Antigen Peptide Database Workbench"),
    "Agent 工作台": ("对话", "Conversation"),
    "Agent 控制台": ("智能助手控制台", "Agent Console"),
    "立即执行 Agent": ("立即执行智能助手", "Run Agent"),
    "Agent 分析建议": ("智能助手分析建议", "Agent Analysis"),
    "Agent 的一致性判断、冲突解释和证据建议会显示在这里": ("智能助手的一致性判断、冲突解释和证据建议会显示在这里", "Agent consistency, conflict, and evidence suggestions appear here"),
    "Agent 的建议理由和证据要求": ("智能助手的建议理由和证据要求", "Agent rationale and evidence requirements"),
    "Agent 任务完成": ("智能助手任务完成", "Agent task completed"),
    "Agent 任务失败": ("智能助手任务失败", "Agent task failed"),
    "Paper / Study 审核": ("论文/研究审核", "Paper / Study Review"),
    "Pair / 观察组审核": ("配对/观察组审核", "Pair / Observation Review"),
    "Pair 审核": ("配对审核", "Pair Review"),
    "Paper 审核": ("论文审核", "Paper Review"),
    "Provider": ("服务提供方", "Provider"),
    "Base URL": ("接口地址", "Base URL"),
    "API Key": ("接口密钥", "API Key"),
    "Record ID": ("记录编号", "Record ID"),
    "Source type": ("来源类型", "Source type"),
    "Source database": ("来源数据库", "Source database"),
    "Evidence tags": ("真实性证据", "Evidence tags"),
    "Source": ("来源", "Source"),
    "Table/View": ("数据表/视图", "Table/View"),
    "Pair key": ("配对键", "Pair key"),
    "TCR alpha": ("TCR α", "TCR alpha"),
    "TCR beta": ("TCR β", "TCR beta"),
    "TCR alpha CDR3": ("TCR α CDR3", "TCR alpha CDR3"),
    "TCR beta CDR3": ("TCR β CDR3", "TCR beta CDR3"),
    "Peptide": ("肽", "Peptide"),
    "肽 ID": ("肽 ID", "Peptide ID"),
    "肽序列": ("肽序列", "Peptide sequence"),
    "肽类型": ("肽类型", "Peptide type"),
    "分类类型": ("分类类型", "Classification type"),
    "研究用途": ("研究用途", "Research use"),
    "信息完整度": ("信息完整度", "Information completeness"),
    "信息置信度": ("信息置信度", "Information confidence"),
    "来源文章": ("来源文章", "Source article"),
    "证据位置": ("证据位置", "Evidence location"),
    "MHC allele": ("MHC 等位基因", "MHC allele"),
    "MHC": ("MHC", "MHC"),
    "Outcome": ("结果", "Outcome"),
    "Reference": ("来源引用", "Reference"),
    "Raw file": ("原始文件", "Raw file"),
    "Journal": ("期刊", "Journal"),
    "Evidence ID": ("证据编号", "Evidence ID"),
    "Candidate ID": ("候选编号", "Candidate ID"),
    "Group ID": ("组编号", "Group ID"),
    "Task ID": ("任务编号", "Task ID"),
    "Status": ("状态", "Status"),
    "中文": ("中文", "Chinese"),
    "English": ("English", "English"),
    "TCR-pMHC 研究工作台": ("肿瘤抗原肽信息数据库", "Tumor Antigen Peptide Information Database"),
    "用自然语言描述任何任务，通用 Agent 会自动检索、分析、生成图表报告并核对证据。": ("用自然语言描述任何任务，通用 Agent 会自动检索、分析、生成图表报告并核对证据。", "Describe any task in natural language; the General Agent searches, analyzes, builds charts and reports, and checks evidence."),
    "开始一个任务": ("开始一个任务", "Start a task"),
    "开始处理": ("开始处理", "Start"),
    "导入数据": ("导入数据", "Import data"),
    "打开待确认组": ("打开待确认组", "Open review queue"),
    "打开数据检索": ("打开数据检索", "Open data search"),
    "打开论文证据": ("打开论文证据", "Open paper evidence"),
    "本地观察记录": ("本地观察记录", "Local observations"),
    "标准化 pair": ("标准化配对", "Normalized pairs"),
    "跨来源重叠组": ("跨来源重叠组", "Cross-source overlap groups"),
    "方向冲突组": ("方向冲突组", "Outcome conflict groups"),
    "推荐流程": ("推荐流程", "Recommended workflow"),
    "最近任务": ("最近任务", "Recent tasks"),
    "查看全部任务": ("查看全部任务", "View all tasks"),
    "工作台": ("工作台", "Dashboard"),
    "研究工作台": ("研究工作台", "Research workbench"),
    "暂无任务记录": ("暂无任务记录", "No task records"),
    "导入与待确认": ("导入与待确认", "Import and review"),
    "数据检索": ("数据检索", "Data search"),
    "▦  数据检索": ("▦  数据检索", "▦  Data search"),
    "筛选条件 ▾": ("筛选条件 ▾", "Filters ▾"),
    "筛选条件 ▴": ("筛选条件 ▴", "Filters ▴"),
    "列设置 ▾": ("列设置 ▾", "Columns ▾"),
    "导出 ▾": ("导出 ▾", "Export ▾"),
    "☆ 保存查询": ("☆ 保存查询", "☆ Save query"),
    "最近查询 ▾": ("最近查询 ▾", "Recent ▾"),
    "? 使用说明": ("? 使用说明", "? Help"),
    "清除": ("清除", "Clear"),
    "首页": ("首页", "First page"),
    "末页": ("末页", "Last page"),
    "智能助手控制台": ("对话", "Conversation"),
    "Agent 控制台": ("对话", "Conversation"),
    "配对审核": ("配对审核", "Pair review"),
    "Pair 审核": ("配对审核", "Pair review"),
    "论文审核": ("论文审核", "Paper review"),
    "Paper 审核": ("论文审核", "Paper review"),
    "真实性评分": ("真实性评分", "Authenticity scoring"),
    "冲突与重叠": ("冲突与重叠", "Conflicts and overlaps"),
    "发布与审计": ("发布与审计", "Publish and audit"),
    "任务队列": ("任务队列", "Task queue"),
    "恢复中断任务": ("恢复中断任务", "Recover interrupted task"),
    "待确认计划": ("待确认计划", "Plan awaiting approval"),
    "执行此计划": ("执行此计划", "Execute this plan"),
    "查看计划差异": ("查看计划差异", "View plan diff"),
    "恢复最近计划": ("恢复最近计划", "Restore recent plan"),
    "恢复计划": ("恢复计划", "Restore plan"),
    "暂停计划": ("暂停计划", "Pause plan"),
    "取消计划": ("取消计划", "Cancel plan"),
    "停止当前任务": ("停止当前任务", "Stop current task"),
    "停止任务并保留进度": ("停止任务并保留进度", "Stop and keep progress"),
    "打开计划": ("打开计划", "Open plan"),
    "清除计划": ("清除计划", "Clear plan"),
    "计划生成后会显示在这里。你可以在执行前修改步骤和审核要求。": ("计划生成后会显示在这里。你可以在执行前修改步骤和审核要求。", "The generated plan appears here. You can edit steps and review requirements before execution."),
    "正在执行已确认计划…": ("正在执行已确认计划…", "Executing the approved plan..."),
    "设置": ("设置", "Settings"),
    "语言": ("语言", "Language"),
    "界面语言": ("界面语言", "Interface language"),
    "保存语言": ("保存语言", "Save language"),
    "隐藏执行过程": ("隐藏执行过程", "Hide execution trace"),
    "查看执行过程": ("查看执行过程", "Show execution trace"),
    "可审计执行过程": ("可审计执行过程", "Auditable execution trace"),
    "执行进度与工作摘要": ("执行进度与工作摘要", "Execution progress and work summary"),
    "等待任务开始": ("等待任务开始", "Waiting for a task to start"),
    "当前步骤": ("当前步骤", "Current step"),
    "步骤": ("步骤", "Step"),
    "思考摘要": ("思考摘要", "Reasoning summary"),
    "已运行": ("已运行", "Worked for"),
    "本次运行": ("本次运行", "This run"),
    "个操作": ("个操作", "operations"),
    "个事件": ("个事件", "events"),
    "查看运行过程": ("查看运行过程", "View run details"),
    "记录": ("记录", "Event"),
    "工作流仍在运行，下一步完成后会继续更新这里。": ("工作流仍在运行，下一步完成后会继续更新这里。", "The workflow is still running; this panel will update when the next step completes."),
    "下一步：请确认或修改候选结果，再进入审核或任务队列。": ("下一步：请确认或修改候选结果，再进入审核或任务队列。", "Next: confirm or edit the candidate result, then continue to review or queue it."),
    "下一步：检查失败原因后，可以重试当前任务。": ("下一步：检查失败原因后，可以重试当前任务。", "Next: inspect the error and retry the current task."),
    "下一步：查看结果摘要，或打开数据检索页继续筛选和审核。": ("下一步：查看结果摘要，或打开数据检索页继续筛选和审核。", "Next: review the result summary, or open Data Search to filter and review records."),
    "这里显示模型可公开的工作摘要、工具进度和结果，不显示隐性思维链。": ("这里显示模型可公开的工作摘要、工具进度和结果，不显示隐性思维链。", "This shows public work summaries, tool progress, and results; hidden chain-of-thought is not shown."),
    "整理范围": ("整理范围", "Data scope"),
    "当前文献筛选结果": ("当前文献筛选结果", "Current filtered literature results"),
    "特定文献": ("特定文献", "Specific paper"),
    "TCR-pMHC 配对": ("TCR-pMHC 配对", "TCR-pMHC pair"),
    "本地数据查询结果": ("本地数据查询结果", "Local data query results"),
    "需要先确认整理范围": ("需要先确认整理范围", "Data scope needs confirmation"),
    "审核入口": ("审核入口", "Review destination"),
    "论文审核（文献、全文和字段提案）": ("论文审核（文献、全文和字段提案）", "Paper review (papers, full text, and field proposals)"),
    "导入与待确认（确认导入记录）": ("导入与待确认（确认导入记录）", "Import and pending review (confirm imported records)"),
    "发布与审计（候选观察和字段提案）": ("发布与审计（候选观察和字段提案）", "Publish and audit (candidate observations and proposals)"),
    "真实性评分（六维评分）": ("真实性评分（六维评分）", "Authenticity scoring (six dimensions)"),
    "冲突与重叠（冲突解释）": ("冲突与重叠（冲突解释）", "Conflicts and overlaps (conflict explanations)"),
    "配对审核（来源对照）": ("配对审核（来源对照）", "Pair review (source comparison)"),
    "Agent 控制台（任务确认）": ("Agent 控制台（任务确认）", "Agent console (task approval)"),
    "查看原始结果": ("查看原始结果", "Show raw result"),
    "收起原始结果": ("收起原始结果", "Hide raw result"),
    "查看详细数据": ("查看详细数据", "Show detailed data"),
    "退出结果快照": ("退出结果快照", "Exit result snapshot"),
    "Agent 查询结果": ("Agent 查询结果", "Agent query results"),
    "记录详情": ("记录详情", "Record details"),
    "当前为 Agent 结果快照：以下数据来自本次查询，不会重新访问网络或模型。": (
        "当前为 Agent 结果快照：以下数据来自本次查询，不会重新访问网络或模型。",
        "Agent result snapshot: these records came from the current query; no network or model request will be made.",
    ),
    "收起详细数据": ("收起详细数据", "Hide detailed data"),
    "论文工作流": ("论文工作流", "Paper workflow"),
    "确认并进入任务队列": ("确认并进入任务队列", "Approve and queue task"),
    "稍后处理": ("稍后处理", "Process later"),
    "打开任务队列": ("打开任务队列", "Open task queue"),
    "隐藏连接与任务设置": ("隐藏连接与任务设置", "Hide connection and task settings"),
    "显示连接与任务设置": ("显示连接与任务设置", "Show connection and task settings"),
    "语言已更新": ("语言已更新", "Language updated"),
    "中文界面": ("中文界面", "Chinese interface"),
    "英文界面": ("英文界面", "English interface"),
    "写入模式": ("写入模式", "Write mode"),
    "候选审核（推荐）": ("候选审核（推荐）", "Candidate review (recommended)"),
    "直接写入（保留审计）": ("直接写入（保留审计）", "Direct write (with audit)"),
    "高级任务": ("高级任务", "Advanced task"),
    "显示高级工作流": ("显示高级工作流", "Show advanced workflow"),
    "任务范围": ("任务范围", "Task scope"),
    "应用密钥": ("应用密钥", "Apply key"),
    "测试连接": ("测试连接", "Test connection"),
    "查看工具接口": ("查看工具接口", "View tool interfaces"),
    "加入任务队列": ("加入任务队列", "Add to queue"),
    "TCR-pMHC": ("TCR-pMHC", "TCR-pMHC"),
    "研究工作台": ("研究工作台", "Research workbench"),
    "评分与冲突": ("评分与冲突", "Scoring and conflicts"),
    "发布与运维": ("发布与运维", "Publishing and operations"),
    "通用 Agent": ("通用 Agent", "General Agent"),
    "执行模式": ("执行模式", "Execution mode"),
    "计划模式": ("计划模式", "Plan mode"),
    "思考强度": ("思考强度", "Reasoning effort"),
    "自动": ("自动", "Auto"),
    "无": ("无", "None"),
    "最低": ("最低", "Minimal"),
    "低": ("低", "Low"),
    "中": ("中", "Medium"),
    "高": ("高", "High"),
    "最高": ("最高", "XHigh"),
    "CodeBestie 中转": ("CodeBestie 中转", "CodeBestie gateway"),
    "OpenAI 官方": ("OpenAI 官方", "OpenAI official"),
    "DeepSeek 官方": ("DeepSeek 官方", "DeepSeek official"),
    "自定义兼容 API": ("自定义兼容 API", "Custom compatible API"),
    "自动（优先 Responses，失败后使用 Chat Completions）": ("自动（优先 Responses，失败后使用 Chat Completions）", "Auto (Responses first, then Chat Completions)"),
    "Responses API": ("Responses API", "Responses API"),
    "Chat Completions API": ("Chat Completions API", "Chat Completions API"),
    "完成": ("完成", "Completed"),
    "需审核": ("需审核", "Review required"),
    "进行中": ("进行中", "Running"),
    "失败": ("失败", "Failed"),
    "已取消": ("已取消", "Cancelled"),
    "记录": ("记录", "Recorded"),
    "暂无执行记录。": ("暂无执行记录。", "No execution records."),
    "数据库": ("数据库", "Database"),
    "文献": ("文献", "Literature"),
    "全部来源类型": ("全部来源类型", "All source types"),
    "全部状态": ("全部状态", "All statuses"),
    "全部确认状态": ("全部确认状态", "All review statuses"),
    "全部分类类型": ("全部分类类型", "All classification types"),
    "全部肿瘤抗原分类": ("全部肿瘤抗原分类", "All tumor antigen classes"),
    "未分类/待确认": ("未分类/待确认", "Unclassified / pending"),
    "刷新": ("刷新", "Refresh"),
    "清除筛选": ("清除筛选", "Clear filters"),
    "应用筛选": ("应用筛选", "Apply filters"),
    "搜索": ("搜索", "Search"),
    "继续检索下一批": ("继续检索下一批", "Search next batch"),
    "检索未抽取论文（跨数据库）": ("检索未抽取论文（跨数据库）", "Search unprocessed papers (all databases)"),
    "检索未抽取论文（PubMed）": ("检索未抽取论文（PubMed）", "Search unprocessed papers (PubMed)"),
    "检索未抽取相关文献": ("检索未抽取相关文献", "Search related unprocessed papers"),
    "继续检索下一批未抽取论文": ("继续检索下一批未抽取论文", "Search next batch of unprocessed papers"),
    "未抽取文献池 / 检索状态": ("未抽取文献池 / 检索状态", "Unprocessed literature pool / search status"),
    "最近检索记录": ("最近检索记录", "Recent search record"),
    "检索批次（仅用于继续分页）": ("检索批次（仅用于继续分页）", "Search batch (pagination only)"),
    "当前未抽取文献池（新检索结果会自动加入；点击一篇即可单篇抽取）": (
        "当前未抽取文献池（新检索结果会自动加入；点击一篇即可单篇抽取）",
        "Current unprocessed pool (new results are added automatically; click one paper for single extraction)",
    ),
    "当前全局未抽取文献池（新检索结果会自动加入；点击一篇即可单篇抽取）": (
        "当前全局未抽取文献池（新检索结果会自动加入；点击一篇即可单篇抽取）",
        "Global unprocessed literature pool (new results are added automatically; click one paper for single extraction)",
    ),
    "批量抽取/重试论文": ("批量抽取/重试论文", "Extract / retry papers"),
    "导出": ("导出", "Export"),
    "确认": ("确认", "Approve"),
    "拒绝": ("拒绝", "Reject"),
    "待确认": ("待确认", "Pending review"),
    "已确认": ("已确认", "Approved"),
    "已拒绝": ("已拒绝", "Rejected"),
    "需要修改": ("需要修改", "Needs revision"),
    "服务提供方": ("服务提供方", "Provider"),
    "接口地址": ("接口地址", "Base URL"),
    "接口密钥": ("接口密钥", "API key"),
    "记录编号": ("记录编号", "Record ID"),
    "来源类型": ("来源类型", "Source type"),
    "来源数据库": ("来源数据库", "Source database"),
    "真实性证据": ("真实性证据", "Authenticity evidence"),
    "肿瘤抗原分类": ("肿瘤抗原分类", "Tumor antigen class"),
    "肿瘤抗原证据": ("肿瘤抗原证据", "Tumor antigen evidence"),
    "原始文件": ("原始文件", "Raw file"),
    "字段": ("字段", "Field"),
    "候选值": ("候选值", "Candidate value"),
    "定位": ("定位", "Locator"),
    "状态": ("状态", "Status"),
    "抽取状态": ("抽取状态", "Extraction status"),
    "实体": ("实体", "Entity"),
    "时间": ("时间", "Time"),
    "类型": ("类型", "Type"),
    "操作者": ("操作者", "Actor"),
    "理由": ("理由", "Reason"),
    "错误": ("错误", "Error"),
    "更新时间": ("更新时间", "Updated"),
    "模型": ("模型", "Model"),
    "来源": ("来源", "Source"),
    "期刊": ("期刊", "Journal"),
    "默认只处理开放全文；主动开启后才会把摘要作为证据不明确的候选输入。": ("默认只处理开放全文；主动开启后才会把摘要作为证据不明确的候选输入。", "Only open full text is processed by default. Enable this to use abstracts as unclear-evidence candidates."),
    "结果": ("结果", "Outcome"),
    "引用": ("引用", "Reference"),
    "配对键": ("配对键", "Pair key"),
    "证据编号": ("证据编号", "Evidence ID"),
    "候选编号": ("候选编号", "Candidate ID"),
    "肽来源机器学习分类器": ("肽来源机器学习分类器", "Peptide origin classifier"),
    "训练/更新分类器": ("训练/更新分类器", "Train / update classifier"),
    "分类器建议": ("分类器建议", "Classifier suggestion"),
    "机器学习分类建议": ("机器学习分类建议", "Machine learning suggestion"),
    "训练使用 Agent 阅读阶段生成的信息和证据支持的弱标签；无标签记录参与自训练。指标表示对已有标签的一致性，不代表独立生物学准确率。模型建议不会改写主分类，也不会自动发布。": (
        "训练使用 Agent 阅读阶段生成的信息和证据支持的弱标签；无标签记录参与自训练。指标表示对已有标签的一致性，不代表独立生物学准确率。模型建议不会改写主分类，也不会自动发布。",
        "Training uses Agent-stage information and evidence-backed weak labels; unlabeled records participate in self-training. Metrics measure agreement with stored labels, not independent biological accuracy. Suggestions never change the primary class or publish data automatically.",
    ),
    "模型读取过的原文证据（仅供人工复核）": ("模型读取过的原文证据（仅供人工复核）", "Source evidence seen by the model (for human review)"),
    "组编号": ("组编号", "Group ID"),
    "任务编号": ("任务编号", "Task ID"),
    "运行编号": ("运行编号", "Run ID"),
    "版本": ("版本", "Version"),
    "行数": ("行数", "Rows"),
    "批次编号": ("批次编号", "Batch ID"),
    "审计记录": ("审计记录", "Audit log"),
    "论文待确认观察": ("论文待确认观察", "Paper observations for review"),
    "字段候选": ("字段候选", "Field proposals"),
    "评分候选": ("评分候选", "Score proposals"),
    "新记录先进入待确认组；人工确认后才可发布到正式观察表。原始文件只读保留，批次记录 SHA-256、来源、版本、行号和标准化字段。": ("新记录先进入待确认组；人工确认后才可发布到正式观察表。原始文件只读保留，批次记录 SHA-256、来源、版本、行号和标准化字段。", "New records enter the review queue first. Human approval is required before publishing. Raw files remain read-only with batch hash, source, version, row, and normalized fields."),
    "查看主 CSV、待确认导入记录和已发布正式观察。原始字段保持不变，搜索和分页按需读取。": ("查看主 CSV、待确认导入记录和已发布正式观察。原始字段保持不变，搜索和分页按需读取。", "Browse the master CSV, pending imports, and published observations. Raw fields are preserved; search and paging load data as needed."),
    "保留论文原文定位，逐条审核 TCR、肽、MHC 和实验字段候选。": ("保留论文原文定位，逐条审核 TCR、肽、MHC 和实验字段候选。", "Keep paper locators and review TCR, peptide, MHC, and experiment field candidates one by one."),
    "候选结果先审核，再由人工明确发布。所有正式修改都保留旧值、新值、证据和运行 ID。": ("候选结果先审核，再由人工明确发布。所有正式修改都保留旧值、新值、证据和运行 ID。", "Review candidates before publishing. Every formal change keeps the old value, new value, evidence, and run ID."),
    "并排比较同一标准化配对的来源记录。相同结果方向可补充真实性证据；不同结果方向仍作为冲突保留。": ("并排比较同一标准化配对的来源记录。相同结果方向可补充真实性证据；不同结果方向仍作为冲突保留。", "Compare source records for the same normalized pair. Matching outcomes can add evidence; different outcomes remain conflicts."),
    "队列任务可暂停、恢复、重试，并保留输入范围与失败原因。": ("队列任务可暂停、恢复、重试，并保留输入范围与失败原因。", "Queued tasks can be paused, resumed, and retried while retaining scope and failure reasons."),
    "任务可并行运行。选择任意任务查看详情，暂停按钮只作用于当前选中的任务；阶段、心跳和结果会持续保存。": (
        "任务可并行运行。选择任意任务查看详情，暂停按钮只作用于当前选中的任务；阶段、心跳和结果会持续保存。",
        "Tasks can run in parallel. Select any task to view details; pause applies only to the selected task, while stages, heartbeats, and results are saved continuously.",
    ),
    "选择你想完成的事情": ("选择你想完成的事情", "Choose what you want to do"),
    "开始一个任务": ("开始一个任务", "Start a task"),
    "导入与待确认": ("导入与待确认", "Import and review"),
    "数据检索": ("数据检索", "Data search"),
    "发布与审计": ("发布与审计", "Publish and audit"),
    "冲突与重叠": ("冲突与重叠", "Conflicts and overlaps"),
    "导入数据并确认字段映射": ("导入数据并确认字段映射", "Import data and confirm field mapping"),
    "来源数据库": ("来源数据库", "Source database"),
    "数据集": ("数据集", "Dataset"),
    "查询": ("查询", "Search"),
    "每页": ("每页", "Per page"),
    "标签匹配：": ("标签匹配：", "Tag matching:"),
    "全部满足": ("全部满足", "All selected tags"),
    "满足其一": ("满足其一", "Any selected tag"),
    "选择标签后点击应用：": ("选择标签后点击应用：", "Select tags, then apply:"),
    "真实性证据（可多选）": ("真实性证据（可多选）", "Authenticity evidence (multi-select)"),
    "肿瘤抗原证据（可多选）": ("肿瘤抗原证据（可多选）", "Tumor antigen evidence (multi-select)"),
    "第一页": ("第一页", "First page"),
    "上一页": ("上一页", "Previous page"),
    "下一页": ("下一页", "Next page"),
    "最后一页": ("最后一页", "Last page"),
    "打开配对审核": ("打开配对审核", "Open pair review"),
    "智能助手分析建议": ("智能助手分析建议", "Agent analysis"),
    "让智能助手提出评分": ("让智能助手提出评分", "Ask agent for a score"),
    "保存当前审核": ("保存当前审核", "Save current review"),
    "合并相同配对证据": ("合并相同配对证据", "Merge matching pair evidence"),
    "只合并同配对且结果一致的来源": ("只合并同配对且结果一致的来源", "Merge only matching pairs with the same outcome"),
}


def translated_text(value: str, language: str) -> str:
    """Translate an exact display string while preserving unknown text."""
    value = str(value or "")
    for source, (zh, en) in UI_TRANSLATIONS.items():
        if value in {source, zh, en}:
            return en if language == "en" else zh
    return value


CONFLICT_REGISTER = DATA_ROOT / "data" / "inventory" / "conflict_review_register_v2.csv"
OVERLAP_REGISTER = DATA_ROOT / "data" / "inventory" / "cross_source_overlap_register_v2.csv"
IMPORT_MAPPING_FIELDS = [
    ("source_record_id", "Record ID"),
    ("tcr_alpha_cdr3", "TCR alpha CDR3"),
    ("tcr_beta_cdr3", "TCR beta CDR3"),
    ("peptide", "Peptide"),
    ("mhc_allele", "MHC allele"),
    ("binding_outcome_as_reported", "Outcome"),
    ("source_reference", "Reference"),
    ("journal", "Journal"),
    ("source_type", "Source type"),
    ("source_database", "Source database"),
    ("evidence_tags", "Evidence tags"),
    ("antigen_class", "Tumor antigen class"),
    ("antigen_description", "Antigen description"),
    ("antigen_evidence_tags", "Tumor antigen evidence"),
]


def read_review_register(path, query="", limit=500):
    """Read a bounded slice of a review register without loading the full file."""
    rows = []
    needle = query.strip().lower()
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            if needle and not any(needle in str(value or "").lower() for value in row.values()):
                continue
            rows.append({key: str(value or "") for key, value in row.items()})
            if len(rows) >= limit:
                break
    return rows


class DashboardPage(QWidget):
    """Landing page for the research workflow, keeping implementation details out of view."""

    def __init__(self, window):
        super().__init__()
        self.window = window
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(14)

        title = QLabel("肿瘤抗原肽信息数据库")
        title.setObjectName("pageTitle")
        layout.addWidget(title)
        subtitle = QLabel("用自然语言描述任何任务，通用 Agent 会自动检索、分析、生成图表报告并核对证据。")
        subtitle.setObjectName("muted")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        task_box = QGroupBox("开始一个任务")
        task_layout = QVBoxLayout(task_box)
        task_layout.setContentsMargins(16, 14, 16, 16)
        self.prompt = QLineEdit()
        self.prompt.setMinimumHeight(38)
        self.prompt.setPlaceholderText("例如：查找这个肽在不同数据库中的 TCR、MHC 和结果差异")
        self.prompt.returnPressed.connect(self.start_task)
        task_layout.addWidget(self.prompt)
        task_actions = QHBoxLayout()
        task_actions.addWidget(button("开始处理", self.start_task))
        task_actions.addWidget(button("导入数据", lambda: self.window.open_route("import")))
        task_actions.addWidget(button("打开待确认组", self.window.open_pending_review))
        task_actions.addWidget(button("打开数据检索", lambda: self.window.open_route("data")))
        task_actions.addWidget(button("打开论文证据", lambda: self.window.open_route("paper")))
        task_actions.addStretch()
        task_layout.addLayout(task_actions)
        layout.addWidget(task_box)

        metrics = QGridLayout()
        metrics.setHorizontalSpacing(12)
        metrics.setVerticalSpacing(12)
        metric_values = [
            ("845,897", "本地观察记录"),
            ("790,769", "标准化配对"),
            ("23,362", "跨来源重叠组"),
            ("9", "方向冲突组"),
        ]
        # Keep two cards per row so the dashboard remains readable on high-DPI
        # displays and during a fullscreen transition. Four cards in one row
        # make the page minimum width grow beyond the available viewport.
        for index, (value, label) in enumerate(metric_values):
            card = QGroupBox(label)
            card.setObjectName("metricCard")
            card_layout = QVBoxLayout(card)
            value_label = QLabel(value)
            value_label.setObjectName("metricValue")
            card_layout.addWidget(value_label)
            metrics.addWidget(card, index // 2, index % 2)
        metrics.setColumnStretch(0, 1)
        metrics.setColumnStretch(1, 1)
        layout.addLayout(metrics)

        lower = QVBoxLayout()
        lower.setSpacing(12)
        workflow = QGroupBox("推荐流程")
        workflow_layout = QVBoxLayout(workflow)
        for text in (
            "1. 导入原始 CSV/TSV 并确认字段映射",
            "2. 检索 TCR、肽、MHC 的跨来源记录",
            "3. 打开论文证据并核对原文定位",
            "4. 处理冲突、形成六维真实性评分",
            "5. 在发布与审计页确认正式版本",
        ):
            label = QLabel(text)
            label.setObjectName("muted")
            workflow_layout.addWidget(label)
        lower.addWidget(workflow)

        recent = QGroupBox("最近任务")
        recent_layout = QVBoxLayout(recent)
        tasks = list_tasks(5)
        if tasks:
            for task in tasks:
                label = QLabel(f"{task.get('status', '')} · {task.get('task_type', '')}")
                label.setToolTip(str(task.get("task_id", "")))
                recent_layout.addWidget(label)
        else:
            empty = QLabel("暂无任务记录")
            empty.setObjectName("muted")
            recent_layout.addWidget(empty)
            recent_layout.addWidget(button("查看全部任务", lambda: self.window.open_route("tasks")))
        lower.addWidget(recent)
        layout.addLayout(lower)
        layout.addStretch()

    def start_task(self):
        text = self.prompt.text().strip()
        if not text:
            self.prompt.setFocus()
            return
        self.window.open_agent_task(text)


class ChatComposer(QPlainTextEdit):
    """Mainstream-style composer: Enter to send, Shift+Enter for a newline.

    Also accepts files dragged from Explorer and grows with content up to a
    readable cap, matching how modern chat clients size the input box.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.attachment_callback = None
        self.submit_callback = None
        self._min_height = 52
        self._max_height = 190
        self.setFixedHeight(self._min_height)
        self.textChanged.connect(self._auto_resize)

    def _auto_resize(self):
        doc_height = int(self.document().size().height()) + 16
        target = max(self._min_height, min(self._max_height, doc_height))
        if self.height() != target:
            self.setFixedHeight(target)

    def keyPressEvent(self, event):
        key = event.key()
        modifiers = event.modifiers()
        if key in (Qt.Key_Return, Qt.Key_Enter):
            if modifiers & Qt.ShiftModifier:
                # Shift+Enter inserts a normal newline.
                super().keyPressEvent(event)
                return
            if callable(self.submit_callback):
                event.accept()
                self.submit_callback()
                return
        super().keyPressEvent(event)

    def dragEnterEvent(self, event):
        if event.mimeData() and event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if event.mimeData() and event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event):
        if not event.mimeData() or not event.mimeData().hasUrls():
            super().dropEvent(event)
            return
        paths = []
        for url in event.mimeData().urls():
            local = str(url.toLocalFile() or "")
            if local and os.path.isfile(local):
                paths.append(local)
        if paths and callable(self.attachment_callback):
            self.attachment_callback(paths)
        event.acceptProposedAction()


class AgentPage(QWidget):
    _NON_CONVERSATION_STATUS_MESSAGES = {
        "接口密钥已应用到当前运行会话，不会写入数据库。",
        "当前会话已存在接口密钥，未覆盖。",
        "未提供接口密钥。",
    }

    def __init__(self, window):
        super().__init__()
        self.window = window
        self.settings = QSettings("TCR-pMHC", "Workbench")
        self._saved_api_key = _load_saved_api_key(self.settings)
        self.conversation_history = []
        self.session_context = {}
        self.conversation_id = ""
        self.active_run_conversation_id = ""
        self.active_assistant_message_id = ""
        self.last_message_id = ""
        self.active_run_id = ""
        self.active_trace = []
        self._recoverable_run_id = ""
        self._recoverable_message_id = ""
        self._recoverable_status = ""
        self._recoverable_context = {}
        self.active_run_started_at = 0.0
        self.active_run_elapsed_seconds = 0
        self.active_operation_count = 0
        self.active_event_count = 0
        self.run_clock_finished = False
        self.run_timer = QTimer(self)
        self.run_timer.setInterval(1000)
        self.run_timer.timeout.connect(self.update_run_summary)
        self.last_result_details = None
        self._result_cache = {}
        self._loading_conversation = False
        self._assistant_status = "completed"
        self.attachments: list[dict[str, str]] = []
        self._queued_requests: list[dict[str, Any]] = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Mainstream chat header: conversation title on the left, model picker
        # and an overflow (...) menu on the right. No big page title / blurb.
        self.header_bar = QFrame()
        self.header_bar.setObjectName("chatHeader")
        header_layout = QHBoxLayout(self.header_bar)
        header_layout.setContentsMargins(22, 12, 18, 12)
        header_layout.setSpacing(8)
        self.header_left = QHBoxLayout()
        self.header_left.setSpacing(6)
        self.header_right = QHBoxLayout()
        self.header_right.setSpacing(8)
        header_layout.addLayout(self.header_left)
        header_layout.addStretch(1)
        header_layout.addLayout(self.header_right)
        layout.addWidget(self.header_bar)

        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        self.task = QComboBox()
        # Only one conversational entry remains: the General Agent.  The old
        # "自然语言任务" controlled route and the fixed advanced workflows are
        # no longer user-selectable; their capabilities live in the tool set.
        self.task.addItem("通用 Agent", "general_agent")
        self.task.setProperty("translate_items", True)
        self.task_label = QLabel("任务")
        self.task_label.hide()
        self.task.hide()
        self.execution_mode = QComboBox()
        self.execution_mode.addItem("执行模式", "execute")
        self.execution_mode.addItem("计划模式", "plan")
        self.execution_mode.setProperty("translate_items", True)
        saved_execution_mode = str(self.settings.value("agent/execution_mode", "execute"))
        mode_index = self.execution_mode.findData(saved_execution_mode)
        if mode_index < 0:
            mode_index = self.execution_mode.findText(saved_execution_mode)
        if mode_index >= 0:
            self.execution_mode.setCurrentIndex(mode_index)
        self.execution_mode.setToolTip("计划模式只生成步骤和审核要求，不执行检索、抽取或写入。")
        self.advanced_tasks = QCheckBox("显示任务选项")
        self.advanced_tasks.setToolTip("所有对话统一由通用 Agent 处理；这里仅显示当前任务类型。")
        self.advanced_tasks.toggled.connect(self.toggle_advanced_tasks)
        self.mode = QComboBox()
        self.mode.addItem("候选审核（推荐）", "candidate")
        self.mode.addItem("直接写入（保留审计）", "direct_write")
        self.mode.setProperty("translate_items", True)
        self.mode.setToolTip("候选审核只生成待确认结果；直接写入会将有证据的候选写入正式表并记录审计。")
        self.provider = QComboBox()
        for label, key in (
            ("CodeBestie 中转", "codebestie"),
            ("OpenAI 官方", "openai"),
            ("DeepSeek 官方", "deepseek"),
            ("自定义兼容 API", "custom_compatible"),
        ):
            self.provider.addItem(label, key)
        self.provider.setProperty("translate_items", True)
        saved_provider = str(self.settings.value("agent/provider", "codebestie"))
        provider_index = self.provider.findData(saved_provider)
        if provider_index < 0:
            provider_index = self.provider.findText(saved_provider)
        if provider_index >= 0:
            self.provider.setCurrentIndex(provider_index)
        self.provider.setToolTip("选择服务类型；兼容服务的具体地址在接口地址中填写。")
        self.model = QComboBox()
        self.model.setEditable(True)
        self.model.addItem("自动路由")
        self.model.addItems([
            "gpt-5.6-sol", "gpt-5.6-luna", "gpt-5.6-terra", "gpt-5.6",
            "gpt-6-luna", "gpt-6-sol", "gpt-5.5", "gpt-5-mini", "gpt-4.1-mini", "gpt-4o-mini",
            "deepseek-chat", "deepseek-reasoner",
        ])
        saved_model = str(self.settings.value("agent/model", "") or "").strip()
        # Migrate the old generic default so an existing CodeBestie setup does
        # not keep sending requests to gpt-5-mini, which is usually absent from
        # the user's selected gateway channel.
        if not saved_model or (saved_provider == "codebestie" and saved_model == "gpt-5-mini"):
            saved_model = default_model_for_provider(saved_provider)
        self.model.setCurrentText(saved_model)
        self.model.setToolTip("可选择预设模型，也可以直接输入服务支持的模型 ID。")
        self.reasoning_effort = QComboBox()
        for label, value in (
            ("自动", "auto"), ("无", "none"), ("最低", "minimal"),
            ("低", "low"), ("中", "medium"), ("高", "high"), ("最高", "xhigh"),
            ("最大", "max"),
        ):
            self.reasoning_effort.addItem(label, value)
        saved_effort = str(self.settings.value(
            "agent/reasoning_effort", os.getenv("OPENAI_REASONING_EFFORT", "auto")
        ) or "auto")
        try:
            saved_effort = normalize_reasoning_effort(saved_effort)
        except ValueError:
            saved_effort = "auto"
        effort_index = self.reasoning_effort.findData(saved_effort)
        self.reasoning_effort.setCurrentIndex(effort_index if effort_index >= 0 else 0)
        self.reasoning_effort.setProperty("translate_items", True)
        self.reasoning_effort.setToolTip("对支持推理的模型设置思考强度；自动模式由服务商决定，不支持时会自动降级。")
        self.protocol = QComboBox()
        self.protocol.addItem("自动（优先 Responses，失败后使用 Chat Completions）", "auto")
        self.protocol.addItem("Responses API", "responses")
        self.protocol.addItem("Chat Completions API", "chat_completions")
        self.protocol.setProperty("translate_items", True)
        saved_protocol = str(self.settings.value("agent/protocol", os.getenv("OPENAI_PROTOCOL", "auto")))
        protocol_index = self.protocol.findData(saved_protocol)
        self.protocol.setCurrentIndex(protocol_index if protocol_index >= 0 else 0)
        self.protocol.setToolTip("中转服务只支持聊天接口时选择 Chat Completions；不确定时使用自动。")
        self.base_url = QLineEdit(str(self.settings.value("agent/base_url", os.getenv("OPENAI_BASE_URL", "https://codebestie.org"))))
        self.base_url.setPlaceholderText("例如：https://codebestie.org 或 https://api.example.com/v1")
        self.api_key = QLineEdit()
        self.api_key.setEchoMode(QLineEdit.Password)
        self.api_key.setPlaceholderText(
            "已加载本机保存密钥；输入新密钥可替换" if self._saved_api_key
            else "留空则使用系统 OPENAI_API_KEY；输入后点击应用密钥可保存"
        )
        self.apply_key_button = button("应用密钥", self.apply_credentials)
        self.load_env_button = button("从环境变量载入", self.load_environment_settings)
        self.load_env_button.setToolTip(
            "读取 CCSwitch 或其他兼容网关写入的 OPENAI_API_KEY、OPENAI_BASE_URL、OPENAI_MODEL 和 OPENAI_PROTOCOL；"
            "密钥只载入当前进程，不会自动保存。"
        )
        key_row = QHBoxLayout()
        key_row.addWidget(self.api_key, 1)
        key_row.addWidget(self.apply_key_button)
        key_row.addWidget(self.load_env_button)
        self.provider.currentTextChanged.connect(self.provider_changed)
        self.provider.currentTextChanged.connect(self.save_preferences)
        self.provider.currentTextChanged.connect(self.update_chat_status)
        self.model.currentTextChanged.connect(self.save_preferences)
        self.model.currentTextChanged.connect(self.update_chat_status)
        self.reasoning_effort.currentIndexChanged.connect(self.save_preferences)
        self.reasoning_effort.currentIndexChanged.connect(self.update_chat_status)
        self.execution_mode.currentIndexChanged.connect(self.save_preferences)
        self.protocol.currentIndexChanged.connect(self.save_preferences)
        self.base_url.textChanged.connect(self.save_preferences)
        self.scope = ChatComposer()
        self.scope.attachment_callback = self.add_attachments
        self.scope.setPlaceholderText("输入问题或任务，可直接把文件拖到这里（xlsx/docx/csv/txt/pdf）")
        self.scope.setFixedHeight(76)
        self.scope.setObjectName("chatComposer")
        self.scope.setTabChangesFocus(True)
        self.task.currentTextChanged.connect(self.task_changed)
        form.addRow(self.task_label, self.task)
        form.addRow("写入模式", self.mode)
        form.addRow("服务提供方", self.provider)
        form.addRow("模型", self.model)
        form.addRow("思考强度", self.reasoning_effort)
        protocol_row = QHBoxLayout()
        protocol_row.addWidget(self.protocol, 1)
        self.models_button = button("读取可用模型", self.load_models)
        protocol_row.addWidget(self.models_button)
        form.addRow("接口协议", protocol_row)
        form.addRow("接口地址", self.base_url)
        form.addRow("接口密钥", key_row)

        # ---- Header: conversation title (click to rename) + status + model + menu ----
        self.session_title = QLabel("新对话")
        self.session_title.setObjectName("chatSessionTitle")
        self.session_title.setCursor(Qt.PointingHandCursor)
        self.session_title.setToolTip("双击重命名会话")
        self.session_title.installEventFilter(self)
        self.header_left.addWidget(self.session_title)
        self.chat_status = QLabel("就绪")
        self.chat_status.setObjectName("chatStatus")
        self.header_left.addWidget(self.chat_status)

        # Model picker in the header (mainstream convention). Selecting a value
        # mirrors the advanced-settings combo so all existing call sites keep
        # reading a single source of truth (self.model).
        self.model_button = QToolButton()
        self.model_button.setObjectName("modelPicker")
        self.model_button.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.model_button.setPopupMode(QToolButton.InstantPopup)
        self.model_button.setCursor(Qt.PointingHandCursor)
        self.model_menu = QMenu(self.model_button)
        self.model_button.setMenu(self.model_menu)
        self._refresh_model_button()
        self.model.currentTextChanged.connect(lambda _t: self._refresh_model_button())
        self.header_right.addWidget(self.model_button)

        # Overflow menu (...): secondary actions that a mainstream client keeps
        # out of the main surface.
        self.menu_button = QToolButton()
        self.menu_button.setObjectName("overflowMenu")
        self.menu_button.setText("⋯")
        self.menu_button.setToolTip("更多操作")
        self.menu_button.setPopupMode(QToolButton.InstantPopup)
        self.menu_button.setCursor(Qt.PointingHandCursor)
        self.overflow_menu = QMenu(self.menu_button)
        self.overflow_menu.addAction("新建会话", self.new_conversation)
        self.overflow_menu.addAction("重命名会话", self.rename_conversation)
        self.overflow_menu.addSeparator()
        self.overflow_menu.addAction("清空对话", self.clear_chat)
        self.overflow_menu.addAction("连接与任务设置", self.toggle_settings)
        self.overflow_menu.addAction("查看工具接口", self.show_tools)
        self.overflow_menu.addSeparator()
        self.overflow_menu.addAction("加入任务队列", self.enqueue)
        self.overflow_menu.addAction("测试连接", self.test_connection)
        self.menu_button.setMenu(self.overflow_menu)
        self.header_right.addWidget(self.menu_button)

        # Legacy controls stay parented but hidden, so existing callbacks and
        # translation passes remain safe without cluttering the chat surface.
        self.run_summary_button = QToolButton()
        self.run_summary_button.setObjectName("runSummaryButton")
        self.run_summary_button.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.run_summary_button.setAutoRaise(True)
        self.run_summary_button.setToolTip("查看运行过程")
        self.run_summary_button.clicked.connect(self.open_trace_from_summary)
        self.run_summary_button.setMinimumWidth(170)
        self.run_summary_button.setMaximumWidth(360)
        self.run_summary_button.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.run_summary_button.setVisible(False)
        self.resume_agent_button = button("恢复任务", self.resume_agent_task)
        self.resume_agent_button.setObjectName("secondaryButton")
        self.resume_agent_button.setEnabled(False)
        self.resume_agent_button.setVisible(False)
        self.clear_button = button("清空对话", self.clear_chat)
        self.clear_button.setObjectName("secondaryButton")
        self.clear_button.setVisible(False)
        self.restore_plan_button = button("恢复计划", self.restore_latest_plan)
        self.restore_plan_button.setObjectName("secondaryButton")
        self.restore_plan_button.setVisible(False)
        self._legacy_toolbar_host = QWidget()
        legacy_tb = QHBoxLayout(self._legacy_toolbar_host)
        legacy_tb.setContentsMargins(0, 0, 0, 0)
        for legacy in (self.run_summary_button, self.resume_agent_button,
                       self.clear_button, self.restore_plan_button):
            legacy_tb.addWidget(legacy)
        self._legacy_toolbar_host.setVisible(False)
        layout.addWidget(self._legacy_toolbar_host)

        # ---- Conversation surface: full-width, single transcript ----
        # The old in-page conversation list duplicated the global sidebar list;
        # it is retained as a hidden object for compatibility but no longer
        # takes space, matching mainstream single-surface chat clients.
        self.conversation_splitter = QSplitter(Qt.Horizontal)
        self.conversation_splitter.setObjectName("conversationSplitter")
        conversation_panel = QWidget()
        conversation_layout = QVBoxLayout(conversation_panel)
        conversation_layout.setContentsMargins(0, 0, 0, 0)
        conversation_header = QHBoxLayout()
        conversation_header.addWidget(QLabel("对话"))
        self.new_conversation_button = button("新建", self.new_conversation)
        self.new_conversation_button.setObjectName("secondaryButton")
        conversation_header.addWidget(self.new_conversation_button)
        conversation_layout.addLayout(conversation_header)
        self.conversation_list = QListWidget()
        self.conversation_list.setMinimumWidth(205)
        self.conversation_list.setMaximumWidth(270)
        self.conversation_list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.conversation_list.currentItemChanged.connect(self.select_conversation)
        conversation_layout.addWidget(self.conversation_list, 1)
        conversation_panel.setVisible(False)
        self.conversation_splitter.addWidget(conversation_panel)
        self.output = ChatTranscript()
        self.output.setObjectName("chatTranscript")
        self.output.setMinimumHeight(320)
        self.output.message_added_callback = self._on_message_added
        self.output.link_clicked.connect(self.handle_chat_link)
        self.conversation_splitter.addWidget(self.output)
        self.conversation_splitter.setStretchFactor(0, 0)
        self.conversation_splitter.setStretchFactor(1, 1)
        self.conversation_splitter.setSizes([0, 1000])
        self.conversation_splitter.setHandleWidth(0)
        layout.addWidget(self.conversation_splitter, 1)

        self.pending_plan = None
        self.plan_panel = QFrame()
        self.plan_panel.setObjectName("planReviewPanel")
        plan_layout = QVBoxLayout(self.plan_panel)
        plan_layout.setContentsMargins(10, 8, 10, 8)
        self.plan_title = QLabel("待确认计划")
        plan_layout.addWidget(self.plan_title)
        self.plan_editor = QPlainTextEdit()
        self.plan_editor.setPlaceholderText("计划生成后会显示在这里。你可以在执行前修改步骤和审核要求。")
        self.plan_editor.setMinimumHeight(120)
        self.plan_editor.setMaximumHeight(240)
        plan_layout.addWidget(self.plan_editor)
        plan_actions = QGridLayout()
        plan_actions.setHorizontalSpacing(8)
        plan_actions.setVerticalSpacing(6)
        self.execute_plan_button = button("执行此计划", self.execute_approved_plan)
        self.execute_plan_button.setObjectName("primaryButton")
        plan_actions.addWidget(self.execute_plan_button, 0, 0)
        self.pause_plan_button = button("暂停计划", self.pause_current_plan)
        self.pause_plan_button.setObjectName("secondaryButton")
        self.pause_plan_button.setEnabled(False)
        plan_actions.addWidget(self.pause_plan_button, 0, 1)
        self.resume_plan_button = button("恢复计划", self.resume_current_plan)
        self.resume_plan_button.setObjectName("secondaryButton")
        self.resume_plan_button.setEnabled(False)
        plan_actions.addWidget(self.resume_plan_button, 0, 2)
        self.cancel_plan_button = button("取消计划", self.cancel_current_plan)
        self.cancel_plan_button.setObjectName("secondaryButton")
        self.cancel_plan_button.setEnabled(False)
        plan_actions.addWidget(self.cancel_plan_button, 0, 3)
        self.plan_diff_button = button("查看计划差异", self.show_plan_diff)
        plan_actions.addWidget(self.plan_diff_button, 1, 0)
        plan_actions.addWidget(button("清除计划", self.clear_pending_plan), 1, 1)
        plan_actions.setColumnStretch(4, 1)
        plan_layout.addLayout(plan_actions)
        self.plan_panel.setVisible(False)
        layout.addWidget(self.plan_panel)

        self.trace_toggle = button("查看执行过程", self.toggle_trace)
        self.trace_toggle.setObjectName("secondaryButton")
        self.trace_toggle.setCheckable(True)
        self.trace_toggle.setChecked(False)
        layout.addWidget(self.trace_toggle)
        self.trace_panel = QFrame()
        self.trace_panel.setObjectName("executionTracePanel")
        trace_layout = QVBoxLayout(self.trace_panel)
        trace_layout.setContentsMargins(10, 8, 10, 8)
        self.trace_title = QLabel("执行进度与工作摘要")
        self.trace_title.setObjectName("sectionTitle")
        trace_layout.addWidget(self.trace_title)
        self.trace_current = QLabel("等待任务开始")
        self.trace_current.setObjectName("traceCurrent")
        self.trace_current.setWordWrap(True)
        trace_layout.addWidget(self.trace_current)
        self.trace_next = QLabel()
        self.trace_next.setObjectName("traceNext")
        self.trace_next.setWordWrap(True)
        trace_layout.addWidget(self.trace_next)
        self.trace_view = QTextBrowser()
        self.trace_view.setOpenExternalLinks(False)
        self.trace_view.setMinimumHeight(120)
        self.trace_view.setMaximumHeight(250)
        trace_layout.addWidget(self.trace_view)
        self.trace_details_toggle = button("查看原始结果", self.toggle_trace_details)
        self.trace_details_toggle.setObjectName("secondaryButton")
        self.trace_details_toggle.setCheckable(True)
        self.trace_details_toggle.setChecked(False)
        self.trace_details_toggle.setEnabled(False)
        trace_layout.addWidget(self.trace_details_toggle)
        self.trace_details_view = QPlainTextEdit()
        self.trace_details_view.setReadOnly(True)
        self.trace_details_view.setMaximumHeight(280)
        self.trace_details_view.setPlaceholderText("原始任务结果、证据 ID 和运行字段")
        self.trace_details_view.setVisible(False)
        trace_layout.addWidget(self.trace_details_view)
        self.trace_panel.setVisible(False)
        layout.addWidget(self.trace_panel)

        self.pipeline_panel = QFrame()
        self.pipeline_panel.setObjectName("agentPipelinePanel")
        pipeline_layout = QVBoxLayout(self.pipeline_panel)
        pipeline_layout.setContentsMargins(10, 8, 10, 8)
        self.pipeline_title = QLabel("论文工作流")
        self.pipeline_title.setObjectName("sectionTitle")
        pipeline_layout.addWidget(self.pipeline_title)
        self.pipeline_summary = QLabel()
        self.pipeline_summary.setWordWrap(True)
        self.pipeline_summary.setObjectName("muted")
        pipeline_layout.addWidget(self.pipeline_summary)
        pipeline_actions = QHBoxLayout()
        self.pipeline_approve_button = button("确认并进入任务队列", self.approve_pipeline_task)
        self.pipeline_approve_button.setObjectName("primaryButton")
        pipeline_actions.addWidget(self.pipeline_approve_button)
        pipeline_actions.addWidget(button("稍后处理", self.defer_pipeline_task))
        pipeline_actions.addWidget(button("打开任务队列", lambda: self.window.open_route("tasks")))
        pipeline_actions.addStretch()
        pipeline_layout.addLayout(pipeline_actions)
        self.pipeline_panel.setVisible(False)
        layout.addWidget(self.pipeline_panel)

        # ---- Unified composer card (mainstream chat input) ----
        self.composer_card = QFrame()
        self.composer_card.setObjectName("composerCard")
        card_layout = QVBoxLayout(self.composer_card)
        card_layout.setContentsMargins(12, 8, 10, 8)
        card_layout.setSpacing(2)

        self.scope.submit_callback = self.run
        self.scope.setFixedHeight(52)
        self.scope.setPlaceholderText("给 Agent 发送任务或提问，可把文件拖进来…")
        self.scope.setFrameShape(QFrame.NoFrame)
        card_layout.addWidget(self.scope)

        composer_actions = QHBoxLayout()
        composer_actions.setContentsMargins(0, 0, 0, 0)
        composer_actions.setSpacing(6)
        self.attach_button = QToolButton()
        self.attach_button.setObjectName("composerAttach")
        self.attach_button.setText("＋")
        self.attach_button.setToolTip("添加附件（xlsx/docx/csv/txt/pdf）")
        self.attach_button.setCursor(Qt.PointingHandCursor)
        self.attach_button.clicked.connect(self.choose_attachments)
        composer_actions.addWidget(self.attach_button)
        self.attachment_label = QLabel("")
        self.attachment_label.setObjectName("composerAttachLabel")
        composer_actions.addWidget(self.attachment_label)
        self.clear_attach_button = QToolButton()
        self.clear_attach_button.setObjectName("composerAttach")
        self.clear_attach_button.setText("×")
        self.clear_attach_button.setToolTip("清除附件")
        self.clear_attach_button.setCursor(Qt.PointingHandCursor)
        self.clear_attach_button.clicked.connect(self.clear_attachments)
        self.clear_attach_button.setVisible(False)
        composer_actions.addWidget(self.clear_attach_button)
        composer_actions.addStretch(1)
        self.composer_hint = QLabel("Enter 发送 · Shift+Enter 换行")
        self.composer_hint.setObjectName("composerHint")
        composer_actions.addWidget(self.composer_hint)

        # Send / Stop occupy the same slot: while a task runs the primary
        # action becomes a square stop button, like mainstream chat clients.
        self.send_button = QToolButton()
        self.send_button.setObjectName("composerSend")
        self.send_button.setText("↑")
        self.send_button.setToolTip("发送（Enter）")
        self.send_button.setCursor(Qt.PointingHandCursor)
        self.send_button.clicked.connect(self.run)
        composer_actions.addWidget(self.send_button)
        self.stop_button = QToolButton()
        self.stop_button.setObjectName("composerStop")
        self.stop_button.setText("■")
        self.stop_button.setToolTip("停止生成（Esc）")
        self.stop_button.setCursor(Qt.PointingHandCursor)
        self.stop_button.clicked.connect(self.stop_active_task)
        self.stop_button.setVisible(False)
        composer_actions.addWidget(self.stop_button)
        card_layout.addLayout(composer_actions)

        composer_wrap = QHBoxLayout()
        composer_wrap.setContentsMargins(20, 4, 20, 0)
        composer_wrap.addStretch(1)
        composer_wrap.addWidget(self.composer_card, 1)
        composer_wrap.addStretch(1)
        layout.addLayout(composer_wrap)

        self.disclaimer = QLabel("内容由 AI 生成，重要结论请核对原始文献与数据。")
        self.disclaimer.setObjectName("composerDisclaimer")
        self.disclaimer.setAlignment(Qt.AlignHCenter)
        layout.addWidget(self.disclaimer)

        # Advanced connection/task settings stay available from the (...) menu
        # but are never part of the default chat surface.
        self.settings_toggle = button("显示连接与任务设置", self.toggle_settings)
        self.settings_toggle.setObjectName("secondaryButton")
        self.settings_toggle.setVisible(False)
        layout.addWidget(self.settings_toggle)
        self.settings_panel = QWidget()
        settings_layout = QVBoxLayout(self.settings_panel)
        settings_layout.setContentsMargins(20, 0, 20, 0)
        settings_layout.addWidget(self.advanced_tasks)
        settings_layout.addLayout(form)
        row = QGridLayout()
        row.setHorizontalSpacing(8)
        row.addWidget(button("加入任务队列", self.enqueue), 0, 0)
        self.test_connection_button = button("测试连接", self.test_connection)
        row.addWidget(self.test_connection_button, 0, 1)
        row.addWidget(button("查看工具接口", self.show_tools), 0, 2)
        row.setColumnStretch(3, 1)
        settings_layout.addLayout(row)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.hide()
        settings_layout.addWidget(self.progress)
        self.settings_panel.setVisible(False)
        layout.addWidget(self.settings_panel)
        self.update_chat_status()
        self.refresh_conversation_list()
        if not self.conversation_history:
            self.output.add_message("assistant", "你好，我可以帮你检索和整理 TCR-pMHC 数据，也可以回答普通问题。\n请直接输入你的问题或任务。")

    def refresh_conversation_list(self, select_id: str | None = None):
        """Reload durable conversations without triggering a network call."""
        rows = list_agent_conversations(100)
        if not rows:
            created = create_agent_conversation("新对话")
            rows = [created]
        target = str(select_id or self.conversation_id or rows[0].get("conversation_id", ""))
        blocker = QSignalBlocker(self.conversation_list)
        self.conversation_list.clear()
        selected = None
        for row in rows:
            status = str(row.get("status") or "active")
            suffix = {"running": " · 进行中", "failed": " · 失败", "completed": " · 已完成"}.get(status, "")
            item = QListWidgetItem(f"{row.get('title') or '新对话'}{suffix}")
            item.setData(Qt.UserRole, str(row.get("conversation_id", "")))
            item.setToolTip(f"最近更新：{row.get('updated_at', '')}")
            self.conversation_list.addItem(item)
            if str(row.get("conversation_id", "")) == target:
                selected = item
        del blocker
        if selected is None and self.conversation_list.count():
            selected = self.conversation_list.item(0)
        if selected is not None:
            self.conversation_list.setCurrentItem(selected)
            self.load_conversation(str(selected.data(Qt.UserRole) or ""))

    def new_conversation(self):
        if self.active_assistant_message_id:
            QMessageBox.information(self, "任务进行中", "当前任务完成前不能切换对话。")
            return
        row = create_agent_conversation("新对话")
        self.refresh_conversation_list(row.get("conversation_id", ""))
        self.output.add_message("assistant", "你好，我可以帮你检索和整理 TCR-pMHC 数据，也可以回答普通问题。\n请直接输入你的问题或任务。")

    def select_conversation(self, current, _previous=None):
        if current is None or self.active_assistant_message_id:
            return
        self.load_conversation(str(current.data(Qt.UserRole) or ""))

    def load_conversation(self, conversation_id: str):
        row = get_agent_conversation(conversation_id, include_messages=True)
        if not row:
            return
        self._loading_conversation = True
        try:
            self.run_timer.stop()
            self.active_run_started_at = 0.0
            self.active_run_elapsed_seconds = 0
            self.active_operation_count = 0
            self.active_event_count = 0
            self.run_clock_finished = False
            self.run_summary_button.setVisible(False)
            self.conversation_id = str(row.get("conversation_id", ""))
            self.session_context = row.get("session_context") if isinstance(row.get("session_context"), dict) else {}
            self.conversation_history = []
            self.output.clear()
            self.active_trace = []
            self.last_result_details = None
            self._result_cache = {}
            self._recoverable_run_id = ""
            self._recoverable_message_id = ""
            self._recoverable_status = ""
            self._recoverable_context = {}
            self.resume_agent_button.setEnabled(False)
            live_message = None
            recoverable_message = None
            messages = row.get("messages") if isinstance(row.get("messages"), list) else []
            for message in messages:
                role = str(message.get("role") or "assistant")
                content = str(message.get("content") or "")
                # Older builds persisted connection-panel status text as
                # assistant turns because ChatTranscript.setPlainText() was
                # treated as a message append. Keep those rows in SQLite for
                # audit compatibility, but do not display or reuse them as
                # conversation context.
                if role == "assistant" and content.strip() in self._NON_CONVERSATION_STATUS_MESSAGES:
                    continue
                trace = message.get("execution_trace")
                if isinstance(trace, list) and trace:
                    self.active_trace = trace
                metadata = message.get("metadata") if isinstance(message.get("metadata"), dict) else {}
                message_status = str(message.get("status") or "completed").strip().lower()
                stored_result = metadata.get("result") if isinstance(metadata.get("result"), dict) else None
                result_status = str((stored_result or {}).get("status") or "").strip().lower()
                if role == "assistant" and (
                    bool(metadata.get("live"))
                    or message_status in {"running", "paused", "cancelled", "failed", "awaiting_approval"}
                ) and stored_result is None:
                    # The live assistant item is rendered by ChatTranscript's
                    # fixed execution row. Keep its durable message ID so a
                    # resumed turn can update the same item in SQLite.
                    live_message = dict(message)
                    continue
                if role == "assistant" and (
                    result_status in {"paused", "cancelled", "failed", "awaiting_approval"}
                    or message_status in {"paused", "cancelled", "failed", "awaiting_approval"}
                ) and str(message.get("run_id") or "").strip():
                    recoverable_message = dict(message)
                if isinstance(metadata.get("result"), dict):
                    stored_result = metadata.get("result")
                    result_run_id = str(stored_result.get("run_id") or message.get("run_id") or "").strip()
                    if result_run_id:
                        self._result_cache[result_run_id] = stored_result
                    self.last_result_details = stored_result
                    # Older runs stored the complete structured response as
                    # the chat content.  Re-render it as a short, readable
                    # answer whenever the durable result is available.
                    if role == "assistant":
                        content = self.render_result_message(metadata["result"])
                elif role == "assistant":
                    # Compatibility for conversations created before result
                    # metadata was persisted.
                    try:
                        legacy_result = json.loads(content)
                    except (TypeError, ValueError, json.JSONDecodeError):
                        legacy_result = None
                    if isinstance(legacy_result, dict) and (
                        "status" in legacy_result or "records" in legacy_result
                    ):
                        self.last_result_details = legacy_result
                        content = self.render_result_message(legacy_result)
                self.output.add_message(role, content)
                self.conversation_history.append({"role": role, "content": content[:4000]})
            active_run_id = str(
                (live_message or {}).get("run_id")
                or (recoverable_message or {}).get("run_id")
                or row.get("active_run_id")
                or ""
            ).strip()
            snapshot = get_agent_run_snapshot(active_run_id) if active_run_id else {}
            snapshot_output = snapshot.get("output") if isinstance(snapshot, dict) else {}
            if not isinstance(snapshot_output, dict):
                snapshot_output = {}
            snapshot_checkpoint = snapshot_output.get("_agent_session_checkpoint")
            if not isinstance(snapshot_checkpoint, dict):
                snapshot_checkpoint = {}
            has_resume_checkpoint = bool(snapshot_checkpoint) or any(
                isinstance(snapshot_output.get(key), dict) and bool(snapshot_output.get(key))
                for key in ("_compact_peptide_checkpoint", "_extraction_checkpoint")
            )
            checkpoint_context = snapshot_checkpoint.get("session_context")
            if isinstance(checkpoint_context, dict):
                self._recoverable_context = dict(checkpoint_context)
            # Runtime events are the durable replay source.  Merge them by
            # item_id so a completed tool/model item replaces its started
            # state instead of appearing twice after a restart.
            persisted_events = []
            for stored_event in snapshot.get("events", []) if isinstance(snapshot, dict) else []:
                payload = stored_event.get("payload") if isinstance(stored_event, dict) else None
                event = dict(payload) if isinstance(payload, dict) else (dict(stored_event) if isinstance(stored_event, dict) else {})
                if event:
                    if stored_event.get("event_id") and not event.get("event_id"):
                        event["event_id"] = stored_event.get("event_id")
                    persisted_events.append(event)
            if persisted_events:
                merged_trace = []
                trace_indexes = {}
                for event in list(self.active_trace) + persisted_events:
                    if not isinstance(event, dict):
                        continue
                    item_id = str(event.get("item_id") or "").strip()
                    if item_id and item_id in trace_indexes:
                        merged_trace[trace_indexes[item_id]] = event
                    else:
                        if item_id:
                            trace_indexes[item_id] = len(merged_trace)
                        merged_trace.append(event)
                self.active_trace = merged_trace
            snapshot_status = str((snapshot or {}).get("status") or "").strip().lower()
            recoverable_status = snapshot_status or str((recoverable_message or {}).get("status") or "").strip().lower()
            if active_run_id and has_resume_checkpoint:
                # A process restart cannot leave a real worker running. Treat
                # a stale running row as paused until the user explicitly
                # resumes it from the saved checkpoint.
                if recoverable_status == "running":
                    recoverable_status = "paused"
                self._recoverable_run_id = active_run_id
                self._recoverable_message_id = str(
                    (live_message or {}).get("message_id")
                    or (recoverable_message or {}).get("message_id")
                    or ""
                )
                self._recoverable_status = recoverable_status or "paused"
                self.resume_agent_button.setEnabled(True)
                self.active_run_id = active_run_id
                if live_message:
                    self.output.update_live_execution(
                        "任务已暂停；已保存会话检查点和执行事件，可点击“恢复任务”继续。",
                        "已暂停",
                    )
            elif live_message:
                # A legacy/direct route may have persisted a live placeholder
                # without an Agent checkpoint. Do not expose a misleading
                # resume action; keep a clear terminal transcript instead.
                self.output.add_message(
                    "assistant",
                    "任务已中断，但没有找到可恢复的 Agent 会话检查点；请重新执行任务。",
                )
                self.conversation_history.append({
                    "role": "assistant",
                    "content": "任务已中断，但没有找到可恢复的 Agent 会话检查点；请重新执行任务。",
                })
            self.show_execution_trace(self.active_trace, active_run_id)
            self.show_execution_details(self.last_result_details)
            self.restore_pipeline_confirmation()
            # Restore the compact Codex-style run summary from the durable
            # result. Older conversations did not persist these counters, so
            # derive them from the saved execution events when possible.
            stored_summary = self.last_result_details if isinstance(self.last_result_details, dict) else {}
            try:
                self.active_run_elapsed_seconds = max(0, int(stored_summary.get("run_elapsed_seconds") or 0))
            except (TypeError, ValueError):
                self.active_run_elapsed_seconds = 0
            try:
                self.active_operation_count = max(0, int(stored_summary.get("operation_count") or 0))
            except (TypeError, ValueError):
                self.active_operation_count = 0
            try:
                self.active_event_count = max(0, int(stored_summary.get("event_count") or 0))
            except (TypeError, ValueError):
                self.active_event_count = 0
            if self.active_trace:
                self.active_event_count = max(self.active_event_count, len(self.active_trace))
                if not self.active_operation_count:
                    self.active_operation_count = sum(
                        1 for item in self.active_trace
                        if isinstance(item, dict)
                        and (
                            str(item.get("stage") or "") in {"tool", "source_search", "download", "labels", "pipeline", "search", "evidence", "review", "saving"}
                            and (str(item.get("status") or "") == "running" or str(item.get("event") or "") in {"started", "queued"})
                        )
                    )
            if self.active_event_count and not self._recoverable_run_id:
                self.run_clock_finished = True
                self.update_run_summary()
            pending = self.session_context.get("pending_plan")
            if isinstance(pending, dict) and pending.get("plan_id"):
                self.show_plan_review(pending)
            self.session_title.setText(str(row.get("title") or "新对话"))
            status = str(row.get("status") or "active")
            if self._recoverable_run_id:
                status = self._recoverable_status
                self._assistant_status = status
            self.chat_status.setText({
                "running": "进行中",
                "failed": "已失败",
                "invalid_plan": "计划无效",
                "paused": "已暂停",
                "cancelled": "已停止",
                "awaiting_approval": "等待确认",
            }.get(status, "就绪"))
        finally:
            self._loading_conversation = False

    def _on_message_added(self, role: str, content: str):
        if self._loading_conversation or not self.conversation_id:
            return
        if role == "assistant" and self.active_assistant_message_id:
            save_agent_message(
                self.active_run_conversation_id or self.conversation_id, role, content,
                message_id=self.active_assistant_message_id, run_id=self.active_run_id,
                status=self._assistant_status, execution_trace=self.active_trace,
            )
            return
        self.last_message_id = save_agent_message(self.conversation_id, role, content, status="completed")
        if role == "user":
            current_title = self.session_title.text().strip()
            if current_title in {"新对话", "New conversation", ""}:
                title = content.strip().replace("\n", " ")[:36] or "新对话"
                self.session_title.setText(title)
                update_agent_conversation(self.conversation_id, title=title)
                item = self.conversation_list.currentItem()
                if item is not None:
                    item.setText(title)

    def open_trace_from_summary(self, _checked=False):
        """Retired: progress is shown inline in the conversation transcript."""
        return

    @staticmethod
    def _format_elapsed(seconds: int) -> str:
        value = max(0, int(seconds or 0))
        minutes, remaining = divmod(value, 60)
        hours, minutes = divmod(minutes, 60)
        if hours:
            return f"{hours}小时 {minutes}分钟 {remaining}秒"
        if minutes:
            return f"{minutes}分钟 {remaining}秒"
        return f"{remaining}秒"

    def update_run_summary(self):
        if self.active_run_started_at and not self.run_clock_finished:
            self.active_run_elapsed_seconds = int(time.monotonic() - self.active_run_started_at)
        if not self.active_run_started_at and not self.active_event_count:
            self.run_summary_button.setVisible(False)
            return
        prefix = translated_text("本次运行", self.window.language) if self.run_clock_finished else translated_text("已运行", self.window.language)
        elapsed = self._format_elapsed(self.active_run_elapsed_seconds)
        full_text = (
            f"{prefix} {elapsed} · {self.active_operation_count} {translated_text('个操作', self.window.language)} · "
            f"{self.active_event_count} {translated_text('个事件', self.window.language)}  ›"
        )
        self.run_summary_button.setToolTip(full_text)
        metrics = self.run_summary_button.fontMetrics()
        self.run_summary_button.setText(metrics.elidedText(full_text, Qt.ElideRight, 342))
        # Keep the in-chat summary button hidden; status bar still reflects
        # live progress so the user is never left without feedback.
        self.run_summary_button.setVisible(False)
        # Mirror the same live clock in the fixed application status bar. The
        # paper page already owns this bar during paper extraction; this keeps
        # Agent tasks equally visible when the user is on another route.
        runtime_label = getattr(self.window, "operation_runtime_label", None)
        if runtime_label is not None:
            prefix = "Runtime" if self.window.language == "en" else "运行时间"
            runtime_label.setText(f"{prefix}: {self._format_elapsed(self.active_run_elapsed_seconds)}")
        stage_label = getattr(self.window, "operation_stage_label", None)
        if stage_label is not None and self.active_run_started_at:
            stage_prefix = "Stage" if self.window.language == "en" else "阶段"
            stage = "Running" if self._assistant_status == "running" else self._assistant_status
            if self.window.language != "en":
                stage = {
                    "Running": "处理中", "completed": "已完成", "failed": "失败",
                    "invalid_plan": "计划无效",
                    "cancelled": "已停止", "paused": "已暂停", "awaiting_approval": "等待确认",
                }.get(stage, stage)
            stage_label.setText(f"{stage_prefix}: Agent · {stage}")

    def start_run_clock(self):
        self.active_run_started_at = time.monotonic()
        self.active_run_elapsed_seconds = 0
        self.active_operation_count = 0
        self.active_event_count = 0
        self.run_clock_finished = False
        self.run_timer.start(1000)
        self.update_run_summary()

    def stop_run_clock(self):
        if self.active_run_started_at:
            self.active_run_elapsed_seconds = int(time.monotonic() - self.active_run_started_at)
        self.run_timer.stop()
        self.run_clock_finished = True
        self.update_run_summary()

    # ---- Mainstream chat affordances -------------------------------------
    def _set_running_state(self, running: bool):
        """Swap the composer's send / stop button while a task is in flight."""
        send = getattr(self, "send_button", None)
        stop = getattr(self, "stop_button", None)
        if send is not None:
            send.setVisible(not running)
        if stop is not None:
            stop.setVisible(bool(running))
        hint = getattr(self, "composer_hint", None)
        if hint is not None:
            hint.setText("正在生成 · 按 Esc 停止" if running else "Enter 发送 · Shift+Enter 换行")

    def _refresh_model_button(self):
        """Keep the header model picker in sync with the settings combo."""
        button = getattr(self, "model_button", None)
        menu = getattr(self, "model_menu", None)
        combo = getattr(self, "model", None)
        if button is None or combo is None:
            return
        current = combo.currentText().strip() or "选择模型"
        button.setText(f"⌄  {current}")
        button.setToolTip(f"当前模型：{current}（点击切换）")
        if menu is None:
            return
        menu.clear()
        seen = []
        for i in range(combo.count()):
            name = combo.itemText(i).strip()
            if name and name not in seen:
                seen.append(name)
        if current and current not in seen:
            seen.insert(0, current)
        for name in seen:
            action = QAction(name, menu)
            action.setCheckable(True)
            action.setChecked(name == current)
            action.triggered.connect(
                lambda _checked=False, value=name: self._select_model(value)
            )
            menu.addAction(action)

    def _select_model(self, name: str):
        combo = getattr(self, "model", None)
        if combo is not None:
            combo.setCurrentText(name)
        self._refresh_model_button()

    def routing_config(self) -> dict:
        """Return the model routing settings consumed by AgentRuntime."""
        auto = self.model.currentText().strip() == "自动路由"
        return {
            "mode": "auto" if auto else "manual",
            "models": {
                "reasoning": str(self.settings.value("agent/route_reasoning_model", "") or "").strip(),
                "fast": str(self.settings.value("agent/route_fast_model", "") or "").strip(),
                "fallback": str(self.settings.value("agent/route_fallback_model", "") or "").strip(),
            },
        }

    def resolved_model(self) -> str:
        """Resolve the auto route to a concrete ID for non-runtime callers."""
        text = self.model.currentText().strip()
        if text != "自动路由":
            return text
        routing = self.routing_config().get("models") or {}
        return (
            str(routing.get("reasoning") or "").strip()
            or str(routing.get("fast") or "").strip()
            or default_model_for_provider(self.provider_key())
        )

    def rename_conversation(self):
        """Rename the current conversation (mainstream title editing)."""
        from PyQt5.QtWidgets import QInputDialog
        if not self.conversation_id:
            self.window.statusBar().showMessage("当前没有可重命名的会话", 3000)
            return
        current = self.session_title.text().strip() or "新对话"
        text, ok = QInputDialog.getText(
            self, "重命名会话", "会话名称：", QLineEdit.Normal, current
        )
        if not ok or not str(text).strip():
            return
        title = str(text).strip()[:160]
        try:
            update_agent_conversation(self.conversation_id, title=title)
        except Exception as exc:
            self.window.statusBar().showMessage(f"重命名失败：{exc}", 4000)
            return
        self.session_title.setText(title)
        self.refresh_conversation_list(self.conversation_id)
        if hasattr(self.window, "_refresh_session_list"):
            self.window._refresh_session_list()
        self.window.statusBar().showMessage("会话已重命名", 3000)

    def eventFilter(self, watched, event):
        if watched is getattr(self, "session_title", None) and event.type() == QEvent.MouseButtonDblClick:
            self.rename_conversation()
            return True
        return super().eventFilter(watched, event)

    def _connect_agent_worker(self, worker, completed_slot=None, failed_slot=None):
        self.worker = worker
        worker.completed.connect(completed_slot or self.done)
        worker.failed.connect(failed_slot or self.fail)
        if hasattr(worker, "event"):
            worker.event.connect(self._handle_agent_event)
        self.active_run_conversation_id = self.conversation_id
        self.active_assistant_message_id = ""
        self.active_run_id = ""
        self.active_trace = []
        self._live_stream_text = ""
        self._assistant_status = "running"
        self.start_run_clock()
        self.conversation_list.setEnabled(False)
        self.window.set_operation_stop_enabled(True)
        self._set_running_state(True)

    def stop_active_task(self):
        """Request cooperative cancellation for the active Agent worker."""
        worker = getattr(self, "worker", None)
        if isinstance(worker, QThread) and worker.isRunning():
            worker.request_cancel()
            # Match the paper-page stop behavior immediately. The worker's
            # completion/failure slot will restore the final idle state after
            # the provider connection observes the cancellation.
            self.window.set_operation_stop_enabled(False)
            self.send_button.setEnabled(False)
            self.chat_status.setText("正在停止当前任务…")
            self.output.update_live_execution(
                "已请求停止当前任务，正在等待当前模型或工具连接安全结束。",
                "正在停止",
            )
            self.window.statusBar().showMessage("已请求停止 Agent 任务，正在关闭当前连接。", 5000)
            self.window.operation_stage_label.setText(
                "Stage: Stopping" if self.window.language == "en" else "阶段：正在停止"
            )
            runtime_label = getattr(self.window, "operation_runtime_label", None)
            if runtime_label is not None:
                prefix = "Runtime" if self.window.language == "en" else "运行时间"
                runtime_label.setText(f"{prefix}: {self._format_elapsed(self.active_run_elapsed_seconds)}")
            return True
        self.window.set_operation_stop_enabled(False)
        return False

    def _handle_pending_tool_approval(self, result):
        """Ask once, then record a tool signature so the resumed run can proceed."""
        pending = result.get("pending_tool") if isinstance(result, dict) else None
        if not isinstance(pending, dict):
            return
        name = str(pending.get("name") or "").strip()
        arguments = pending.get("arguments") if isinstance(pending.get("arguments"), dict) else {}
        run_id = str(result.get("run_id") or "").strip()
        signature = str(pending.get("signature") or tool_signature(name, arguments, scope=run_id))
        level = str(pending.get("permission_level") or "L3")
        change = build_tool_change_preview(name, arguments)
        try:
            dialog = ToolApprovalDialog(self, name, level, arguments, change)
            accepted = dialog.exec_() == QDialog.Accepted
        except Exception:
            preview_text = json.dumps(arguments, ensure_ascii=False, indent=2, default=str)[:1600]
            answer = QMessageBox.question(
                self,
                "工具审批",
                f"Agent 请求执行工具：{name}\n权限级别：{level}\n\n参数预览：\n{preview_text}\n\n批准后将从检查点继续执行。",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            accepted = answer == QMessageBox.Yes
        if not accepted:
            self.window.statusBar().showMessage(f"已拒绝工具 {name}", 5000)
            return
        context = dict(self.session_context or {})
        signatures = list(context.get("approved_tool_signatures") or [])
        if signature not in signatures:
            signatures.append(signature)
        context["approved_tool_signatures"] = signatures[-100:]
        self.session_context = context
        if self.conversation_id:
            update_agent_conversation(self.conversation_id, session_context=context)
        if run_id:
            snapshot = get_agent_run_snapshot(run_id)
            output = snapshot.get("output") if isinstance(snapshot, dict) else {}
            checkpoint = output.get("_agent_session_checkpoint") if isinstance(output, dict) else {}
            if isinstance(checkpoint, dict):
                messages = checkpoint.get("messages") if isinstance(checkpoint.get("messages"), list) else []
                next_round = int(checkpoint.get("next_tool_round") or 0)
                save_agent_session_checkpoint(run_id, messages, next_round, context)
        self.window.statusBar().showMessage(f"已批准工具 {name}，正在继续执行", 5000)
        QTimer.singleShot(0, self.resume_agent_task)

    def resume_agent_task(self):
        """Resume the latest paused Agent session from its durable checkpoint."""
        if self.active_assistant_message_id:
            self.window.statusBar().showMessage("当前任务仍在运行，请先等待完成或停止任务。", 4000)
            return
        run_id = str(self._recoverable_run_id or "").strip()
        if not run_id:
            self.window.statusBar().showMessage("当前没有可恢复的 Agent 会话。", 4000)
            self.resume_agent_button.setEnabled(False)
            return
        snapshot = get_agent_run_snapshot(run_id)
        if not isinstance(snapshot, dict) or not snapshot:
            self.window.statusBar().showMessage("找不到可恢复的 Agent 运行快照。", 5000)
            self.resume_agent_button.setEnabled(False)
            return
        output = snapshot.get("output") if isinstance(snapshot.get("output"), dict) else {}
        checkpoint = output.get("_agent_session_checkpoint") if isinstance(output, dict) else {}
        checkpoint = checkpoint if isinstance(checkpoint, dict) else {}
        context = checkpoint.get("session_context") if isinstance(checkpoint.get("session_context"), dict) else {}
        context = dict(context)
        input_scope = str(snapshot.get("input_scope") or context.get("scope") or "").strip()
        context.setdefault("scope", input_scope)
        context.setdefault("instruction", input_scope)
        context["conversation_id"] = self.conversation_id
        task_type = str(snapshot.get("task_type") or "agent_runtime").strip() or "agent_runtime"
        mode = str(snapshot.get("mode") or self.mode_key()).strip() or self.mode_key()
        saved_provider_config = context.get("provider_config") if isinstance(context.get("provider_config"), dict) else {}
        provider_name = str(
            saved_provider_config.get("provider_name") or snapshot.get("provider") or self.provider_key()
        ).strip() or self.provider_key()
        model = str(
            saved_provider_config.get("model") or snapshot.get("model") or self.model.currentText()
        ).strip() or self.model.currentText().strip()
        base_url = str(saved_provider_config.get("base_url") or self.base_url.text().strip()).strip() or None
        protocol = str(saved_provider_config.get("protocol") or self.protocol.currentData() or "auto").strip() or "auto"
        reasoning_effort = str(
            saved_provider_config.get("reasoning_effort") or self.reasoning_effort.currentData() or "auto"
        ).strip() or "auto"
        message_id = str(self._recoverable_message_id or "").strip()
        saved_trace = list(self.active_trace)
        saved_elapsed = int(self.active_run_elapsed_seconds or 0)
        saved_operations = int(self.active_operation_count or 0)
        saved_events = int(self.active_event_count or len(saved_trace))

        # Paper extraction checkpoints contain both the AgentRuntime turn and
        # the outer three-stage extraction checkpoint. Resume the outer task
        # when its source path is available; otherwise fall back to the shared
        # AgentRuntime session for ordinary tool-enabled conversations.
        source = str(
            context.get("document_path")
            or context.get("source")
            or output.get("source_path")
            or ""
        ).strip()
        is_document_resume = task_type == "extract_candidate_fields" and bool(source) and (
            "_compact_peptide_checkpoint" in output or "_extraction_checkpoint" in output
        )
        if is_document_resume:
            worker = Worker(
                extract_candidate_fields_from_document,
                source,
                str(context.get("study_id") or input_scope),
                mode,
                provider_name,
                model,
                base_url,
                protocol,
                context.get("evidence_tags") if isinstance(context.get("evidence_tags"), list) else None,
                str(context.get("approved_plan") or ""),
                reasoning_effort,
                str(context.get("data_profile") or "peptide_observation"),
                resume_run_id=run_id,
                conversation_id=self.conversation_id,
                _emit_event=True,
                _control_callbacks=True,
            )
            completed_slot = self.done_document_extraction
        else:
            worker = Worker(
                run_agent,
                task_type,
                context,
                mode,
                provider_name,
                model,
                existing_run_id=run_id,
                base_url=base_url,
                protocol=protocol,
                reasoning_effort=reasoning_effort,
                _emit_event=True,
                _control_callbacks=True,
            )
            completed_slot = self.done

        self.progress.hide()  # chat-only: progress is inline in the transcript
        self.chat_status.setText("恢复 Agent 任务…")
        self.output.update_live_execution(
            "正在从最近保存的会话检查点恢复任务。",
            "恢复中",
        )
        self.resume_agent_button.setEnabled(False)
        self._connect_agent_worker(worker, completed_slot=completed_slot, failed_slot=self.fail)
        # _connect_agent_worker initializes a fresh live run. Restore the
        # durable item identity and counters so the resumed turn updates the
        # same transcript item and the clock continues from the old run.
        self.active_run_conversation_id = self.conversation_id
        self.active_assistant_message_id = message_id
        self.active_run_id = run_id
        self.active_trace = saved_trace
        self.active_operation_count = saved_operations
        self.active_event_count = saved_events
        self.active_run_elapsed_seconds = saved_elapsed
        self.active_run_started_at = time.monotonic() - max(0, saved_elapsed)
        self.run_clock_finished = False
        self.run_timer.start(1000)
        self._assistant_status = "running"
        worker.start()

    @staticmethod
    def _live_event_text(event: dict) -> tuple[str, str]:
        """Convert a runtime event into one concise Codex-style update."""
        status = str(event.get("status") or "running").strip().lower()
        title = str(event.get("title") or event.get("stage") or "正在处理").strip()
        detail = " ".join(str(event.get("detail") or "").split())
        labels = {
            "running": "处理中", "completed": "已完成", "needs_review": "等待确认",
            "failed": "失败", "paused": "已暂停", "cancelled": "已停止",
        }
        label = labels.get(status, "处理中")
        if detail:
            return f"{title}：{detail}", label
        return title, label

    def _handle_agent_event(self, event):
        if not isinstance(event, dict):
            return
        run_id = str(event.get("run_id") or self.active_run_id or "")
        if run_id:
            self.active_run_id = run_id
        is_stream_delta = (
            str(event.get("item_kind") or "").strip().lower() == "assistant_stream"
            or str(event.get("event_type") or "").strip().lower()
            in {"model_output_delta", "text_delta", "assistant_stream"}
        )
        if is_stream_delta:
            delta = str(event.get("delta") or event.get("text") or "")
            if delta:
                self._live_stream_text = (self._live_stream_text + delta)[-4000:]
            preview = self._live_stream_text.strip()
            if len(preview) > 1400:
                preview = "…" + preview[-1400:]
            self.output.update_live_execution(
                "正在接收模型输出……" + (f"\n{preview}" if preview else ""),
                "生成中",
            )
            # Token-level events are transient UI updates. They must not add
            # rows to the durable execution trace or paper timeline.
            return
        if str(event.get("item_kind") or "").strip().lower() == "provider_heartbeat":
            # A non-streaming relay can be generating for a long time. Keep
            # the live conversation row and fixed stage label moving without
            # adding a durable trace row for every heartbeat.
            live_text, live_status = self._live_event_text(event)
            self.output.update_live_execution(live_text, live_status)
            if self.active_run_conversation_id or self.conversation_id:
                self.chat_status.setText(f"处理中 · {str(event.get('detail') or live_text)[:80]}")
            stage_label = getattr(self.window, "operation_stage_label", None)
            if stage_label is not None:
                prefix = "Stage" if self.window.language == "en" else "阶段"
                stage_label.setText(f"{prefix}: Agent · {live_status}")
            return
        self.active_event_count += 1
        event_stage = str(event.get("stage") or "")
        event_name = str(event.get("event") or "")
        if event_stage in {"tool", "source_search", "download", "labels", "pipeline", "search", "evidence", "review", "saving"} and (
            str(event.get("status") or "") == "running" or event_name in {"started", "queued"}
        ):
            self.active_operation_count += 1
        self.update_run_summary()
        conversation_id = self.active_run_conversation_id or self.conversation_id
        if not self.active_assistant_message_id and conversation_id:
            self.active_assistant_message_id = save_agent_message(
                conversation_id, "assistant", "正在处理……", run_id=self.active_run_id,
                status="running", execution_trace=[], metadata={"live": True},
            )
        event_item_id = str(event.get("item_id") or "").strip()
        if event_item_id:
            replaced = False
            for index, previous in enumerate(self.active_trace):
                if str(previous.get("item_id") or "").strip() == event_item_id:
                    self.active_trace[index] = dict(event)
                    replaced = True
                    break
            if not replaced:
                self.active_trace.append(dict(event))
        else:
            self.active_trace.append(dict(event))
        live_text, live_status = self._live_event_text(event)
        self.output.update_live_execution(live_text, live_status)
        if conversation_id:
            save_agent_message(
                conversation_id, "assistant", "正在处理……", message_id=self.active_assistant_message_id,
                run_id=self.active_run_id, status="running", execution_trace=self.active_trace,
                metadata={"live": True},
            )
            update_agent_conversation(conversation_id, status="running", active_run_id=self.active_run_id)
        if conversation_id == self.conversation_id:
            self.show_execution_trace(self.active_trace, self.active_run_id)
            detail = str(event.get("detail") or event.get("title") or "")
            if detail:
                self.chat_status.setText(f"处理中 · {detail[:80]}")
                stage_label = getattr(self.window, "operation_stage_label", None)
                if stage_label is not None:
                    prefix = "Stage" if self.window.language == "en" else "阶段"
                    stage_label.setText(f"{prefix}: Agent · {detail[:80]}")

    def toggle_settings(self):
        visible = not self.settings_panel.isVisible()
        self.settings_panel.setVisible(visible)
        text = "隐藏连接与任务设置" if visible else "显示连接与任务设置"
        self.settings_toggle.setText(translated_text(text, self.window.language))
        self._schedule_host_sync()

    def toggle_trace(self, checked=None):
        # Chat-only experience: the execution-trace panel is retired. Progress
        # is shown inline in the conversation transcript instead.
        if self.trace_toggle.isChecked():
            blocker = QSignalBlocker(self.trace_toggle)
            self.trace_toggle.setChecked(False)
            del blocker
        self.trace_panel.setVisible(False)

    def _schedule_host_sync(self):
        """Recalculate the outer scroll host after a collapsible panel changes."""
        host = getattr(self.window, "route_hosts", {}).get("agent")
        if host is not None:
            host._schedule_sync()

    def toggle_trace_details(self, checked=None):
        visible = bool(self.trace_details_toggle.isChecked())
        self.trace_details_view.setVisible(visible)
        text = "收起原始结果" if visible else "查看原始结果"
        self.trace_details_toggle.setText(translated_text(text, self.window.language))
        self._schedule_host_sync()

    def show_pipeline_action(self, result):
        task_id = str(result.get("extraction_task_id") or "").strip() if isinstance(result, dict) else ""
        if not task_id:
            self.pipeline_panel.setVisible(False)
            self.pipeline_approve_button.setEnabled(False)
            return
        download = result.get("download_summary") if isinstance(result.get("download_summary"), dict) else {}
        discovered = int(result.get("discovered_count") or 0)
        new_count = int(result.get("new_count") or 0)
        downloaded = int(download.get("downloaded_count") or 0)
        unavailable = int(download.get("unavailable_count") or 0)
        failed = int(download.get("failed_count") or 0)
        eligible = int(result.get("extraction_eligible_count") or 0)
        excluded = int(result.get("extraction_ineligible_count") or 0)
        task_status = ""
        try:
            task_row = next(
                (row for row in list_tasks(200) if str(row.get("task_id") or "") == task_id),
                None,
            )
            task_status = str((task_row or {}).get("status") or "").strip().lower()
        except Exception:
            task_status = ""
        download_parts = [f"开放全文缓存 {downloaded} 篇"]
        if unavailable:
            download_parts.append(f"暂不可用 {unavailable} 篇")
        if failed:
            download_parts.append(f"下载异常 {failed} 篇（可重试）")
        task_state_text = {
            "awaiting_approval": "等待人工确认",
            "queued": "已进入任务队列，请在任务队列点击“运行/重试”",
            "running": "正在任务队列中运行",
            "completed": "任务已完成，可查看抽取结果",
            "failed": "任务失败，可在任务队列重试",
        }.get(task_status, "等待人工确认")
        self.pipeline_summary.setText(
            f"来源命中记录 {int(result.get('source_record_count') or discovered)} 条，新增唯一论文 {discovered} 篇；"
            + "，".join(download_parts) + "。\n"
            + (f"当前实际可抽取 {eligible} 篇，另外 {excluded} 篇没有可处理全文。\n" if excluded else "")
            + f"抽取任务 {task_id}：{task_state_text}。"
        )
        self.pipeline_panel.setVisible(True)
        self.pipeline_approve_button.setEnabled(bool(task_id) and task_status in {"", "awaiting_approval"})
        self._pipeline_task_id = task_id
        self._schedule_host_sync()

    def restore_pipeline_confirmation(self):
        """Restore the paper-task confirmation panel from durable chat data."""
        candidates = []
        if isinstance(self.last_result_details, dict):
            candidates.append(self.last_result_details)
        candidates.extend(
            value for value in self._result_cache.values()
            if isinstance(value, dict) and value is not self.last_result_details
        )
        for result in reversed(candidates):
            if str(result.get("extraction_task_id") or "").strip():
                self.show_pipeline_action(result)
                return True
        return False

    def approve_pipeline_task(self):
        task_id = str(getattr(self, "_pipeline_task_id", "") or "").strip()
        if not task_id:
            return
        try:
            approve_agent_task(task_id)
        except Exception as exc:
            QMessageBox.warning(self, "无法确认抽取任务", str(exc))
            return
        self.pipeline_approve_button.setEnabled(False)
        tasks_page = getattr(self.window, "tasks_page", None)
        if tasks_page is not None and hasattr(tasks_page, "focus_task"):
            tasks_page.focus_task(task_id)
        self.pipeline_summary.setText(f"任务 {task_id} 已确认并进入任务队列。请在任务队列点击“运行/重试”开始抽取。")
        self.window.statusBar().showMessage("论文抽取任务已确认，正在打开任务队列")
        self.window.open_route("tasks")

    def defer_pipeline_task(self):
        self.pipeline_panel.setVisible(False)
        self._schedule_host_sync()

    def show_execution_details(self, result):
        """Keep raw structured output available without making it the chat log."""
        self.last_result_details = result if isinstance(result, dict) else None
        has_result = isinstance(self.last_result_details, dict) and bool(self.last_result_details)
        self.trace_details_toggle.setEnabled(has_result)
        if not has_result:
            self.trace_details_toggle.setChecked(False)
            self.trace_details_view.clear()
            self.trace_details_view.setVisible(False)
            self.trace_details_toggle.setText(translated_text("查看原始结果", self.window.language))
            return
        self.trace_details_view.setPlainText(
            json.dumps(self.last_result_details, ensure_ascii=False, indent=2, default=str)
        )
        self.trace_details_toggle.setChecked(False)
        self.trace_details_view.setVisible(False)
        self.trace_details_toggle.setText(translated_text("查看原始结果", self.window.language))

    def show_execution_trace(self, trace, run_id=""):
        """Render readable workflow progress without exposing hidden chain-of-thought."""
        items = trace if isinstance(trace, list) else []
        rows = []
        status_labels = {
            "completed": (translated_text("完成", self.window.language), "#287a4b"),
            "needs_review": (translated_text("需审核", self.window.language), "#a56700"),
            "running": (translated_text("进行中", self.window.language), "#1769aa"),
            "failed": (translated_text("失败", self.window.language), "#b42318"),
            "cancelled": (translated_text("已取消", self.window.language), "#667085"),
            "paused": (translated_text("已暂停", self.window.language), "#a56700"),
            "awaiting_approval": (translated_text("等待确认", self.window.language), "#a56700"),
        }
        valid_items = [item for item in items if isinstance(item, dict)]
        # The final event is the authoritative current state. Older running
        # events are retained as history and must not hide a later completion
        # or failure event.
        current = valid_items[-1] if valid_items else None
        if current:
            current_status = str(current.get("status") or "completed")
            current_label = status_labels.get(
                current_status,
                (translated_text("记录", self.window.language), "#56616f"),
            )[0]
            current_title = str(current.get("title") or current.get("stage") or "当前步骤")
            current_detail = str(current.get("detail") or "").strip()
            self.trace_current.setText(
                f"{translated_text('当前步骤', self.window.language)}：{current_title} · {current_label}"
                + (f"\n{current_detail}" if current_detail else "")
            )
            if current_status == "running":
                self.trace_next.setText(translated_text("工作流仍在运行，下一步完成后会继续更新这里。", self.window.language))
            elif current_status == "needs_review":
                self.trace_next.setText(translated_text("下一步：请确认或修改候选结果，再进入审核或任务队列。", self.window.language))
            elif current_status == "failed":
                self.trace_next.setText(translated_text("下一步：检查失败原因后，可以重试当前任务。", self.window.language))
            elif current_status == "paused":
                self.trace_next.setText(translated_text("下一步：恢复任务后，从最近保存的检查点继续。", self.window.language))
            elif current_status == "cancelled":
                self.trace_next.setText(translated_text("下一步：任务已停止；已完成的证据和候选结果仍保留。", self.window.language))
            elif current_status == "awaiting_approval":
                self.trace_next.setText(translated_text("下一步：完成所需的人工确认后再继续。", self.window.language))
            elif current_status == "completed":
                self.trace_next.setText(translated_text("下一步：查看结果摘要，或打开数据检索页继续筛选和审核。", self.window.language))
            else:
                self.trace_next.clear()
        else:
            self.trace_current.setText(translated_text("等待任务开始", self.window.language))
            self.trace_next.clear()
        # Put the newest event first so the current step is visible without
        # requiring the user to scroll to the bottom of a long run.
        for index, item in enumerate(reversed(valid_items), start=1):
            if not isinstance(item, dict):
                continue
            label, color = status_labels.get(
                str(item.get("status", "completed")),
                (translated_text("记录", self.window.language), "#56616f"),
            )
            title = html.escape(str(item.get("title", item.get("stage", "步骤"))))
            detail = html.escape(str(item.get("detail", ""))).replace("\n", "<br>")
            rows.append(
                f'<div style="margin:4px 0"><span style="color:#7a8694">{translated_text("步骤", self.window.language)} {len(valid_items) - index + 1}</span> '
                f'<span style="color:{color};font-weight:700">{label}</span> '
                f'<b>{title}</b><span style="color:#586575">：{detail}</span></div>'
            )
        if run_id:
            rows.append(f'<div style="margin-top:7px;color:#7a8694">运行 ID：{html.escape(str(run_id))}</div>')
        rows.append(
            '<div style="margin-top:5px;color:#8a94a3;font-size:11px">'
            + html.escape(translated_text(
                "这里显示模型可公开的工作摘要、工具进度和结果，不显示隐性思维链。",
                self.window.language,
            ))
            + "</div>"
        )
        self.trace_view.setHtml("".join(rows) or translated_text("暂无执行记录。", self.window.language))
        self.trace_toggle.setEnabled(bool(items) or bool(run_id))

    @staticmethod
    def format_plan_text(plan):
        if not isinstance(plan, dict):
            return str(plan or "")
        lines = [str(plan.get("summary") or "任务理解：待确认")]
        for step in plan.get("steps", []):
            if not isinstance(step, dict):
                continue
            detail = str(step.get("detail") or "").strip()
            review = "（需人工确认）" if step.get("requires_review", True) else ""
            title = f"{step.get('id', '')}. {step.get('title', '')}{review}"
            lines.append(title + (f"：{detail}" if detail else ""))
            action = str(step.get("action") or "").strip()
            if action:
                lines.append("   动作：" + action)
            inputs = step.get("inputs") if isinstance(step.get("inputs"), list) else []
            outputs = step.get("outputs") if isinstance(step.get("outputs"), list) else []
            if inputs:
                lines.append("   输入：" + "；".join(str(item) for item in inputs))
            if outputs:
                lines.append("   输出：" + "；".join(str(item) for item in outputs))
        if plan.get("evidence_requirements"):
            lines.append("证据要求：" + "；".join(str(item) for item in plan["evidence_requirements"]))
        if plan.get("review_points"):
            lines.append("审核节点：" + "；".join(str(item) for item in plan["review_points"]))
        if plan.get("risks"):
            lines.append("风险：" + "；".join(str(item) for item in plan["risks"]))
        return "\n".join(lines)

    @staticmethod
    def _result_json_directory():
        """Choose a writable location for human-readable Agent result files."""
        candidates = [DATA_ROOT / "data" / "agent_results"]
        local_root = os.getenv("LOCALAPPDATA")
        if local_root:
            candidates.append(Path(local_root) / "TCR-pMHC-Workbench" / "agent_results")
        candidates.append(Path.cwd() / "agent_results")
        for directory in candidates:
            try:
                directory.mkdir(parents=True, exist_ok=True)
                probe = directory / ".write_probe"
                probe.write_text("", encoding="ascii")
                probe.unlink(missing_ok=True)
                return directory
            except (OSError, PermissionError):
                continue
        return None

    def _ensure_result_json_path(self, result):
        """Persist one immutable-by-run JSON snapshot and return its path."""
        if not isinstance(result, dict):
            return ""
        existing = str(result.get("result_json_path") or "").strip()
        if existing and Path(existing).exists():
            return existing
        directory = self._result_json_directory()
        if directory is None:
            return ""
        run_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(result.get("run_id") or "latest"))
        target = directory / f"agent_result_{run_id}.json"
        payload = dict(result)
        payload.pop("result_json_path", None)
        try:
            target.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        except (OSError, TypeError, ValueError):
            return ""
        result["result_json_path"] = str(target)
        panel = getattr(self.window, "context_panel", None)
        if panel is not None and hasattr(panel, "refresh_files"):
            panel.refresh_files()
        return str(target)

    def _resolve_result_for_run(self, run_id):
        """Resolve a durable Agent result without issuing a new query."""
        target = str(run_id or "").strip()
        if not target:
            return None

        cached = self._result_cache.get(target)
        if isinstance(cached, dict):
            return cached
        if isinstance(self.last_result_details, dict) and str(
            self.last_result_details.get("run_id") or ""
        ).strip() == target:
            return self.last_result_details

        # Older conversations may not have populated the in-memory cache yet.
        try:
            conversation = get_agent_conversation(self.conversation_id, include_messages=True)
        except Exception:
            conversation = None
        messages = conversation.get("messages", []) if isinstance(conversation, dict) else []
        for message in reversed(messages if isinstance(messages, list) else []):
            metadata = message.get("metadata") if isinstance(message, dict) else None
            result = metadata.get("result") if isinstance(metadata, dict) else None
            if isinstance(result, dict) and str(result.get("run_id") or "").strip() == target:
                self._result_cache[target] = result
                return result

        # The result snapshot is also written as an immutable JSON file.  Try
        # the stored path first, then the normal source and installed paths so
        # old conversations remain usable after an EXE upgrade.
        paths = []
        if isinstance(self.last_result_details, dict):
            stored_path = str(self.last_result_details.get("result_json_path") or "").strip()
            if stored_path:
                paths.append(Path(stored_path))
        filename = f"agent_result_{re.sub(r'[^A-Za-z0-9_.-]+', '_', target)}.json"
        paths.extend([
            DATA_ROOT / "data" / "agent_results" / filename,
            Path.cwd() / "data" / "agent_results" / filename,
        ])
        local_root = os.getenv("LOCALAPPDATA")
        if local_root:
            paths.append(Path(local_root) / "TCR-pMHC-Workbench" / "agent_results" / filename)
        seen = set()
        for path in paths:
            key = str(path)
            if key in seen or not path.exists():
                continue
            seen.add(key)
            try:
                result = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, TypeError, ValueError, json.JSONDecodeError):
                continue
            if isinstance(result, dict) and str(result.get("run_id") or "").strip() == target:
                result["result_json_path"] = str(path)
                self._result_cache[target] = result
                return result
        return None

    def handle_chat_link(self, target):
        """Handle explicit application links embedded in Agent summaries."""
        value = str(target or "").strip()
        # Per-message actions (copy / regenerate). These are emitted by the
        # chat bubble action row and behave like a mainstream chat client.
        if value.startswith("agent://copy/"):
            tail = value.split("agent://copy/", 1)[1]
            if tail.isdigit():
                text = self.output.message_text(int(tail))
                if text:
                    QApplication.clipboard().setText(text)
                    self.window.statusBar().showMessage("已复制该消息", 2500)
            return
        if value.startswith("agent://regen/"):
            tail = value.split("agent://regen/", 1)[1]
            if tail.isdigit():
                prompt = self.output.last_user_text_before(int(tail))
                if prompt and not self.active_assistant_message_id:
                    self.scope.setPlainText(prompt)
                    self.run()
                elif not prompt:
                    self.window.statusBar().showMessage("找不到可重新生成的提问", 2500)
            return
        if value.startswith("app://route/"):
            route = value.split("app://route/", 1)[1].split("?", 1)[0].strip()
            if route == "import_pending":
                self.window.open_pending_review()
            elif route:
                if route == "agent":
                    self.restore_pipeline_confirmation()
                self.window.open_route(route)
            return
        if value.startswith("data://result/") or value.startswith("agent://result/"):
            run_id = value.split("/result/", 1)[1].split("?", 1)[0].strip()
            result = self._resolve_result_for_run(run_id)
            if isinstance(result, dict):
                self.window.open_data_result(result, run_id)
            else:
                self.window.statusBar().showMessage(f"找不到运行 {run_id} 的结果快照")
            return
        if value.startswith("file://"):
            if not QDesktopServices.openUrl(QUrl(value)):
                self.window.statusBar().showMessage("无法打开结果 JSON 文件")

    def _result_scope_summary(self, result):
        """Return a short, human-readable description of what was processed."""
        if not isinstance(result, dict):
            return ""
        route = result.get("route") if isinstance(result.get("route"), dict) else {}
        task_type = str(route.get("task_type") or result.get("task_type") or "").strip()
        query = str(
            result.get("local_query")
            or result.get("query")
            or route.get("query")
            or ""
        ).strip()
        if task_type in {"search_local", "inspect_local", "find_tumor_antigens", "propose_score_components"}:
            if query:
                return f"{translated_text('本地数据查询结果', self.window.language)}：{query[:180]}"
            return translated_text("本地数据查询结果", self.window.language)
        if task_type in {
            "search_all", "search_literature", "literature_pipeline", "filter_literature",
            "queue_literature", "extract_literature",
        } or result.get("candidates") is not None:
            count = result.get("discovered_count")
            if count is None and isinstance(result.get("candidates"), list):
                count = len(result.get("candidates") or [])
            suffix = f"（{int(count):,} 篇）" if str(count or "").isdigit() else ""
            return f"{translated_text('当前文献筛选结果', self.window.language)}{suffix}" + (f"：{query[:160]}" if query else "")
        if task_type in {"extract_candidate_fields", "extract_document"}:
            document = str(route.get("document_path") or result.get("document_path") or "").strip()
            pmid = str(route.get("pmid") or result.get("pmid") or "").strip()
            target = pmid or document
            return f"{translated_text('特定文献', self.window.language)}：{target[:180]}" if target else translated_text("特定文献", self.window.language)
        pair_key = str(result.get("pair_key") or route.get("pair_key") or "").strip()
        if pair_key or task_type in {"compare_observations", "search_pair"}:
            return f"{translated_text('TCR-pMHC 配对', self.window.language)}：{pair_key or query or '待确定'}"
        return query[:180]

    def _render_scope_clarification(self, result):
        """Explain missing scope with examples instead of exposing a parser error."""
        route = result.get("route") if isinstance(result, dict) and isinstance(result.get("route"), dict) else {}
        reason = str(result.get("message") or route.get("rationale") or "还不能确定要处理的对象。").strip()
        return (
            f"{translated_text('需要先确认整理范围', self.window.language)}。\n"
            f"{reason}\n\n"
            "请选择或直接用自然语言说明：\n"
            "1. 当前文献筛选结果：例如“整理当前论文审核页筛选出的文献”。\n"
            "2. 特定文献：例如“整理 PMID 12345678”或提供 DOI、标题、PDF。\n"
            "3. TCR-pMHC 配对：例如“比较 pair_key=pair_xxx”或提供 CDR3、肽段和 HLA。\n"
            "4. 本地数据查询结果：例如“查询包含 NY-ESO-1 和 HLA-A*02:01 的记录”。\n\n"
            "只说明范围不会修改正式数据库；真正生成的候选结果会进入相应审核入口。"
        )

    def render_result_message(self, result):
        if not isinstance(result, dict):
            return str(result or "任务已完成。")
        status = str(result.get("status", ""))
        if status == "answered":
            return str(result.get("answer", "任务已完成。"))
        if status == "plan":
            plan = result.get("plan")
            if isinstance(plan, dict):
                return f"{result.get('message', '计划已生成。')}\n\n" + self.format_plan_text(plan)
            return f"{result.get('message', '计划已生成。')}\n\n{result.get('plan_text', result.get('plan', ''))}"
        if status == "invalid_plan":
            return (
                "计划生成失败，未执行任何检索、抽取或写入操作。\n\n"
                + str(result.get("message") or "模型返回的计划未通过结构校验。")
            )
        route = result.get("route") if isinstance(result.get("route"), dict) else {}
        if str(route.get("task_type") or "") == "needs_clarification":
            return self._render_scope_clarification(result)
        if str(route.get("task_type") or "") == "search_local" or result.get("local_record_count") is not None:
            return self.render_local_query_result(result)
        message = str(result.get("message", ""))
        records = result.get("records")
        candidates = result.get("candidates")
        proposals = result.get("proposals")
        conflicts = result.get("conflicts")
        source_errors = result.get("source_errors")
        score_ids = result.get("score_proposal_ids")
        label_ids = result.get("label_assignment_ids")
        candidate_observation_ids = result.get("candidate_observation_ids")
        extraction_task_id = result.get("extraction_task_id")
        details = []
        if isinstance(records, list):
            details.append(f"找到 {len(records)} 条记录")
        if result.get("local_record_count") is not None:
            details.append(f"本地命中 {result.get('local_record_count', 0)} 条记录")
            if result.get("local_has_more"):
                details.append("本地结果超过当前页，可继续检索下一页")
        if isinstance(candidates, list) and result.get("queued_count") is None and result.get("processed_count") is None:
            details.append(f"发现 {result.get('discovered_count', len(candidates))} 篇文献，新增 {result.get('new_count', 0)} 篇")
        if result.get("continued"):
            details.append("已从上次分页位置继续检索")
        exhausted_sources = result.get("exhausted_sources")
        if isinstance(exhausted_sources, list) and exhausted_sources:
            details.append("已到末页来源：" + "、".join(str(item) for item in exhausted_sources))
        if result.get("queued_count") is not None:
            details.append(f"加入论文待确认组 {result.get('queued_count', 0)} 篇")
        if result.get("processed_count") is not None:
            details.append(
                f"抽取 {result.get('processed_count', 0)} 篇，跳过 {result.get('skipped_count', 0)} 篇，"
                f"重试 {result.get('retry_count', 0)} 篇，"
                f"失败 {len(result.get('failed', [])) if isinstance(result.get('failed'), list) else 0} 篇"
            )
            if result.get("already_extracted_count") is not None:
                details.append(f"已有完成记录 {result.get('already_extracted_count', 0)} 篇未重复处理")
        if isinstance(proposals, list):
            details.append(f"生成 {len(proposals)} 条字段提案")
        if isinstance(conflicts, list) and conflicts:
            details.append(f"发现 {len(conflicts)} 个冲突项")
        if isinstance(score_ids, list) and score_ids:
            details.append(f"生成 {len(score_ids)} 条评分候选")
        if isinstance(label_ids, list) and label_ids:
            details.append(f"生成 {len(label_ids)} 条标签建议，均保留 AI 置信度和文献证据支持强度")
        if isinstance(candidate_observation_ids, list) and candidate_observation_ids:
            details.append(f"形成 {len(candidate_observation_ids)} 条待确认观察")
        if extraction_task_id:
            details.append(f"已创建论文抽取任务 {extraction_task_id}，等待确认")
        if isinstance(source_errors, list) and source_errors:
            failed_sources = [
                str(item.get("source", "未知来源"))
                for item in source_errors if isinstance(item, dict)
            ]
            if failed_sources:
                details.append("暂时不可用来源：" + "、".join(dict.fromkeys(failed_sources)))
        if result.get("evidence_truncated"):
            details.append("证据文本已截断，不能视为全文完成核对")
        warnings = result.get("score_persistence_warnings")
        if isinstance(warnings, list) and warnings:
            details.append(f"评分候选有 {len(warnings)} 项待补充")
        label_warnings = result.get("label_persistence_warnings")
        if isinstance(label_warnings, list) and label_warnings:
            details.append(f"标签建议有 {len(label_warnings)} 项待补充证据或对象")
        if status == "needs_review":
            prefix = "需要人工确认。"
        elif status == "candidate":
            prefix = "已生成待确认候选。"
        elif status == "paused":
            prefix = "计划已暂停，可在安全检查点恢复。"
        elif status == "cancelled":
            prefix = "任务已停止；已完成的证据和候选结果仍保留。"
        elif status == "awaiting_approval":
            prefix = "任务等待人工确认后继续。"
        elif status == "failed":
            prefix = "任务失败，可检查错误后重试。"
        else:
            prefix = "任务已完成。"
        parts = [message or prefix]
        scope = self._result_scope_summary(result)
        if scope:
            parts.append(f"{translated_text('整理范围', self.window.language)}：{scope}")
        if details:
            parts.append("；".join(details) + "。")
        if status in {"candidate", "needs_review"}:
            review_links = self._review_links_for_result(result)
            if review_links:
                parts.append(
                    f"{translated_text('审核入口', self.window.language)}：正式数据库未被自动修改。请点击以下页面名称确认："
                    + "、".join(review_links)
                    + "。"
                )
            else:
                parts.append(
                    "审核入口：正式数据库未被自动修改。请点击 "
                    "[Agent 控制台（任务确认）](app://route/agent) 查看并确认后续操作。"
                )
        return "\n".join(parts)

    def _review_links_for_result(self, result):
        """Return explicit review destinations for a candidate result."""
        if not isinstance(result, dict):
            return []
        route = result.get("route") if isinstance(result.get("route"), dict) else {}
        task_type = str(route.get("task_type") or "")
        links = []

        def add(label: str, route_key: str) -> None:
            if not any(route_key == existing[0] for existing in links):
                links.append((route_key, f"[{translated_text(label, self.window.language)}](app://route/{route_key})"))

        if result.get("extraction_task_id"):
            add("Agent 控制台（任务确认）", "agent")
        if task_type in {"literature_pipeline", "search_literature", "search_all", "extract_literature", "filter_literature", "queue_literature"} or result.get("candidates"):
            add("论文审核（文献、全文和字段提案）", "paper")
        if result.get("queued_count") is not None:
            add("导入与待确认（确认导入记录）", "import_pending")
        if result.get("candidate_observation_ids") or result.get("proposals"):
            add("发布与审计（候选观察和字段提案）", "publication")
        if result.get("score_proposal_ids"):
            add("真实性评分（六维评分）", "score")
        if result.get("conflicts"):
            add("冲突与重叠（冲突解释）", "conflicts")
        if result.get("pair_key") or task_type in {"compare_observations", "search_pair"}:
            add("配对审核（来源对照）", "pair")
        if not links:
            add("Agent 控制台（任务确认）", "agent")
        return [item[1] for item in links]

    @staticmethod
    def _display_record_value(record, *keys, default="未提供"):
        for key in keys:
            value = record.get(key) if isinstance(record, dict) else None
            if value is not None and str(value).strip() and str(value).strip().lower() not in {"none", "null"}:
                return str(value).strip()
        return default

    def render_local_query_result(self, result):
        """Render local search results as a compact answer for nontechnical users."""
        json_path = self._ensure_result_json_path(result)
        records = result.get("records") if isinstance(result.get("records"), list) else []
        total = result.get("local_record_count")
        try:
            total = int(total) if total is not None else len(records)
        except (TypeError, ValueError):
            total = len(records)
        shown = len(records)
        lines = [str(result.get("message") or "本地数据查询完成。")]
        scope = self._result_scope_summary(result)
        if scope:
            lines.append(f"{translated_text('整理范围', self.window.language)}：{scope}")
        if total > shown:
            lines.append(f"共找到 {total:,} 条记录，本次显示前 {shown:,} 条。")
        else:
            lines.append(f"共找到 {total:,} 条记录。")

        sources = Counter(
            self._display_record_value(item, "source_database", "source_type", default="未知来源")
            for item in records
        )
        if sources:
            source_text = "、".join(f"{name} {count:,} 条" for name, count in sources.most_common(6))
            lines.append("来源：" + source_text + "。")

        if records:
            lines.append("\n示例记录：")
            for index, record in enumerate(records[:6], start=1):
                alpha = self._display_record_value(record, "tcr_alpha_cdr3", default="-")
                beta = self._display_record_value(record, "tcr_beta_cdr3", default="-")
                peptide = self._display_record_value(record, "peptide", default="-")
                mhc = self._display_record_value(record, "mhc_allele", "mhc", default="-")
                source = self._display_record_value(record, "source_database", "source_type", default="未知来源")
                reference = self._display_record_value(record, "source_reference", "pmid", "doi", default="无引用")
                lines.append(
                    f"{index}. TCR α {alpha}；TCR β {beta}；肽段 {peptide}；MHC {mhc}；"
                    f"来源 {source}；引用 {reference}"
                )
            if shown > 6:
                lines.append(f"其余 {shown - 6:,} 条已在数据浏览页显示。")
        if result.get("local_has_more"):
            lines.append("当前结果还有下一页，可继续输入“继续”查看后续记录。")
        links = []
        if json_path:
            json_name = Path(json_path).name
            links.append(f"[打开完整 JSON：{json_name}]({QUrl.fromLocalFile(json_path).toString()})")
        run_id = str(result.get("run_id") or "").strip()
        if run_id:
            links.append(f"[在数据检索中查看结果](data://result/{run_id})")
        if links:
            lines.append("查看：" + " · ".join(links))
        lines.append("本次查询只读本地数据，没有修改数据库；数据浏览页可查看全部字段。")
        return "\n".join(lines)

    def clear_chat(self):
        if self.active_assistant_message_id:
            QMessageBox.information(self, "任务进行中", "当前任务完成后再清空对话。")
            return
        if self.conversation_id:
            archive_agent_conversation(self.conversation_id)
        created = create_agent_conversation("新对话")
        self.conversation_history = []
        self.session_context = {}
        self.trace_view.clear()
        self.trace_current.setText(translated_text("等待任务开始", self.window.language))
        self.trace_next.clear()
        self.run_timer.stop()
        self.active_run_started_at = 0.0
        self.active_run_elapsed_seconds = 0
        self.active_operation_count = 0
        self.active_event_count = 0
        self.run_clock_finished = False
        self.run_summary_button.setVisible(False)
        self.show_execution_details(None)
        self.trace_toggle.setChecked(False)
        self.toggle_trace(False)
        self.chat_status.setText("就绪")
        self.clear_pending_plan()
        self.refresh_conversation_list(created.get("conversation_id", ""))
        self.output.add_message("assistant", "对话已清空。请直接输入新的问题或任务。")

    def clear_pending_plan(self):
        self.pending_plan = None
        self.session_context.pop("pending_plan", None)
        self.plan_editor.clear()
        self.plan_panel.setVisible(False)
        self.pause_plan_button.setEnabled(False)
        self.resume_plan_button.setEnabled(False)
        self._schedule_host_sync()

    def pause_current_plan(self):
        if not isinstance(self.pending_plan, dict):
            return
        plan_id = str(self.pending_plan.get("plan_id", "")).strip()
        if not plan_id:
            return
        try:
            request_plan_pause(plan_id)
            self.pause_plan_button.setEnabled(False)
            self.resume_plan_button.setEnabled(True)
            self.output.add_message("system", f"已请求暂停计划：{plan_id}。当前网络调用结束后会在安全检查点停下。")
        except Exception as exc:
            self.output.add_message("assistant", f"请求暂停计划失败：{exc}")

    def resume_current_plan(self):
        if not isinstance(self.pending_plan, dict):
            return
        plan_id = str(self.pending_plan.get("plan_id", "")).strip()
        if not plan_id:
            return
        try:
            resume_plan(plan_id)
            self.pause_plan_button.setEnabled(False)
            self.resume_plan_button.setEnabled(False)
            self.execute_plan_button.setEnabled(True)
            self.output.add_message("system", f"计划已恢复，可以从未完成阶段继续：{plan_id}")
        except Exception as exc:
            self.output.add_message("assistant", f"恢复计划失败：{exc}")

    def cancel_current_plan(self):
        if not isinstance(self.pending_plan, dict):
            return
        plan_id = str(self.pending_plan.get("plan_id", "")).strip()
        if not plan_id:
            return
        try:
            cancel_plan(plan_id)
            self.pending_plan["plan_status"] = "cancelled"
            self.pause_plan_button.setEnabled(False)
            self.resume_plan_button.setEnabled(False)
            self.cancel_plan_button.setEnabled(False)
            self.execute_plan_button.setEnabled(False)
            self.output.add_message("system", f"计划已取消：{plan_id}。已完成步骤和证据仍保留。")
        except Exception as exc:
            self.output.add_message("assistant", f"取消计划失败：{exc}")

    def restore_latest_plan(self):
        rows = list_execution_plans(1, ["draft", "approved", "failed", "executing", "paused"])
        if not rows:
            self.output.add_message("assistant", "没有可恢复的未完成计划。")
            return
        row = rows[0]
        try:
            plan = json.loads(row.get("plan_json") or "{}")
            route = json.loads(row.get("route_json") or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            self.output.add_message("assistant", "最近计划记录损坏，无法恢复。")
            return
        result = {
            "status": "plan",
            "plan": plan,
            "plan_text": row.get("original_text", ""),
            "edited_plan_text": row.get("edited_text", ""),
            "instruction": row.get("instruction", ""),
            "execution_route": route,
            "plan_id": row.get("plan_id", ""),
            "run_id": row.get("plan_run_id", ""),
            "plan_status": row.get("status", "draft"),
            "message": f"已恢复计划（状态：{row.get('status', 'draft')}）。请检查后执行。",
        }
        self.show_plan_review(result)
        self.show_execution_trace([
            {"stage": "plan", "title": "恢复计划", "detail": f"计划编号：{row.get('plan_id', '')}", "status": "completed"},
        ], row.get("plan_run_id", ""))

    def show_plan_diff(self):
        if not isinstance(self.pending_plan, dict):
            return
        original = self.format_plan_text(self.pending_plan.get("plan", {})).splitlines()
        edited = self.plan_editor.toPlainText().splitlines()
        diff = "\n".join(difflib.unified_diff(original, edited, fromfile="原始计划", tofile="确认计划", lineterm=""))
        self.output.add_message("assistant", diff or "原始计划与当前确认计划没有差异。")

    def show_plan_review(self, result):
        self.pending_plan = result
        plan = result.get("plan")
        edited_text = str(result.get("edited_plan_text") or "").strip()
        if edited_text:
            self.plan_editor.setPlainText(edited_text)
        elif isinstance(plan, dict):
            self.plan_editor.setPlainText(self.format_plan_text(plan))
        else:
            self.plan_editor.setPlainText(str(result.get("plan_text", result.get("plan", ""))))
        # Chat-only experience: keep the plan data for compatibility but do
        # not surface the separate approval panel. Results stay in the chat.
        self.plan_panel.setVisible(False)
        self.execute_plan_button.setEnabled(True)
        status = str(result.get("plan_status", result.get("status", "draft")))
        self.pause_plan_button.setEnabled(status == "executing")
        self.resume_plan_button.setEnabled(status == "paused")
        self.cancel_plan_button.setEnabled(status in {"draft", "approved", "executing", "paused", "failed"})
        self._schedule_host_sync()

    def execute_approved_plan(self):
        if not isinstance(self.pending_plan, dict):
            return
        instruction = str(self.pending_plan.get("instruction") or (self.pending_plan.get("route") or {}).get("query", "")).strip()
        route = self.pending_plan.get("execution_route")
        if not instruction or not isinstance(route, dict):
            self.output.add_message("assistant", "当前计划缺少可执行路由，请重新生成计划。")
            return
        self.execute_plan_button.setEnabled(False)
        self.pause_plan_button.setEnabled(True)
        self.resume_plan_button.setEnabled(False)
        self.progress.hide()  # chat-only: progress is inline in the transcript
        self.chat_status.setText("正在执行已确认计划…")
        self.show_execution_trace([
            {"stage": "plan", "title": "人工确认计划", "detail": "已确认计划，开始按步骤执行", "status": "running"},
        ], self.pending_plan.get("run_id", ""))
        self.worker = Worker(
            run_approved_plan,
            instruction,
            self.plan_editor.toPlainText().strip(),
            route,
            self.pending_plan.get("run_id", ""),
            self.mode_key(),
            self.provider_key(),
            self.model.currentText().strip(),
            self.base_url.text().strip() or None,
            self.protocol.currentData() or "auto",
            self.reasoning_effort.currentData() or "auto",
            self.pending_plan.get("plan") if isinstance(self.pending_plan.get("plan"), dict) else None,
            _emit_event=True,
            _control_callbacks=True,
        )
        self._connect_agent_worker(self.worker)
        self.worker.start()

    def update_chat_status(self, *_args):
        model = self.model.currentText().strip() or "未选择模型"
        effort = self.reasoning_effort.currentData() or "auto"
        self.chat_status.setText(f"{self.provider.currentText()} · {model} · {effort}")

    def toggle_advanced_tasks(self, enabled):
        self.task_label.setVisible(enabled)
        self.task.setVisible(enabled)
        if not enabled:
            index = self.task.findData("general_agent")
            if index >= 0:
                self.task.setCurrentIndex(index)
        self._schedule_host_sync()

    def provider_changed(self, label):
        provider_id = self.provider.currentData() or label
        if provider_id == "codebestie" and not self.base_url.text().strip():
            self.base_url.setText("https://codebestie.org")
        elif provider_id == "openai" and self.base_url.text().strip() == "https://codebestie.org":
            self.base_url.clear()
        elif provider_id == "deepseek":
            # DeepSeek exposes a standard OpenAI-compatible Chat Completions
            # endpoint.  Fill the official values only when the field still
            # holds another provider's default, so a manual override survives.
            current_url = self.base_url.text().strip()
            if not current_url or "codebestie" in current_url.lower():
                self.base_url.setText("https://api.deepseek.com")
            protocol_index = self.protocol.findData("chat_completions")
            if protocol_index >= 0:
                blocker = QSignalBlocker(self.protocol)
                self.protocol.setCurrentIndex(protocol_index)
                del blocker
        current_model = self.model.currentText().strip()
        generic_models = {"", "gpt-5-mini", "gpt-5.6-sol"}
        if provider_id == "deepseek" and current_model not in {"deepseek-chat", "deepseek-reasoner"}:
            blocker = QSignalBlocker(self.model)
            self.model.setCurrentText("deepseek-chat")
            del blocker
        elif current_model in generic_models:
            blocker = QSignalBlocker(self.model)
            self.model.setCurrentText(default_model_for_provider(provider_id))
            del blocker
        self.save_preferences()
        self.update_chat_status()

    def save_preferences(self, *_args):
        self.settings.setValue("agent/provider", self.provider.currentData() or "codebestie")
        self.settings.setValue("agent/model", self.model.currentText().strip())
        self.settings.setValue("agent/protocol", self.protocol.currentData() or "auto")
        self.settings.setValue("agent/reasoning_effort", self.reasoning_effort.currentData() or "auto")
        self.settings.setValue("agent/base_url", self.base_url.text().strip())
        self.settings.setValue("agent/execution_mode", self.execution_mode.currentData() or "execute")

    def task_changed(self, label):
        self.scope.setPlaceholderText(
            "直接描述要做什么，例如：检索 3 篇肿瘤抗原肽文献，或把这份表格整理成图表报告"
        )

    def show_tools(self):
        self.output.setPlainText(json.dumps(get_agent_tool_schemas(), ensure_ascii=False, indent=2))

    def mode_key(self):
        return str(self.mode.currentData() or "candidate")

    def execution_mode_key(self):
        # Simplified chat-only experience: every request goes straight to the
        # general Agent tool loop.  The plan/approval workflow UI is retired.
        return "execute"

    def apply_credentials(self):
        value = self.api_key.text().strip()
        if value:
            os.environ["OPENAI_API_KEY"] = value
            encrypted = _protect_api_key(value)
            if encrypted:
                self.settings.setValue("agent/api_key_dpapi", encrypted)
                self.settings.sync()
                self._saved_api_key = value
                message = "接口密钥已应用并保存到本机"
            else:
                message = "接口密钥已应用到当前会话（本机加密保存不可用）"
            # Connection settings are UI state, not a user turn.  Do not send
            # this status through ChatTranscript.setPlainText(), which records
            # its input as an assistant message and used to flood every
            # conversation with repeated credential notices.
            self.window.statusBar().showMessage(message)
        elif os.getenv("OPENAI_API_KEY"):
            self.window.statusBar().showMessage(
                "本机保存的接口密钥已加载，未覆盖" if self._saved_api_key
                else "当前会话已存在接口密钥，未覆盖"
            )
        else:
            self.window.statusBar().showMessage("未提供接口密钥")

    @staticmethod
    def _environment_value(*names: str) -> str:
        for name in names:
            value = str(os.getenv(name, "") or "").strip()
            if value:
                return value
        return ""

    @staticmethod
    def _ccswitch_or_openai_value(ccswitch_name: str, *openai_names: str) -> str:
        """Prefer the active CCSwitch profile over stale OpenAI variables."""
        switch_value = str(os.getenv(ccswitch_name, "") or "").strip()
        if switch_value:
            return switch_value
        return AgentPage._environment_value(*openai_names)

    def load_environment_settings(self):
        """Apply a CCSwitch/OpenAI-compatible environment profile explicitly."""
        ccswitch_profile = load_ccswitch_profile()
        provider = self._ccswitch_or_openai_value("CCSWITCH_PROVIDER", "OPENAI_PROVIDER")
        model = self._ccswitch_or_openai_value("CCSWITCH_MODEL", "OPENAI_MODEL")
        base_url = self._ccswitch_or_openai_value("CCSWITCH_BASE_URL", "OPENAI_BASE_URL", "OPENAI_API_BASE")
        protocol = self._ccswitch_or_openai_value("CCSWITCH_PROTOCOL", "OPENAI_PROTOCOL")
        reasoning = self._ccswitch_or_openai_value("CCSWITCH_REASONING_EFFORT", "OPENAI_REASONING_EFFORT")
        key = self._ccswitch_or_openai_value("CCSWITCH_API_KEY", "OPENAI_API_KEY")
        if ccswitch_profile.get("status") == "ok":
            provider = provider or str(ccswitch_profile.get("provider") or "")
            model = model or str(ccswitch_profile.get("model") or "")
            base_url = base_url or str(ccswitch_profile.get("base_url") or "")
            protocol = protocol or str(ccswitch_profile.get("protocol") or "")
            reasoning = reasoning or str(ccswitch_profile.get("reasoning_effort") or "")
            key = key or str(ccswitch_profile.get("api_key") or "")
        changed: list[str] = []

        if provider:
            provider_aliases = {
                "codebestie": "codebestie", "code bestie": "codebestie",
                "openai": "openai", "openai_official": "openai",
                "custom": "custom_compatible", "custom_compatible": "custom_compatible",
            }
            provider_key = provider_aliases.get(provider.lower(), provider)
            index = self.provider.findData(provider_key)
            if index >= 0:
                self.provider.setCurrentIndex(index)
                changed.append("服务商")
        if model:
            self.model.setCurrentText(model)
            changed.append("模型")
        if base_url:
            self.base_url.setText(normalize_openai_base_url(base_url))
            changed.append("接口地址")
        if protocol:
            try:
                protocol = str(protocol).strip().lower()
                index = self.protocol.findData(protocol)
                if index >= 0:
                    self.protocol.setCurrentIndex(index)
                    changed.append("协议")
            except Exception:
                pass
        if reasoning:
            try:
                index = self.reasoning_effort.findData(normalize_reasoning_effort(reasoning))
                if index >= 0:
                    self.reasoning_effort.setCurrentIndex(index)
                    changed.append("思考强度")
            except ValueError:
                pass
        if key:
            os.environ["OPENAI_API_KEY"] = key
            self.api_key.clear()
            changed.append("当前进程密钥")
        if changed:
            self.save_preferences()
            self.update_chat_status()
            profile_name = str(ccswitch_profile.get("profile_name") or "").strip()
            suffix = f"（CCSwitch：{profile_name}）" if profile_name else ""
            self.window.statusBar().showMessage("已载入 CCSwitch/环境配置" + suffix + "：" + "、".join(changed))
        else:
            self.window.statusBar().showMessage(
                "未检测到 OPENAI_*、CCSWITCH_* 或 CCSwitch 当前档案；请先启动 CCSwitch 或填写接口设置。"
            )

    def test_connection(self):
        self.apply_credentials()
        if not os.getenv("OPENAI_API_KEY"):
            self.output.setPlainText("未检测到接口密钥，请先填写密钥并点击应用密钥。")
            return
        self.test_connection_button.setEnabled(False)
        self.output.setPlainText("正在测试服务连接...")
        self.connection_worker = Worker(
            test_provider_connection,
            self.provider_key(),
            self.model.currentText().strip(),
            self.base_url.text().strip() or None,
            self.protocol.currentData() or "auto",
            self.reasoning_effort.currentData() or "auto",
        )
        self.connection_worker.completed.connect(self.connection_done)
        self.connection_worker.failed.connect(self.connection_failed)
        self.connection_worker.start()

    def connection_done(self, result):
        self.test_connection_button.setEnabled(True)
        self.output.setPlainText(json.dumps(result, ensure_ascii=False, indent=2))
        self.window.statusBar().showMessage("服务连接测试成功")

    def load_models(self):
        self.apply_credentials()
        if not os.getenv("OPENAI_API_KEY"):
            self.output.setPlainText("未检测到接口密钥，请先填写密钥并点击应用密钥。")
            return
        self.models_button.setEnabled(False)
        self.output.setPlainText("正在读取服务端模型列表...")
        self.models_worker = Worker(
            list_provider_models,
            os.getenv("OPENAI_API_KEY"),
            self.base_url.text().strip() or None,
            self.provider_key(),
        )
        self.models_worker.completed.connect(self.models_loaded)
        self.models_worker.failed.connect(self.models_failed)
        self.models_worker.start()

    def models_loaded(self, result):
        self.models_button.setEnabled(True)
        models = [str(item) for item in result.get("models", [])]
        # If the gateway only exposed /v1/models, keep the discovered API
        # root so subsequent chat requests use the same route. This handles
        # users pasting a host URL while still preserving custom prefixes.
        discovered_url = str(result.get("url", "") or "")
        if discovered_url.lower().endswith("/v1/models"):
            discovered_base = discovered_url[:-len("/models")].rstrip("/")
            if discovered_base and normalize_openai_base_url(self.base_url.text()) != discovered_base:
                self.base_url.setText(discovered_base)
        current = self.model.currentText().strip()
        if current and current not in models:
            # Keep a manually entered model visible even when the service
            # returns a scoped list for the current API key/channel.
            models.append(current)
        blocker = QSignalBlocker(self.model)
        self.model.clear()
        self.model.addItems(models)
        self.model.setCurrentText(current if current in models else (models[0] if models else current))
        del blocker
        self.save_preferences()
        self.output.setPlainText(json.dumps(result, ensure_ascii=False, indent=2))
        if result.get("status") == "fallback":
            self.window.statusBar().showMessage("服务商未提供模型列表，已保留预设模型；请点击测试连接验证")
        else:
            provider_count = len(result.get("provider_models", []))
            self.window.statusBar().showMessage(
                f"已读取服务端 {provider_count} 个模型，并保留 {len(models)} 个可测试预设"
            )

    def models_failed(self, error):
        self.models_button.setEnabled(True)
        self.output.setPlainText(f"读取模型列表失败：\n{error}\n\n仍可在模型框中手动输入服务商提供的模型 ID。")
        self.window.statusBar().showMessage("读取模型列表失败")

    def connection_failed(self, error):
        self.test_connection_button.setEnabled(True)
        self.output.setPlainText(f"服务连接测试失败：\n{error}")
        self.window.statusBar().showMessage("服务连接测试失败")

    def enqueue(self):
        self.apply_credentials()
        scope = self.scope.toPlainText().strip()
        if not scope:
            QMessageBox.warning(self, "缺少任务范围", "请填写任务范围。")
            return
        context = {
            "scope": scope,
            "base_url": self.base_url.text().strip(),
            "protocol": self.protocol.currentData() or "auto",
            "reasoning_effort": self.reasoning_effort.currentData() or "auto",
            "execution_mode": self.execution_mode_key(),
            "session_context": dict(self.session_context),
            "conversation": list(self.conversation_history[-8:]),
        }
        provider = self.provider_key()
        task_id = enqueue_task(self.task.currentData() or self.task.currentText(), context, self.mode_key(), provider, self.resolved_model())
        self.output.setPlainText(json.dumps({"task_id": task_id, "status": "queued"}, ensure_ascii=False, indent=2))
        self.window.statusBar().showMessage("任务已加入队列")

    def _finish_local_command(self, instruction: str, answer: str, detail: str) -> bool:
        """Record a UI-only natural-language command without calling the model.

        Navigation, presentation settings and cancellation belong to the
        desktop shell rather than the paper Agent. Keeping them here makes
        the chat a complete command surface while preventing model text from
        invoking arbitrary Qt methods.
        """
        self.output.add_message("user", instruction)
        self.output.add_message("assistant", answer)
        self.conversation_history.append({"role": "user", "content": instruction[:4000]})
        self.conversation_history.append({"role": "assistant", "content": answer[:4000]})
        trace = [
            {"stage": "local", "title": "执行界面命令", "detail": detail, "status": "completed"},
        ]
        self.active_trace = trace
        self.show_execution_trace(trace)
        self.show_execution_details({"status": "completed", "message": answer, "execution_trace": trace})
        self.chat_status.setText("已完成")
        self.window.statusBar().showMessage(answer[:180], 5000)
        return True

    def _handle_local_command(self, instruction: str) -> bool:
        """Handle safe desktop commands expressed in the Agent composer.

        Data operations continue through ``run_natural_language_task`` and its
        audited backend routes. This bridge covers commands whose effect is
        purely local to the running window, so users do not need to leave the
        conversation to navigate, refresh, change language or stop work.
        """
        raw = str(instruction or "").strip()
        compact = re.sub(r"\s+", "", raw.lower())
        if not compact:
            return False

        # A stop/pause command must be checked before the running-message
        # guard in ``run``; otherwise the composer cannot control a task that
        # currently owns the transcript slot.
        stop_markers = (
            "停止当前任务", "停止当前运行", "取消当前任务", "终止当前任务",
            "停止抽取", "停止检索", "stopcurrent", "cancelcurrent", "stoptask",
        )
        pause_markers = ("暂停当前任务", "暂停当前运行", "暂停抽取", "pausecurrent", "pausetask")
        if any(marker in compact for marker in stop_markers):
            stopped = self.stop_active_task()
            if not stopped:
                return self._finish_local_command(raw, "当前没有正在运行的可停止任务。", "检查当前 Worker 状态")
            return self._finish_local_command(raw, "已请求停止当前任务；已完成的证据和候选结果会保留。", "已向当前 Worker 发送取消请求")
        if any(marker in compact for marker in pause_markers):
            worker = getattr(self, "worker", None)
            if isinstance(worker, QThread) and worker.isRunning():
                worker.request_pause()
                return self._finish_local_command(raw, "已请求暂停当前任务，当前网络调用结束后会在安全检查点暂停。", "已向当前 Worker 设置暂停标记")
            paper_page = getattr(self.window, "paper_page", None)
            if paper_page is not None and callable(getattr(paper_page, "pause_batch_extract", None)):
                paper_page.pause_batch_extract()
                return self._finish_local_command(raw, "已请求暂停论文批量任务。", "调用论文批量任务暂停入口")
            return self._finish_local_command(raw, "当前没有正在运行的可暂停任务。", "检查当前 Worker 状态")

        # Session commands are deliberately local and do not require a key.
        if any(marker in compact for marker in ("清空对话", "清除对话", "clearchat")):
            if self.active_assistant_message_id:
                return self._finish_local_command(raw, "当前任务仍在运行，完成或停止后才能清空对话。", "拒绝在运行中清空会话")
            self.clear_chat()
            return True
        if any(marker in compact for marker in ("新建对话", "新对话", "newconversation", "newchat")):
            if self.active_assistant_message_id:
                return self._finish_local_command(raw, "当前任务仍在运行，完成或停止后才能新建对话。", "拒绝在运行中切换会话")
            self.new_conversation()
            return self._finish_local_command(raw, "已新建对话。", "调用本地会话创建入口")

        # Language and connection controls affect only the local workbench.
        if any(marker in compact for marker in ("切换英文", "英文界面", "使用英文", "switchtoenglish", "englishui")):
            self.window.set_language("en")
            return self._finish_local_command(raw, "已切换为英文界面。", "更新工作台语言设置")
        if any(marker in compact for marker in ("切换中文", "中文界面", "使用中文", "switchtochinese", "chineseui")):
            self.window.set_language("zh")
            return self._finish_local_command(raw, "已切换为中文界面。", "更新工作台语言设置")
        if any(marker in compact for marker in ("测试连接", "检查接口", "testconnection")):
            self.toggle_settings()
            self.test_connection()
            return self._finish_local_command(raw, "已开始测试当前模型接口，结果会显示在连接设置中。", "调用本地接口测试入口")
        if any(marker in compact for marker in ("读取可用模型", "列出模型", "获取模型列表", "listmodels", "loadmodels")):
            self.toggle_settings()
            self.load_models()
            return self._finish_local_command(raw, "已开始读取服务商支持的模型列表。", "调用本地模型列表入口")
        if any(marker in compact for marker in ("查看工具接口", "列出工具", "showtools", "listtools")):
            self.toggle_settings()
            self.show_tools()
            return self._finish_local_command(raw, "已打开当前 Agent 工具接口清单。", "调用本地工具清单入口")
        if any(marker in compact for marker in ("打开数据库目录", "打开数据库文件夹", "opendatabasedirectory")):
            page = getattr(self.window, "settings_page", None)
            if page is not None and callable(getattr(page, "open_database_directory", None)):
                page.open_database_directory()
                return self._finish_local_command(raw, "已打开本地数据库目录。", "调用设置页数据库目录入口")

        # Explicit navigation commands are kept separate from search commands
        # so “查询数据” still reaches the audited local-search route.
        navigation_aliases = (
            (("首页", "概览", "dashboard", "home"), "dashboard", "首页"),
            (("智能助手", "agent", "对话页", "聊天页"), "agent", "智能助手"),
            (("导入页", "导入数据页", "importpage", "打开导入"), "import", "导入与待确认"),
            (("数据检索页", "数据浏览页", "打开数据检索", "打开数据浏览", "datapage"), "data", "数据检索"),
            (("配对审核页", "观察组审核", "打开配对审核", "pairpage"), "pair", "配对审核"),
            (("论文审核页", "论文证据页", "打开论文审核", "打开论文证据", "paperpage"), "paper", "论文证据"),
            (("评分审核页", "真实性评分页", "打开评分审核", "scorepage"), "score", "评分审核"),
            (("发布审核页", "候选审核页", "打开发布审核", "reviewpage", "publicationpage"), "publication", "发布审核"),
            (("任务队列页", "打开任务队列", "任务管理页", "taskspage"), "tasks", "任务队列"),
            (("设置页", "打开设置", "系统设置", "settingspage"), "settings", "设置"),
        )
        navigation_words = ("打开", "进入", "切换到", "显示", "查看", "go", "open", "switch")
        if any(word in compact for word in navigation_words):
            for aliases, route, label in navigation_aliases:
                if any(alias in compact for alias in aliases):
                    self.window.open_route(route)
                    return self._finish_local_command(raw, f"已打开{label}页面。", f"切换工作台路由：{route}")

        if any(marker in compact for marker in ("刷新当前页", "刷新页面", "重新加载当前页", "refreshcurrent", "refreshpage")):
            current_host = self.window.stack.currentWidget()
            current_page = None
            for route, host in getattr(self.window, "route_hosts", {}).items():
                if host is current_host:
                    current_page = getattr(self.window, "route_pages", {}).get(route)
                    break
            refreshed = False
            for method_name in ("refresh", "refresh_literature_cache", "refresh_label_management", "refresh_studies"):
                method = getattr(current_page, method_name, None) if current_page is not None else None
                if callable(method):
                    method()
                    refreshed = True
                    break
            return self._finish_local_command(
                raw,
                "已刷新当前页面。" if refreshed else "当前页面没有可调用的刷新动作。",
                "调用当前路由的刷新入口" if refreshed else "当前路由未提供刷新入口",
            )

        if any(marker in compact for marker in ("显示执行过程", "查看执行过程", "展开执行过程", "showtrace", "showexecution")):
            return self._finish_local_command(raw, "执行过程已改为在对话中实时显示，无需单独展开。", "内联进度提示")
        if any(marker in compact for marker in ("显示连接设置", "打开连接设置", "显示高级设置", "showsettings")):
            if not self.settings_panel.isVisible():
                self.toggle_settings()
            return self._finish_local_command(raw, "已展开连接与任务设置。", "展开 Agent 设置面板")

        return False

    def choose_attachments(self):
        paths, _selected = QFileDialog.getOpenFileNames(
            self, "加入对话附件", "",
            "数据与文档 (*.xlsx *.xls *.csv *.tsv *.txt *.md *.json *.docx *.pdf *.png *.jpg *.jpeg);;所有文件 (*.*)",
        )
        if paths:
            self.add_attachments(paths)

    def _update_attachment_label(self):
        label = getattr(self, "attachment_label", None)
        if label is not None:
            count = len(self.attachments)
            label.setText(f"{count} 个附件" if count else "")
            label.setToolTip(
                "\n".join(item.get("name", "") for item in self.attachments) if count else ""
            )
        clear = getattr(self, "clear_attach_button", None)
        if clear is not None:
            clear.setVisible(bool(self.attachments))

    def add_attachments(self, paths):
        added = []
        rejected = []
        directory = workspace.ensure_workspace() / "attachments" / time.strftime("%Y%m%d")
        directory.mkdir(parents=True, exist_ok=True)
        for raw in paths:
            source = Path(str(raw or ""))
            try:
                if not source.is_file():
                    rejected.append(str(source.name))
                    continue
                if source.stat().st_size > 50 * 1024 * 1024:
                    rejected.append(f"{source.name}（超过 50 MB）")
                    continue
                name = re.sub(r"[^A-Za-z0-9\u4e00-\u9fff._-]+", "_", source.name)[:120] or "attachment"
                target = directory / name
                counter = 1
                while target.exists():
                    target = directory / f"{counter}_{name}"
                    counter += 1
                shutil.copy2(str(source), str(target))
                relative = workspace.relative_path(target)
                self.attachments.append({
                    "path": relative, "name": source.name,
                    "size": str(target.stat().st_size), "suffix": target.suffix.lower(),
                })
                workspace.record_artifact(target, "attachment", {
                    "action": "chat_attachment", "original_name": source.name,
                })
                added.append(source.name)
            except Exception as exc:
                rejected.append(f"{source.name}（{exc}）")
        if added:
            self.scope.insertPlainText("\n" + "\n".join(f"[附件] {name}" for name in added))
            self._update_attachment_label()
            self.window.statusBar().showMessage(f"已加入附件：{'、'.join(added)}", 5000)
        if rejected:
            QMessageBox.warning(self, "附件未加入", "以下文件无法加入：\n" + "\n".join(rejected))

    def clear_attachments(self):
        self.attachments = []
        self._update_attachment_label()

    def _start_next_queued(self):
        if self.active_assistant_message_id or not self._queued_requests:
            return
        request = self._queued_requests.pop(0)
        remaining = len(self._queued_requests)
        if remaining:
            self.chat_status.setText(f"处理中 · 还有 {remaining} 项排队")
        QTimer.singleShot(0, lambda value=request: self._execute_request(value))

    def run(self):
        self.apply_credentials()
        scope = self.scope.toPlainText().strip()
        if not scope and not self.attachments:
            QMessageBox.warning(self, "缺少任务范围", "请填写任务范围，或拖入一个附件。")
            return
        if scope and self._handle_local_command(scope):
            self.scope.clear()
            self.clear_attachments()
            return
        attachments = list(self.attachments)
        request = {"scope": scope, "attachments": attachments}
        display = scope or "请分析我上传的附件。"
        if attachments:
            display += "\n" + "\n".join(f"[附件] {item.get('name') or item.get('path')}" for item in attachments)
        self.output.add_message("user", display)
        self.conversation_history.append({"role": "user", "content": display[:4000]})
        self.scope.clear()
        self.clear_attachments()
        if self.active_assistant_message_id:
            # The transcript has one live assistant slot; keep its identity
            # intact and run the next request as soon as it finishes.
            self._queued_requests.append(request)
            self.chat_status.setText(f"排队中 · {len(self._queued_requests)} 项")
            self.window.statusBar().showMessage(
                f"任务已排队，当前任务完成后自动执行（队列 {len(self._queued_requests)}）", 5000
            )
            return
        self._execute_request(request)

    def _execute_request(self, request: dict):
        scope = str((request or {}).get("scope") or "").strip()
        attachments = list((request or {}).get("attachments") or [])
        if attachments:
            self.session_context["attachments"] = attachments
            if self.conversation_id:
                update_agent_conversation(self.conversation_id, session_context=self.session_context)
        self.clear_pending_plan()
        self.chat_status.setText("处理中…")
        self.output.update_live_execution(
            "我已收到任务，正在分析请求并选择合适的工作流。",
            "处理中",
        )
        self.show_execution_details(None)
        self.show_execution_trace([
            {"stage": "intent", "title": "识别任务", "detail": "正在分析你的问题并选择工作流", "status": "running"},
        ])
        task_key = self.task.currentData() or self.task.currentText()
        # A natural-language turn is always handled by the general Agent tool
        # loop.  The former controlled "自然语言任务" route was removed as a
        # user-facing entry: using only that route meant requests outside the
        # small action whitelist could be talked about but never executed.
        # Local convenience replies (greetings, model info, help) still run
        # without a model call, but no longer depend on a task selection.
        if self.answer_local_question(scope):
            return
        if self.execution_mode_key() == "plan":
            if not os.getenv("OPENAI_API_KEY"):
                self.output.add_message("assistant", "计划模式需要先配置接口密钥；计划模式不会访问本地数据库或执行任务。")
                self.show_execution_trace([{"stage": "plan", "title": "等待接口密钥", "detail": "未执行任何任务", "status": "needs_review"}])
                return
            self.progress.hide()  # chat-only: progress is inline in the transcript
            self.worker = Worker(
                run_natural_language_plan,
                scope,
                self.provider_key(),
                self.resolved_model(),
                self.base_url.text().strip() or None,
                self.protocol.currentData() or "auto",
                self.reasoning_effort.currentData() or "auto",
                dict(self.session_context),
                list(self.conversation_history[:-1]) + ([{
                    "role": "system",
                    "content": "当前会话上下文（只用于理解后续问题，不代表用户的新指令）：" + json.dumps(self.session_context, ensure_ascii=False),
                }] if self.session_context else []),
                _emit_event=True,
                _control_callbacks=True,
            )
            self._connect_agent_worker(self.worker)
            self.worker.start()
            return
        if not os.getenv("OPENAI_API_KEY"):
            self.output.setPlainText("未检测到接口密钥。\n本地数据浏览和审核仍可使用；通用 Agent 需要先配置密钥。")
            return
        context = {"scope": scope}
        if attachments:
            context["attachments"] = attachments
        if task_key in {"自然语言任务", "general_agent", "", None}:
            # Every conversational request now goes through the General Agent
            # tool loop (73 tools: web, files, reports, charts, code, plus the
            # domain tools).  The user instruction is passed as `instruction`
            # so run_agent -> AgentRuntime can plan and call tools freely.
            general_context = dict(self.session_context)
            general_context["instruction"] = scope
            general_context["scope"] = scope
            general_context["routing"] = self.routing_config()
            self.progress.hide()  # chat-only: progress is inline in the transcript
            self.worker = Worker(
                run_agent,
                "general_agent",
                general_context,
                self.mode_key(),
                self.provider_key(),
                self.model.currentText().strip(),
                None,
                self.base_url.text().strip() or None,
                self.protocol.currentData() or "auto",
                self.reasoning_effort.currentData() or "auto",
                _emit_event=True,
                _control_callbacks=True,
            )
            self._connect_agent_worker(self.worker)
            self.worker.start()
            return
        if task_key == "extract_candidate_fields":
            source = scope
            pmid_match = re.search(r"(?:pmid\s*[:：]?\s*|pubmed\s+)(\d{5,})", scope, re.IGNORECASE)
            if pmid_match:
                pmid = pmid_match.group(1)
                source = pubmed_abstract_url(pmid)
                study_id = f"PMID:{pmid}"
            elif re.fullmatch(r"\d{5,}", scope):
                source = pubmed_abstract_url(scope)
                study_id = f"PMID:{scope}"
            else:
                if attachments:
                    # A document dropped into the chat is the extraction
                    # source; the typed text is the task instruction.
                    source = attachments[0].get("path") or source
                study_id = f"LOCAL:{Path(source).name}" if "://" not in source else ""
            self.progress.hide()  # chat-only: progress is inline in the transcript
            self.worker = Worker(
                extract_candidate_fields_from_document,
                source,
                study_id,
                self.mode_key(),
                self.provider_key(),
                self.resolved_model(),
                self.base_url.text().strip() or None,
                self.protocol.currentData() or "auto",
                [],
                "",
                self.reasoning_effort.currentData() or "auto",
                conversation_id=self.conversation_id,
                _emit_event=True,
                _control_callbacks=True,
            )
            self._connect_agent_worker(
                self.worker,
                completed_slot=self.done_document_extraction,
                failed_slot=self.fail,
            )
            self.worker.start()
            return
        if task_key == "compare_observations":
            context["observations"] = get_pair_group(scope, 100)
            if not context["observations"]:
                self.output.setPlainText(
                    "compare_observations 需要填写真实的 pair_key。\n"
                    "当前范围没有匹配到观察记录，因此没有可供智能助手比较的数据。\n"
                    "如需测试论文抽取，请将任务切换为 extract_candidate_fields，并填写 PDF 路径。"
                )
                self.window.statusBar().showMessage("未找到可比较的观察记录")
                return
        context["routing"] = self.routing_config()
        self.progress.hide()  # chat-only: progress is inline in the transcript
        self.worker = Worker(
            run_agent,
            task_key,
            context,
            self.mode_key(),
            self.provider_key(),
            self.model.currentText().strip(),
            None,
            self.base_url.text().strip() or None,
            self.protocol.currentData() or "auto",
            self.reasoning_effort.currentData() or "auto",
            _emit_event=True,
            _control_callbacks=True,
        )
        self._connect_agent_worker(self.worker)
        self.worker.start()

    @staticmethod
    def looks_like_underspecified_request(text):
        """Detect actionable but target-free requests before calling the router."""
        value = str(text or "").lower().replace(" ", "")
        if is_literature_search_request(value):
            return False
        action_words = (
            "查询", "查找", "搜索", "找", "找出", "处理", "抽取", "提取", "评分", "评估",
            "合并", "补充证据", "核对", "比较", "导入", "检索", "审核", "整理", "分析",
            "挖掘", "收集", "归类", "分类", "建立", "找一下", "帮我", "我想", "需要",
            "search", "find", "extract", "score", "merge", "review", "analy", "mine", "collect",
            "help", "want", "need",
        )
        identifiers = (
            r"pmid[:：]?\s*\d{5,}", r"10\.\d{4,9}/\S+", r"pair[_ -]?\w{6,}",
            r"[A-Z][A-Z0-9]{4,}", r"[A-Z][A-Z0-9*:_-]{4,}", r"[A-Za-z]:\\",
            r"\.pdf\b", r"\.txt\b", r"record[_ -]?id",
        )
        if not any(word in value for word in action_words):
            return False
        import re as _re
        return not any(_re.search(pattern, value, flags=_re.IGNORECASE) for pattern in identifiers)

    def answer_local_question(self, question):
        normalized = question.lower().replace(" ", "")
        action_markers = (
            "检索", "搜索", "查找", "查询", "找文献", "找论文", "抽取", "提取", "评分",
            "比较", "导入", "执行", "处理", "分析", "挖掘", "search", "find", "extract",
            "score", "compare", "import", "run",
        )
        explanation_markers = ("如何", "怎么", "为什么", "是什么", "能否", "是否", "what", "how", "why", "can")
        # A greeting or model question may precede a real task. Do not let a
        # local convenience reply swallow the actionable part of the request.
        if any(marker in normalized for marker in action_markers) and not any(
            marker in normalized for marker in explanation_markers
        ):
            return False
        model_words = ("什么模型", "哪个模型", "当前模型", "模型是什么", "你是谁", "你是哪个")
        if any(word in normalized for word in model_words):
            answer = (
                f"当前桌面智能助手配置为：\n服务提供方：{self.provider.currentText()}\n"
                f"模型：{self.model.currentText().strip()}\n接口地址：{self.base_url.text().strip() or '官方默认地址'}\n\n"
                "这是当前工作台选择的模型标识；中转服务可能在服务端进一步路由。"
            )
            detail = "已直接返回当前服务提供方和模型设置"
        elif any(word in normalized for word in ("你好", "您好", "hello", "hi")):
            answer = "你好。我可以检索和整理肿瘤抗原肽信息，提取肽序列、来源、呈递、免疫反应、功能和实验依据，并把结果放入待确认组。TCR、MHC/HLA 等信息会作为可选关联保留。"
            detail = "已在本地完成问候响应"
        elif any(word in normalized for word in ("能做什么", "可以做什么", "有什么功能", "帮助", "help", "whatcanyoudo", "whatisyourfunction")):
            answer = (
                "你可以直接用自然语言描述任务，例如：\n"
                "• 检索 TCR-pMHC 肿瘤文献\n"
                "• 查询本地包含某个肽或 HLA 的记录\n"
                "• 比较同一配对的跨来源结果\n"
                "• 从 PMID 或 PDF 抽取候选字段\n"
                "• 给记录生成六维真实性评分建议\n\n"
                "检索和查询结果先显示为候选或待确认数据，不会无证据修改正式库。"
            )
            detail = "已返回工作台功能说明"
        elif any(word in normalized for word in ("如何检索", "怎么检索", "文献数据", "文献检索", "检索文献", "如何搜索文献")):
            answer = (
                "你不需要自己写复杂检索式。直接输入‘检索 TCR-pMHC 肿瘤文献’即可。\n\n"
                "工作台会依次查询 PubMed、Europe PMC、Crossref 和 OpenAlex，合并 PMID、DOI 或标题相同的结果，"
                "再按 TCR、肽、MHC/HLA、开放全文和期刊标签筛选。新结果先进入待确认组；只有人工确认后，"
                "才会抽取论文证据或发布到正式数据库。点击‘继续检索’可以从上次分页位置获取下一批。"
            )
            detail = "已返回简化的文献检索流程说明"
        elif any(word in normalized for word in ("为什么要这样做", "为什么要检索", "为什么要评分", "为什么要人工确认", "为什么需要证据")):
            answer = (
                "因为同一条 TCR-pMHC 关系可能来自多个数据库、论文或实验，字段可能缺失，结果方向也可能冲突。"
                "工作台把原始记录、论文定位、候选提案和人工审核分开保存，避免模型把摘要中的推测直接写成事实。"
                "真实性评分只反映来源和证据质量，不等同于结合强度、功能强弱或治疗价值。"
            )
            detail = "已返回数据真实性和人工审核的原因"
        elif any(word in normalized for word in ("什么是tcr", "什么是pmhc", "什么是tcrpmhc", "tcrpmhc是什么", "tcr-pmhc是什么")):
            answer = (
                "TCR-pMHC 是 T 细胞受体（TCR）识别肽-MHC 复合物（pMHC）的三者关系。数据库中的一条观察通常至少要能"
                "对应 TCR 链或 CDR3、肽段、MHC/HLA 以及来源和实验结果。缺少其中一项时仍可保留原始记录，但不能把它当作"
                "三者关系已经被完整验证。"
            )
            detail = "已返回 TCR-pMHC 基本概念说明"
        elif any(word in normalized for word in ("可信度评分", "真实性评分", "六维评分", "怎么评分", "如何评分")):
            answer = (
                "当前六个真实性维度各为 0–3 分：来源可追溯性、TCR/肽/MHC 身份完整性、三者关联确定性、结果与原文一致性、"
                "实验方法信息完整性、独立验证程度。初始值 1 只表示待审核，不能直接当作正式结论；正式评分必须关联证据编号和定位，"
                "并经过人工确认。"
            )
            detail = "已返回六维真实性评分规则"
        else:
            return False
        self.output.add_message(
            "assistant",
            answer
        )
        self.conversation_history.append({"role": "assistant", "content": answer[:4000]})
        local_trace = [
            {"stage": "local", "title": "读取本地配置", "detail": "未调用远程模型，未访问数据库", "status": "completed"},
            {"stage": "answer", "title": "生成回答", "detail": detail, "status": "completed"},
        ]
        self.active_trace = local_trace
        self.show_execution_trace(local_trace)
        if self.last_message_id:
            save_agent_message(
                self.conversation_id, "assistant", answer,
                message_id=self.last_message_id, status="completed", execution_trace=local_trace,
            )
        # A local answer never starts a worker, so it must close the same
        # surface a completed run closes. Otherwise the composer stays on
        # “处理中…” and the next request looks like it was never accepted.
        self.progress.hide()
        self.stop_run_clock()
        self.window.set_operation_stop_enabled(False)
        self.send_button.setEnabled(True)
        self._set_running_state(False)
        self.active_assistant_message_id = ""
        self._assistant_status = "answered"
        self.chat_status.setText("已完成")
        self.update_run_summary()
        self.window.statusBar().showMessage("已回答本地问题")
        return True

    def provider_key(self):
        return str(self.provider.currentData() or "openai")

    def done(self, result):
        if not isinstance(result, dict):
            result = {"status": "completed", "message": str(result or "任务已完成。")}
        result_status = str(result.get("status") or "completed").strip().lower()
        if result_status not in {"completed", "candidate", "needs_review", "answered", "plan", "invalid_plan", "paused", "cancelled", "awaiting_approval"}:
            result_status = "completed"
        self.progress.hide()
        self.stop_run_clock()
        self.window.set_operation_stop_enabled(False)
        self.send_button.setEnabled(True)
        self._set_running_state(False)
        self._assistant_status = result_status
        self.update_run_summary()
        if isinstance(result, dict) and isinstance(result.get("execution_trace"), list):
            # The live callback can contain source-by-source search and
            # download events that the compact backend result omits. Keep the
            # richer live trace when it has more detail so completion does not
            # collapse the user's view back to three summary lines.
            result_trace = list(result.get("execution_trace") or [])
            if len(result_trace) > len(self.active_trace):
                self.active_trace = result_trace
        rendered = self.render_result_message(result)
        if isinstance(result, dict):
            # Persist the summary counters with the structured result so the
            # same conversation can restore its collapsed run bar later.
            result["run_elapsed_seconds"] = int(self.active_run_elapsed_seconds or 0)
            result["operation_count"] = int(self.active_operation_count or 0)
            result["event_count"] = int(self.active_event_count or len(self.active_trace))
            result_run_id = str(result.get("run_id") or "").strip()
            if result_run_id:
                self._result_cache[result_run_id] = result
        self.output.clear_live_execution()
        self.output.add_message("assistant", rendered)
        self.conversation_history.append({"role": "assistant", "content": rendered[:4000]})
        if isinstance(result, dict):
            route = result.get("route") if isinstance(result.get("route"), dict) else {}
            if result.get("search_id"):
                self.session_context["search_id"] = str(result.get("search_id"))
            if result.get("local_next_offset") is not None:
                self.session_context["local_offset"] = int(result.get("local_next_offset") or 0)
            if isinstance(result.get("candidate_ids"), list):
                self.session_context["candidate_ids"] = [
                    str(item) for item in result.get("candidate_ids", []) if str(item).strip()
                ]
            if route.get("task_type"):
                self.session_context["last_task_type"] = str(route.get("task_type"))
            route_query = route.get("query") or route.get("document_path")
            if result.get("query") or route_query:
                self.session_context["last_query"] = str(result.get("query") or route_query)
        if result_status == "plan":
            self.show_plan_review(result)
            self.session_context["pending_plan"] = {
                key: result.get(key) for key in (
                    "status", "plan", "plan_text", "edited_plan_text", "instruction",
                    "execution_route", "plan_id", "run_id", "plan_status", "message",
                ) if result.get(key) is not None
            }
        elif result_status == "paused":
            if isinstance(self.pending_plan, dict):
                self.pending_plan["plan_status"] = "paused"
                self.pause_plan_button.setEnabled(False)
                self.resume_plan_button.setEnabled(True)
                self.execute_plan_button.setEnabled(False)
        elif result_status not in {"cancelled", "awaiting_approval"}:
            self.session_context.pop("pending_plan", None)
            self.clear_pending_plan()
        self.show_execution_trace(self.active_trace or result.get("execution_trace", []), result.get("run_id", ""))
        self.show_execution_details(result)
        self.show_pipeline_action(result)
        recoverable_statuses = {"paused", "cancelled", "failed", "awaiting_approval"}
        if result_status in recoverable_statuses and str(result.get("run_id") or self.active_run_id).strip():
            self._recoverable_run_id = str(result.get("run_id") or self.active_run_id).strip()
            self._recoverable_message_id = str(self.active_assistant_message_id or "")
            self._recoverable_status = result_status
            self._recoverable_context = dict(self.session_context)
            self.resume_agent_button.setEnabled(result_status in {"paused", "cancelled", "failed", "awaiting_approval"})
        else:
            self._recoverable_run_id = ""
            self._recoverable_message_id = ""
            self._recoverable_status = ""
            self._recoverable_context = {}
            self.resume_agent_button.setEnabled(False)
        if self.active_run_conversation_id:
            try:
                stored_result = json.loads(json.dumps(result, ensure_ascii=False, default=str))
            except (TypeError, ValueError):
                stored_result = {"status": str(result.get("status") or "completed"), "message": "结果无法序列化"}
            save_agent_message(
                self.active_run_conversation_id, "assistant", rendered,
                message_id=self.active_assistant_message_id, run_id=result.get("run_id", ""),
                status=result_status, execution_trace=self.active_trace,
                metadata={"result": stored_result},
            )
            update_agent_conversation(
                self.active_run_conversation_id, status=result_status,
                session_context=self.session_context, active_run_id="",
            )
        self.conversation_list.setEnabled(True)
        finished_conversation = self.active_run_conversation_id or self.conversation_id
        self.active_assistant_message_id = ""
        self.active_run_conversation_id = ""
        self.active_run_id = ""
        self.refresh_conversation_list(finished_conversation)
        self.update_chat_status()
        status_text = {
            "paused": "任务已暂停",
            "cancelled": "任务已停止",
            "awaiting_approval": "等待人工确认",
        }.get(result_status, "任务完成")
        self.window.statusBar().showMessage(
            f"智能助手{status_text} · {self.provider.currentText()} · {self.model.currentText().strip()}"
        )
        self.window.notify_task_finished(
            str(result.get("run_id") or "Agent任务"), result_status,
        )
        if result_status == "awaiting_approval" and isinstance(result.get("pending_tool"), dict):
            QTimer.singleShot(0, lambda payload=dict(result): self._handle_pending_tool_approval(payload))
        route_type = str((result.get("route") or {}).get("task_type", ""))
        if route_type in {"search_all", "search_literature", "literature_pipeline", "filter_literature", "queue_literature", "extract_literature"}:
            paper_page = getattr(self.window, "paper_page", None)
            if paper_page is not None:
                paper_page.load_agent_search_result(result)
            local_records = result.get("local_records") if isinstance(result, dict) else None
            if isinstance(local_records, list):
                data_page = getattr(self.window, "data_page", None)
                if data_page is not None:
                    data_page.load_agent_results(local_records, str(result.get("local_query") or ""))
            self.window.open_route("paper")
        elif route_type == "search_local":
            data_page = getattr(self.window, "data_page", None)
            if data_page is not None:
                data_page.load_agent_results(result.get("records", []), str((result.get("route") or {}).get("query", "")))
            self.window.open_route("data")
        if result_status not in {"paused", "awaiting_approval", "cancelled"}:
            self._start_next_queued()
        elif self._queued_requests:
            self.chat_status.setText(f"等待确认 · {len(self._queued_requests)} 项排队")

    def done_document_extraction(self, result):
        """Finish the explicit paper extraction task and refresh its review queue."""
        if isinstance(result, dict):
            result.setdefault("route", {"task_type": "extract_candidate_fields"})
        self.done(result)
        publication_page = getattr(self.window, "publication_page", None)
        if publication_page is not None:
            publication_page.refresh()
        self.window.notify_task_finished(
            str(getattr(self, "_extraction_run_id", "") or "论文批量抽取"),
            task_status,
        )
        self.window.open_route("publication")

    def fail(self, error):
        failed_run_id = str(self.active_run_id or "").strip()
        failed_message_id = str(self.active_assistant_message_id or "").strip()
        self.progress.hide()
        self.stop_run_clock()
        self.window.set_operation_stop_enabled(False)
        self.send_button.setEnabled(True)
        self._set_running_state(False)
        self._assistant_status = "failed"
        self.update_run_summary()
        failure_event = {"stage": "failed", "title": "任务失败", "detail": str(error), "status": "failed", "run_id": self.active_run_id}
        self.active_trace.append(failure_event)
        if isinstance(self.pending_plan, dict):
            self.execute_plan_button.setEnabled(True)
        self.output.clear_live_execution()
        self.output.add_message("assistant", f"智能助手任务失败：\n{error}")
        self.show_execution_trace(self.active_trace, self.active_run_id)
        failure_result = {
            "status": "failed", "error": str(error), "run_id": self.active_run_id,
            "run_elapsed_seconds": int(self.active_run_elapsed_seconds or 0),
            "operation_count": int(self.active_operation_count or 0),
            "event_count": int(self.active_event_count or len(self.active_trace)),
        }
        if failed_run_id:
            self._recoverable_run_id = failed_run_id
            self._recoverable_message_id = failed_message_id
            self._recoverable_status = "failed"
            self._recoverable_context = dict(self.session_context)
            self.resume_agent_button.setEnabled(True)
        self.show_execution_details(failure_result)
        self.chat_status.setText("请求失败")
        finished_conversation = self.active_run_conversation_id or self.conversation_id
        if finished_conversation:
            save_agent_message(
                finished_conversation, "assistant", f"智能助手任务失败：\n{error}",
                message_id=self.active_assistant_message_id, run_id=self.active_run_id,
                status="failed", execution_trace=self.active_trace,
                metadata={"result": failure_result},
            )
            update_agent_conversation(
                finished_conversation, status="failed",
                session_context=self.session_context, active_run_id="",
            )
        self.conversation_list.setEnabled(True)
        self.active_assistant_message_id = ""
        self.active_run_conversation_id = ""
        self.active_run_id = ""
        self.refresh_conversation_list(finished_conversation)
        self.window.statusBar().showMessage("智能助手任务失败")
        self.window.notify_task_finished(str(failed_run_id or "Agent任务"), "failed", str(error))
        self._start_next_queued()


class ImportPage(QWidget):
    """Import raw CSV/TSV files without overwriting the curated master CSV."""

    PREVIEW_COLUMNS = [
        ("source_record_id", "Record ID"),
        ("tcr_alpha_cdr3", "TCR alpha"),
        ("tcr_beta_cdr3", "TCR beta"),
        ("peptide", "Peptide"),
        ("mhc_allele", "MHC"),
        ("binding_outcome_as_reported", "Outcome"),
        ("source_reference", "Reference"),
        ("source_type", "Source type"),
        ("journal", "Journal"),
        ("source_database", "Source database"),
        ("evidence_tags", "Evidence tags"),
        ("antigen_class", "分类类型"),
        ("antigen_description", "抗原来源描述"),
        ("antigen_evidence_tags", "肿瘤抗原证据"),
        ("pair_key", "Pair key"),
    ]
    EVIDENCE_LABELS = EVIDENCE_TAGS

    def __init__(self, window):
        super().__init__()
        self.window = window
        self.preview_rows = []
        # The page already lives inside ResponsivePageHost, which owns the
        # single scroll area for every route. A second scroll area here made
        # the page measure against two independent viewports during a
        # maximize/fullscreen transition and could compress adjacent controls.
        layout = QVBoxLayout(self)
        # Keep a small side gutter so the long review form can still fit the
        # usable viewport when Windows is at 150% scaling.
        layout.setContentsMargins(14, 14, 14, 18)
        title = QLabel("导入与待确认")
        title.setObjectName("pageTitle")
        layout.addWidget(title)
        subtitle = QLabel("新记录先进入待确认组；人工确认后才可发布到正式观察表。原始文件只读保留，批次记录 SHA-256、来源、版本、行号和标准化字段。")
        subtitle.setObjectName("muted")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        workflow_hint = QLabel(
            "处理顺序：导入/检索 → 来源分类（数据库或文献）→ 期刊和真实性证据标签 → "
            "待确认 → 人工确认 → 发布正式库。多选证据标签按“全部满足”筛选。"
        )
        workflow_hint.setObjectName("workflowHint")
        workflow_hint.setWordWrap(True)
        layout.addWidget(workflow_hint)

        form = QFormLayout()
        path_row = QHBoxLayout()
        self.path = QLineEdit()
        self.path.setPlaceholderText("选择待导入的 CSV、TSV 或 XLSX")
        path_row.addWidget(self.path, 1)
        path_row.addWidget(button("选择文件", self.choose_file))
        path_row.addWidget(button("使用现有主 CSV", self.use_existing_master))
        form.addRow("原始文件", path_row)
        self.source_database = QLineEdit()
        self.source_database.setPlaceholderText("留空则使用文件名")
        form.addRow("来源数据库", self.source_database)
        self.source_type = QComboBox()
        self.source_type.addItem("数据库", "database")
        self.source_type.addItem("文献", "literature")
        self.source_type.currentIndexChanged.connect(self.source_type_changed)
        form.addRow("来源类型", self.source_type)
        self.journal = QLineEdit()
        self.journal.setPlaceholderText("文献来源填写期刊；数据库来源可留空")
        form.addRow("期刊", self.journal)
        self.release = QLineEdit()
        self.release.setPlaceholderText("可选：发布日期、版本号或导出版本")
        form.addRow("来源版本", self.release)
        evidence_box = QGroupBox("真实性证据标签（可多选）")
        evidence_layout = QGridLayout(evidence_box)
        self.evidence_checks = {}
        for index, (tag, label) in enumerate(self.EVIDENCE_LABELS.items()):
            check = QCheckBox(label)
            check.setToolTip(tag)
            self.evidence_checks[tag] = check
            evidence_layout.addWidget(check, index // 2, index % 2)
        evidence_layout.setColumnStretch(0, 1)
        evidence_layout.setColumnStretch(1, 1)
        form.addRow(evidence_box)
        antigen_evidence_box = QGroupBox("肿瘤抗原证据标签（可多选）")
        antigen_evidence_layout = QGridLayout(antigen_evidence_box)
        self.antigen_evidence_checks = {}
        for index, (tag, label) in enumerate(ANTIGEN_EVIDENCE_TAGS.items()):
            check = QCheckBox(label)
            check.setToolTip(tag)
            self.antigen_evidence_checks[tag] = check
            antigen_evidence_layout.addWidget(check, index // 2, index % 2)
        form.addRow(antigen_evidence_box)
        layout.addLayout(form)

        mapping_box = QGroupBox("字段映射（可修改）")
        mapping_layout = QVBoxLayout(mapping_box)
        mapping_hint = QLabel("预览文件后可为每个标准字段选择原始列；留空表示使用自动识别。")
        mapping_hint.setObjectName("muted")
        mapping_hint.setWordWrap(True)
        mapping_layout.addWidget(mapping_hint)
        template_row = QHBoxLayout()
        template_row.addWidget(QLabel("映射模板"))
        self.template_selector = QComboBox()
        self.template_selector.addItem("不使用模板", "")
        self.template_selector.currentIndexChanged.connect(self.apply_selected_template)
        template_row.addWidget(self.template_selector, 1)
        template_row.addWidget(button("保存当前映射", self.save_template))
        template_row.addWidget(button("刷新模板", self.refresh_mapping_templates))
        mapping_layout.addLayout(template_row)
        self.mapping_table = QTableWidget(len(IMPORT_MAPPING_FIELDS), 2)
        self.mapping_table.setHorizontalHeaderLabels(["标准字段", "原始列"])
        self.mapping_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.mapping_table.setMaximumHeight(250)
        for index, (field, label) in enumerate(IMPORT_MAPPING_FIELDS):
            self.mapping_table.setItem(index, 0, QTableWidgetItem(label))
        self.mapping_table.horizontalHeader().setStretchLastSection(True)
        mapping_layout.addWidget(self.mapping_table)
        layout.addWidget(mapping_box)

        actions = QHBoxLayout()
        actions.addWidget(button("预览字段映射", self.preview))
        self.import_button = button("导入并标准化", self.import_file)
        actions.addWidget(self.import_button)
        actions.addWidget(button("刷新批次", self.refresh_batches))
        actions.addStretch()
        layout.addLayout(actions)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.hide()
        layout.addWidget(self.progress)

        self.preview_label = QLabel("尚未预览文件")
        self.preview_label.setObjectName("sectionTitle")
        layout.addWidget(self.preview_label)
        self.preview_table = QTableWidget(0, len(self.PREVIEW_COLUMNS))
        self.preview_table.setHorizontalHeaderLabels([label for _, label in self.PREVIEW_COLUMNS])
        self.preview_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.preview_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        layout.addWidget(self.preview_table, 2)

        self.batch_label = QLabel("历史导入批次")
        self.batch_label.setObjectName("sectionTitle")
        layout.addWidget(self.batch_label)
        self.batch_table = QTableWidget(0, 8)
        self.batch_table.setHorizontalHeaderLabels(["Batch ID", "来源类型", "来源", "期刊", "版本", "行数", "状态", "SHA-256"])
        self.batch_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.batch_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.batch_table.cellClicked.connect(self.select_batch)
        layout.addWidget(self.batch_table, 1)
        self.selected_batch = ""
        self.review_records = []
        filter_box = QGroupBox("待确认组筛选")
        filter_layout = QVBoxLayout(filter_box)
        filter_layout.setSpacing(8)
        self.filter_source_type = QComboBox()
        self.filter_source_type.addItem("全部来源类型", "")
        self.filter_source_type.addItem("数据库", "database")
        self.filter_source_type.addItem("文献", "literature")
        self.filter_journal = QLineEdit()
        self.filter_journal.setPlaceholderText("期刊包含...")
        self.filter_status = QComboBox()
        self.filter_status.addItems(["全部状态", "pending", "approved", "rejected", "needs_revision"])
        self.filter_antigen_class = QComboBox()
        self.filter_antigen_class.addItem("全部分类类型", "")
        for class_key in controlled_classification_keys():
            self.filter_antigen_class.addItem(peptide_classification_label(class_key), class_key)
        basic_filter_layout = QGridLayout()
        basic_filter_layout.setHorizontalSpacing(8)
        basic_filter_layout.setVerticalSpacing(6)
        basic_filter_layout.addWidget(QLabel("来源类型"), 0, 0)
        basic_filter_layout.addWidget(self.filter_source_type, 0, 1)
        basic_filter_layout.addWidget(QLabel("期刊"), 0, 2)
        basic_filter_layout.addWidget(self.filter_journal, 0, 3)
        basic_filter_layout.addWidget(QLabel("审核状态"), 1, 0)
        basic_filter_layout.addWidget(self.filter_status, 1, 1)
        basic_filter_layout.addWidget(QLabel("分类类型"), 1, 2)
        basic_filter_layout.addWidget(self.filter_antigen_class, 1, 3)
        basic_filter_layout.setColumnStretch(1, 1)
        basic_filter_layout.setColumnStretch(3, 2)
        filter_layout.addLayout(basic_filter_layout)
        evidence_box = QGroupBox("真实性证据")
        evidence_layout = QGridLayout(evidence_box)
        self.filter_evidence_checks = {}
        for index, (tag, label) in enumerate(self.EVIDENCE_LABELS.items()):
            check = QCheckBox(label)
            check.setToolTip(tag)
            self.filter_evidence_checks[tag] = check
            evidence_layout.addWidget(check, index // 3, index % 3)
        for column in range(3):
            evidence_layout.setColumnStretch(column, 1)
        filter_layout.addWidget(evidence_box)
        antigen_evidence_box = QGroupBox("肿瘤抗原证据")
        antigen_evidence_layout = QGridLayout(antigen_evidence_box)
        self.filter_antigen_evidence_checks = {}
        for index, (tag, label) in enumerate(ANTIGEN_EVIDENCE_TAGS.items()):
            check = QCheckBox(label)
            check.setToolTip(tag)
            self.filter_antigen_evidence_checks[tag] = check
            antigen_evidence_layout.addWidget(check, index // 3, index % 3)
        for column in range(3):
            antigen_evidence_layout.setColumnStretch(column, 1)
        filter_layout.addWidget(antigen_evidence_box)
        filter_actions = QHBoxLayout()
        filter_actions.addWidget(button("全部批次待确认", self.show_all_pending))
        filter_actions.addWidget(button("筛选", self.load_review_records))
        filter_actions.addStretch()
        filter_layout.addLayout(filter_actions)
        layout.addWidget(filter_box)
        stats_row = QHBoxLayout()
        stats_row.addWidget(QLabel("待确认统计"))
        self.review_stats = QLabel("尚未刷新")
        self.review_stats.setObjectName("muted")
        self.review_stats.setWordWrap(True)
        stats_row.addWidget(self.review_stats, 1)
        stats_row.addWidget(button("刷新统计", self.refresh_review_stats))
        layout.addLayout(stats_row)
        self.review_table = QTableWidget(0, 9)
        self.review_table.setHorizontalHeaderLabels(["行号", "Record ID", "来源", "期刊", "分类类型", "证据标签", "质量提示", "状态", "审核人"])
        self.review_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.review_table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.review_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.review_table.cellClicked.connect(self.select_import_record)
        self.review_table.itemSelectionChanged.connect(self.selection_changed)
        layout.addWidget(QLabel("导入行审核"), 0)
        layout.addWidget(self.review_table, 1)
        review_controls = QGridLayout()
        self.review_status = QComboBox()
        self.review_status.addItems(["pending", "approved", "rejected", "needs_revision"])
        self.review_reviewer = QLineEdit()
        self.review_reviewer.setPlaceholderText("审核人")
        self.review_notes = QLineEdit()
        self.review_notes.setPlaceholderText("审核备注")
        self.review_tag_checks = {}
        tag_box = QGroupBox("该行证据标签")
        tag_layout = QGridLayout(tag_box)
        for index, (tag, label) in enumerate(self.EVIDENCE_LABELS.items()):
            check = QCheckBox(label)
            check.setToolTip(tag)
            self.review_tag_checks[tag] = check
            tag_layout.addWidget(check, index // 2, index % 2)
        tag_layout.setColumnStretch(0, 1)
        tag_layout.setColumnStretch(1, 1)
        review_controls.addWidget(QLabel("状态"), 0, 0)
        review_controls.addWidget(self.review_status, 0, 1)
        review_controls.addWidget(self.review_reviewer, 0, 2)
        review_controls.addWidget(self.review_notes, 0, 3)
        review_controls.addWidget(button("保存行审核", self.save_import_review), 1, 0)
        review_controls.addWidget(button("确认选中行", self.approve_selected_reviews), 1, 1)
        review_controls.addWidget(button("发布选中行", self.publish_selected_reviews), 1, 2)
        review_controls.addWidget(button("发布已审核行", self.publish_import_review), 1, 3)
        review_controls.setColumnStretch(3, 1)
        layout.addLayout(review_controls)
        layout.addWidget(tag_box)
        antigen_review_row = QHBoxLayout()
        antigen_review_row.addWidget(QLabel("分类类型"))
        self.review_antigen_class = QComboBox()
        self.review_antigen_class.addItem("未分类/待确认", "")
        for class_key in controlled_classification_keys():
            self.review_antigen_class.addItem(peptide_classification_label(class_key), class_key)
        antigen_review_row.addWidget(self.review_antigen_class)
        self.review_antigen_evidence_checks = {}
        antigen_review_box = QGroupBox("肿瘤抗原证据")
        antigen_review_layout = QGridLayout(antigen_review_box)
        for index, (tag, label) in enumerate(ANTIGEN_EVIDENCE_TAGS.items()):
            check = QCheckBox(label)
            check.setToolTip(tag)
            self.review_antigen_evidence_checks[tag] = check
            antigen_review_layout.addWidget(check, index // 2, index % 2)
        antigen_review_layout.setColumnStretch(0, 1)
        antigen_review_layout.setColumnStretch(1, 1)
        antigen_review_row.addWidget(antigen_review_box, 1)
        layout.addLayout(antigen_review_row)
        self.selected_record = None
        self.source_type_changed(self.source_type.currentIndex())
        self.refresh_mapping_templates()
        self.refresh_batches()
        self.refresh_review_stats()

    def choose_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择原始数据", "", "Data (*.csv *.tsv *.xlsx);;All files (*)")
        if path:
            self.path.setText(path)

    def use_existing_master(self):
        master = DATA_ROOT / "data" / "inventory" / "tcr_pmhc_all_records_v1_scored.csv"
        if not master.exists():
            QMessageBox.warning(self, "找不到主 CSV", f"未找到现有主数据文件：{master}")
            return
        self.path.setText(str(master))
        self.source_database.setText("existing_master")
        self.source_type.setCurrentIndex(self.source_type.findData("database"))
        self.journal.clear()
        self.release.setText("local_master")
        self.preview_label.setText("已选择现有主 CSV。请先预览字段映射，再决定是否导入待确认组。")
        self.window.statusBar().showMessage("已载入现有主 CSV 路径；尚未写入数据库")

    def preview(self):
        path = self.path.text().strip()
        if not path:
            QMessageBox.warning(self, "缺少文件", "请先选择 CSV、TSV 或 XLSX 文件。")
            return
        self.preview_label.setText("正在读取字段映射...")
        self.worker = Worker(
            preview_source_file, path, 30, self.current_mapping(),
            self.source_type.currentData(), self.journal.text().strip(), self.selected_evidence_tags(), self.selected_antigen_evidence_tags(),
        )
        self.worker.completed.connect(self.preview_done)
        self.worker.failed.connect(lambda error: QMessageBox.critical(self, "预览失败", error))
        self.worker.start()

    def preview_done(self, result):
        self.preview_rows = result.get("preview", [])
        self.set_mapping_headers(result.get("headers", []))
        self.preview_label.setText(f"字段：{', '.join(result.get('headers', []))} · 预览 {len(self.preview_rows)} 行")
        self.preview_table.setRowCount(len(self.preview_rows))
        for row_index, item in enumerate(self.preview_rows):
            normalized = item.get("normalized", {})
            for column, (key, _label) in enumerate(self.PREVIEW_COLUMNS):
                self.preview_table.setItem(row_index, column, QTableWidgetItem(str(normalized.get(key, ""))))
        self.preview_table.resizeColumnsToContents()
        self.window.statusBar().showMessage("字段预览完成")

    def import_file(self):
        path = self.path.text().strip()
        if not path:
            QMessageBox.warning(self, "缺少文件", "请先选择 CSV、TSV 或 XLSX 文件。")
            return
        self.import_button.setEnabled(False)
        self.progress.hide()  # chat-only: progress is inline in the transcript
        self.preview_label.setText("正在导入并标准化，原始文件不会被覆盖...")
        self.worker = Worker(
            import_source_file, path, self.source_database.text(), self.release.text(), self.current_mapping(),
            self.source_type.currentData(), self.journal.text().strip(), self.selected_evidence_tags(), self.selected_antigen_evidence_tags(),
        )
        self.worker.completed.connect(self.import_done)
        self.worker.failed.connect(self.import_failed)
        self.worker.start()

    def import_done(self, result):
        self.import_button.setEnabled(True)
        self.progress.hide()
        self.preview_label.setText(json.dumps(result, ensure_ascii=False, indent=2))
        self.refresh_batches()
        self.refresh_review_stats()
        self.window.statusBar().showMessage(f"导入完成：{result.get('row_count', 0)} 行")

    def import_failed(self, error):
        self.import_button.setEnabled(True)
        self.progress.hide()
        self.preview_label.setText(f"导入失败：\n{error}")
        self.window.statusBar().showMessage("导入失败")

    def refresh_batches(self):
        rows = list_import_batches(100)
        self.batch_table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            source_type = SOURCE_TYPES.get(row.get("source_type", "database"), row.get("source_type", "database"))
            values = [row.get("batch_id", ""), source_type, row.get("source_database", ""), row.get("journal", ""), row.get("release", ""), row.get("row_count", ""), row.get("status", ""), row.get("sha256", "")[:16]]
            for column, value in enumerate(values):
                self.batch_table.setItem(index, column, QTableWidgetItem(str(value)))
        self.batch_table.resizeColumnsToContents()

    def current_mapping(self):
        mapping = {}
        for index, (field, _label) in enumerate(IMPORT_MAPPING_FIELDS):
            control = self.mapping_table.cellWidget(index, 1)
            if control and control.currentData():
                mapping[field] = str(control.currentData())
        return mapping

    def selected_evidence_tags(self):
        return [tag for tag, check in self.evidence_checks.items() if check.isChecked()]

    def selected_antigen_evidence_tags(self):
        return [tag for tag, check in self.antigen_evidence_checks.items() if check.isChecked()]

    def selected_review_evidence_tags(self):
        return [tag for tag, check in self.review_tag_checks.items() if check.isChecked()]

    def source_type_changed(self, _index):
        literature = self.source_type.currentData() == "literature"
        self.journal.setEnabled(literature)
        if not literature:
            self.journal.setPlaceholderText("数据库来源可留空")
        else:
            self.journal.setPlaceholderText("例如：Nature、Cancer Research")

    def set_mapping_headers(self, headers):
        previous = self.current_mapping() if self.mapping_table.cellWidget(0, 1) else {}
        for index, (field, _label) in enumerate(IMPORT_MAPPING_FIELDS):
            control = QComboBox()
            control.addItem("自动识别", "")
            for header in headers:
                control.addItem(str(header), str(header))
            selected = previous.get(field, "")
            if selected and control.findData(selected) >= 0:
                control.setCurrentIndex(control.findData(selected))
            self.mapping_table.setCellWidget(index, 1, control)
        self.apply_selected_template()
        self.mapping_table.resizeColumnsToContents()

    def refresh_mapping_templates(self):
        if not hasattr(self, "template_selector"):
            return
        selected = self.template_selector.currentData()
        self.template_selector.blockSignals(True)
        self.template_selector.clear()
        self.template_selector.addItem("不使用模板", "")
        for item in list_mapping_templates(100):
            self.template_selector.addItem(item["name"], json.dumps(item.get("mapping", {}), ensure_ascii=False))
        index = self.template_selector.findData(selected)
        self.template_selector.setCurrentIndex(index if index >= 0 else 0)
        self.template_selector.blockSignals(False)

    def apply_selected_template(self, _index=None):
        if not hasattr(self, "mapping_table"):
            return
        raw = self.template_selector.currentData() or ""
        try:
            mapping = json.loads(raw) if raw else {}
        except (TypeError, ValueError, json.JSONDecodeError):
            mapping = {}
        for index, (field, _label) in enumerate(IMPORT_MAPPING_FIELDS):
            control = self.mapping_table.cellWidget(index, 1)
            if control and mapping.get(field) and control.findData(mapping[field]) >= 0:
                control.setCurrentIndex(control.findData(mapping[field]))

    def save_template(self):
        mapping = self.current_mapping()
        if not mapping:
            QMessageBox.warning(self, "没有映射", "请先预览文件并选择至少一个原始列。")
            return
        name, accepted = QInputDialog.getText(self, "保存映射模板", "模板名称：")
        if not accepted or not name.strip():
            return
        save_mapping_template(name, mapping)
        self.refresh_mapping_templates()
        self.window.statusBar().showMessage("字段映射模板已保存")

    def select_batch(self, row, _column):
        item = self.batch_table.item(row, 0)
        if not item:
            return
        self.selected_batch = item.text()
        self.load_review_records()

    def refresh_review_stats(self):
        self.worker = Worker(get_import_review_stats, self.selected_batch)
        self.worker.completed.connect(self.show_review_stats)
        self.worker.failed.connect(lambda error: self.review_stats.setText(f"统计失败：{error}"))
        self.worker.start()

    def show_review_stats(self, stats):
        status_labels = {
            "pending": "待确认",
            "approved": "已确认",
            "rejected": "已拒绝",
            "needs_revision": "需补充",
        }
        source_labels = {key: SOURCE_TYPES.get(key, key) for key in stats.get("by_source_type", {})}
        statuses = "、".join(
            f"{status_labels.get(key, key)} {value}"
            for key, value in stats.get("by_status", {}).items()
        ) or "无记录"
        sources = "、".join(
            f"{source_labels.get(key, key)} {value}"
            for key, value in stats.get("by_source_type", {}).items()
        ) or "无来源"
        journals = "、".join(
            f"{item['journal']} {item['count']}"
            for item in stats.get("by_journal", [])[:5]
        ) or "无期刊"
        scope = "当前批次" if self.selected_batch else "全部批次"
        quality = "、".join(
            f"{VALIDATION_FLAG_LABELS.get(key, key)} {value}"
            for key, value in stats.get("by_validation_flag", {}).items()
        ) or "无质量提示"
        antigen_classes = "、".join(
            f"{antigen_class_label(key)} {value}"
            for key, value in stats.get("by_antigen_class", {}).items()
        ) or "未分类"
        antigen_evidence = "、".join(
            f"{ANTIGEN_EVIDENCE_TAGS.get(key, key)} {value}"
            for key, value in stats.get("by_antigen_evidence_tag", {}).items()
        ) or "无明确抗原证据描述"
        self.review_stats.setText(f"{scope}共 {stats.get('total', 0)} 行｜状态：{statuses}｜来源：{sources}｜期刊：{journals}｜抗原分类：{antigen_classes}｜抗原证据：{antigen_evidence}｜质量：{quality}")

    def load_review_records(self):
        status = self.filter_status.currentText()
        if status == "全部状态":
            status = ""
        self.worker = Worker(
            list_import_records, self.selected_batch, 500, 0,
            self.filter_source_type.currentData() or "", self.filter_journal.text().strip(),
            [tag for tag, check in self.filter_evidence_checks.items() if check.isChecked()], status,
            self.filter_antigen_class.currentData() or "",
            [tag for tag, check in self.filter_antigen_evidence_checks.items() if check.isChecked()],
        )
        self.worker.completed.connect(self.populate_review_records)
        self.worker.failed.connect(lambda error: QMessageBox.critical(self, "读取审核记录失败", error))
        self.worker.start()
        self.refresh_review_stats()

    def show_all_pending(self):
        self.selected_batch = ""
        self.filter_status.setCurrentText("pending")
        self.load_review_records()

    def populate_review_records(self, rows):
        self.review_records = rows
        self.review_table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            normalized = row.get("normalized", {})
            trio = " / ".join(filter(None, [normalized.get("tcr_alpha_cdr3"), normalized.get("tcr_beta_cdr3"), normalized.get("peptide"), normalized.get("mhc_allele")]))
            source_type = SOURCE_TYPES.get(row.get("source_type", "database"), row.get("source_type", "database"))
            tags = "、".join(self.EVIDENCE_LABELS.get(tag, tag) for tag in row.get("evidence_tags", []))
            flags = "、".join(VALIDATION_FLAG_LABELS.get(flag, flag) for flag in row.get("validation_flags", []))
            values = [row.get("row_number", ""), normalized.get("source_record_id", ""), source_type, row.get("journal", ""), antigen_class_label(normalized.get("antigen_class", "")), tags, flags, row.get("review_status", "pending"), row.get("reviewer", "")]
            for column, value in enumerate(values):
                self.review_table.setItem(index, column, QTableWidgetItem(str(value)))
        self.review_table.resizeColumnsToContents()

    def select_import_record(self, row, _column):
        if row >= len(self.review_records):
            return
        self.selected_record = self.review_records[row]
        self.review_status.setCurrentText(self.selected_record.get("review_status", "pending"))
        self.review_reviewer.setText(self.selected_record.get("reviewer", "") or "")
        self.review_notes.setText(self.selected_record.get("review_notes", "") or "")
        tags = set(self.selected_record.get("evidence_tags", []))
        for tag, check in self.review_tag_checks.items():
            check.setChecked(tag in tags)
        normalized = self.selected_record.get("normalized", {})
        class_key = normalized.get("antigen_class", "")
        class_index = self.review_antigen_class.findData(class_key)
        self.review_antigen_class.setCurrentIndex(class_index if class_index >= 0 else 0)
        antigen_tags = set(normalized.get("antigen_evidence_tags", []))
        for tag, check in self.review_antigen_evidence_checks.items():
            check.setChecked(tag in antigen_tags)
        self.preview_label.setText(json.dumps(self.selected_record, ensure_ascii=False, indent=2, default=str))

    def selection_changed(self):
        selected_rows = sorted({index.row() for index in self.review_table.selectionModel().selectedRows()})
        if selected_rows:
            self.selected_record = self.review_records[selected_rows[0]]

    def selected_review_records(self):
        selected_rows = sorted({index.row() for index in self.review_table.selectionModel().selectedRows()})
        return [self.review_records[index] for index in selected_rows if index < len(self.review_records)]

    def save_import_review(self):
        if not self.selected_record:
            QMessageBox.warning(self, "未选择记录", "请先选择一条导入行。")
            return
        review_import_record(
            self.selected_record["record_id"], self.review_status.currentText(),
            self.review_reviewer.text().strip() or "gui_user", self.review_notes.text().strip(),
            self.selected_review_evidence_tags() or None,
            self.review_antigen_class.currentData() or "",
            [tag for tag, check in self.review_antigen_evidence_checks.items() if check.isChecked()],
        )
        self.load_review_records()
        self.refresh_review_stats()
        self.window.statusBar().showMessage("导入行审核已保存")

    def approve_selected_reviews(self):
        records = self.selected_review_records()
        if not records:
            QMessageBox.warning(self, "未选择记录", "请先多选待确认行。")
            return
        reviewer = self.review_reviewer.text().strip() or "gui_user"
        tags = self.selected_review_evidence_tags() or None
        antigen_class = self.review_antigen_class.currentData() or ""
        antigen_evidence_tags = [tag for tag, check in self.review_antigen_evidence_checks.items() if check.isChecked()]
        for record in records:
            review_import_record(record["record_id"], "approved", reviewer, self.review_notes.text().strip(), tags, antigen_class, antigen_evidence_tags)
        self.load_review_records()
        self.refresh_review_stats()
        self.window.statusBar().showMessage(f"已确认 {len(records)} 行，仍需发布才会进入正式库")

    def publish_selected_reviews(self):
        records = self.selected_review_records()
        if not records:
            QMessageBox.warning(self, "未选择记录", "请先多选已确认行。")
            return
        published = 0
        for record in records:
            try:
                publish_import_record(record["record_id"], "gui_user", "导入审核页面批量人工发布")
                published += 1
            except Exception:
                continue
        self.load_review_records()
        self.refresh_review_stats()
        self.window.statusBar().showMessage(f"已发布 {published}/{len(records)} 行；只有 approved 行可进入正式库")

    def publish_import_review(self):
        if not self.selected_record:
            QMessageBox.warning(self, "未选择记录", "请先选择一条导入行。")
            return
        try:
            observation_id = publish_import_record(
                self.selected_record["record_id"], "gui_user", "导入审核页面人工发布",
            )
        except Exception as exc:
            QMessageBox.warning(self, "无法发布", str(exc))
            return
        self.preview_label.setText(f"已发布正式 observation：{observation_id}")
        self.window.statusBar().showMessage("导入行已发布到正式观察表")


class DataPage(QWidget):
    """Search-first local data browser.

    The heavy backend filtering (``_filtered_result_rows``) is kept intact;
    the UI around it is a mainstream search page: one primary search box,
    collapsible filters, selectable columns, structured detail and export.
    """

    COLUMNS = [
        ("peptide_id", "肽 ID"),
        ("peptide", "肽序列"),
        ("classification_type", "分类类型"),
        ("research_use", "研究用途"),
        ("completeness", "信息完整度"),
        ("information_confidence", "信息置信度"),
        ("source_reference", "来源文章"),
        ("evidence_locator", "证据位置"),
        ("source_database", "来源数据库"),
        ("source_table_or_view", "数据表/视图"),
        ("source_record_id", "记录编号"),
        ("dedup_pair_key", "配对键"),
        ("tcr_alpha_cdr3", "TCR α CDR3"),
        ("tcr_beta_cdr3", "TCR β CDR3"),
        ("mhc_allele", "MHC/HLA"),
        ("binding_outcome_as_reported", "结果"),
        ("raw_file", "原始文件"),
        ("source_type", "来源类型"),
        ("journal", "期刊"),
        ("title", "论文标题"),
        ("antigen_class", "肿瘤抗原分类"),
        ("antigen_description", "抗原来源描述"),
        ("antigen_evidence_tags", "肿瘤抗原证据"),
        ("evidence_tags", "真实性证据"),
        ("evidence_tag_status", "证据标签状态"),
        ("provenance_tags", "来源属性"),
        ("validation_flags", "质量提示"),
        ("review_status", "确认状态"),
    ]

    DEFAULT_VISIBLE_COLUMNS = [
        "peptide_id", "peptide", "classification_type", "source_reference",
        "evidence_locator", "source_database", "journal", "review_status",
        "mhc_allele", "information_confidence",
    ]

    def __init__(self, window):
        super().__init__()
        self.window = window
        self.settings = QSettings("TCR-pMHC", "Workbench")
        self.page = 0
        self.rows = []
        self.selected_row = None
        self._result_rows = []
        self._result_query = ""
        self._result_run_id = ""
        self._result_total_count = 0
        self._result_path = ""
        self._result_scope_active = False
        self._result_kind = "agent"
        self._result_meta = {}
        self._total_count = 0
        self._ui_ready = False
        self._request_seq = 0
        self._old_workers = []
        self._updating_pagination = False
        self._updating_sort = False
        self._suppress_width_save = False
        self._visible_columns = list(self.DEFAULT_VISIBLE_COLUMNS)
        self._column_widths = {}
        self._sort_column = -1
        self._sort_order = Qt.AscendingOrder
        self._saved_queries = []
        self._recent_queries = []
        self._page_size = 100
        self._search_mode = "fields"
        self._fulltext_mode = "phrase"
        self._filter_expanded = False
        self._load_settings()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setSpacing(9)

        # ---------- Header ----------
        header = QFrame()
        header.setObjectName("dataHeaderCard")
        header_layout = QVBoxLayout(header)
        header_layout.setContentsMargins(16, 11, 16, 11)
        header_layout.setSpacing(3)
        title_row = QHBoxLayout()
        title = QLabel("数据检索")
        title.setObjectName("pageTitle")
        title_row.addWidget(title)
        title_row.addStretch(1)
        self.help_toggle = QToolButton()
        self.help_toggle.setText("? 使用说明")
        self.help_toggle.setObjectName("dataToolButton")
        self.help_toggle.setCheckable(True)
        self.help_toggle.setCursor(Qt.PointingHandCursor)
        self.save_query_button = QToolButton()
        self.save_query_button.setText("☆ 保存查询")
        self.save_query_button.setObjectName("dataToolButton")
        self.save_query_button.setCursor(Qt.PointingHandCursor)
        self.save_query_button.setToolTip("把当前检索条件与筛选保存为常用查询")
        self.save_query_button.clicked.connect(_safe_button_slot(self.save_current_query))
        self.recent_button = QToolButton()
        self.recent_button.setText("最近查询 ▾")
        self.recent_button.setObjectName("dataToolButton")
        self.recent_button.setPopupMode(QToolButton.InstantPopup)
        self.recent_button.setCursor(Qt.PointingHandCursor)
        self.recent_menu = QMenu(self.recent_button)
        self.recent_button.setMenu(self.recent_menu)
        self.export_button = QToolButton()
        self.export_button.setText("导出 ▾")
        self.export_button.setObjectName("dataToolButton")
        self.export_button.setPopupMode(QToolButton.InstantPopup)
        self.export_button.setCursor(Qt.PointingHandCursor)
        self.export_menu = QMenu(self.export_button)
        self.export_menu.addAction("导出当前页 Excel", self.export_current_page)
        self.export_menu.addAction("导出全部结果 Excel", self.export_all_results)
        self.export_menu.addAction("导出当前页 CSV", self.export_csv)
        self.export_button.setMenu(self.export_menu)
        for widget in (self.help_toggle, self.save_query_button, self.recent_button, self.export_button):
            title_row.addWidget(widget)
        header_layout.addLayout(title_row)
        subtitle = QLabel("统一检索正式库、待确认记录、文献与已发布观察；结果先在下方预览，再决定导出或送审。")
        subtitle.setObjectName("muted")
        header_layout.addWidget(subtitle)
        self.help_text = QLabel(
            "数据集：正式全量 CSV（默认合并数据库记录与文献观察）、已导入并标准化记录、文献检索结果、"
            "论文待确认观察、已发布正式观察表。字段检索按关键词/来源精确匹配；全文检索使用 FTS5 覆盖"
            "观察 payload、研究标题、期刊与肽序列。标签筛选支持「全部满足 / 满足其一」，证据标签为自动"
            "建议，确认后才用于正式结论。Agent 结果快照与全文检索结果只显示本次返回的数据，不会重新联网。"
        )
        self.help_text.setObjectName("dataHelpText")
        self.help_text.setWordWrap(True)
        self.help_text.setVisible(False)
        header_layout.addWidget(self.help_text)
        self.help_toggle.toggled.connect(self.help_text.setVisible)
        layout.addWidget(header)

        # ---------- Result scope banner (single line) ----------
        self.result_scope_panel = QFrame()
        self.result_scope_panel.setObjectName("dataResultScopePanel")
        result_scope_layout = QHBoxLayout(self.result_scope_panel)
        result_scope_layout.setContentsMargins(10, 7, 10, 7)
        self.result_scope_label = QLabel()
        self.result_scope_label.setObjectName("dataScopeLabel")
        result_scope_layout.addWidget(self.result_scope_label, 1)
        self.exit_result_scope_button = button("退出结果快照", self.exit_result_scope)
        self.exit_result_scope_button.setObjectName("secondaryButton")
        result_scope_layout.addWidget(self.exit_result_scope_button)
        self.result_scope_panel.setVisible(False)
        layout.addWidget(self.result_scope_panel)

        # ---------- Search card ----------
        search_card = QFrame()
        search_card.setObjectName("dataSearchCard")
        search_layout = QVBoxLayout(search_card)
        search_layout.setContentsMargins(14, 11, 14, 11)
        search_layout.setSpacing(8)

        row1 = QHBoxLayout()
        row1.setSpacing(7)
        self.search_mode = QComboBox()
        self.search_mode.addItem("字段检索", "fields")
        self.search_mode.addItem("全文检索", "fulltext")
        self.search_mode.setToolTip("字段检索：按表格字段匹配；全文检索：FTS5 覆盖全部观察字段与论文元数据")
        self.fulltext_mode = QComboBox()
        for label, value in (("短语", "phrase"), ("任意词", "any"), ("全部词", "all"), ("前缀", "prefix")):
            self.fulltext_mode.addItem(label, value)
        self.fulltext_mode.setVisible(False)
        self.dataset = QComboBox()
        self.dataset.addItem("正式全量 CSV", "master")
        self.dataset.addItem("已导入并标准化记录", "imported")
        self.dataset.addItem("文献检索结果", "literature")
        self.dataset.addItem("论文待确认观察", "literature_candidates")
        self.dataset.addItem("已发布正式观察表", "observations")
        self.dataset.setToolTip("选择要检索的本地数据集")
        self.query = QLineEdit()
        self.query.setObjectName("dataQueryEdit")
        self.query.setPlaceholderText("关键词：肽序列 / 抗原 / CDR3 / MHC / 记录 ID（Enter 检索）")
        self.source = QLineEdit()
        self.source.setPlaceholderText("来源数据库（可选，精确匹配）")
        self.page_size = QSpinBox()
        self.page_size.setRange(10, 500)
        self.page_size.setValue(max(10, min(500, int(self._page_size or 100))))
        self.search_button = button("查询", self.search)
        self.search_button.setObjectName("primaryButton")
        self.clear_button = button("清除", self.clear_filters)
        self.clear_button.setObjectName("secondaryButton")
        row1.addWidget(self.search_mode)
        row1.addWidget(self.fulltext_mode)
        row1.addWidget(self.dataset)
        row1.addWidget(self.query, 1)
        row1.addWidget(QLabel("每页"))
        row1.addWidget(self.page_size)
        row1.addWidget(self.search_button)
        row1.addWidget(self.clear_button)
        search_layout.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(7)
        self.filter_toggle = QToolButton()
        self.filter_toggle.setObjectName("dataToolButton")
        self.filter_toggle.setText("筛选条件 ▾")
        self.filter_toggle.setCheckable(True)
        self.filter_toggle.setCursor(Qt.PointingHandCursor)
        self.filter_toggle.setToolTip("展开低频筛选条件；已生效的条件会显示在右侧")
        self.chip_bar = QWidget()
        self.chip_layout = QHBoxLayout(self.chip_bar)
        self.chip_layout.setContentsMargins(0, 0, 0, 0)
        self.chip_layout.setSpacing(5)
        self.column_button = QToolButton()
        self.column_button.setText("列设置 ▾")
        self.column_button.setObjectName("dataToolButton")
        self.column_button.setPopupMode(QToolButton.InstantPopup)
        self.column_button.setCursor(Qt.PointingHandCursor)
        self.column_menu = QMenu(self.column_button)
        self.column_button.setMenu(self.column_menu)
        row2.addWidget(self.filter_toggle)
        row2.addWidget(QLabel("来源："))
        row2.addWidget(self.source, 1)
        row2.addWidget(self.chip_bar, 2)
        row2.addWidget(self.column_button)
        search_layout.addLayout(row2)
        layout.addWidget(search_card)

        # ---------- Filter drawer (existing backend filters, now collapsed) ----------
        self.import_filter_box = QGroupBox("筛选条件")
        import_filter_layout = QVBoxLayout(self.import_filter_box)
        import_filter_layout.setSpacing(8)
        self.import_source_type = QComboBox()
        self.import_source_type.addItem("全部来源类型", "")
        self.import_source_type.addItem("数据库", "database")
        self.import_source_type.addItem("文献", "literature")
        self.import_source_type.currentIndexChanged.connect(self.source_type_filter_changed)
        self.import_journal = QLineEdit()
        self.import_journal.setPlaceholderText("期刊包含...")
        self.import_status = QComboBox()
        self.import_status.addItems(["全部确认状态", "pending", "approved", "rejected", "needs_revision", "published"])
        self.import_antigen_class = QComboBox()
        self.import_antigen_class.addItem("全部分类类型", "")
        for class_key, class_label in PEPTIDE_CLASSIFICATION_CLASSES.items():
            if class_key != "unclassified":
                self.import_antigen_class.addItem(peptide_classification_label(class_key), class_key)
        basic_filter_layout = QGridLayout()
        basic_filter_layout.setHorizontalSpacing(8)
        basic_filter_layout.setVerticalSpacing(6)
        basic_filter_layout.addWidget(QLabel("来源类型"), 0, 0)
        basic_filter_layout.addWidget(self.import_source_type, 0, 1)
        basic_filter_layout.addWidget(QLabel("期刊"), 0, 2)
        basic_filter_layout.addWidget(self.import_journal, 0, 3)
        basic_filter_layout.addWidget(QLabel("确认状态"), 1, 0)
        basic_filter_layout.addWidget(self.import_status, 1, 1)
        basic_filter_layout.addWidget(QLabel("分类类型"), 1, 2)
        basic_filter_layout.addWidget(self.import_antigen_class, 1, 3)
        basic_filter_layout.setColumnStretch(1, 1)
        basic_filter_layout.setColumnStretch(3, 2)
        import_filter_layout.addLayout(basic_filter_layout)

        self.advanced_filter_toggle = QToolButton()
        self.advanced_filter_toggle.setObjectName("filterToggle")
        self.advanced_filter_toggle.setText("显示标签筛选")
        self.advanced_filter_toggle.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.advanced_filter_toggle.setCheckable(True)
        self.advanced_filter_toggle.setChecked(False)
        self.advanced_filter_toggle.setCursor(Qt.PointingHandCursor)
        self.advanced_filter_toggle.setToolTip("低频标签条件默认收起，避免占用数据表空间。")
        self.advanced_filter_toggle.toggled.connect(self.toggle_advanced_filters)
        import_filter_layout.addWidget(self.advanced_filter_toggle, 0, Qt.AlignLeft)

        self.advanced_filter_panel = QWidget()
        advanced_filter_layout = QVBoxLayout(self.advanced_filter_panel)
        advanced_filter_layout.setContentsMargins(0, 0, 0, 0)
        advanced_filter_layout.setSpacing(6)
        evidence_box = QGroupBox("真实性证据（可多选）")
        evidence_layout = QGridLayout(evidence_box)
        evidence_layout.setContentsMargins(8, 10, 8, 8)
        self.import_evidence_checks = {}
        for index, (tag, label) in enumerate(EVIDENCE_TAGS.items()):
            check = QCheckBox(label)
            check.setToolTip(tag)
            self.import_evidence_checks[tag] = check
            evidence_layout.addWidget(check, index // 3, index % 3)
        advanced_filter_layout.addWidget(evidence_box)

        antigen_box = QGroupBox("肿瘤抗原证据（可多选）")
        antigen_layout = QGridLayout(antigen_box)
        antigen_layout.setContentsMargins(8, 10, 8, 8)
        self.import_antigen_evidence_checks = {}
        for index, (tag, label) in enumerate(ANTIGEN_EVIDENCE_TAGS.items()):
            check = QCheckBox(label)
            check.setToolTip(tag)
            self.import_antigen_evidence_checks[tag] = check
            antigen_layout.addWidget(check, index // 2, index % 2)
        advanced_filter_layout.addWidget(antigen_box)
        label_box = QGroupBox("肿瘤抗原肽证据标签（可多选）")
        label_layout = QGridLayout(label_box)
        label_layout.setContentsMargins(8, 10, 8, 8)
        self.local_label_checks = {}
        try:
            local_label_defs = list_label_definitions(active_only=True)
        except Exception:
            local_label_defs = []
        for index, item in enumerate(local_label_defs):
            key = str(item.get("label_key") or "")
            check = QCheckBox(str(item.get("label_name") or key))
            check.setToolTip(key)
            self.local_label_checks[key] = check
            label_layout.addWidget(check, index // 4, index % 4)
        advanced_filter_layout.addWidget(label_box)
        local_label_options = QHBoxLayout()
        local_label_options.addWidget(QLabel("AI 置信度至少"))
        self.local_label_ai_min = QComboBox()
        self.local_label_ai_min.addItem("不限", "")
        self.local_label_ai_min.addItem("中", "medium")
        self.local_label_ai_min.addItem("强", "strong")
        local_label_options.addWidget(self.local_label_ai_min)
        local_label_options.addWidget(QLabel("证据支持至少"))
        self.local_label_evidence_min = QComboBox()
        self.local_label_evidence_min.addItem("不限", "")
        self.local_label_evidence_min.addItem("中", "medium")
        self.local_label_evidence_min.addItem("强", "strong")
        local_label_options.addWidget(self.local_label_evidence_min)
        self.local_label_locator_strict = QCheckBox("只看正文/补充材料定位")
        local_label_options.addWidget(self.local_label_locator_strict)
        self.local_label_include_metadata = QCheckBox("包含仅元数据标签")
        self.local_label_include_metadata.setChecked(True)
        local_label_options.addWidget(self.local_label_include_metadata)
        self.local_label_include_pending = QCheckBox("包含待补证据标签")
        self.local_label_include_pending.setChecked(True)
        local_label_options.addWidget(self.local_label_include_pending)
        local_label_options.addStretch(1)
        advanced_filter_layout.addLayout(local_label_options)
        self.advanced_filter_panel.setVisible(False)
        import_filter_layout.addWidget(self.advanced_filter_panel)

        filter_actions = QHBoxLayout()
        filter_actions.addWidget(QLabel("标签匹配："))
        self.tag_match_mode = QComboBox()
        self.tag_match_mode.addItem("全部满足", "all")
        self.tag_match_mode.addItem("满足其一", "any")
        self.tag_match_mode.setToolTip("全部满足：所选标签都必须存在；满足其一：任意一个所选标签存在即可。")
        filter_actions.addWidget(self.tag_match_mode)
        filter_actions.addWidget(QLabel("选择标签后点击应用："))
        filter_actions.addWidget(button("应用筛选", self.search))
        filter_actions.addWidget(button("清除筛选", self.clear_filters))
        filter_actions.addStretch()
        import_filter_layout.addLayout(filter_actions)

        self.filter_drawer = QFrame()
        self.filter_drawer.setObjectName("dataFilterDrawer")
        filter_drawer_layout = QVBoxLayout(self.filter_drawer)
        filter_drawer_layout.setContentsMargins(12, 10, 12, 10)
        filter_drawer_layout.addWidget(self.import_filter_box)
        self.filter_drawer.setVisible(False)
        layout.addWidget(self.filter_drawer)

        # ---------- State + statistics ----------
        state_row = QHBoxLayout()
        self.state_label = QLabel("就绪")
        self.state_label.setObjectName("dataStateLabel")
        self.stats_label = QLabel("")
        self.stats_label.setObjectName("muted")
        self.empty_clear_button = button("清除筛选", self.clear_filters)
        self.empty_clear_button.setObjectName("secondaryButton")
        self.empty_clear_button.setVisible(False)
        state_row.addWidget(self.state_label, 1)
        state_row.addWidget(self.stats_label)
        state_row.addWidget(self.empty_clear_button)
        layout.addLayout(state_row)

        # ---------- Pagination ----------
        nav = QHBoxLayout()
        nav.setSpacing(6)
        self.first_button = button("首页", lambda: self._go_to_page(0))
        self.previous = button("上一页", self.previous_page)
        self.page_jump = QSpinBox()
        self.page_jump.setRange(1, 1)
        self.page_jump.setToolTip("跳转到指定页")
        self.page_label = QLabel("第 1 页")
        self.page_label.setObjectName("muted")
        self.next = button("下一页", self.next_page)
        self.last_button = button("末页", lambda: self._go_to_page(10 ** 9))
        for widget in (self.first_button, self.previous, self.page_jump, self.page_label,
                       self.next, self.last_button):
            nav.addWidget(widget)
        nav.addStretch(1)
        layout.addLayout(nav)

        # ---------- Table + structured detail ----------
        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setObjectName("dataTable")
        self.table.setHorizontalHeaderLabels([label for _, label in self.COLUMNS])
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        self.table.cellClicked.connect(self.select_row)
        self.table.itemDoubleClicked.connect(lambda item: self.select_row(item.row(), item.column()))
        self.table.horizontalHeader().setSectionsMovable(True)
        self.table.horizontalHeader().sectionClicked.connect(self._on_header_clicked)
        self.table.horizontalHeader().sectionResized.connect(self._save_column_widths)
        self._width_timer = QTimer(self)
        self._width_timer.setSingleShot(True)
        self._width_timer.timeout.connect(self._flush_column_widths)

        self.detail = QTextBrowser()
        self.detail.setObjectName("dataDetail")
        self.detail.setOpenExternalLinks(False)
        self.detail.setHtml(
            "<p style='color:#9aa3ad;font-size:10pt'>点击表格中的一行，查看分区整理的完整字段与证据信息。</p>"
        )
        self.detail_title = QLabel("记录详情")
        self.detail_title.setObjectName("sectionTitle")
        self.open_pair_button = button("打开配对审核", self.open_pair)
        self.open_pair_button.setEnabled(False)
        self.open_paper_button = button("打开论文审核", self._open_paper)
        self.copy_detail_button = button("复制 JSON", self._copy_detail_json)
        self.copy_peptide_button = button("复制肽序列", self._copy_peptide)
        self.copy_peptide_button.setEnabled(False)
        detail_panel = QWidget()
        detail_layout = QVBoxLayout(detail_panel)
        detail_layout.setContentsMargins(12, 0, 0, 0)
        detail_header = QHBoxLayout()
        detail_header.addWidget(self.detail_title)
        detail_header.addStretch()
        detail_header.addWidget(self.copy_peptide_button)
        detail_header.addWidget(self.copy_detail_button)
        detail_header.addWidget(self.open_paper_button)
        detail_header.addWidget(self.open_pair_button)
        detail_layout.addLayout(detail_header)
        detail_layout.addWidget(self.detail, 1)
        splitter = QSplitter()
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self.table)
        splitter.addWidget(detail_panel)
        splitter.setStretchFactor(0, 4)
        splitter.setStretchFactor(1, 2)
        layout.addWidget(splitter, 1)

        # ---------- Signals & shortcuts ----------
        self.dataset.currentIndexChanged.connect(self.dataset_changed)
        self.query.returnPressed.connect(self.search)
        self.source.returnPressed.connect(self.search)
        self.page_size.valueChanged.connect(_safe_button_slot(self._on_page_size_changed))
        self.search_mode.currentIndexChanged.connect(_safe_button_slot(self._on_search_mode_changed))
        self.fulltext_mode.currentIndexChanged.connect(
            lambda _i: self._save_settings("data/fulltext_mode", self.fulltext_mode.currentData() or "phrase")
        )
        self.page_jump.valueChanged.connect(_safe_button_slot(self._on_page_jump))
        self.filter_toggle.toggled.connect(self._on_filter_toggled)
        shortcut_search = QShortcut(QKeySequence("Ctrl+F"), self)
        shortcut_search.activated.connect(self.focus_search)
        shortcut_export = QShortcut(QKeySequence("Ctrl+E"), self)
        shortcut_export.activated.connect(self.export_current_page)

        # ---------- Restore persisted view state ----------
        self._build_column_menu()
        self._apply_visible_columns()
        self._restore_column_widths()
        mode_index = self.search_mode.findData(self._search_mode)
        if mode_index >= 0:
            self.search_mode.setCurrentIndex(mode_index)
        mode_ft_index = self.fulltext_mode.findData(self._fulltext_mode)
        if mode_ft_index >= 0:
            self.fulltext_mode.setCurrentIndex(mode_ft_index)
        self._on_search_mode_changed()
        self.filter_toggle.setChecked(bool(self._filter_expanded))
        self._on_filter_toggled(bool(self._filter_expanded))
        self._refresh_filter_chips()
        self._refresh_query_menus()
        self._apply_sort_indicator()
        self._ui_ready = True
        self.load_page()

    # ---------------- settings helpers ----------------
    def _load_settings(self):
        raw = self.settings.value("data/visible_columns")
        if isinstance(raw, str):
            try:
                parsed = json.loads(raw)
            except (TypeError, ValueError):
                parsed = None
            if isinstance(parsed, list):
                valid = [item for item in parsed if item in {key for key, _ in self.COLUMNS}]
                if valid:
                    self._visible_columns = valid
        raw = self.settings.value("data/column_widths")
        if isinstance(raw, str):
            try:
                parsed = json.loads(raw)
            except (TypeError, ValueError):
                parsed = None
            if isinstance(parsed, dict):
                self._column_widths = parsed
        try:
            self._page_size = int(self.settings.value("data/page_size", 100) or 100)
        except (TypeError, ValueError):
            self._page_size = 100
        self._search_mode = str(self.settings.value("data/search_mode", "fields") or "fields")
        self._fulltext_mode = str(self.settings.value("data/fulltext_mode", "phrase") or "phrase")
        try:
            self._sort_column = int(self.settings.value("data/sort_column", -1) or -1)
        except (TypeError, ValueError):
            self._sort_column = -1
        try:
            self._sort_order = (Qt.DescendingOrder
                               if int(self.settings.value("data/sort_order", 0) or 0)
                               else Qt.AscendingOrder)
        except (TypeError, ValueError):
            self._sort_order = Qt.AscendingOrder
        saved = self.settings.value("data/filter_expanded", False)
        self._filter_expanded = str(saved).lower() in {"1", "true", "yes"} if isinstance(saved, str) else bool(saved)
        for key, attr in (("data/saved_queries", "_saved_queries"),
                          ("data/recent_queries", "_recent_queries")):
            raw = self.settings.value(key)
            if isinstance(raw, str):
                try:
                    parsed = json.loads(raw)
                except (TypeError, ValueError):
                    parsed = None
                if isinstance(parsed, list):
                    setattr(self, attr, [item for item in parsed if isinstance(item, dict)][:20])

    def _save_settings(self, key, value):
        payload = json.dumps(value, ensure_ascii=False) if isinstance(value, (list, dict)) else value
        self.settings.setValue(key, payload)

    # ---------------- columns ----------------
    def _build_column_menu(self):
        self.column_menu.clear()
        self._column_actions = {}
        for key, label in self.COLUMNS:
            action = self.column_menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(key in self._visible_columns)
            action.triggered.connect(
                lambda checked, k=key: self._on_column_toggled(k, checked)
            )
            self._column_actions[key] = action
        self.column_menu.addSeparator()
        self.column_menu.addAction("恢复默认列", self._reset_columns)

    def _on_column_toggled(self, key, checked):
        remaining = [item for item in self._visible_columns if item != key]
        if not checked and not remaining:
            self._column_actions[key].setChecked(True)
            self._set_state("empty", "至少保留一列")
            return
        columns = [item for item, _ in self.COLUMNS
                   if (item == key and checked) or item in remaining]
        self._visible_columns = columns
        self._apply_visible_columns()
        self._save_settings("data/visible_columns", self._visible_columns)

    def _reset_columns(self):
        self._visible_columns = list(self.DEFAULT_VISIBLE_COLUMNS)
        for key, action in self._column_actions.items():
            action.setChecked(key in self._visible_columns)
        self._apply_visible_columns()
        self._save_settings("data/visible_columns", self._visible_columns)

    def _apply_visible_columns(self):
        visible = set(self._visible_columns)
        for index, (key, _label) in enumerate(self.COLUMNS):
            self.table.setColumnHidden(index, key not in visible)

    def _restore_column_widths(self):
        if not isinstance(self._column_widths, dict):
            return
        self._suppress_width_save = True
        try:
            for index, (key, _label) in enumerate(self.COLUMNS):
                width = self._column_widths.get(key)
                if isinstance(width, (int, float)) and 40 <= width <= 800:
                    self.table.setColumnWidth(index, int(width))
        finally:
            self._suppress_width_save = False

    def _save_column_widths(self, *_args):
        if not self._ui_ready or self._suppress_width_save:
            return
        self._width_timer.start(400)

    def _flush_column_widths(self):
        widths = {}
        for index, (key, _label) in enumerate(self.COLUMNS):
            width = self.table.columnWidth(index)
            if width > 0:
                widths[key] = width
        if widths:
            self._column_widths = widths
            self._save_settings("data/column_widths", widths)

    def _resize_columns(self):
        self._suppress_width_save = True
        try:
            self.table.resizeColumnsToContents()
            for index in range(len(self.COLUMNS)):
                if self.table.columnWidth(index) > 340:
                    self.table.setColumnWidth(index, 340)
        finally:
            self._suppress_width_save = False
        self._restore_column_widths()

    # ---------------- sorting ----------------
    def _apply_sort_indicator(self):
        """Show the persisted sort arrow without enabling Qt's in-table sort.

        Qt's built-in sorting reorders items visually while ``self.rows`` keeps
        the backend order, which would make the row-to-record mapping wrong.
        Sorting is applied explicitly in ``_on_header_clicked`` instead.
        """
        self._updating_sort = True
        try:
            self.table.setSortingEnabled(False)
            if 0 <= self._sort_column < len(self.COLUMNS):
                self.table.horizontalHeader().setSortIndicator(self._sort_column, self._sort_order)
        finally:
            self._updating_sort = False

    def _on_header_clicked(self, column):
        if not self._ui_ready or not (0 <= column < len(self.COLUMNS)):
            return
        if column == self._sort_column:
            self._sort_order = (Qt.DescendingOrder
                               if self._sort_order == Qt.AscendingOrder
                               else Qt.AscendingOrder)
        else:
            self._sort_column = column
            self._sort_order = Qt.AscendingOrder
        self._save_settings("data/sort_column", self._sort_column)
        self._save_settings("data/sort_order", 1 if self._sort_order == Qt.DescendingOrder else 0)
        if self._result_scope_active:
            # Snapshots hold every result in memory: sort the whole result set.
            self.load_result_snapshot_page()
        else:
            # Backend pages are sorted within the current page; the chosen
            # column/order is persisted and reused on the next visit.
            rows = self._sort_rows(list(self.rows))
            self.populate(rows, self._total_count)

    def _sort_rows(self, rows):
        if not (0 <= self._sort_column < len(self.COLUMNS)):
            return rows
        key = self.COLUMNS[self._sort_column][0]

        def value(row):
            raw = row.get(key, "")
            if isinstance(raw, (list, dict)):
                raw = json.dumps(raw, ensure_ascii=False)
            return str(raw or "").lower()

        return sorted(rows, key=value, reverse=(self._sort_order == Qt.DescendingOrder))

    # ---------------- search behaviour ----------------
    def _on_page_size_changed(self, _value=None):
        if not self._ui_ready:
            return
        self._save_settings("data/page_size", self.page_size.value())
        self.page = 0
        self.search()

    def _on_search_mode_changed(self, _index=None):
        mode = self.search_mode.currentData() or "fields"
        self.fulltext_mode.setVisible(mode == "fulltext")
        if mode == "fulltext":
            self.query.setPlaceholderText("全文检索：词、短语、肽序列、HLA 等位基因（Enter 检索）")
        else:
            self.query.setPlaceholderText("关键词：肽序列 / 抗原 / CDR3 / MHC / 记录 ID（Enter 检索）")
        self._save_settings("data/search_mode", mode)
        if self._ui_ready and mode == "fields" and self._result_scope_active:
            self.exit_result_scope()

    def _on_filter_toggled(self, checked):
        self.filter_drawer.setVisible(bool(checked))
        self.filter_toggle.setText("筛选条件 ▴" if checked else "筛选条件 ▾")
        self._save_settings("data/filter_expanded", bool(checked))
        host = getattr(self.window, "route_hosts", {}).get("data")
        if host is not None:
            host._schedule_sync()

    def _on_page_jump(self, value):
        if not self._ui_ready or self._updating_pagination:
            return
        self._go_to_page(int(value) - 1)

    def focus_search(self):
        self.help_toggle.setChecked(False)
        self.query.setFocus()
        self.query.selectAll()

    def toggle_advanced_filters(self, expanded):
        self.advanced_filter_panel.setVisible(bool(expanded))
        self.advanced_filter_toggle.setText("收起标签筛选" if expanded else "显示标签筛选")
        host = getattr(self.window, "route_hosts", {}).get("data")
        if host is not None:
            host._schedule_sync()

    def search(self):
        if not self._ui_ready:
            return
        self.page = 0
        self._refresh_filter_chips()
        self._push_recent_query()
        if (self.search_mode.currentData() or "fields") == "fulltext":
            self.run_fulltext_search()
            return
        if self._result_scope_active:
            self.load_result_snapshot_page()
        else:
            self.load_page()

    def open_fulltext_search(self):
        """Legacy entry point: switch the main search box into fulltext mode."""
        index = self.search_mode.findData("fulltext")
        if index >= 0:
            self.search_mode.setCurrentIndex(index)
        self.focus_search()

    def clear_filters(self):
        self._ui_ready = False
        try:
            self.query.clear()
            self.source.clear()
            self.import_source_type.setCurrentIndex(0)
            self.import_journal.clear()
            self.import_status.setCurrentIndex(0)
            self.import_antigen_class.setCurrentIndex(0)
            self.tag_match_mode.setCurrentIndex(0)
            for check in [*self.import_evidence_checks.values(), *self.import_antigen_evidence_checks.values()]:
                check.setChecked(False)
            for check in self.local_label_checks.values():
                check.setChecked(False)
            self.local_label_ai_min.setCurrentIndex(0)
            self.local_label_evidence_min.setCurrentIndex(0)
            self.local_label_locator_strict.setChecked(False)
            self.local_label_include_metadata.setChecked(True)
            self.local_label_include_pending.setChecked(True)
        finally:
            self._ui_ready = True
        self.search()

    def source_type_filter_changed(self, _index):
        """Keep the selected dataset fixed; only re-run the current query."""
        self.search()

    def dataset_changed(self, _index):
        if self._result_scope_active:
            self.exit_result_scope()
            return
        dataset = self.dataset.currentData()
        imported = dataset == "imported"
        literature_candidates = dataset in {"literature", "literature_candidates", "candidate_observations"}
        self.import_status.setEnabled(imported or literature_candidates)
        if not (imported or literature_candidates):
            self.import_status.setCurrentText("全部确认状态")
        self.import_source_type.blockSignals(True)
        if literature_candidates:
            self.import_source_type.setCurrentIndex(self.import_source_type.findData("literature"))
        elif dataset == "master":
            self.import_source_type.setCurrentIndex(self.import_source_type.findData(""))
        self.import_source_type.blockSignals(False)
        self.search()

    # ---------------- query states & chips ----------------
    def _query_state(self):
        return {
            "mode": self.search_mode.currentData() or "fields",
            "fulltext_mode": self.fulltext_mode.currentData() or "phrase",
            "dataset": self.dataset.currentData() or "master",
            "query": self.query.text().strip(),
            "source": self.source.text().strip(),
            "source_type": self.import_source_type.currentData() or "",
            "journal": self.import_journal.text().strip(),
            "status": self.import_status.currentText(),
            "antigen_class": self.import_antigen_class.currentData() or "",
            "page_size": self.page_size.value(),
        }

    @staticmethod
    def _query_label(state):
        query = str(state.get("query") or "").strip()
        if query:
            return query[:34]
        dataset = str(state.get("dataset") or "master")
        labels = {"master": "正式全量", "imported": "已导入", "literature": "文献结果",
                  "literature_candidates": "待确认观察", "observations": "正式观察"}
        return labels.get(dataset, "本地检索") + ("（含筛选）" if state.get("source_type") else "")

    def _push_recent_query(self):
        state = self._query_state()
        if not (state["query"] or state["source"] or state["source_type"]
                or state["journal"] or state["antigen_class"]
                or (state["status"] not in {"", "全部确认状态"})):
            return
        fingerprint = json.dumps(state, ensure_ascii=False, sort_keys=True)
        entries = [item for item in self._recent_queries
                   if json.dumps(item, ensure_ascii=False, sort_keys=True) != fingerprint]
        entries.insert(0, state)
        self._recent_queries = entries[:8]
        self._save_settings("data/recent_queries", self._recent_queries)
        self._refresh_query_menus()

    def save_current_query(self):
        state = self._query_state()
        state["name"] = self._query_label(state)
        entries = [item for item in self._saved_queries if item.get("name") != state["name"]]
        entries.insert(0, state)
        self._saved_queries = entries[:20]
        self._save_settings("data/saved_queries", self._saved_queries)
        self._refresh_query_menus()
        self._set_state("ok", f"已保存查询「{state['name']}」")

    def _apply_query_state(self, state):
        if not isinstance(state, dict):
            return
        self._ui_ready = False
        try:
            mode_index = self.search_mode.findData(state.get("mode") or "fields")
            if mode_index >= 0:
                self.search_mode.setCurrentIndex(mode_index)
            ft_index = self.fulltext_mode.findData(state.get("fulltext_mode") or "phrase")
            if ft_index >= 0:
                self.fulltext_mode.setCurrentIndex(ft_index)
            ds_index = self.dataset.findData(state.get("dataset") or "master")
            if ds_index >= 0:
                self.dataset.setCurrentIndex(ds_index)
            self.query.setText(str(state.get("query") or ""))
            self.source.setText(str(state.get("source") or ""))
            st_index = self.import_source_type.findData(state.get("source_type") or "")
            if st_index >= 0:
                self.import_source_type.setCurrentIndex(st_index)
            self.import_journal.setText(str(state.get("journal") or ""))
            status = str(state.get("status") or "全部确认状态")
            status_index = self.import_status.findText(status)
            if status_index >= 0:
                self.import_status.setCurrentIndex(status_index)
            cls_index = self.import_antigen_class.findData(state.get("antigen_class") or "")
            if cls_index >= 0:
                self.import_antigen_class.setCurrentIndex(cls_index)
            try:
                self.page_size.setValue(max(10, min(500, int(state.get("page_size") or 100))))
            except (TypeError, ValueError):
                pass
        finally:
            self._ui_ready = True
        self._on_search_mode_changed()
        self.search()

    def _refresh_query_menus(self):
        self.recent_menu.clear()
        recent_title = self.recent_menu.addAction("最近查询")
        recent_title.setEnabled(False)
        for state in self._recent_queries[:8]:
            self.recent_menu.addAction(
                self._query_label(state),
                lambda _c=False, s=state: self._apply_query_state(s),
            )
        self.recent_menu.addSeparator()
        saved_title = self.recent_menu.addAction("已保存查询")
        saved_title.setEnabled(False)
        if not self._saved_queries:
            empty = self.recent_menu.addAction("（暂无，点 ☆ 保存查询）")
            empty.setEnabled(False)
        for state in self._saved_queries[:20]:
            self.recent_menu.addAction(
                "☆ " + str(state.get("name") or self._query_label(state)),
                lambda _c=False, s=state: self._apply_query_state(s),
            )
        self.recent_menu.addSeparator()
        self.recent_menu.addAction("清空最近查询", self._clear_recent_queries)

    def _clear_recent_queries(self):
        self._recent_queries = []
        self._save_settings("data/recent_queries", [])
        self._refresh_query_menus()

    def _refresh_filter_chips(self):
        while self.chip_layout.count():
            item = self.chip_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        chips = []
        query = self.query.text().strip()
        if query:
            chips.append(("关键词：" + query[:24], lambda: (self.query.clear(), self.search())))
        source = self.source.text().strip()
        if source:
            chips.append(("来源：" + source[:20], lambda: (self.source.clear(), self.search())))
        if (self.dataset.currentData() or "master") != "master":
            chips.append(("数据集：" + self.dataset.currentText(),
                          lambda: (self.dataset.setCurrentIndex(0), self.search())))
        source_type = self.import_source_type.currentData() or ""
        if source_type:
            chips.append(("来源类型：" + self.import_source_type.currentText(),
                          lambda: (self.import_source_type.setCurrentIndex(0), self.search())))
        journal = self.import_journal.text().strip()
        if journal:
            chips.append(("期刊：" + journal[:20], lambda: (self.import_journal.clear(), self.search())))
        status = self.import_status.currentText()
        if status and status != "全部确认状态":
            chips.append(("状态：" + status,
                          lambda: (self.import_status.setCurrentIndex(0), self.search())))
        antigen_class = self.import_antigen_class.currentData() or ""
        if antigen_class:
            chips.append(("分类：" + self.import_antigen_class.currentText(),
                          lambda: (self.import_antigen_class.setCurrentIndex(0), self.search())))
        tag_count = sum(1 for check in [*self.import_evidence_checks.values(),
                                        *self.import_antigen_evidence_checks.values(),
                                        *self.local_label_checks.values()] if check.isChecked())
        if tag_count:
            def clear_tags():
                for check in [*self.import_evidence_checks.values(),
                              *self.import_antigen_evidence_checks.values(),
                              *self.local_label_checks.values()]:
                    check.setChecked(False)
                self.search()
            chips.append((f"标签 {tag_count} 项", clear_tags))
        if not chips:
            hint = QLabel("未设置筛选条件")
            hint.setObjectName("muted")
            self.chip_layout.addWidget(hint)
        else:
            for label, clear_fn in chips[:8]:
                chip = QToolButton()
                chip.setObjectName("dataChip")
                chip.setText(label + "  ×")
                chip.setToolTip("点击移除此条件")
                chip.setCursor(Qt.PointingHandCursor)
                chip.clicked.connect(_safe_button_slot(clear_fn))
                self.chip_layout.addWidget(chip)
        self.chip_layout.addStretch(1)

    # ---------------- loading, state & pagination ----------------
    def _set_state(self, kind, text):
        colors = {"loading": "#2f6f4f", "ok": "#374151",
                  "empty": "#b26a00", "error": "#c0392b"}
        self.state_label.setText(text)
        self.state_label.setStyleSheet(
            f"color: {colors.get(kind, '#374151')}; font-weight: 600; padding: 2px 0;"
        )
        self.empty_clear_button.setVisible(kind == "empty")

    def _cancel_active_worker(self):
        current = getattr(self, "worker", None)
        if isinstance(current, Worker) and current.isRunning():
            # The backend call may finish, but a monotonically increasing
            # request sequence guarantees its result is discarded.
            current.request_cancel()

    def _drop_worker(self, worker):
        try:
            self._old_workers.remove(worker)
        except ValueError:
            pass

    def load_page(self):
        if self._result_scope_active:
            self.load_result_snapshot_page()
            return
        self.previous.setEnabled(self.page > 0)
        self.next.setEnabled(False)
        self._set_state("loading", "正在读取本地数据…")
        self.window.statusBar().showMessage("正在读取本地数据...")
        self._request_seq += 1
        seq = self._request_seq
        self._cancel_active_worker()
        dataset = self.dataset.currentData()
        evidence_tags = [tag for tag, check in self.import_evidence_checks.items() if check.isChecked()]
        antigen_evidence_tags = [tag for tag, check in self.import_antigen_evidence_checks.items() if check.isChecked()]
        label_keys = [key for key, check in self.local_label_checks.items() if check.isChecked()]
        worker = Worker(
            search_local_data_page,
            dataset,
            self.query.text().strip(),
            self.source.text().strip(),
            self.page_size.value(),
            self.page * self.page_size.value(),
            self.import_source_type.currentData() or "",
            self.import_journal.text().strip(),
            evidence_tags,
            "" if self.import_status.currentText() == "全部确认状态" else self.import_status.currentText(),
            self.import_antigen_class.currentData() or "",
            antigen_evidence_tags,
            self.tag_match_mode.currentData() or "all",
            label_keys,
            self.tag_match_mode.currentData() or "all",
            self.local_label_ai_min.currentData() or "",
            self.local_label_evidence_min.currentData() or "",
            (["fulltext", "supplement"] if self.local_label_locator_strict.isChecked() else [])
            + ([] if self.local_label_include_pending.isChecked() else ["exclude_pending"]),
            self.local_label_include_metadata.isChecked(),
        )
        worker.completed.connect(lambda result, s=seq: self._on_page_result(result, s))
        worker.failed.connect(lambda error, s=seq: self._on_page_error(error, s))
        worker.finished.connect(lambda: self._drop_worker(worker))
        self.worker = worker
        self._old_workers.append(worker)
        worker.start()

    def _on_page_result(self, result, seq):
        if seq != self._request_seq:
            return
        self.populate_page_result(result)

    def _on_page_error(self, error, seq):
        if seq != self._request_seq:
            return
        message = str(error)
        self._set_state("error", f"读取失败：{message[:120]}")
        self.window.statusBar().showMessage(f"读取失败：{message}", 8000)

    def populate_page_result(self, result):
        if isinstance(result, dict) and isinstance(result.get("rows"), list):
            self._total_count = int(result.get("total_count") or 0)
            self.populate(result.get("rows") or [], self._total_count)
            return
        rows = result or []
        self._total_count = len(rows)
        self.populate(rows, self._total_count)

    def run_fulltext_search(self):
        text = self.query.text().strip()
        if not text:
            self._set_state("empty", "请输入检索词后使用全文检索")
            return
        self._set_state("loading", "正在建立/查询全文索引…")
        self._request_seq += 1
        seq = self._request_seq
        self._cancel_active_worker()
        mode = self.fulltext_mode.currentData() or "phrase"
        worker = Worker(domain_tools.search_peptides_fulltext, text, 500, mode)
        worker.completed.connect(
            lambda result, s=seq, q=text: self._on_fulltext_result(result, s, q)
        )
        worker.failed.connect(lambda error, s=seq: self._on_page_error(error, s))
        worker.finished.connect(lambda: self._drop_worker(worker))
        self.worker = worker
        self._old_workers.append(worker)
        worker.start()

    def _on_fulltext_result(self, result, seq, query):
        if seq != self._request_seq:
            return
        records = (result or {}).get("records") or []
        rows = []
        for item in records:
            if not isinstance(item, dict):
                continue
            rows.append({
                "peptide_id": item.get("candidate_id") or "",
                "peptide": item.get("sequence") or "",
                "classification_type": item.get("primary_class") or "",
                "source_database": item.get("source") or "",
                "source_reference": item.get("source_reference") or "",
                "journal": item.get("journal") or "",
                "title": item.get("study_id") or "",
                "evidence_locator": item.get("snippet") or "",
                "evidence_tags": item.get("evidence_ids") or [],
                "review_status": "候选观察",
                "source_type": "literature",
                "source_table_or_view": "obs_fts",
            })
        self._result_kind = "fulltext"
        self._result_meta = {
            "engine": (result or {}).get("engine"),
            "count": (result or {}).get("count"),
            "index_documents": (result or {}).get("index_documents"),
        }
        self.load_fulltext_results(rows, query)

    def load_fulltext_results(self, rows, query=""):
        self._result_rows = [dict(row) for row in (rows or []) if isinstance(row, dict)]
        self._result_query = str(query or "")
        self._result_run_id = ""
        self._result_total_count = len(self._result_rows)
        self._result_path = ""
        self._result_scope_active = True
        self.page = 0
        self._clear_filter_inputs()
        self.result_scope_panel.setVisible(True)
        self.detail_title.setText(translated_text("记录详情 · 全文检索", self.window.language))
        self.load_result_snapshot_page()
        meta = self._result_meta
        self.result_scope_label.setText(
            f"全文检索 “{self._result_query}” · {meta.get('engine') or 'FTS5'} · "
            f"{len(self._result_rows)} 条 / 索引 {meta.get('index_documents') or 0} 条 · "
            "结果为候选观察，需证据核验"
        )

    def _clear_filter_inputs(self):
        self._ui_ready = False
        try:
            self.query.clear()
            self.source.clear()
            self.import_source_type.setCurrentIndex(0)
            self.import_journal.clear()
            self.import_status.setCurrentIndex(0)
            self.import_antigen_class.setCurrentIndex(0)
            self.tag_match_mode.setCurrentIndex(0)
            for check in [*self.import_evidence_checks.values(),
                          *self.import_antigen_evidence_checks.values(),
                          *self.local_label_checks.values()]:
                check.setChecked(False)
            self.local_label_ai_min.setCurrentIndex(0)
            self.local_label_evidence_min.setCurrentIndex(0)
            self.local_label_locator_strict.setChecked(False)
            self.local_label_include_metadata.setChecked(True)
            self.local_label_include_pending.setChecked(True)
        finally:
            self._ui_ready = True
        self._refresh_filter_chips()

    def _display_row(self, row):
        if str(row.get("source_table_or_view") or "") == "candidate_observations" or row.get("candidate_id"):
            info = peptide_information(row, row)
            payload = row.get("payload") if isinstance(row.get("payload"), dict) else row
            classification = (
                payload.get("confirmed_class") or payload.get("provisional_class")
                or payload.get("antigen_class") or row.get("confirmed_class")
                or row.get("provisional_class") or row.get("antigen_class")
            )
            row = {**row, "peptide_id": info["peptide_id"], "peptide": info["sequence"],
                   "classification_type": peptide_classification_label(classification),
                   "research_use": info["research_use"],
                   "completeness": info["completeness"], "information_confidence": info["confidence"],
                   "source_reference": info["source_article"],
                   "evidence_locator": info["evidence_locator"]}
        else:
            classification = (
                row.get("confirmed_class") or row.get("provisional_class")
                or row.get("antigen_class")
            )
            row = {**row, "classification_type": peptide_classification_label(classification)}
        result = dict(row)
        for key, _label in self.COLUMNS:
            value = result.get(key, "")
            if key == "source_type":
                value = SOURCE_TYPES.get(str(value), value)
            elif key == "antigen_class":
                value = antigen_class_label(value)
            elif key in {"antigen_evidence_tags", "evidence_tags", "provenance_tags"}:
                tag_values = value if isinstance(value, list) else []
                if not tag_values and isinstance(value, str):
                    try:
                        parsed = json.loads(value)
                        if isinstance(parsed, list):
                            tag_values = parsed
                    except (TypeError, ValueError, json.JSONDecodeError):
                        tag_values = [part.strip() for part in value.split(",") if part.strip()]
                labels = ANTIGEN_EVIDENCE_TAGS if key == "antigen_evidence_tags" else EVIDENCE_TAGS
                value = "、".join(labels.get(tag, tag) for tag in tag_values)
            elif key == "validation_flags":
                if isinstance(value, list):
                    value = "、".join(VALIDATION_FLAG_LABELS.get(flag, flag) for flag in value)
            result[key] = value
        return result

    def populate(self, rows, total_count=None):
        self.rows = rows
        if total_count is not None:
            self._total_count = max(0, int(total_count))
        highlight = self.query.text().strip().lower()
        self._updating_sort = True
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            display = self._display_row(row)
            for column, (key, _label) in enumerate(self.COLUMNS):
                value = display.get(key, "")
                text = str(value)
                item = QTableWidgetItem(text)
                item.setToolTip(text[:400])
                item.setData(Qt.UserRole, index)
                if highlight and highlight in text.lower():
                    item.setBackground(QColor("#fff2b8"))
                    item.setForeground(QColor("#5c4100"))
                self.table.setItem(index, column, item)
        self._resize_columns()
        self._apply_sort_indicator()
        self._updating_sort = False
        self._update_pagination()
        self._update_stats()
        if not rows:
            self._set_state("empty", "没有符合条件的记录 · 试试放宽筛选或清除条件")
            self.detail.setHtml(
                "<p style='color:#9aa3ad;font-size:10pt'>当前没有结果。"
                "可以清除筛选条件，或切换数据集 / 检索模式后重试。</p>"
            )
            self.selected_row = None
            self.open_pair_button.setEnabled(False)
            self.copy_peptide_button.setEnabled(False)
        else:
            self._set_state("ok", f"已显示 {len(rows):,} 条（共 {self._total_count:,} 条）")
        self.window.statusBar().showMessage(f"已读取本地数据：{len(rows)} 条")

    def _update_stats(self):
        rows = self.rows or []
        if not rows:
            self.stats_label.setText("")
            return
        database = sum(1 for row in rows if str(row.get("source_type") or "") == "database")
        literature = sum(1 for row in rows if str(row.get("source_type") or "") == "literature")
        confirmed = sum(1 for row in rows if str(row.get("review_status") or "") in {"approved", "published"})
        pending = sum(1 for row in rows if str(row.get("review_status") or "") in {"pending", "needs_revision"})
        evidenced = sum(1 for row in rows if row.get("evidence_tags") or row.get("evidence_locator"))
        self.stats_label.setText(
            f"本页 {len(rows)} 条 · 数据库 {database} / 文献 {literature} · "
            f"已确认 {confirmed} / 待确认 {pending} · 有证据 {evidenced}"
        )

    def _update_pagination(self):
        page_size = max(1, self.page_size.value())
        total_pages = max(1, (self._total_count + page_size - 1) // page_size)
        if self.page >= total_pages:
            self.page = total_pages - 1
        self._updating_pagination = True
        try:
            self.page_jump.setRange(1, total_pages)
            self.page_jump.setValue(self.page + 1)
            self.page_label.setText(
                f"第 {self.page + 1} / {total_pages} 页 · 共 {self._total_count:,} 条"
            )
            self.first_button.setEnabled(self.page > 0)
            self.previous.setEnabled(self.page > 0)
            self.next.setEnabled(self.page + 1 < total_pages)
            self.last_button.setEnabled(self.page + 1 < total_pages)
        finally:
            self._updating_pagination = False

    def _go_to_page(self, page_number):
        page_size = max(1, self.page_size.value())
        total_pages = max(1, (self._total_count + page_size - 1) // page_size)
        self.page = max(0, min(int(page_number), total_pages - 1))
        if self._result_scope_active:
            self.load_result_snapshot_page()
        else:
            self.load_page()

    def previous_page(self):
        self._go_to_page(self.page - 1)

    def next_page(self):
        self._go_to_page(self.page + 1)

    # ---------------- Agent result snapshot ----------------
    def load_agent_results(self, rows, query="", run_id="", total_count=None,
                           result_path="", source_summary=None):
        """Open an in-memory Agent result snapshot for local review."""
        self._result_rows = [dict(row) for row in (rows or []) if isinstance(row, dict)]
        self._result_query = str(query or "")
        self._result_run_id = str(run_id or "")
        self._result_total_count = int(total_count) if total_count is not None else len(self._result_rows)
        self._result_path = str(result_path or "")
        self._result_scope_active = True
        self._result_kind = "agent"
        self._result_meta = {}
        self.page = 0
        self._clear_filter_inputs()
        self.result_scope_panel.setVisible(True)
        self.detail_title.setText(translated_text("记录详情 · Agent 结果", self.window.language))
        self.load_result_snapshot_page()
        parts = [f"Agent 结果快照 · {len(self._result_rows):,} 条"]
        if self._result_query:
            parts.append(f"查询 “{self._result_query[:60]}”")
        if self._result_run_id:
            parts.append(f"运行 {self._result_run_id}")
        summary = str(source_summary or "").strip()
        if summary:
            parts.append(summary[:80])
        if self._result_path:
            parts.append("完整 JSON 已保存")
        self.result_scope_label.setText(" · ".join(parts))

    def load_result_snapshot_page(self):
        if not self._result_scope_active:
            return
        filtered = self._sort_rows(self._filtered_result_rows())
        page_size = max(1, self.page_size.value())
        start = self.page * page_size
        page_rows = filtered[start:start + page_size]
        self.populate(page_rows, len(filtered))
        self.window.statusBar().showMessage(f"已显示结果快照：{len(page_rows)} 条")

    @staticmethod
    def _display_source_value(row):
        for key in ("source_database", "source_type", "journal"):
            value = row.get(key) if isinstance(row, dict) else None
            if value is not None and str(value).strip():
                return str(value).strip()
        return "未知来源"

    def _snapshot_value(self, row, *keys):
        for key in keys:
            value = row.get(key) if isinstance(row, dict) else None
            if value is not None and str(value).strip():
                return str(value).strip()
        return ""

    def _snapshot_tags(self, row, key):
        value = row.get(key) if isinstance(row, dict) else None
        if isinstance(value, list):
            return {str(item).strip() for item in value if str(item).strip()}
        return {item.strip() for item in str(value or "").replace("，", ",").split(",") if item.strip()}

    def _filtered_result_rows(self):
        rows = list(self._result_rows)
        query = self.query.text().strip().lower()
        source = self.source.text().strip().lower()
        source_type = str(self.import_source_type.currentData() or "").strip()
        journal = self.import_journal.text().strip().lower()
        status = self.import_status.currentText()
        antigen_class = str(self.import_antigen_class.currentData() or "")
        evidence_tags = {tag for tag, check in self.import_evidence_checks.items() if check.isChecked()}
        antigen_tags = {tag for tag, check in self.import_antigen_evidence_checks.items() if check.isChecked()}
        label_keys = {key for key, check in self.local_label_checks.items() if check.isChecked()}
        output = []
        for row in rows:
            searchable = " ".join(str(row.get(key, "")) for key, _ in self.COLUMNS).lower()
            if query and query not in searchable:
                continue
            if source and source != self._snapshot_value(row, "source_database", "source_type").lower():
                continue
            if source_type and str(row.get("source_type") or "") != source_type:
                continue
            if journal and journal not in str(row.get("journal") or "").lower():
                continue
            if status and status != "全部确认状态" and str(row.get("review_status") or "") != status:
                continue
            if antigen_class and str(row.get("antigen_class") or "") != antigen_class:
                continue
            if evidence_tags and not self._tags_match_for_page(evidence_tags, self._snapshot_tags(row, "evidence_tags")):
                continue
            if antigen_tags and not self._tags_match_for_page(antigen_tags, self._snapshot_tags(row, "antigen_evidence_tags")):
                continue
            if label_keys:
                assignments = row.get("label_assignments") if isinstance(row.get("label_assignments"), list) else []
                assignments = [item for item in assignments if isinstance(item, dict)]
                if not self.local_label_include_metadata.isChecked():
                    assignments = [item for item in assignments if str(item.get("locator_status") or "") != "metadata"]
                if not self.local_label_include_pending.isChecked():
                    assignments = [item for item in assignments if str(item.get("label_key") or "") != "evidence_pending"]
                ai_min = {"": 0, "medium": 2, "strong": 3}.get(str(self.local_label_ai_min.currentData() or ""), 0)
                evidence_min = {"": 0, "medium": 2, "strong": 3}.get(str(self.local_label_evidence_min.currentData() or ""), 0)
                rank = {"weak": 1, "medium": 2, "strong": 3}
                assignments = [item for item in assignments if rank.get(str(item.get("ai_confidence") or "weak"), 0) >= ai_min and rank.get(str(item.get("evidence_strength") or "unknown"), 0) >= evidence_min]
                if self.local_label_locator_strict.isChecked():
                    assignments = [item for item in assignments if str(item.get("locator_status") or "") in {"fulltext", "supplement"}]
                actual = {str(item.get("label_key") or "") for item in assignments}
                if (bool(label_keys & actual) if self.tag_match_mode.currentData() == "any" else label_keys.issubset(actual)) is False:
                    continue
            output.append(row)
        return output

    def _tags_match_for_page(self, selected, actual):
        selected = set(selected or [])
        actual = set(actual or [])
        if not selected:
            return True
        if self.tag_match_mode.currentData() == "any":
            return bool(selected & actual)
        return selected.issubset(actual)

    def exit_result_scope(self):
        self._result_rows = []
        self._result_query = ""
        self._result_run_id = ""
        self._result_total_count = 0
        self._result_path = ""
        self._result_scope_active = False
        self._result_meta = {}
        self.result_scope_panel.setVisible(False)
        self.detail_title.setText(translated_text("记录详情", self.window.language))
        self.search()

    # ---------------- structured detail ----------------
    def _render_detail(self, row):
        groups = [
            ("基本信息", [("肽 ID", "peptide_id"), ("肽序列", "peptide"),
                      ("分类类型", "classification_type"), ("研究用途", "research_use"),
                      ("信息完整度", "completeness"), ("信息置信度", "information_confidence")]),
            ("序列与 MHC", [("TCR α CDR3", "tcr_alpha_cdr3"), ("TCR β CDR3", "tcr_beta_cdr3"),
                       ("MHC/HLA", "mhc_allele"), ("结果", "binding_outcome_as_reported")]),
            ("证据与定位", [("来源文章", "source_reference"), ("证据位置", "evidence_locator"),
                       ("真实性证据", "evidence_tags"), ("肿瘤抗原证据", "antigen_evidence_tags"),
                       ("质量提示", "validation_flags"), ("确认状态", "review_status")]),
            ("来源与溯源", [("来源数据库", "source_database"), ("数据表/视图", "source_table_or_view"),
                       ("记录编号", "source_record_id"), ("配对键", "dedup_pair_key"),
                       ("原始文件", "raw_file"), ("来源类型", "source_type"),
                       ("期刊", "journal"), ("论文标题", "title")]),
        ]

        def fmt(key, value):
            if isinstance(value, list):
                value = "、".join(str(item) for item in value)
            elif isinstance(value, dict):
                value = json.dumps(value, ensure_ascii=False)
            text = str(value or "").strip()
            if not text:
                return ""
            if key == "source_type":
                text = SOURCE_TYPES.get(text, text)
            elif key == "antigen_class":
                text = antigen_class_label(text)
            return html.escape(text)[:600]

        parts = []
        for group_title, fields in groups:
            lines = []
            for label, key in fields:
                value = fmt(key, row.get(key))
                if value:
                    lines.append(
                        "<tr><td style='color:#6b7280;padding:2px 10px 2px 0;white-space:nowrap'>"
                        f"{html.escape(label)}</td><td style='color:#1f2937'>{value}</td></tr>"
                    )
            if lines:
                parts.append(
                    f"<h4 style='margin:10px 0 4px;color:#2f6f4f'>{html.escape(group_title)}</h4>"
                    "<table style='font-size:10pt'>" + "".join(lines) + "</table>"
                )
        if not parts:
            return "<p style='color:#9aa3ad'>该记录没有可显示的字段。</p>"
        return "".join(parts)

    def select_row(self, row, _column):
        if row >= len(self.rows):
            return
        source_row = row
        anchor = self.table.item(row, 0)
        if anchor is not None:
            mapped = anchor.data(Qt.UserRole)
            if mapped is not None:
                try:
                    source_row = int(mapped)
                except (TypeError, ValueError):
                    source_row = row
        if source_row >= len(self.rows):
            return
        self.selected_row = self.rows[source_row]
        selected = self.selected_row
        record_id = selected.get("source_record_id") or selected.get("peptide_id") or ""
        self.detail_title.setText(
            f"记录详情 · {selected.get('source_database', '')} / {record_id}"
        )
        self.open_pair_button.setEnabled(bool(
            selected.get("dedup_pair_key") or selected.get("pair_key")
        ))
        self.copy_peptide_button.setEnabled(bool(selected.get("peptide")))
        self.detail.setHtml(self._render_detail(selected))

    def _copy_detail_json(self):
        if not self.selected_row:
            return
        QApplication.clipboard().setText(json.dumps(self.selected_row, ensure_ascii=False, indent=2))
        self.window.statusBar().showMessage("已复制记录 JSON", 4000)

    def _copy_peptide(self):
        if not self.selected_row:
            return
        QApplication.clipboard().setText(str(self.selected_row.get("peptide") or ""))
        self.window.statusBar().showMessage("已复制肽序列", 4000)

    def _open_paper(self):
        self.window.open_route("paper")

    def open_pair(self):
        if not self.selected_row:
            return
        pair_key = self.selected_row.get("dedup_pair_key") or self.selected_row.get("pair_key", "")
        self.window.open_pair_query(pair_key)

    # ---------------- export ----------------
    def _export_matrix(self, rows):
        visible = [(key, label) for index, (key, label) in enumerate(self.COLUMNS)
                   if not self.table.isColumnHidden(index)]
        if not visible:
            visible = self.COLUMNS[:10]
        matrix = [[label for _key, label in visible]]
        for row in rows:
            display = self._display_row(row)
            values = []
            for key, _label in visible:
                value = display.get(key, "")
                if isinstance(value, (list, dict)):
                    value = json.dumps(value, ensure_ascii=False)
                values.append(str(value or ""))
            matrix.append(values)
        return matrix

    def export_current_page(self):
        self._export_rows(list(self.rows), "数据检索_当前页")

    def export_all_results(self):
        if self._result_scope_active:
            rows = self._sort_rows(self._filtered_result_rows())
        else:
            rows = list(self.rows)
        self._export_rows(rows, "数据检索_全部结果")

    def export_csv(self):
        rows = list(self.rows)
        if not rows:
            self._set_state("empty", "没有可导出的结果")
            return
        try:
            target = workspace.ensure_workspace() / (
                f"数据检索_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
            )
            with open(target, "w", encoding="utf-8-sig", newline="") as handle:
                csv.writer(handle).writerows(self._export_matrix(rows))
            self._set_state("ok", f"已导出 CSV：{target}")
            self.window.statusBar().showMessage(f"已导出 CSV：{target}", 8000)
        except Exception as exc:
            self._set_state("error", f"导出 CSV 失败：{exc}")

    def _export_rows(self, rows, title):
        if not rows:
            self._set_state("empty", "没有可导出的结果")
            return
        try:
            result = general_tools.export_xlsx(
                title=title,
                sheets=[{"name": "检索结果", "rows": self._export_matrix(rows)}],
            )
            path = (result or {}).get("path")
            if not path:
                raise RuntimeError((result or {}).get("error") or "未返回文件路径")
            self._set_state("ok", f"已导出 Excel：{path}")
            self.window.statusBar().showMessage(f"已导出 Excel：{path}", 8000)
        except Exception as exc:
            self._set_state("error", f"导出失败：{exc}")



class PairPage(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window = window
        self.rows = []
        self.group_rows = []
        self.selected_pair = ""
        layout = QVBoxLayout(self)
        title = QLabel("配对/观察组审核")
        title.setObjectName("pageTitle")
        layout.addWidget(title)
        subtitle = QLabel("并排比较同一标准化配对的来源记录。相同结果方向可补充真实性证据；不同结果方向仍作为冲突保留。")
        subtitle.setObjectName("muted")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)
        row = QHBoxLayout()
        self.query = QLineEdit()
        self.query.setPlaceholderText("输入 pair_key、TCR CDR3、肽或 MHC")
        row.addWidget(self.query, 1)
        row.addWidget(button("搜索", self.search))
        layout.addLayout(row)
        self.table = QTableWidget(0, 12)
        self.table.setHorizontalHeaderLabels(["来源", "来源类型", "期刊", "记录 ID", "TCRα", "TCRβ", "肽", "MHC", "结果", "证据标签", "确认状态", "pair_key"])
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.cellClicked.connect(self.select_row)
        self.table.setAlternatingRowColors(True)
        self.table.setMinimumHeight(190)
        layout.addWidget(self.table)

        comparison_box = QGroupBox("来源并排比较")
        comparison_layout = QVBoxLayout(comparison_box)
        self.comparison = QTableWidget(0, 1)
        self.comparison.setHorizontalHeaderLabels(["字段"])
        self.comparison.setSelectionMode(QAbstractItemView.NoSelection)
        self.comparison.setEditTriggers(QAbstractItemView.NoEditTriggers)
        comparison_layout.addWidget(self.comparison)
        layout.addWidget(comparison_box, 2)

        bottom = QHBoxLayout()
        review_box = QGroupBox("人工审核")
        review_form = QFormLayout(review_box)
        self.review_status = QComboBox()
        self.review_status.addItems(["未审核", "已核对来源", "标签差异已解释", "真实方向冲突保留", "需要补充原文"])
        self.reviewer = QLineEdit()
        self.review_notes = QLineEdit()
        self.review_notes.setPlaceholderText("记录判断依据、待补充内容或冲突解释")
        review_form.addRow("状态", self.review_status)
        review_form.addRow("审核人", self.reviewer)
        review_form.addRow("备注", self.review_notes)
        review_form.addRow(button("保存审核", self.save_review), QLabel(""))
        self.merge_button = button("合并相同数据证据", self.merge_evidence)
        self.merge_button.setEnabled(False)
        review_form.addRow(self.merge_button, QLabel("只合并同 pair 且结果一致的来源"))
        bottom.addWidget(review_box, 1)

        agent_box = QGroupBox("智能助手分析建议")
        agent_layout = QVBoxLayout(agent_box)
        self.agent_button = button("分析当前观察组", self.analyze)
        self.agent_button.setEnabled(False)
        agent_layout.addWidget(self.agent_button)
        self.agent_output = QPlainTextEdit()
        self.agent_output.setReadOnly(True)
        self.agent_output.setPlaceholderText("智能助手的一致性判断、冲突解释和证据建议会显示在这里")
        agent_layout.addWidget(self.agent_output, 1)
        bottom.addWidget(agent_box, 1)
        layout.addLayout(bottom, 1)

    def search(self):
        query = self.query.text().strip()
        if not query:
            return
        self.window.statusBar().showMessage("正在搜索全量数据...")
        self.worker = Worker(search_all_records, query, "", 200)
        self.worker.completed.connect(self.populate)
        self.worker.failed.connect(lambda e: QMessageBox.critical(self, "搜索失败", e))
        self.worker.start()

    def populate(self, rows):
        self.rows = rows
        self.table.setRowCount(len(rows))
        keys = ["source_database", "source_type", "journal", "source_record_id", "tcr_alpha_cdr3", "tcr_beta_cdr3", "peptide", "mhc_allele", "binding_outcome_as_reported", "evidence_tags", "review_status", "dedup_pair_key"]
        for i, row in enumerate(rows):
            for j, key in enumerate(keys):
                value = row.get(key, "")
                if key == "source_type":
                    value = SOURCE_TYPES.get(str(value), value)
                elif key == "evidence_tags":
                    value = "、".join(EVIDENCE_TAGS.get(tag, tag) for tag in (value or [])) if isinstance(value, list) else value
                self.table.setItem(i, j, QTableWidgetItem(str(value)))
        self.table.resizeColumnsToContents()
        self.window.statusBar().showMessage(f"找到 {len(rows)} 条记录")

    def select_row(self, row, _column):
        if row < len(self.rows):
            self.selected_source_row = self.rows[row]
            pair = self.rows[row].get("dedup_pair_key", "")
            self.selected_pair = pair
            self.group_rows = get_pair_group(pair, 1000)
            self.agent_button.setEnabled(bool(self.group_rows))
            self.merge_button.setEnabled(self.target_for_merge(self.selected_source_row) is not None)
            self.populate_comparison()
            self.window.statusBar().showMessage(f"已载入观察组：{pair} · {len(self.group_rows)} 条来源记录")

    @staticmethod
    def target_for_merge(row):
        # Formal rows can retain their original source_table_or_view
        # (for example imported_records or candidate_observations). The
        # stable observation_id is the authoritative signal here.
        if row.get("observation_id"):
            return "observation", str(row["observation_id"])
        if row.get("record_id"):
            return "imported_record", str(row["record_id"])
        return None

    def merge_evidence(self):
        source_row = getattr(self, "selected_source_row", None)
        target = self.target_for_merge(source_row or {})
        if not self.selected_pair or not target:
            QMessageBox.warning(self, "无法合并", "请选择已导入或已发布的记录。主 CSV 只读，不能直接写回。")
            return
        self.merge_button.setEnabled(False)
        self.agent_output.setPlainText("正在合并同数据的真实性证据；冲突结果会保留为独立记录...")
        self.worker = Worker(
            merge_pair_evidence,
            self.selected_pair,
            target[1],
            target[0],
            self.reviewer.text().strip() or "gui_user",
            self.review_notes.text().strip() or "Pair 页面人工合并同数据证据",
        )
        self.worker.completed.connect(self.merge_done)
        self.worker.failed.connect(self.merge_failed)
        self.worker.start()

    def merge_done(self, result):
        self.merge_button.setEnabled(True)
        self.agent_output.setPlainText(json.dumps(result, ensure_ascii=False, indent=2))
        self.group_rows = get_pair_group(self.selected_pair, 1000)
        self.populate_comparison()
        self.window.statusBar().showMessage("证据已补充到目标记录，原始来源记录保留")

    def merge_failed(self, error):
        self.merge_button.setEnabled(True)
        self.agent_output.setPlainText(f"证据合并失败：\n{error}")
        self.window.statusBar().showMessage("证据合并失败")

    def populate_comparison(self):
        fields = [
            ("TCR α", "tcr_alpha_cdr3"),
            ("TCR β", "tcr_beta_cdr3"),
            ("Peptide", "peptide"),
            ("MHC", "mhc_allele"),
            ("结果", "binding_outcome_as_reported"),
            ("来源引用", "source_reference"),
            ("原始文件", "raw_file"),
            ("来源类型", "source_type"),
            ("期刊", "journal"),
            ("分类类型", "antigen_class"),
            ("分类冲突", "antigen_class_conflicts"),
            ("抗原来源描述", "antigen_description"),
            ("肿瘤抗原证据", "antigen_evidence_tags"),
            ("真实性证据", "evidence_tags"),
            ("补充证据来源", "evidence_sources"),
            ("质量提示", "validation_flags"),
            ("确认状态", "review_status"),
        ]
        rows = self.group_rows[:12]
        self.comparison.setColumnCount(1 + len(rows))
        headers = ["字段"] + [
            f"{item.get('source_database', '')}\n{item.get('source_record_id', '')}" for item in rows
        ]
        self.comparison.setHorizontalHeaderLabels(headers)
        self.comparison.setRowCount(len(fields))
        for row_index, (label, key) in enumerate(fields):
            self.comparison.setItem(row_index, 0, QTableWidgetItem(label))
            for column_index, item in enumerate(rows, start=1):
                raw_value = item.get(key, "") or ""
                if key == "source_type":
                    raw_value = SOURCE_TYPES.get(str(raw_value), raw_value)
                elif key == "evidence_tags":
                    raw_value = "、".join(EVIDENCE_TAGS.get(tag, tag) for tag in raw_value) if isinstance(raw_value, list) else raw_value
                elif key == "antigen_class":
                    raw_value = antigen_class_label(raw_value)
                elif key == "antigen_class_conflicts":
                    raw_value = "、".join(antigen_class_label(item) for item in raw_value) if isinstance(raw_value, list) else raw_value
                elif key == "antigen_evidence_tags":
                    raw_value = "、".join(ANTIGEN_EVIDENCE_TAGS.get(tag, tag) for tag in raw_value) if isinstance(raw_value, list) else raw_value
                elif key == "validation_flags":
                    raw_value = "、".join(VALIDATION_FLAG_LABELS.get(flag, flag) for flag in raw_value) if isinstance(raw_value, list) else raw_value
                elif key == "evidence_sources":
                    if isinstance(raw_value, list):
                        raw_value = "、".join(str(item.get("source_record_id") or item.get("record_id") or "") for item in raw_value)
                value = str(raw_value)
                cell = QTableWidgetItem(value)
                if key == "binding_outcome_as_reported" and value:
                    cell.setToolTip("原始结果标签，不代表已完成真实性审核")
                self.comparison.setItem(row_index, column_index, cell)
        self.comparison.resizeColumnsToContents()
        self.comparison.setColumnWidth(0, 130)

    def save_review(self):
        if not self.selected_pair:
            QMessageBox.warning(self, "未选择观察组", "请先搜索并选择一个 Pair 观察组。")
            return
        reviewer = self.reviewer.text().strip() or "gui_user"
        save_review(
            "pair",
            self.selected_pair,
            self.review_status.currentText(),
            reviewer,
            self.review_notes.text().strip(),
        )
        self.window.statusBar().showMessage("Pair 审核已保存")

    def analyze(self):
        if not self.group_rows:
            return
        agent_page = getattr(self.window, "agent_page", None)
        if agent_page is not None:
            agent_page.apply_credentials()
        if not os.getenv("OPENAI_API_KEY"):
            self.agent_output.setPlainText("未检测到 OPENAI_API_KEY，无法请求 Agent 分析。")
            return
        model = agent_page.model.currentText().strip() if agent_page else default_model_for_provider("openai")
        base_url = agent_page.base_url.text().strip() if agent_page else os.getenv("OPENAI_BASE_URL", "")
        provider = agent_page.provider_key() if agent_page else "openai"
        protocol = agent_page.protocol.currentData() if agent_page else "auto"
        self.agent_button.setEnabled(False)
        self.agent_output.setPlainText("正在比较来源记录并生成审核建议...")
        self.worker = Worker(
            run_agent,
            "compare_observations",
            {"scope": self.selected_pair, "observations": self.group_rows},
            "candidate",
            provider,
            model,
            None,
            base_url or None,
            protocol or "auto",
            _control_callbacks=True,
        )
        self.worker.completed.connect(self.analysis_done)
        self.worker.failed.connect(self.analysis_failed)
        self.window.set_operation_stop_enabled(True)
        self.worker.start()

    def analysis_done(self, result):
        self.agent_button.setEnabled(True)
        self.window.set_operation_stop_enabled(False)
        self.agent_output.setPlainText(json.dumps(result, ensure_ascii=False, indent=2))
        self.window.statusBar().showMessage("观察组分析完成，结果仍需人工审核")

    def analysis_failed(self, error):
        self.agent_button.setEnabled(True)
        self.window.set_operation_stop_enabled(False)
        self.agent_output.setPlainText(f"Agent 分析失败：\n{error}")
        self.window.statusBar().showMessage("观察组分析失败")


class PaperPage(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window = window
        self.selected_evidence = None
        self.selected_proposal = None
        self._evidence_page_size = 500
        self._evidence_offset = 0
        self._evidence_study_id = ""
        self._evidence_rows = []
        self._evidence_total = 0
        self.literature_search_id = ""
        self._batch_resume_ids = []
        self._batch_request = None
        self._single_resume_request = None
        self._literature_rows = []
        self._pubmed_rows = []
        # Single-paper extraction uses the same execution panel as batch
        # extraction.  Keep its clock and current phase independent from the
        # Agent page so the user can see progress while the model is waiting.
        self._extraction_started_at = 0.0
        self._extraction_elapsed_seconds = 0
        self._extraction_run_id = ""
        self._extraction_task_mode = "idle"
        self._extraction_phase = "等待开始"
        self._last_extraction_clock_log = -1
        self._last_extraction_result = {}
        self._last_extraction_study_id = ""
        self._extraction_trace_items = []
        self._extraction_timer = QTimer(self)
        self._extraction_timer.setInterval(1000)
        self._extraction_timer.timeout.connect(self._update_extraction_clock)
        layout = QVBoxLayout(self)
        title = QLabel("论文/研究审核")
        title.setObjectName("pageTitle")
        layout.addWidget(title)
        subtitle = QLabel("以肽为观察对象，在论文待确认观察中统一核对肽序列、来源、HLA、TCR、实验和证据字段。")
        subtitle.setObjectName("muted")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        search_box = QGroupBox("检索未抽取论文（跨数据库）")
        search_layout = QVBoxLayout(search_box)
        topic_controls = QHBoxLayout()
        topic_controls.addWidget(QLabel("研究主题"))
        self.topic_combo = QComboBox()
        self.topic_combo.addItem("肿瘤抗原肽及免疫相关研究", "peptide_tumor")
        self.topic_combo.addItem("TCR-pMHC 肿瘤研究", "tcr_pmhc_tumor")
        self.topic_combo.addItem("肿瘤新抗原", "tumor_neoantigen")
        self.topic_combo.addItem("TCR 结合实验", "tcr_binding")
        self.topic_combo.addItem("TCR 功能实验", "tcr_function")
        self.topic_combo.addItem("自定义主题", "custom")
        topic_controls.addWidget(self.topic_combo, 1)
        self.simple_topic = QLineEdit()
        self.simple_topic.setPlaceholderText("例如：黑色素瘤新抗原，或肺癌 TCR 功能实验")
        self.simple_topic.setVisible(False)
        topic_controls.addWidget(self.simple_topic, 2)
        self.advanced_query = QCheckBox("高级检索式")
        self.advanced_query.setToolTip("仅在需要编辑 PubMed 布尔语法时打开")
        topic_controls.addWidget(self.advanced_query)
        search_layout.addLayout(topic_controls)
        search_controls = QHBoxLayout()
        self.pubmed_query = QLineEdit()
        self.pubmed_query.setPlaceholderText("高级检索式，例如：(TCR OR CDR3) AND (HLA OR pMHC)")
        self.pubmed_query.setVisible(False)
        self.pubmed_limit = QSpinBox()
        self.pubmed_limit.setRange(1, 100)
        self.pubmed_limit.setValue(20)
        self.pubmed_limit.setPrefix("最多 ")
        self.pubmed_limit.setSuffix(" 篇")
        search_controls.addWidget(self.pubmed_query, 1)
        search_controls.addWidget(self.pubmed_limit)
        self.pubmed_search_button = button("检索未抽取论文（PubMed）", self.search_pubmed)
        search_controls.addWidget(self.pubmed_search_button)
        search_layout.addLayout(search_controls)
        # Keep discovery controls in explicit rows. A single long horizontal
        # row becomes unreadable (and can be painted over) under Windows
        # display scaling or a narrow maximized window.
        harvest_controls = QVBoxLayout()
        harvest_controls.setSpacing(6)
        self.source_pubmed = QCheckBox("PubMed")
        self.source_pubmed.setChecked(True)
        self.source_europepmc = QCheckBox("Europe PMC")
        self.source_europepmc.setChecked(True)
        self.source_crossref = QCheckBox("Crossref")
        self.source_crossref.setChecked(True)
        self.source_openalex = QCheckBox("OpenAlex")
        self.source_openalex.setChecked(True)
        source_row = QHBoxLayout()
        source_row.addWidget(QLabel("批量发现来源"))
        source_row.addWidget(self.source_pubmed)
        source_row.addWidget(self.source_europepmc)
        source_row.addStretch(1)
        source_row_extra = QHBoxLayout()
        source_row_extra.addSpacing(106)
        source_row_extra.addWidget(self.source_crossref)
        source_row_extra.addWidget(self.source_openalex)
        source_row_extra.addStretch(1)
        harvest_controls.addLayout(source_row)
        harvest_controls.addLayout(source_row_extra)
        self.mindate = QLineEdit()
        self.mindate.setPlaceholderText("起始年份，例如 2000")
        self.mindate.setMaximumWidth(130)
        self.maxdate = QLineEdit()
        self.maxdate.setPlaceholderText("结束年份，例如 2026")
        self.maxdate.setMaximumWidth(130)
        date_row = QHBoxLayout()
        date_row.addWidget(QLabel("年份"))
        date_row.addWidget(self.mindate)
        date_row.addWidget(self.maxdate)
        self.harvest_limit = QSpinBox()
        self.harvest_limit.setRange(1, 100000)
        self.harvest_limit.setValue(1000)
        self.harvest_limit.setPrefix("最多 ")
        self.harvest_limit.setSuffix(" 篇/来源")
        date_row.addWidget(self.harvest_limit)
        date_row.addStretch(1)
        harvest_controls.addLayout(date_row)
        self.harvest_button = button("检索未抽取相关文献", self.harvest_literature)
        self.continue_harvest_button = button("继续检索下一批未抽取论文", self.continue_harvest_literature)
        self.continue_harvest_button.setEnabled(False)
        self.download_open_access = QCheckBox("自动下载开放全文")
        self.download_open_access.setChecked(True)
        self.download_open_access.setToolTip("检索后保存可访问的 PDF/XML/HTML 到本地缓存；不会下载付费墙后的全文。")
        self.download_abstract = QCheckBox("无全文时下载摘要")
        self.download_abstract.setChecked(False)
        self.download_abstract.setToolTip("摘要只作为候选证据，不等同于全文实验验证。")
        self.include_abstract = QCheckBox("无全文时处理摘要")
        self.include_abstract.setChecked(False)
        self.include_abstract.setToolTip("默认只处理开放全文；主动开启后才会把摘要作为证据不明确的候选输入。")
        self.data_profile_combo = QComboBox()
        for profile_key, profile in LITERATURE_DATA_PROFILES.items():
            self.data_profile_combo.addItem(str(profile.get("label", profile_key)), profile_key)
        self.data_profile_combo.setToolTip("默认以肽为观察对象，同时保留来源、HLA、TCR、实验、功能和真实性证据；旧的三元组类型仍可兼容使用。")
        self.process_unprocessed = QCheckBox("处理未处理论文")
        self.process_retry = QCheckBox("重试失败/跳过")
        self.process_all = QCheckBox("处理全部论文")
        self.processing_mode_group = QButtonGroup(self)
        # Keep the two checkbox controls mutually exclusive while allowing
        # the user to return to the no-mode state for selected-row processing.
        self.processing_mode_group.setExclusive(False)
        self.processing_mode_group.addButton(self.process_unprocessed)
        self.processing_mode_group.addButton(self.process_retry)
        self.processing_mode_group.addButton(self.process_all)
        self.process_unprocessed.toggled.connect(
            lambda checked: self._uncheck_processing_modes(self.process_unprocessed) if checked else None
        )
        self.process_retry.toggled.connect(
            lambda checked: self._uncheck_processing_modes(self.process_retry) if checked else None
        )
        self.process_all.toggled.connect(
            lambda checked: self._uncheck_processing_modes(self.process_all) if checked else None
        )
        self.profile_summary = QLabel("当前类型：待处理 0 · 已完成 0 · 失败 0")
        self.profile_summary.setObjectName("muted")
        self.profile_summary.setWordWrap(True)
        self.batch_extract_button = button("下载并抽取肽及相关信息", self.batch_extract_literature)
        self.batch_extract_button.setEnabled(False)
        discovery_actions = QHBoxLayout()
        discovery_actions.addWidget(self.harvest_button)
        discovery_actions.addWidget(self.continue_harvest_button)
        discovery_actions.addStretch(1)
        harvest_controls.addLayout(discovery_actions)

        download_options = QHBoxLayout()
        download_options.addWidget(self.download_open_access)
        download_options.addWidget(self.download_abstract)
        download_options.addWidget(self.include_abstract)
        download_options.addStretch(1)
        harvest_controls.addLayout(download_options)

        extraction_action = QHBoxLayout()
        extraction_action.addWidget(self.batch_extract_button)
        self.bind_document_button = button("绑定本地论文", self.bind_selected_literature_document)
        self.bind_document_button.setToolTip("下载地址被拒绝或没有开放全文时，选择本地 PDF/XML/TXT 绑定到当前论文。")
        self.bind_document_button.setEnabled(False)
        extraction_action.addWidget(self.bind_document_button)
        extraction_action.addStretch(1)
        harvest_controls.addLayout(extraction_action)

        profile_row = QHBoxLayout()
        profile_row.addWidget(QLabel("收集数据类型"))
        profile_row.addWidget(self.data_profile_combo)
        profile_row.addStretch(1)
        harvest_controls.addLayout(profile_row)

        processing_row = QHBoxLayout()
        processing_row.addWidget(QLabel("处理范围"))
        processing_row.addWidget(self.process_unprocessed)
        processing_row.addWidget(self.process_retry)
        processing_row.addWidget(self.process_all)
        processing_row.addStretch(1)
        harvest_controls.addLayout(processing_row)
        harvest_controls.addWidget(self.profile_summary)
        search_layout.addLayout(harvest_controls)

        cache_box = QWidget()
        cache_layout = QGridLayout(cache_box)
        cache_layout.setHorizontalSpacing(8)
        cache_layout.setVerticalSpacing(6)
        cache_layout.addWidget(QLabel("检索批次（仅用于继续分页）"), 0, 0)
        self.literature_batch_combo = QComboBox()
        self.literature_batch_combo.setMinimumWidth(260)
        self.literature_batch_combo.setToolTip("选择最近一次检索记录以继续分页；不会限制下方的未抽取文献池，也不会访问网络。")
        self.literature_batch_combo.currentIndexChanged.connect(self.select_literature_batch)
        cache_layout.addWidget(self.literature_batch_combo, 0, 1, 1, 3)
        self.literature_cache_summary = QLabel("暂无本地论文批次。点击“重新检索”获取新论文。")
        self.literature_cache_summary.setObjectName("muted")
        self.literature_cache_summary.setWordWrap(True)
        cache_layout.addWidget(self.literature_cache_summary, 1, 0, 1, 4)
        self.restore_literature_button = button("恢复上次结果", self.restore_literature_cache)
        self.refresh_literature_button = button("刷新本地结果", self.refresh_literature_cache)
        self.refresh_literature_button.setEnabled(False)
        self.research_literature_button = button("重新检索", self.research_literature)
        cache_layout.addWidget(self.restore_literature_button, 2, 0)
        cache_layout.addWidget(self.refresh_literature_button, 2, 1)
        cache_layout.addWidget(self.research_literature_button, 2, 2)
        # The continuation button already belongs to the discovery controls.
        # Adding the same QWidget here would move it out of that row.
        self.cache_section = CollapsibleSection("文献池 / 检索状态", cache_box, expanded=False)
        search_layout.addWidget(self.cache_section)
        self.pubmed_table = QTableWidget(0, 9)
        self.pubmed_table.setHorizontalHeaderLabels(["来源", "文献 ID", "年份", "期刊", "标题", "全文", "下载状态", "当前类型状态", "证据覆盖"])
        self.pubmed_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.pubmed_table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.pubmed_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.pubmed_table.cellClicked.connect(self.select_pubmed_result)
        self.pubmed_table.itemSelectionChanged.connect(self.update_batch_extract_label)
        self.pubmed_table.setMaximumHeight(170)
        self.paper_list_title = QLabel(
            "当前全局未抽取文献池（新检索结果会自动加入；点击一篇即可单篇抽取）"
        )
        self.paper_list_title.setObjectName("sectionTitle")
        paper_list_header = QHBoxLayout()
        paper_list_header.addWidget(self.paper_list_title, 1)
        self.literature_pool_scope = QComboBox()
        is_english = getattr(self.window, "language", "zh") == "en"
        self.literature_pool_scope.addItem("Unextracted papers" if is_english else "未抽取文献", "unprocessed")
        self.literature_pool_scope.addItem("Extracted papers" if is_english else "已抽取文献", "completed")
        self.literature_pool_scope.setToolTip(
            "View papers by extraction status for the selected data type."
            if is_english else "按当前收集数据类型查看未抽取或已完成抽取的论文。"
        )
        self.literature_pool_scope.currentIndexChanged.connect(self.change_literature_pool_scope)
        paper_list_header.addWidget(self.literature_pool_scope)
        search_layout.addLayout(paper_list_header)
        search_layout.addWidget(self.pubmed_table)

        extraction_box = QWidget()
        extraction_layout = QVBoxLayout(extraction_box)
        extraction_top = QHBoxLayout()
        self.extraction_progress = QProgressBar()
        self.extraction_progress.setRange(0, 1)
        self.extraction_progress.setValue(0)
        self.extraction_progress.setFormat("未开始")
        self.extraction_progress.setTextVisible(True)
        extraction_top.addWidget(self.extraction_progress, 1)
        self.extraction_status = QLabel("等待选择论文")
        self.extraction_status.setMinimumWidth(220)
        extraction_top.addWidget(self.extraction_status)
        extraction_layout.addLayout(extraction_top)
        extraction_meta = QHBoxLayout()
        self.extraction_phase_label = QLabel("阶段：等待开始")
        self.extraction_phase_label.setObjectName("muted")
        self.extraction_phase_label.setWordWrap(True)
        extraction_meta.addWidget(self.extraction_phase_label, 1)
        self.extraction_runtime_label = QLabel("运行时间：00:00")
        self.extraction_runtime_label.setObjectName("muted")
        extraction_meta.addWidget(self.extraction_runtime_label)
        self.extraction_run_label = QLabel("运行 ID：—")
        self.extraction_run_label.setObjectName("muted")
        self.extraction_run_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        extraction_meta.addWidget(self.extraction_run_label)
        extraction_layout.addLayout(extraction_meta)
        extraction_actions = QHBoxLayout()
        extraction_actions.addWidget(QLabel("批次大小"))
        self.extraction_chunk_size = QSpinBox()
        self.extraction_chunk_size.setRange(1, 1000)
        self.extraction_chunk_size.setValue(10)
        self.extraction_chunk_size.setSuffix(" 篇/批")
        self.extraction_chunk_size.setToolTip("每完成这一批论文就提交一次状态并检查暂停/停止请求。")
        extraction_actions.addWidget(self.extraction_chunk_size)
        self.pause_batch_button = button("暂停批量任务", self.pause_batch_extract)
        self.pause_batch_button.setEnabled(False)
        self.resume_batch_button = button("继续任务", self.resume_batch_extract)
        self.resume_batch_button.setEnabled(False)
        self.stop_batch_button = button("停止任务并保留进度", self.stop_batch_extract)
        self._set_stop_action_enabled(False)
        extraction_actions.addWidget(self.pause_batch_button)
        extraction_actions.addWidget(self.resume_batch_button)
        extraction_actions.addWidget(self.stop_batch_button)
        extraction_actions.addStretch(1)
        extraction_layout.addLayout(extraction_actions)
        self.extraction_log = QPlainTextEdit()
        self.extraction_log.setReadOnly(True)
        self.extraction_log.setUndoRedoEnabled(False)
        # A large batch can produce several thousand progress lines. Keep the
        # live widget bounded; the complete audit trail remains in SQLite.
        self.extraction_log.setMaximumBlockCount(5000)
        self.extraction_log.setPlaceholderText("任务启动后，这里会显示阶段、进度、下载、抽取、跳过和失败日志。")
        self.extraction_log.setMaximumHeight(105)
        extraction_layout.addWidget(self.extraction_log)
        self.extraction_trace_view = QTextBrowser()
        self.extraction_trace_view.setReadOnly(True)
        self.extraction_trace_view.setOpenExternalLinks(False)
        self.extraction_trace_view.setPlaceholderText("任务执行过程会以助手摘要和工具状态显示在这里。")
        self.extraction_trace_view.setMinimumHeight(92)
        self.extraction_trace_view.setMaximumHeight(190)
        extraction_layout.addWidget(self.extraction_trace_view)
        self.extraction_section = CollapsibleSection("执行进度与日志", extraction_box, expanded=False)
        search_layout.addWidget(self.extraction_section)
        layout.addWidget(search_box)
        self.topic_combo.currentIndexChanged.connect(self.topic_changed)
        self.advanced_query.toggled.connect(self.toggle_advanced_query)
        self.data_profile_combo.currentIndexChanged.connect(self.data_profile_changed)
        recover_interrupted_literature_processing()

        organize_box = QWidget()
        organize_layout = QVBoxLayout(organize_box)
        organize_hint = QLabel("先检索，再选择标签筛选；自动标签只作为建议，确认后才用于严格筛选。")
        organize_hint.setObjectName("muted")
        organize_hint.setWordWrap(True)
        organize_layout.addWidget(organize_hint)
        label_grid = QGridLayout()
        self.literature_label_checks = {}
        try:
            label_catalogue = list_label_definitions(active_only=True)
        except Exception:
            label_catalogue = []
        label_items = [(str(item.get("label_key")), str(item.get("label_name") or item.get("label_key"))) for item in label_catalogue]
        for index, (key, label) in enumerate(label_items):
            check = QCheckBox(label)
            check.setToolTip(key)
            self.literature_label_checks[key] = check
            label_grid.addWidget(check, index // 4, index % 4)
        organize_layout.addLayout(label_grid)
        filter_actions = QGridLayout()
        filter_actions.setHorizontalSpacing(8)
        filter_actions.setVerticalSpacing(6)
        filter_actions.addWidget(QLabel("同类标签"), 0, 0)
        self.literature_label_mode = QComboBox()
        self.literature_label_mode.addItem("任一满足", "any")
        self.literature_label_mode.addItem("全部满足", "all")
        filter_actions.addWidget(self.literature_label_mode, 0, 1)
        self.literature_confirmed_only = QCheckBox("只看已确认标签")
        self.literature_confirmed_only.setChecked(False)
        filter_actions.addWidget(self.literature_confirmed_only, 0, 2)
        filter_actions.addWidget(QLabel("AI 置信度至少"), 0, 3)
        self.label_ai_confidence_min = QComboBox()
        self.label_ai_confidence_min.addItem("不限", "")
        self.label_ai_confidence_min.addItem("中", "medium")
        self.label_ai_confidence_min.addItem("强", "strong")
        filter_actions.addWidget(self.label_ai_confidence_min, 0, 4)
        filter_actions.addWidget(QLabel("证据支持至少"), 1, 3)
        self.label_evidence_strength_min = QComboBox()
        self.label_evidence_strength_min.addItem("不限", "")
        self.label_evidence_strength_min.addItem("中", "medium")
        self.label_evidence_strength_min.addItem("强", "strong")
        filter_actions.addWidget(self.label_evidence_strength_min, 1, 4)
        self.label_locator_strict = QCheckBox("只看正文/补充材料定位")
        filter_actions.addWidget(self.label_locator_strict, 2, 0, 1, 2)
        self.label_include_metadata = QCheckBox("包含仅元数据标签")
        self.label_include_metadata.setChecked(True)
        filter_actions.addWidget(self.label_include_metadata, 2, 2, 1, 2)
        self.label_include_pending = QCheckBox("包含待补证据标签")
        self.label_include_pending.setChecked(True)
        filter_actions.addWidget(self.label_include_pending, 2, 4)
        filter_actions.addWidget(button("应用标签筛选", self.filter_literature), 3, 0)
        filter_actions.addWidget(button("清除标签", self.clear_literature_filter), 3, 1)
        filter_actions.addWidget(button("全选结果", self.select_all_literature), 3, 2)
        filter_actions.addWidget(button("确认所选标签", self.confirm_selected_literature_labels), 3, 3)
        filter_actions.addWidget(button("加入待确认组", self.queue_selected_literature), 3, 4)
        filter_actions.setColumnStretch(5, 1)
        organize_layout.addLayout(filter_actions)
        self.organize_section = CollapsibleSection("按标签整理检索结果", organize_box, expanded=False)
        layout.addWidget(self.organize_section)
        self.literature_label_mode.currentIndexChanged.connect(self._persist_literature_view)
        self.literature_confirmed_only.toggled.connect(self._persist_literature_view)
        self.label_ai_confidence_min.currentIndexChanged.connect(self._persist_literature_view)
        self.label_evidence_strength_min.currentIndexChanged.connect(self._persist_literature_view)
        self.label_locator_strict.toggled.connect(self._persist_literature_view)
        self.label_include_metadata.toggled.connect(self._persist_literature_view)
        self.label_include_pending.toggled.connect(self._persist_literature_view)
        for check in self.literature_label_checks.values():
            check.toggled.connect(self._persist_literature_view)
        self.topic_combo.currentIndexChanged.connect(self._persist_literature_view)
        self.simple_topic.textChanged.connect(self._persist_literature_view)

        manual_panel = QWidget()
        manual_layout = QVBoxLayout(manual_panel)
        manual_layout.setContentsMargins(0, 0, 0, 0)
        form = QFormLayout()
        self.pmid = QLineEdit()
        self.pmid.setPlaceholderText("可选：PMID 或 DOI；使用本地文件时可以留空")
        self.path = QLineEdit()
        self.path.setPlaceholderText("选择本地 PDF/XML/TXT，或填写全文网址")
        path_row = QHBoxLayout()
        path_row.addWidget(self.path, 1)
        path_row.addWidget(button("选择文件", self.choose_file))
        form.addRow("论文标识（可选）", self.pmid)
        form.addRow("PDF/TXT 或全文网址", path_row)
        manual_layout.addLayout(form)
        local_hint = QLabel(
            "本地文件已经是完整来源，不需要 PMID。先选择文件，再点击“抽取候选字段”；"
            "论文列表在上方“检索新文献”区域。"
        )
        local_hint.setObjectName("muted")
        local_hint.setWordWrap(True)
        manual_layout.addWidget(local_hint)
        row = QHBoxLayout()
        self.metadata_button = button("获取 PubMed 元数据（需要 PMID）", self.metadata)
        self.metadata_button.setEnabled(False)
        self.pmid.textChanged.connect(lambda value: self.metadata_button.setEnabled(bool(value.strip())))
        self.extract_button = button("抽取候选字段", self.extract_candidates)
        row.addWidget(self.extract_button)
        row.addWidget(self.metadata_button)
        row.addWidget(button("查看论文列表", self.show_literature_list))
        row.addStretch()
        manual_layout.addLayout(row)

        evidence_tag_box = QGroupBox("标签选择")
        evidence_tag_box_layout = QVBoxLayout(evidence_tag_box)
        evidence_tag_box_layout.setContentsMargins(8, 8, 8, 8)
        self.evidence_tag_layout = QGridLayout()
        self.evidence_tag_layout.setHorizontalSpacing(12)
        self.evidence_tag_layout.setVerticalSpacing(5)
        evidence_tag_box_layout.addLayout(self.evidence_tag_layout)
        custom_tag_row = QHBoxLayout()
        self.custom_evidence_tag_edit = QLineEdit()
        self.custom_evidence_tag_edit.setPlaceholderText("输入本篇文章中需要新增的标签")
        self.custom_evidence_tag_edit.setToolTip("人工确认后会保存为可编辑的标签定义，并加入本页复选框；不会自动发布数据。")
        custom_tag_row.addWidget(self.custom_evidence_tag_edit, 1)
        custom_tag_row.addWidget(button("添加自定义标签", self.add_custom_evidence_tag))
        evidence_tag_box_layout.addLayout(custom_tag_row)
        tag_hint = QLabel("勾选只表示本次证据处理使用的标签；AI 新标签必须先在下方候选区确认。")
        tag_hint.setObjectName("muted")
        tag_hint.setWordWrap(True)
        evidence_tag_box_layout.addWidget(tag_hint)
        self.evidence_tag_checks = {}
        self.refresh_evidence_tag_controls()
        self.evidence_tag_section = CollapsibleSection("本篇文献证据标签（可多选）", evidence_tag_box, expanded=False)
        manual_layout.addWidget(self.evidence_tag_section)
        self.manual_section = CollapsibleSection("单篇文献抽取与证据标签", manual_panel, expanded=False)
        layout.addWidget(self.manual_section)

        new_label_box = QWidget()
        new_label_layout = QVBoxLayout(new_label_box)
        new_label_layout.setContentsMargins(0, 0, 0, 0)
        new_label_hint = QLabel("Agent 会从研究目的、方法、结果和讨论中发现未覆盖概念。候选只保存证据和重合判断，确认后才加入标签列表。")
        new_label_hint.setObjectName("muted")
        new_label_hint.setWordWrap(True)
        new_label_layout.addWidget(new_label_hint)
        self.new_label_proposal_table = QTableWidget(0, 6)
        self.new_label_proposal_table.setHorizontalHeaderLabels(["候选标签", "分组", "与旧标签关系", "证据定位", "AI/证据强度", "状态"])
        self.new_label_proposal_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.new_label_proposal_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.new_label_proposal_table.cellClicked.connect(self.select_new_label_proposal)
        self.new_label_proposal_table.setMaximumHeight(180)
        new_label_layout.addWidget(self.new_label_proposal_table)
        new_label_actions = QHBoxLayout()
        self.accept_new_label_button = button("确认新增标签", lambda: self.review_selected_new_label("accept_new"))
        self.merge_new_label_button = button("并入已有标签", lambda: self.review_selected_new_label("merge_existing"))
        self.reject_new_label_button = button("拒绝候选", lambda: self.review_selected_new_label("reject"))
        self.refresh_new_label_button = button("刷新候选", self.refresh_new_label_proposals)
        for control in (self.accept_new_label_button, self.merge_new_label_button, self.reject_new_label_button):
            control.setEnabled(False)
            new_label_actions.addWidget(control)
        new_label_actions.addWidget(self.refresh_new_label_button)
        new_label_actions.addStretch(1)
        new_label_layout.addLayout(new_label_actions)
        self.new_label_proposal_detail = QLabel("选择候选后查看定义、原文摘录和相似标签。")
        self.new_label_proposal_detail.setObjectName("muted")
        self.new_label_proposal_detail.setWordWrap(True)
        new_label_layout.addWidget(self.new_label_proposal_detail)
        self.new_label_section = CollapsibleSection("论文发现的新标签候选", new_label_box, expanded=False)
        layout.addWidget(self.new_label_section)

        study_box = QWidget()
        study_layout = QVBoxLayout(study_box)
        study_controls = QHBoxLayout()
        study_controls.addWidget(button("刷新目录", lambda: self.refresh_studies(clear_filter=False)))
        study_controls.addStretch(1)
        study_layout.addLayout(study_controls)
        self.study_table = QTableWidget(0, 5)
        self.study_table.setHorizontalHeaderLabels(["PMID", "期刊", "年份", "标题", "状态"])
        self.study_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.study_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.study_table.cellClicked.connect(self.select_study)
        self.study_table.setMaximumHeight(145)
        study_layout.addWidget(self.study_table)
        self.study_section = CollapsibleSection("已收录研究目录", study_box, expanded=False)
        layout.addWidget(self.study_section)

        splitter = QSplitter()
        splitter.setChildrenCollapsible(False)
        evidence_panel = QWidget()
        evidence_layout = QVBoxLayout(evidence_panel)
        evidence_layout.setContentsMargins(0, 0, 8, 0)
        evidence_header = QHBoxLayout()
        evidence_title = QLabel("证据条目")
        evidence_title.setObjectName("sectionTitle")
        evidence_header.addWidget(evidence_title)
        self.evidence_count_label = QLabel("未加载")
        self.evidence_count_label.setObjectName("muted")
        evidence_header.addWidget(self.evidence_count_label)
        evidence_header.addStretch(1)
        self.load_more_evidence_button = button("加载更多证据", self.load_more_evidence)
        self.load_more_evidence_button.setEnabled(False)
        evidence_header.addWidget(self.load_more_evidence_button)
        evidence_layout.addLayout(evidence_header)
        self.evidence_table = QTableWidget(0, 5)
        self.evidence_table.setHorizontalHeaderLabels(["原文定位", "证据类型", "证据标签", "原文摘录", "证据编号"])
        self.evidence_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.evidence_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.evidence_table.cellClicked.connect(self.select_evidence)
        evidence_layout.addWidget(self.evidence_table, 1)
        splitter.addWidget(evidence_panel)

        proposal_panel = QWidget()
        proposal_layout = QVBoxLayout(proposal_panel)
        proposal_layout.setContentsMargins(8, 0, 0, 0)
        proposal_title = QLabel("字段候选明细（模型返回后显示）")
        proposal_title.setObjectName("sectionTitle")
        self.proposal_title = proposal_title
        proposal_layout.addWidget(proposal_title)
        self.proposal_table = QTableWidget(0, 5)
        self.proposal_table.setHorizontalHeaderLabels(["字段", "候选值", "原文定位", "审核状态", "候选编号"])
        self.proposal_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.proposal_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.proposal_table.cellClicked.connect(self.select_proposal)
        proposal_layout.addWidget(self.proposal_table, 1)
        proposal_hint = QLabel("字段只在论文待确认观察中统一审核；此处用于查看字段值、证据定位和不确定性。")
        proposal_hint.setObjectName("muted")
        proposal_hint.setWordWrap(True)
        self.proposal_hint = proposal_hint
        proposal_layout.addWidget(proposal_hint)
        splitter.addWidget(proposal_panel)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 1)
        detail_panel = QWidget()
        detail_layout = QVBoxLayout(detail_panel)
        detail_layout.setContentsMargins(0, 0, 0, 0)
        summary_box = QGroupBox("本篇抽取结果概览")
        summary_layout = QVBoxLayout(summary_box)
        summary_layout.setContentsMargins(8, 6, 8, 6)
        self.extraction_summary_label = QLabel(
            "这里显示结构化抽取结果。左侧‘证据条目’只是论文原文片段，不等于已经提取出的字段。"
        )
        self.extraction_summary_label.setObjectName("muted")
        self.extraction_summary_label.setWordWrap(True)
        summary_layout.addWidget(self.extraction_summary_label)
        self.extraction_summary_table = QTableWidget(0, 4)
        self.extraction_summary_table.setHorizontalHeaderLabels(["观察对象", "已提取字段", "字段值摘要", "审核状态"])
        self.extraction_summary_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.extraction_summary_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.extraction_summary_table.setMaximumHeight(155)
        summary_layout.addWidget(self.extraction_summary_table)
        detail_layout.addWidget(summary_box)
        detail_layout.addWidget(splitter, 2)

        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setPlaceholderText("选择证据或候选字段查看原文、理由和不确定性")
        self.detail.setMaximumHeight(190)
        detail_layout.addWidget(self.detail)
        # Keep the result overview visible after selecting a paper. The user
        # should not need to expand a secondary panel to learn whether any
        # structured fields were produced.
        self.detail_section = CollapsibleSection("证据与字段详情", detail_panel, expanded=True)
        layout.addWidget(self.detail_section, 2)
        self.refresh_studies()
        self.refresh_lists()
        self._literature_cache_loading = False
        self.literature_search_id = str(
            self._literature_settings().value("literature/last_search_id", "") or ""
        )
        self._restore_literature_filters()
        QTimer.singleShot(0, self.restore_literature_cache)

    def _literature_settings(self):
        return getattr(self.window, "settings", QSettings("TCR-pMHC", "Workbench"))

    @staticmethod
    def _setting_bool(value, default=False):
        if isinstance(value, bool):
            return value
        if value is None:
            return bool(default)
        return str(value).strip().lower() in {"1", "true", "yes", "on"}

    def _restore_literature_filters(self):
        """Restore the last local view without causing a search or download."""
        settings = self._literature_settings()
        mode = str(settings.value("literature/label_mode", "any") or "any")
        mode_index = self.literature_label_mode.findData(mode)
        if mode_index >= 0:
            self.literature_label_mode.setCurrentIndex(mode_index)
        self.literature_confirmed_only.setChecked(
            self._setting_bool(settings.value("literature/confirmed_only", False))
        )
        for control, key, default in (
            (self.label_ai_confidence_min, "literature/label_ai_confidence_min", ""),
            (self.label_evidence_strength_min, "literature/label_evidence_strength_min", ""),
        ):
            index = control.findData(str(settings.value(key, default) or default))
            if index >= 0:
                control.setCurrentIndex(index)
        self.label_locator_strict.setChecked(self._setting_bool(settings.value("literature/label_locator_strict", False)))
        self.label_include_metadata.setChecked(self._setting_bool(settings.value("literature/label_include_metadata", True), True))
        self.label_include_pending.setChecked(self._setting_bool(settings.value("literature/label_include_pending", True), True))
        stored_profile = str(settings.value("literature/data_profile", "") or "").strip()
        profile = stored_profile or "peptide_observation"
        # Existing installations used the narrow triple profile as the
        # implicit default. Migrate that implicit choice once; later explicit
        # user selections remain unchanged.
        if not self._setting_bool(settings.value("literature/peptide_profile_migrated", False)):
            if not stored_profile or stored_profile == "tcr_pmhc":
                profile = "peptide_observation"
                settings.setValue("literature/data_profile", profile)
            settings.setValue("literature/peptide_profile_migrated", True)
        profile_index = self.data_profile_combo.findData(profile)
        if profile_index >= 0:
            self.data_profile_combo.setCurrentIndex(profile_index)
        saved_topic = str(settings.value("literature/topic", "") or "")
        if saved_topic:
            topic_index = self.topic_combo.findData(saved_topic)
            if topic_index >= 0:
                self.topic_combo.setCurrentIndex(topic_index)
        for key, check in self.literature_label_checks.items():
            check.setChecked(self._setting_bool(settings.value(f"literature/label/{key}", False)))

    def _persist_literature_view(self):
        settings = self._literature_settings()
        settings.setValue("literature/last_search_id", str(self.literature_search_id or ""))
        settings.setValue("literature/label_mode", self.literature_label_mode.currentData() or "any")
        settings.setValue("literature/confirmed_only", self.literature_confirmed_only.isChecked())
        settings.setValue("literature/label_ai_confidence_min", self.label_ai_confidence_min.currentData() or "")
        settings.setValue("literature/label_evidence_strength_min", self.label_evidence_strength_min.currentData() or "")
        settings.setValue("literature/label_locator_strict", self.label_locator_strict.isChecked())
        settings.setValue("literature/label_include_metadata", self.label_include_metadata.isChecked())
        settings.setValue("literature/label_include_pending", self.label_include_pending.isChecked())
        settings.setValue("literature/data_profile", self.current_data_profile())
        settings.setValue("literature/topic", self.topic_combo.currentData() or "")
        for key, check in self.literature_label_checks.items():
            settings.setValue(f"literature/label/{key}", check.isChecked())

    def refresh_literature_batches(self, selected_search_id=""):
        """Refresh the local batch selector; this operation never uses the network."""
        try:
            batches = list_literature_searches(limit=20)
        except Exception as exc:
            self.literature_batch_combo.clear()
            self.literature_cache_summary.setText(f"读取本地论文批次失败：{exc}")
            self.refresh_literature_button.setEnabled(False)
            return []
        self._literature_batches = {str(item.get("search_id")): item for item in batches}
        target = str(selected_search_id or self._literature_settings().value("literature/last_search_id", "") or "")
        with QSignalBlocker(self.literature_batch_combo):
            self.literature_batch_combo.clear()
            for item in batches:
                search_id = str(item.get("search_id") or "")
                query = str(item.get("query") or "未命名检索")
                timestamp = str(item.get("last_run_at") or item.get("updated_at") or "")
                count = int(item.get("candidate_count") or 0)
                label = f"{query[:48]} · {count} 篇"
                if timestamp:
                    label += f" · {timestamp[:16]}"
                self.literature_batch_combo.addItem(label, search_id)
            index = self.literature_batch_combo.findData(target)
            if index < 0 and batches:
                index = 0
            if index >= 0:
                self.literature_batch_combo.setCurrentIndex(index)
        self.refresh_literature_button.setEnabled(bool(batches))
        return batches

    def _load_unprocessed_literature_pool(self):
        """Load the selected profile-specific literature pool."""
        scope = str(self.literature_pool_scope.currentData() or "unprocessed")
        if scope == "completed":
            rows = list_completed_literature_candidates(
                self.current_data_profile(), limit=100000,
            )
        else:
            rows = list_unprocessed_literature_candidates(
                self.current_data_profile(), limit=100000,
            )
        self._literature_rows = list(rows or [])
        self._pubmed_rows = self._literature_rows
        return self._literature_rows

    def change_literature_pool_scope(self, _index=0):
        rows = self._load_unprocessed_literature_pool()
        self.batch_extract_button.setEnabled(bool(rows))
        self.render_literature_rows(rows)
        self.sync_agent_literature_selection(rows)

    def show_unprocessed_literature_pool(self):
        index = self.literature_pool_scope.findData("unprocessed")
        if index >= 0 and self.literature_pool_scope.currentIndex() != index:
            self.literature_pool_scope.setCurrentIndex(index)

    def _has_literature_filter(self):
        return bool(
            any(check.isChecked() for check in self.literature_label_checks.values())
            or self.literature_confirmed_only.isChecked()
            or bool(self.label_ai_confidence_min.currentData() or self.label_evidence_strength_min.currentData())
            or self.label_locator_strict.isChecked()
            or not self.label_include_metadata.isChecked()
            or not self.label_include_pending.isChecked()
        )

    def _apply_literature_batch(self, batch, detail_message="", apply_saved_filter=True):
        if not isinstance(batch, dict) or not batch.get("search_id"):
            self.literature_search_id = ""
            self._literature_rows = []
            self._pubmed_rows = []
            self.pubmed_table.setRowCount(0)
            self.batch_extract_button.setEnabled(False)
            self.continue_harvest_button.setEnabled(False)
            self.refresh_literature_button.setEnabled(False)
            self.literature_cache_summary.setText("暂无本地论文批次。点击“重新检索”获取新论文。")
            return
        self.literature_search_id = str(batch.get("search_id") or "")
        # A search batch only identifies where the records came from and
        # where the next external page begins. The visible work queue is the
        # profile-specific global pool, so prior unprocessed papers remain
        # available when a new search is added.
        self._load_unprocessed_literature_pool()
        sources = {str(item).lower() for item in (batch.get("sources") or [])}
        for source, check in (
            ("pubmed", self.source_pubmed), ("europepmc", self.source_europepmc),
            ("crossref", self.source_crossref), ("openalex", self.source_openalex),
        ):
            check.setChecked(source in sources if sources else check.isChecked())
        progress = batch.get("progress") if isinstance(batch.get("progress"), dict) else {}
        exhausted = {
            source for source in ("pubmed", "europepmc", "crossref", "openalex")
            if bool(progress.get(f"{source}_exhausted", 0))
        }
        self.continue_harvest_button.setEnabled(bool(sources - exhausted))
        self.batch_extract_button.setEnabled(bool(self._pubmed_rows))
        query = str(batch.get("query") or "未命名检索")
        for index in range(self.topic_combo.count()):
            topic_key = self.topic_combo.itemData(index)
            if topic_key and simplify_literature_query(str(topic_key)) == query:
                with QSignalBlocker(self.topic_combo):
                    self.topic_combo.setCurrentIndex(index)
                break
        source_text = "、".join(batch.get("sources") or []) or "未知来源"
        timestamp = str(batch.get("last_run_at") or batch.get("updated_at") or "未记录")
        batch_count = int(batch.get("candidate_count") or len(batch.get("candidates") or []))
        self.literature_cache_summary.setText(
            f"当前全局未抽取文献池：{len(self._pubmed_rows)} 篇\n"
            f"本次检索批次：{batch_count} 篇（仅用于来源追踪和继续分页，不限制下方抽取队列）\n"
            f"最近检索：{query}\n来源：{source_text} · 上次检索：{timestamp}"
        )
        self.refresh_literature_button.setEnabled(True)
        self._persist_literature_view()
        self.render_literature_rows(self._pubmed_rows)
        self.sync_agent_literature_selection(self._pubmed_rows)
        if apply_saved_filter and self._has_literature_filter():
            self.filter_literature()
        elif detail_message:
            self.detail.setPlainText(detail_message)

    def restore_literature_cache(self):
        """Restore the saved local batch; never initiate an external search."""
        if self._literature_cache_loading:
            return
        self._literature_cache_loading = True
        try:
            self._restore_literature_filters()
            settings = self._literature_settings()
            saved_id = str(settings.value("literature/last_search_id", "") or "")
            batch = load_literature_search(saved_id) if saved_id else None
            if not batch or not batch.get("candidates"):
                batch = get_latest_literature_search()
                if batch:
                    batch = load_literature_search(str(batch.get("search_id") or ""))
            self.refresh_literature_batches(str(batch.get("search_id") or "") if batch else "")
            self._apply_literature_batch(
                batch,
                "已恢复上次本地论文结果。没有访问外部数据库；点击“重新检索”获取新论文。",
            )
        except Exception as exc:
            self.literature_cache_summary.setText(f"恢复本地论文批次失败：{exc}")
            self.detail.setPlainText(f"无法读取本地论文缓存：\n{exc}")
        finally:
            self._literature_cache_loading = False

    def refresh_literature_cache(self):
        """Reload the selected batch from SQLite without network access."""
        search_id = str(self.literature_batch_combo.currentData() or self.literature_search_id or "")
        if not search_id:
            self.restore_literature_cache()
            return
        try:
            batch = load_literature_search(search_id)
            self._apply_literature_batch(batch, "已从本地数据库刷新当前论文批次。")
            self.refresh_literature_batches(search_id)
        except Exception as exc:
            self.detail.setPlainText(f"刷新本地论文结果失败：\n{exc}")

    def select_literature_batch(self, _index):
        if self._literature_cache_loading:
            return
        search_id = str(self.literature_batch_combo.currentData() or "")
        if not search_id:
            return
        try:
            batch = load_literature_search(search_id)
            self._apply_literature_batch(batch, "已切换到所选本地论文批次。")
        except Exception as exc:
            self.detail.setPlainText(f"切换论文批次失败：\n{exc}")

    def research_literature(self):
        """Explicitly start a new external search after local results are loaded."""
        self.harvest_literature(continue_search=False)

    def choose_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择文献", "", "Documents (*.pdf *.txt);;All files (*)")
        if path:
            self.path.setText(path)
            self.detail.setPlainText(
                f"已选择本地文献：{path}\n"
                "本地文件可直接抽取，论文标识（PMID/DOI）为可选项。"
            )

    def search_pubmed(self):
        query = self.current_literature_query()
        if not query:
            QMessageBox.warning(self, "缺少研究主题", "请选择研究主题，或输入一句简单描述。")
            return
        active_worker = getattr(self, "worker", None)
        if active_worker is not None and active_worker.isRunning():
            QMessageBox.information(self, "已有任务进行中", "请等待当前文献任务完成，或先停止当前任务。")
            return
        self.pubmed_search_button.setEnabled(False)
        self.extraction_section.set_expanded(True)
        self.extraction_progress.setRange(0, 0)
        self.extraction_progress.setFormat("检索中…")
        self.extraction_status.setText("正在检索未抽取论文")
        self.extraction_log.clear()
        self._start_extraction_clock("literature_search", phase="连接 PubMed")
        self._append_extraction_log(f"开始检索未抽取论文（PubMed）：{query}")
        self.detail.setPlainText(f"正在检索 PubMed 中尚未完成当前数据类型抽取的论文。\n标准检索词：\n{query}")
        self.worker = Worker(
            search_unprocessed_pubmed_articles, query, self.pubmed_limit.value(),
            data_profile=self.current_data_profile(),
            _emit_progress=True,
            _control_callbacks=True,
        )
        self.worker.completed.connect(self.search_pubmed_done)
        self.worker.failed.connect(self.search_pubmed_failed)
        self.worker.progress.connect(self.search_pubmed_progress)
        self._set_stop_action_enabled(True)
        self.worker.start()

    def harvest_literature(self, continue_search=False):
        active_worker = getattr(self, "worker", None)
        if active_worker is not None and active_worker.isRunning():
            QMessageBox.information(self, "已有任务进行中", "请等待当前文献任务完成，或先停止当前任务。")
            return
        query = self.current_literature_query()
        sources = [
            source for source, check in (
                ("pubmed", self.source_pubmed),
                ("europepmc", self.source_europepmc),
                ("crossref", self.source_crossref),
                ("openalex", self.source_openalex),
            ) if check.isChecked()
        ]
        if not query:
            QMessageBox.warning(self, "缺少检索词", "请输入检索词后再进行批量发现。")
            return
        if not sources:
            QMessageBox.warning(self, "缺少文献来源", "至少选择一个外部文献来源。")
            return
        self.harvest_button.setEnabled(False)
        self.continue_harvest_button.setEnabled(False)
        self.research_literature_button.setEnabled(False)
        self.extraction_section.set_expanded(True)
        self.extraction_progress.setRange(0, 0)
        self.extraction_progress.setFormat("检索中…")
        self.extraction_status.setText("正在跨数据库检索")
        self.extraction_log.clear()
        self._start_extraction_clock("literature_search", phase="准备跨数据库检索")
        self._append_extraction_log(
            f"{'继续' if continue_search else '开始'}检索未抽取论文：{query}；来源：{', '.join(sources)}"
        )
        since = self.mindate.text().strip()
        until = self.maxdate.text().strip()
        self.detail.setPlainText(f"正在跨数据库检索尚未完成当前数据类型抽取的论文。\n标准检索词：\n{query}\n来源：{', '.join(sources)}")
        self.worker = Worker(
            harvest_literature, query, sources, self.harvest_limit.value(), since, until,
            bool(continue_search), self.download_open_access.isChecked(),
            self.download_abstract.isChecked(),
            data_profile=self.current_data_profile(), only_unprocessed=True,
            _emit_progress=True,
            _control_callbacks=True,
        )
        self.worker.completed.connect(self.harvest_done)
        self.worker.failed.connect(self.harvest_failed)
        self.worker.progress.connect(self.harvest_progress)
        self._set_stop_action_enabled(True)
        self.worker.start()

    def continue_harvest_literature(self):
        """Fetch the next page for the current topic without restarting it."""
        self.harvest_literature(continue_search=True)

    def _expand_paper_details(self):
        """Reveal evidence details only after the user has selected a record."""
        section = getattr(self, "detail_section", None)
        if section is not None and not section.header.isChecked():
            section.set_expanded(True)

    def show_literature_list(self):
        """Bring the cached/search result table into view for row selection."""
        cache_section = getattr(self, "cache_section", None)
        if cache_section is not None and not cache_section.header.isChecked():
            cache_section.set_expanded(True)
        table = getattr(self, "pubmed_table", None)
        if table is None:
            return
        # PaperPage is hosted inside ResponsivePageHost. Walk upward so this
        # button works regardless of the current navigation container.
        parent = table.parentWidget()
        while parent is not None:
            if isinstance(parent, QScrollArea):
                parent.ensureWidgetVisible(table, 0, 24)
                break
            parent = parent.parentWidget()
        table.setFocus()
        self.detail.setPlainText(
            "请在上方论文列表中点击一篇论文。已下载的论文会自动填入本地文件路径，"
            "随后可直接点击“抽取候选字段”，不需要填写 PMID。"
        )

    def topic_changed(self, _index):
        is_custom = self.topic_combo.currentData() == "custom"
        self.simple_topic.setVisible(is_custom and not self.advanced_query.isChecked())
        if is_custom:
            self.simple_topic.setFocus()

    def toggle_advanced_query(self, enabled):
        self.pubmed_query.setVisible(bool(enabled))
        self.simple_topic.setVisible(bool(not enabled and self.topic_combo.currentData() == "custom"))

    def current_literature_query(self):
        if self.advanced_query.isChecked():
            return self.pubmed_query.text().strip()
        topic_key = self.topic_combo.currentData()
        if topic_key == "custom":
            return simplify_literature_query(self.simple_topic.text().strip())
        return simplify_literature_query(str(topic_key or "tcr_pmhc_tumor"))

    def search_pubmed_progress(self, event):
        """Render direct PubMed search progress in the fixed status area."""
        if not isinstance(event, dict):
            return
        title = str(event.get("title") or "检索 PubMed")
        detail = str(event.get("detail") or "")
        status = str(event.get("status") or "running")
        self._set_extraction_phase(f"{title}：{detail}" if detail else title)
        self.extraction_status.setText(f"{title} · {'已完成' if status == 'completed' else '进行中'}")
        if detail:
            self._append_extraction_log(f"{title}：{detail}")

    def harvest_progress(self, event):
        """Render cross-database source progress while discovery is running."""
        if not isinstance(event, dict):
            return
        title = str(event.get("title") or "文献检索")
        detail = str(event.get("detail") or "")
        status = str(event.get("status") or "running")
        self._set_extraction_phase(f"{title}：{detail}" if detail else title)
        status_label = {
            "running": "进行中", "completed": "已完成", "failed": "失败",
        }.get(status, status)
        self.extraction_status.setText(f"{title} · {status_label}")
        if detail:
            self._append_extraction_log(f"{title}：{detail}")

    def search_pubmed_done(self, articles):
        self.pubmed_search_button.setEnabled(True)
        self.extraction_progress.setRange(0, 1)
        self.extraction_progress.setValue(1)
        self.extraction_progress.setFormat("检索完成")
        self._stop_extraction_clock("PubMed 检索完成")
        raw_articles = list(articles or [])
        try:
            persisted = save_literature_article_batch(self.current_literature_query(), raw_articles, "pubmed")
            self.literature_search_id = str(persisted.get("search_id", ""))
            self.show_unprocessed_literature_pool()
            # Merge the newly persisted records into the shared profile pool;
            # do not replace older unprocessed papers with this search batch.
            self._load_unprocessed_literature_pool()
            self.batch_extract_button.setEnabled(bool(self._pubmed_rows))
            self.refresh_literature_batches(self.literature_search_id)
            # Direct PubMed search used to leave the cache summary showing the
            # previous batch count (often the default 20). Keep the summary
            # synchronized with the batch just persisted above.
            self.literature_cache_summary.setText(
                f"当前全局未抽取文献池：{len(self._literature_rows)} 篇\n"
                f"本次检索批次：{len(raw_articles)} 篇（仅用于来源追踪和继续分页，不限制下方抽取队列）\n"
                f"最近检索：{self.current_literature_query()}\n"
                "来源：PubMed · 上次检索：刚刚"
            )
            self._persist_literature_view()
            self.render_literature_rows(self._literature_rows)
            self.sync_agent_literature_selection(self._literature_rows)
            self.detail.setPlainText(
                f"PubMed 未抽取论文检索完成：本次新增 {len(raw_articles)} 篇；"
                f"当前未抽取文献池共 {len(self._literature_rows)} 篇。\n"
                "现在可以选择论文，或勾选处理模式后点击“下载并抽取”。"
            )
            self.window.notify_task_finished("PubMed 检索", "completed")
        except Exception as exc:
            # Keep metadata browsing usable if local persistence fails, but do
            # not pretend these transient rows are extractable candidates.
            self._pubmed_rows = raw_articles
            self.pubmed_table.setRowCount(len(self._pubmed_rows))
            for row, article in enumerate(self._pubmed_rows):
                values = ["PubMed", article.get("pmid", ""), article.get("year", ""), article.get("journal", ""), article.get("title", ""), "摘要", "未请求", "待处理"]
                for column, value in enumerate(values):
                    self.pubmed_table.setItem(row, column, QTableWidgetItem(str(value)))
            self.pubmed_table.resizeColumnsToContents()
            self.pubmed_table.setColumnWidth(4, 420)
            self.pubmed_table.setColumnWidth(6, 110)
            self.pubmed_table.setColumnWidth(7, 100)
            self.batch_extract_button.setEnabled(False)
            self.detail.setPlainText(f"PubMed 检索完成，但保存论文批次失败：\n{exc}")

    def harvest_done(self, result):
        self.harvest_button.setEnabled(True)
        self.research_literature_button.setEnabled(True)
        self.extraction_progress.setRange(0, 1)
        self.extraction_progress.setValue(1)
        self.extraction_progress.setFormat("检索完成")
        self._stop_extraction_clock("跨数据库检索完成")
        self.literature_search_id = str(result.get("search_id", ""))
        self.show_unprocessed_literature_pool()
        exhausted = {
            str(item) for item in (result.get("exhausted_sources") or [])
            if str(item).strip()
        }
        selected_sources = {
            source for source, check in (
                ("pubmed", self.source_pubmed), ("europepmc", self.source_europepmc),
                ("crossref", self.source_crossref), ("openalex", self.source_openalex),
            ) if check.isChecked()
        }
        self.continue_harvest_button.setEnabled(bool(self.literature_search_id and selected_sources - exhausted))
        # The latest discovery is additive. Show the complete profile-specific
        # unprocessed pool so older papers remain available for extraction.
        self._load_unprocessed_literature_pool()
        self.batch_extract_button.setEnabled(bool(self._literature_rows))
        if self.literature_search_id:
            self.refresh_literature_batches(self.literature_search_id)
            self._persist_literature_view()
        for article in self._literature_rows:
            candidate_id = str(article.get("candidate_id", ""))
            if candidate_id:
                try:
                    suggest_literature_labels(candidate_id)
                except Exception:
                    pass
        self._pubmed_rows = self._literature_rows
        self.refresh_literature_batches(self.literature_search_id)
        self._persist_literature_view()
        self.render_literature_rows(self._literature_rows)
        # Keep the completed search stage and elapsed time visible in the
        # fixed status bar; only clear batch controls that are not relevant
        # until the user starts extraction.
        self._batch_resume_ids = []
        self.pause_batch_button.setEnabled(False)
        self.resume_batch_button.setEnabled(False)
        self._set_stop_action_enabled(False)
        self.refresh_studies(clear_filter=False)
        source_errors = result.get("source_errors") if isinstance(result.get("source_errors"), list) else []
        error_text = ""
        if source_errors:
            error_text = "\n暂时不可用的来源：" + "；".join(
                f"{item.get('source', '未知')}（{str(item.get('error', ''))[:180]}）"
                for item in source_errors if isinstance(item, dict)
            )
        continuation_prefix = "继续检索未抽取论文完成：" if result.get("continued") else "未抽取论文跨库检索完成："
        download_summary = result.get("download_summary") if isinstance(result.get("download_summary"), dict) else {}
        download_text = (
            f"自动下载 {download_summary.get('downloaded_count', 0)} 篇，"
            f"无开放地址 {download_summary.get('unavailable_count', 0)} 篇，"
            f"下载失败 {download_summary.get('failed_count', 0)} 篇。\n"
            if download_summary else ""
        )
        self.detail.setPlainText(
            f"{continuation_prefix}来源命中记录 {result.get('source_record_count', result.get('discovered_count', 0))} 条，"
            f"新增唯一论文 {result.get('new_count', 0)} 篇，"
            f"当前未抽取文献池共 {len(self._literature_rows)} 篇，"
            f"标记为可获取全文 {result.get('open_access_count', 0)} 篇。\n"
            + download_text +
            "当前结果已排除当前数据类型已完成或正在处理的论文。标题/摘要和已下载正文已生成标签建议；带原文定位的标签仍需人工确认。"
            + error_text
        )
        self.window.notify_task_finished("跨数据库文献检索", "completed" if not source_errors else "failed")

    def load_agent_search_result(self, result):
        """Load a search performed from the chat into the paper workspace."""
        if not isinstance(result, dict):
            return
        self.literature_search_id = str(result.get("search_id", "") or "")
        self.show_unprocessed_literature_pool()
        self._load_unprocessed_literature_pool()
        self.batch_extract_button.setEnabled(bool(self._literature_rows))
        for article in self._literature_rows:
            candidate_id = str(article.get("candidate_id", "") or "")
            if candidate_id:
                try:
                    suggest_literature_labels(candidate_id)
                except Exception:
                    # A missing optional label must not hide the search result.
                    pass
        self.render_literature_rows(self._literature_rows)
        self.reset_extraction_progress()
        self.refresh_studies(clear_filter=False)
        source_errors = result.get("source_errors") if isinstance(result.get("source_errors"), list) else []
        error_text = ""
        if source_errors:
            error_text = "\n暂时不可用的来源：" + "；".join(
                str(item.get("source", "未知")) for item in source_errors if isinstance(item, dict)
            )
        self.detail.setPlainText(
            f"智能助手检索已载入：来源命中记录 {int(result.get('source_record_count') or result.get('discovered_count', len(self._literature_rows)))} 条，"
            f"新增唯一论文 {result.get('new_count', 0)} 篇。\n"
            + (f"已下载 {result.get('download_summary', {}).get('downloaded_count', 0)} 篇可访问全文。\n" if isinstance(result.get('download_summary'), dict) else "") +
            "可在下方选择标签筛选；正文标签带证据定位，确认后再加入论文待确认组。"
            + error_text
        )

    def current_data_profile(self):
        return str(self.data_profile_combo.currentData() or "peptide_observation")

    def current_data_profile_label(self):
        profile = LITERATURE_DATA_PROFILES.get(self.current_data_profile(), {})
        return str(profile.get("label") or self.current_data_profile())

    def _uncheck_processing_modes(self, active):
        """Keep the three processing scope switches mutually exclusive."""
        for control in (self.process_unprocessed, self.process_retry, self.process_all):
            if control is active or not control.isChecked():
                continue
            control.blockSignals(True)
            control.setChecked(False)
            control.blockSignals(False)

    def data_profile_changed(self):
        """Refresh the table and counters for the selected collection goal."""
        self._persist_literature_view()
        label = self.current_data_profile_label()
        self.batch_extract_button.setText(f"下载并抽取 {label} 数据")
        if hasattr(self, "_pubmed_rows"):
            self._load_unprocessed_literature_pool()
            self.render_literature_rows(self._pubmed_rows)
            self.sync_agent_literature_selection(self._pubmed_rows)
            self.literature_cache_summary.setText(
                f"当前全局未抽取文献池：{len(self._pubmed_rows)} 篇\n"
                "已按当前收集数据类型重新计算"
            )
        self.update_profile_summary()

    def update_profile_summary(self):
        if not hasattr(self, "profile_summary"):
            return
        ids = [str(item.get("candidate_id", "")) for item in getattr(self, "_pubmed_rows", []) if item.get("candidate_id")]
        try:
            summary = summarize_literature_processing(ids, self.current_data_profile())
        except Exception as exc:
            self.profile_summary.setText(f"当前类型统计失败：{exc}")
            return
        self.profile_summary.setText(
            f"{self.current_data_profile_label()}：共 {summary.get('total', 0)} 篇 · "
            f"未处理 {summary.get('pending', 0)} · 已完成 {summary.get('completed', 0)} · "
            f"处理中 {summary.get('running', 0)} · 已跳过 {summary.get('skipped', 0)} · "
            f"失败 {summary.get('error', 0)} · 可重试 {summary.get('retryable', 0)}"
        )

    def render_literature_rows(self, rows):
        self._pubmed_rows = list(rows or [])
        if hasattr(self, "paper_list_title"):
            count = len(self._pubmed_rows)
            scope = str(self.literature_pool_scope.currentData() or "unprocessed")
            if getattr(self.window, "language", "zh") == "en":
                title = "Extracted literature" if scope == "completed" else "Global unprocessed literature pool"
                self.paper_list_title.setText(f"{title} ({count} papers)")
            else:
                title = "已抽取文献" if scope == "completed" else "当前全局未抽取文献池"
                self.paper_list_title.setText(f"{title}（共 {count} 篇）")
        profile_key = self.current_data_profile() if hasattr(self, "data_profile_combo") else "peptide_observation"
        profile_states = get_literature_processing_states(
            [str(item.get("candidate_id", "")) for item in self._pubmed_rows if item.get("candidate_id")],
            profile_key,
        )
        self.pubmed_table.setRowCount(len(self._pubmed_rows))
        for row, article in enumerate(self._pubmed_rows):
            identifier = article.get("pmid") or article.get("doi") or article.get("external_id", "")
            extraction_labels = {
                "pending": "待处理", "running": "处理中", "completed": "已完成",
                "error": "失败，可重试", "skipped": "已跳过，可重试",
            }
            download_labels = {
                "not_requested": "未请求", "downloading": "下载中", "downloaded": "已下载",
                "unavailable": "无开放地址", "error": "下载失败",
                "deleted": "抽取后已清理缓存", "cleanup_failed": "抽取完成，缓存清理失败",
            }
            coverage_status = str(article.get("evidence_coverage_status") or "unknown")
            coverage_count = int(article.get("evidence_coverage_count") or 0)
            coverage_total = int(article.get("evidence_coverage_total") or 0)
            coverage_labels = {
                "unknown": "未处理", "not_processed": "未处理",
                "not_accessible": "全文不可获取", "abstract_only": "仅摘要",
                "candidate_complete": "候选证据完整", "candidate_partial": "候选证据部分覆盖",
                "needs_review": "需人工核查", "no_candidate_evidence": "未形成候选证据",
                "failed": "处理失败",
            }
            coverage_text = coverage_labels.get(coverage_status, coverage_status)
            if coverage_total:
                coverage_text += f" ({coverage_count}/{coverage_total})"
            values = [
                ", ".join(article.get("sources", [])) if isinstance(article.get("sources"), list) else article.get("source", ""), identifier, article.get("year", ""),
                article.get("journal", ""), article.get("title", ""),
                "可获取" if article.get("open_access") else "仅元数据/摘要",
                download_labels.get(str(article.get("download_status", "not_requested")), str(article.get("download_status", "未请求"))),
                extraction_labels.get(
                    str(profile_states.get(str(article.get("candidate_id", "")), {}).get("status", "pending")),
                    "待处理",
                ),
                coverage_text,
            ]
            for column, value in enumerate(values):
                self.pubmed_table.setItem(row, column, QTableWidgetItem(str(value)))
        self.pubmed_table.resizeColumnsToContents()
        self.pubmed_table.setColumnWidth(4, 420)
        self.pubmed_table.setColumnWidth(6, 110)
        self.pubmed_table.setColumnWidth(7, 100)
        self.pubmed_table.setColumnWidth(8, 150)
        self.update_profile_summary()
        self.update_batch_extract_label()

    def update_batch_extract_label(self):
        """Make it clear when the current paper scope is already cached."""
        if not hasattr(self, "batch_extract_button"):
            return
        label = self.current_data_profile_label() if hasattr(self, "data_profile_combo") else "肽观察及相关信息"
        rows = [item for item in getattr(self, "_pubmed_rows", []) if isinstance(item, dict)]
        # Prefer the explicit selection when the user selected a subset. This
        # avoids saying "下载并抽取" for a cached subset merely because other
        # rows in the visible search result are metadata-only.
        selected_ids = set(self.selected_literature_ids()) if rows and hasattr(self, "pubmed_table") else set()
        scope = [item for item in rows if str(item.get("candidate_id", "")) in selected_ids] if selected_ids else rows
        if scope and all(
            str(item.get("download_status") or "").lower() in {"downloaded", "cached"}
            and str(item.get("fulltext_status") or "").lower() != "abstract_downloaded"
            for item in scope
        ):
            self.batch_extract_button.setText(f"抽取已缓存的{label}数据")
        else:
            self.batch_extract_button.setText(f"下载并抽取{label}数据")
        if hasattr(self, "bind_document_button"):
            self.bind_document_button.setEnabled(len(self.selected_literature_ids()) == 1)

    def bind_selected_literature_document(self):
        selected = self.selected_literature_ids()
        if len(selected) != 1:
            QMessageBox.information(self, "选择一篇论文", "请先在论文表中选择一篇论文，再绑定本地文件。")
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "选择本地论文全文", "", "Documents (*.pdf *.xml *.txt *.html);;All files (*)"
        )
        if not path:
            return
        self.bind_document_button.setEnabled(False)
        self.extraction_status.setText("正在绑定本地论文")
        self.extraction_log.appendPlainText(f"绑定本地文件：{path}")
        self.bind_document_worker = Worker(bind_literature_document, selected[0], path, "GUI 手动绑定")
        self.bind_document_worker.completed.connect(self.bind_document_done)
        self.bind_document_worker.failed.connect(self.bind_document_failed)
        self.bind_document_worker.start()

    def bind_document_done(self, result):
        self.extraction_log.appendPlainText(
            f"本地论文已绑定：证据 {result.get('evidence_count', 0)} 条；可继续执行抽取。"
        )
        self.extraction_status.setText("本地论文已绑定")
        self.refresh_literature_cache()

    def bind_document_failed(self, error):
        self.extraction_status.setText("本地论文绑定失败")
        self.extraction_log.appendPlainText(f"本地论文绑定失败：{error}")
        QMessageBox.warning(self, "绑定失败", str(error))
        self.update_batch_extract_label()

    def selected_literature_ids(self):
        ids = []
        for model_index in self.pubmed_table.selectionModel().selectedRows():
            row = model_index.row()
            if row < len(self._pubmed_rows):
                candidate_id = str(self._pubmed_rows[row].get("candidate_id", ""))
                if candidate_id:
                    ids.append(candidate_id)
        return ids

    def sync_agent_literature_selection(self, rows):
        """Make GUI tag filtering available to the next Agent follow-up."""
        agent_page = getattr(self.window, "agent_page", None)
        if agent_page is None:
            return
        agent_page.session_context["search_id"] = str(self.literature_search_id or "")
        agent_page.session_context["candidate_ids"] = [
            str(item.get("candidate_id")) for item in (rows or [])
            if isinstance(item, dict) and item.get("candidate_id")
        ]
        agent_page.session_context["last_task_type"] = "filter_literature"
        agent_page.session_context["last_query"] = "当前文献筛选结果"

    def filter_literature(self):
        try:
            self._persist_literature_view()
            rows = filter_literature_candidates(
                "",
                journal="",
                labels=[key for key, check in self.literature_label_checks.items() if check.isChecked()],
                label_mode=self.literature_label_mode.currentData() or "any",
                confirmed_only=self.literature_confirmed_only.isChecked(),
                limit=100000,
                ai_confidence_min=self.label_ai_confidence_min.currentData() or "",
                evidence_strength_min=self.label_evidence_strength_min.currentData() or "",
                locator_statuses=((["fulltext", "supplement"] if self.label_locator_strict.isChecked() else [])
                                  + ([] if self.label_include_pending.isChecked() else ["exclude_pending"])),
                include_metadata=self.label_include_metadata.isChecked(),
            )
            if str(self.literature_pool_scope.currentData() or "unprocessed") == "completed":
                completed_ids = {
                    str(item.get("candidate_id") or "")
                    for item in list_completed_literature_candidates(
                        self.current_data_profile(), limit=100000,
                    )
                }
                visible_rows = [
                    item for item in rows
                    if str(item.get("candidate_id") or "") in completed_ids
                ]
            else:
                visible_rows = filter_unprocessed_literature_items(rows, self.current_data_profile())
            self.render_literature_rows(visible_rows)
            self.sync_agent_literature_selection(visible_rows)
            scope_label = "已抽取" if str(self.literature_pool_scope.currentData() or "unprocessed") == "completed" else "未抽取"
            self.detail.setPlainText(f"标签筛选完成：显示 {len(visible_rows)} 篇{scope_label}论文。")
        except Exception as exc:
            self.detail.setPlainText(f"标签筛选失败：{exc}")

    def clear_literature_filter(self):
        for check in self.literature_label_checks.values():
            check.setChecked(False)
        self.label_ai_confidence_min.setCurrentIndex(0)
        self.label_evidence_strength_min.setCurrentIndex(0)
        self.label_locator_strict.setChecked(False)
        self.label_include_metadata.setChecked(True)
        self.label_include_pending.setChecked(True)
        self._persist_literature_view()
        rows = self._load_unprocessed_literature_pool()
        if rows:
            self.render_literature_rows(rows)
            self.sync_agent_literature_selection(rows)
        else:
            self.render_literature_rows([])
            self.sync_agent_literature_selection([])
        self.detail.setPlainText("已清除标签筛选。")

    def select_all_literature(self):
        self.pubmed_table.selectAll()

    def confirm_selected_literature_labels(self):
        ids = self.selected_literature_ids()
        if not ids:
            QMessageBox.information(self, "未选择文献", "请先在结果表中选择文献。")
            return
        selected_labels = {
            key for key, check in self.literature_label_checks.items() if check.isChecked()
        }
        if not selected_labels:
            QMessageBox.information(self, "未选择标签", "请先勾选要确认的标签。")
            return
        confirmed = 0
        metadata_only = 0
        pending = 0
        for candidate_id in ids:
            assignments = list_label_assignments(
                "literature_candidate", candidate_id, current_only=True, limit=500
            )
            for assignment in assignments:
                if assignment.get("review_status") != "suggested":
                    continue
                if assignment.get("label_key") not in selected_labels:
                    continue
                locator_status = str(assignment.get("locator_status") or "missing").lower()
                evidence_ids = assignment.get("evidence_ids")
                has_evidence = isinstance(evidence_ids, list) and bool(evidence_ids)
                if locator_status in {"fulltext", "supplement", "abstract"} and has_evidence:
                    status = "confirmed"
                elif locator_status == "metadata":
                    status = "confirmed_metadata"
                else:
                    pending += 1
                    continue
                try:
                    review_label_assignment(
                        str(assignment.get("assignment_id") or ""), status,
                        actor="gui_user", note="论文页人工确认标签",
                    )
                except Exception:
                    pending += 1
                    continue
                if status == "confirmed_metadata":
                    metadata_only += 1
                else:
                    confirmed += 1
        self.detail.setPlainText(
            f"已确认 {confirmed} 个有原文定位的标签，{metadata_only} 个仅元数据标签。"
            + (f"另有 {pending} 个标签缺少可验证定位，仍保持‘建议’状态。" if pending else "")
            + "仅元数据确认不会被当作正文证据；需要补证据时可在肽观察审核中查看原文。"
        )

    def queue_selected_literature(self):
        ids = self.selected_literature_ids()
        if not ids:
            QMessageBox.information(self, "未选择文献", "请先在结果表中选择需要整理的文献。")
            return
        self.sync_agent_literature_selection([
            row for row in self._pubmed_rows
            if str(row.get("candidate_id", "")) in set(ids)
        ])
        count = queue_literature_candidates(ids)
        self.detail.setPlainText(f"已将 {count} 篇文献加入待确认组。后续可批量抽取开放全文并审核肽及其相关信息。")

    def harvest_failed(self, error):
        self.harvest_button.setEnabled(True)
        self.research_literature_button.setEnabled(True)
        self.continue_harvest_button.setEnabled(bool(self.literature_search_id))
        self.extraction_progress.setRange(0, 1)
        self.extraction_progress.setValue(0)
        self.extraction_progress.setFormat("失败")
        self._set_stop_action_enabled(False)
        self._stop_extraction_clock("跨数据库检索失败")
        self.extraction_status.setText("跨数据库检索失败")
        self._append_extraction_log(f"跨数据库文献发现失败：{error}")
        self.detail.setPlainText(f"跨库文献发现失败：\n{error}")

    def reset_extraction_progress(self):
        """Clear the previous batch state when a new search is loaded."""
        if not hasattr(self, "extraction_progress"):
            return
        self._stop_extraction_clock()
        self.extraction_progress.setRange(0, 1)
        self.extraction_progress.setValue(0)
        self.extraction_progress.setFormat("未开始")
        self.extraction_status.setText("等待选择论文")
        self.extraction_phase_label.setText("阶段：等待开始")
        self.extraction_runtime_label.setText("运行时间：00:00")
        self.extraction_run_label.setText("运行 ID：—")
        self._extraction_phase = "等待开始"
        self._extraction_elapsed_seconds = 0
        self._update_global_operation_status()
        self.extraction_log.clear()
        self._extraction_trace_items = []
        if hasattr(self, "extraction_trace_view"):
            self.extraction_trace_view.clear()
        if hasattr(self, "pause_batch_button"):
            self.pause_batch_button.setEnabled(False)
            self.resume_batch_button.setEnabled(False)
            self._set_stop_action_enabled(False)
        self._batch_resume_ids = []

    def _update_extraction_trace(self, event):
        """Render paper execution as a compact Codex-style public timeline."""
        if not isinstance(event, dict) or not hasattr(self, "extraction_trace_view"):
            return
        if (
            bool(event.get("_ephemeral"))
            or str(event.get("item_kind") or "").strip().lower() == "assistant_stream"
        ):
            return
        item = dict(event)
        item_id = str(item.get("item_id") or item.get("event_id") or "").strip()
        if item_id:
            replaced = False
            for index, previous in enumerate(self._extraction_trace_items):
                previous_id = str(previous.get("item_id") or previous.get("event_id") or "").strip()
                if previous_id == item_id:
                    self._extraction_trace_items[index] = item
                    replaced = True
                    break
            if not replaced:
                self._extraction_trace_items.append(item)
        else:
            self._extraction_trace_items.append(item)
        labels = {
            "running": ("进行中", "#1769aa"),
            "completed": ("已完成", "#287a4b"),
            "needs_review": ("等待确认", "#a56700"),
            "failed": ("失败", "#b42318"),
            "paused": ("已暂停", "#a56700"),
            "cancelled": ("已停止", "#667085"),
        }
        rows = []
        for position, current in enumerate(reversed(self._extraction_trace_items[-120:]), start=1):
            status = str(current.get("status") or "running").strip().lower()
            label, color = labels.get(status, (status or "处理中", "#56616f"))
            title = html.escape(str(current.get("title") or current.get("stage") or "当前步骤"))
            detail = html.escape(" ".join(str(current.get("detail") or "").split()))
            kind = html.escape(str(current.get("item_kind") or "status"))
            rows.append(
                f'<div style="margin:4px 0">'
                f'<span style="color:#7a8694">{len(self._extraction_trace_items) - position + 1}</span> '
                f'<span style="color:{color};font-weight:700">{label}</span> '
                f'<span style="color:#7a8694">[{kind}]</span> '
                f'<b>{title}</b>'
                + (f'<span style="color:#586575">：{detail}</span>' if detail else "")
                + "</div>"
            )
        self.extraction_trace_view.setHtml("".join(rows) or "<span style='color:#7a8694'>等待任务开始</span>")
        self.extraction_trace_view.verticalScrollBar().setValue(
            self.extraction_trace_view.verticalScrollBar().minimum()
        )

    def _set_stop_action_enabled(self, enabled: bool):
        """Keep the local and fixed stop actions in sync."""
        enabled = bool(enabled)
        if hasattr(self, "stop_batch_button"):
            self.stop_batch_button.setEnabled(enabled)
        window = getattr(self, "window", None)
        setter = getattr(window, "set_operation_stop_enabled", None)
        if callable(setter):
            setter(enabled)

    @staticmethod
    def _format_elapsed(seconds):
        total = max(0, int(seconds or 0))
        hours, remainder = divmod(total, 3600)
        minutes, secs = divmod(remainder, 60)
        return f"{hours:02d}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"

    def _start_extraction_clock(self, task_mode="single", run_id="", phase="准备中"):
        """Start the visible execution clock shared by single and batch jobs."""
        self._extraction_task_mode = str(task_mode or "single")
        self._extraction_started_at = time.monotonic()
        self._extraction_elapsed_seconds = 0
        self._extraction_run_id = str(run_id or "")
        self._extraction_phase = str(phase or "处理中")
        self._last_extraction_clock_log = -1
        self.extraction_phase_label.setText(f"阶段：{self._extraction_phase}")
        self.extraction_runtime_label.setText("运行时间：00:00")
        self.extraction_run_label.setText(f"运行 ID：{self._extraction_run_id or '等待后端创建'}")
        self._update_global_operation_status()
        self._extraction_timer.start()

    def _update_extraction_clock(self):
        if not self._extraction_started_at:
            return
        self._extraction_elapsed_seconds = max(0, int(time.monotonic() - self._extraction_started_at))
        self.extraction_runtime_label.setText(
            f"运行时间：{self._format_elapsed(self._extraction_elapsed_seconds)}"
        )
        self._update_global_operation_status()
        # A model request can legitimately produce no backend event for a
        # while.  Emit a compact public heartbeat into the execution log so
        # the user can distinguish “still working” from a frozen window.
        if (
            self._extraction_task_mode == "single"
            and self._extraction_elapsed_seconds >= 15
            and self._extraction_elapsed_seconds % 15 == 0
            and self._last_extraction_clock_log != self._extraction_elapsed_seconds
        ):
            self._last_extraction_clock_log = self._extraction_elapsed_seconds
            self._append_extraction_log(
                f"模型仍在处理当前阶段：{self._extraction_phase}；已运行 "
                f"{self._format_elapsed(self._extraction_elapsed_seconds)}。"
            )

    def _set_extraction_phase(self, phase, run_id=None):
        self._extraction_phase = str(phase or "处理中")
        self.extraction_phase_label.setText(f"阶段：{self._extraction_phase}")
        if run_id:
            self._extraction_run_id = str(run_id)
        self.extraction_run_label.setText(f"运行 ID：{self._extraction_run_id or '等待后端创建'}")
        self._update_global_operation_status()
        self._update_extraction_clock()

    def _update_global_operation_status(self, final=False):
        """Mirror the paper task stage and clock into MainWindow's fixed bar."""
        window = getattr(self, "window", None)
        if window is None:
            return
        stage_label = getattr(window, "operation_stage_label", None)
        runtime_label = getattr(window, "operation_runtime_label", None)
        language = str(getattr(window, "language", "zh") or "zh").lower()
        stage_prefix = "Stage" if language == "en" else "阶段"
        runtime_prefix = "Runtime" if language == "en" else "运行时间"
        if stage_label is not None:
            fallback_phase = "Ready" if language == "en" else "就绪"
            stage_label.setText(f"{stage_prefix}: {self._extraction_phase or fallback_phase}")
            stage_label.setToolTip(f"论文任务阶段：{self._extraction_phase or '就绪'}")
        if runtime_label is not None:
            runtime_label.setText(
                f"{runtime_prefix}: {self._format_elapsed(self._extraction_elapsed_seconds)}"
            )

    def _append_extraction_log(self, message, *, timestamp=True):
        if not hasattr(self, "extraction_log"):
            return
        text = str(message or "").strip()
        if not text:
            return
        if timestamp and self._extraction_started_at:
            elapsed = self._format_elapsed(self._extraction_elapsed_seconds)
            text = f"[{elapsed}] {text}"
        self.extraction_log.appendPlainText(text)
        scrollbar = self.extraction_log.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def _stop_extraction_clock(self, final_phase=""):
        if hasattr(self, "_extraction_timer"):
            self._extraction_timer.stop()
        if self._extraction_started_at:
            self._update_extraction_clock()
        if final_phase:
            self._set_extraction_phase(final_phase)
        self._extraction_started_at = 0.0
        self._last_extraction_clock_log = -1
        self._update_global_operation_status(final=True)

    def batch_extract_literature(self):
        if not getattr(self, "_pubmed_rows", []):
            QMessageBox.warning(self, "没有文献", "请先检索 PubMed 或执行跨库文献发现。")
            return
        selected_ids = self.selected_literature_ids()
        visible_ids = [
            str(item.get("candidate_id", "")) for item in getattr(self, "_pubmed_rows", [])
            if item.get("candidate_id")
        ]
        has_mode = (
            self.process_unprocessed.isChecked()
            or self.process_retry.isChecked()
            or self.process_all.isChecked()
        )
        if not selected_ids and not has_mode:
            QMessageBox.information(
                self, "请选择处理范围",
                "请先在结果表选择论文，或勾选“处理未处理论文”/“重试失败/跳过”/“处理全部论文”。",
            )
            return
        scope_ids = selected_ids or visible_ids
        processing_mode = (
            "all" if self.process_all.isChecked()
            else "retry" if self.process_retry.isChecked()
            else "unprocessed"
        )
        if not scope_ids:
            QMessageBox.information(self, "没有显示结果", "当前论文表没有可处理的文献，请先检索或调整筛选条件。")
            return
        self._start_batch_extract(scope_ids, processing_mode, reset_log=True)

    def _start_batch_extract(self, scope_ids, processing_mode="unprocessed", reset_log=False):
        """Start one resumable worker for the selected paper scope."""
        active_worker = getattr(self, "worker", None)
        if active_worker is not None and active_worker.isRunning():
            self._append_extraction_log("当前已有任务正在运行，忽略重复批量启动请求。")
            self.extraction_status.setText("已有任务进行中")
            return False
        scope_ids = [str(value).strip() for value in (scope_ids or []) if str(value).strip()]
        if not scope_ids:
            QMessageBox.information(self, "没有可处理的论文", "当前范围内没有剩余论文。")
            return False
        queue_literature_candidates(scope_ids)
        profile_key = self.current_data_profile()
        # ``harvest_limit`` limits each online source during discovery.  Once
        # rows are already visible in the paper table, extraction must use the
        # complete current scope rather than silently truncating it to that
        # discovery limit.
        processing_limit = min(max(len(scope_ids), self.harvest_limit.value()), 100000)
        work_items = list_literature_candidates_for_processing(
            self.literature_search_id,
            data_profile=profile_key,
            processing_mode=processing_mode,
            candidate_ids=scope_ids,
            limit=processing_limit,
        )
        if not work_items:
            QMessageBox.information(
                self, "没有可处理的论文",
                f"当前范围内没有需要处理的“{self.current_data_profile_label()}”论文。\n"
                "未处理模式只处理待处理记录；失败和跳过记录请勾选“重试失败/跳过”。",
            )
            return False
        agent_page = getattr(self.window, "agent_page", None)
        if agent_page is not None:
            agent_page.apply_credentials()
        if not os.getenv("OPENAI_API_KEY"):
            QMessageBox.warning(self, "缺少接口密钥", "请先在 Agent 控制台配置 API 密钥。")
            return False
        model = agent_page.model.currentText().strip() if agent_page else default_model_for_provider("openai")
        base_url = agent_page.base_url.text().strip() if agent_page else os.getenv("OPENAI_BASE_URL", "")
        protocol = agent_page.protocol.currentData() if agent_page else os.getenv("OPENAI_PROTOCOL", "auto")
        reasoning_effort = agent_page.reasoning_effort.currentData() if agent_page else os.getenv("OPENAI_REASONING_EFFORT", "auto")
        provider = agent_page.provider_key() if agent_page else "openai"
        self._batch_request = {
            "scope_ids": list(scope_ids), "processing_mode": processing_mode,
            "profile_key": profile_key, "provider": provider, "model": model,
            "base_url": base_url or None, "protocol": protocol or "auto",
            "reasoning_effort": reasoning_effort or "auto",
            "include_abstract": self.include_abstract.isChecked(),
            "chunk_size": self.extraction_chunk_size.value(),
        }
        total = len(work_items)
        self.extraction_progress.setRange(0, max(1, total))
        self.extraction_progress.setValue(0)
        self.extraction_progress.setFormat(f"0/{total}（0%）")
        self.extraction_status.setText(f"准备处理 {total} 篇论文 · {self.current_data_profile_label()}")
        self.extraction_section.set_expanded(True)
        self._start_extraction_clock("batch", phase=f"准备处理 {total} 篇论文")
        if reset_log:
            mode_labels = {
                "all": "处理全部论文",
                "retry": "重试失败/跳过",
                "unprocessed": "处理未处理论文",
            }
            self.extraction_log.clear()
            self._extraction_trace_items = []
            self.extraction_trace_view.clear()
            self._append_extraction_log(
                f"批量任务开始：{self.current_data_profile_label()} · "
                f"{mode_labels.get(processing_mode, processing_mode)} · 共 {total} 篇 · "
                f"每批 {self.extraction_chunk_size.value()} 篇。"
            )
        else:
            self._append_extraction_log(f"继续批量任务：剩余 {total} 篇；已完成论文不会重复提交。")
        self.batch_extract_button.setEnabled(False)
        self.pause_batch_button.setEnabled(True)
        self.resume_batch_button.setEnabled(False)
        self._set_stop_action_enabled(True)
        self.detail.setPlainText(
            f"正在批量下载并抽取{self.current_data_profile_label()}；当前进度和逐篇日志显示在上方。"
            "结果会逐篇进入待确认组，旧运行记录不会被覆盖。"
        )
        self.worker = Worker(
            extract_literature_candidates, self.literature_search_id,
            mode="candidate", provider_name=provider, model=model,
            base_url=base_url, protocol=protocol,
            reasoning_effort=reasoning_effort,
            limit=processing_limit, include_abstract=self.include_abstract.isChecked(),
            data_profile=profile_key, processing_mode=processing_mode,
            candidate_ids=scope_ids, chunk_size=self.extraction_chunk_size.value(),
            _emit_progress=True, _control_callbacks=True,
        )
        self.worker.progress.connect(self.batch_extract_progress)
        self.worker.completed.connect(self.batch_extract_done)
        self.worker.failed.connect(self.batch_extract_failed)
        self.worker.start()
        return True

    def pause_batch_extract(self):
        worker = getattr(self, "worker", None)
        if worker is not None and worker.isRunning():
            worker.request_pause()
            self.pause_batch_button.setEnabled(False)
            self.extraction_status.setText("正在请求暂停，将在当前论文完成后暂停")
            self._append_extraction_log("已请求暂停：当前论文完成后在安全点暂停。")

    def stop_batch_extract(self):
        worker = getattr(self, "worker", None)
        if worker is not None and worker.isRunning():
            worker.request_cancel()
            self.pause_batch_button.setEnabled(False)
            self._set_stop_action_enabled(False)
            self.extraction_status.setText("停止请求已发送，正在关闭当前连接")
            self._set_extraction_phase("正在停止当前任务")
            self._append_extraction_log("已请求停止：正在关闭当前模型/下载连接；已完成结果保留，未开始论文可继续处理。")
            self.window.statusBar().showMessage("已请求停止当前论文任务，正在关闭连接。", 5000)

    def resume_batch_extract(self):
        single_request = getattr(self, "_single_resume_request", None) or {}
        single_run_id = str(single_request.get("run_id") or "").strip()
        if single_run_id:
            self.resume_batch_button.setEnabled(False)
            self._append_extraction_log("继续单篇任务：恢复已保存原文证据，不重新下载论文。")
            self.extract_candidates(single_run_id)
            return
        request = getattr(self, "_batch_request", None) or {}
        remaining = list(getattr(self, "_batch_resume_ids", []) or [])
        if not remaining:
            QMessageBox.information(self, "没有剩余论文", "当前批量任务已经没有未处理论文。")
            self.resume_batch_button.setEnabled(False)
            return
        self._start_batch_extract(remaining, str(request.get("processing_mode") or "unprocessed"), reset_log=False)

    def batch_extract_progress(self, event):
        if not isinstance(event, dict):
            return
        total = max(1, int(event.get("total") or 1))
        current = min(total, max(0, int(event.get("current") or 0)))
        self.extraction_progress.setRange(0, total)
        self.extraction_progress.setValue(current)
        percent = int(round(current * 100 / total)) if total else 0
        event_name = str(event.get("event") or "")
        status = event_name if event_name in {"batch_started", "batch_completed", "paused", "cancelled"} else str(event.get("status") or event_name or "处理中")
        self._update_extraction_trace(event)
        status_labels = {
            "running": "处理中", "completed": "已完成", "skipped": "已跳过",
            "error": "失败", "started": "准备中", "downloaded": "下载完成",
            "cached": "使用本地缓存（未重新下载）", "extracting": "AI抽取中",
            "extracting_wait": "模型处理中",
            "batch_started": "批次开始",
            "batch_completed": "批次完成", "paused": "已暂停", "cancelled": "已停止",
        }
        label = status_labels.get(status, status)
        identifier = str(event.get("pmid") or event.get("doi") or event.get("candidate_id") or "论文")
        title = " ".join(str(event.get("title") or "").split())
        if len(title) > 72:
            title = title[:69] + "..."
        message = str(event.get("message") or "")
        self.extraction_progress.setFormat(f"{current}/{total}（{percent}%）")
        profile_label = str(event.get("data_profile_label") or self.current_data_profile_label())
        mode_label = {
            "all": "处理全部",
            "retry": "重试失败/跳过",
            "unprocessed": "处理未处理",
        }.get(event.get("processing_mode"), "处理未处理")
        self.extraction_status.setText(f"{label}：{identifier} · {profile_label} · {mode_label}")
        self._set_extraction_phase(f"{label}：{message or identifier}", event.get("run_id"))
        if event_name in {"started", "running", "downloaded", "cached", "extracting", "extracting_wait", "completed", "skipped", "error",
                          "batch_started", "batch_completed", "paused", "cancelled"}:
            line = f"[{current}/{total}] {label} {identifier} · {profile_label}"
            if title:
                line += f" | {title}"
            if message:
                line += f" | {message}"
            if event.get("run_id"):
                line += f" | 新运行 {event.get('run_id')}"
            if event.get("previous_run_id"):
                line += f" | 旧运行 {event.get('previous_run_id')}"
            self._append_extraction_log(line)

    def batch_extract_done(self, result):
        result = result if isinstance(result, dict) else {}
        task_status = str(result.get("status") or "completed")
        elapsed = self._format_elapsed(self._extraction_elapsed_seconds)
        self.batch_extract_button.setEnabled(True)
        self.pause_batch_button.setEnabled(False)
        self._set_stop_action_enabled(False)
        self._stop_extraction_clock("批量任务已结束")
        self._batch_resume_ids = list(result.get("remaining_candidate_ids") or [])
        self.resume_batch_button.setEnabled(task_status in {"paused", "cancelled"} and bool(self._batch_resume_ids))
        processed = int(result.get("processed_count", 0))
        skipped = int(result.get("skipped_count", 0))
        failed = int(result.get("failed_count", 0))
        total = int(result.get("selected_count", 0))
        attempted = processed + skipped + failed
        # The progress bar counts papers visited, while the summary below
        # separates successful extraction from skipped and failed papers.
        # Showing ``total - failed`` here previously made 48 successes look
        # like 929 completed papers when 881 were actually skipped.
        progress_value = attempted
        self.extraction_progress.setRange(0, max(1, total))
        self.extraction_progress.setValue(min(total, progress_value))
        progress_label = "已处理" if task_status in {"paused", "cancelled"} else "本批已处理"
        self.extraction_progress.setFormat(f"{progress_label} {min(total, progress_value)}/{total}")
        profile_label = str(result.get("data_profile_label") or self.current_data_profile_label())
        if task_status == "paused":
            self.extraction_status.setText(f"批量已暂停：{profile_label} · 已处理 {processed} · 剩余 {len(self._batch_resume_ids)}")
        elif task_status == "cancelled":
            self.extraction_status.setText(f"批量已停止：{profile_label} · 已处理 {processed} · 剩余 {len(self._batch_resume_ids)}")
        else:
            self.extraction_status.setText(f"批量完成：{profile_label} · 成功 {processed}，跳过 {skipped}，失败 {failed}")
        self._append_extraction_log(
            (f"批量任务{('已暂停' if task_status == 'paused' else '已停止' if task_status == 'cancelled' else '完成')}："
             f"{profile_label} · 成功 {processed} 篇，跳过 {skipped} 篇，失败 {failed} 篇；"
             f"重新处理 {result.get('reprocessed_count', 0)} 篇；总用时 {elapsed}。")
        )
        for item in result.get("failed", []) if isinstance(result.get("failed"), list) else []:
            if isinstance(item, dict):
                self._append_extraction_log(
                    f"失败详情 {item.get('candidate_id', '')}：{str(item.get('error', ''))[:500]}"
                )
        skipped_details = result.get("skipped_details") if isinstance(result.get("skipped_details"), list) else []
        if skipped_details:
            reason_counts = Counter(
                str(item.get("reason") or "未说明原因").strip()
                for item in skipped_details if isinstance(item, dict)
            )
            self._append_extraction_log("跳过原因汇总：")
            for reason, count in reason_counts.most_common():
                self._append_extraction_log(f"- {reason}：{count} 篇")
        for item in result.get("processed", []) if isinstance(result.get("processed"), list) else []:
            if isinstance(item, dict) and item.get("run_id"):
                previous = f"，旧运行 {item.get('previous_run_id')}" if item.get("previous_run_id") else ""
                self._append_extraction_log(
                    f"版本记录 {item.get('candidate_id', '')}：新运行 {item.get('run_id')}{previous}"
                )
        # Reload the active profile pool so completed papers leave the
        # unprocessed queue and appear in the extracted view immediately.
        try:
            refreshed_rows = self._load_unprocessed_literature_pool()
            # Keep the visible queue correct even if a stale search snapshot
            # is still present in the widget while SQLite finishes its commit.
            # Only successful papers are removed; skipped and failed papers
            # remain retryable.
            processed_ids = {
                str(item.get("candidate_id") or "")
                for item in (result.get("processed") or [])
                if isinstance(item, dict) and str(item.get("candidate_id") or "").strip()
            }
            pool_scope = getattr(self, "literature_pool_scope", None)
            pool_scope_key = str(pool_scope.currentData() or "unprocessed") if pool_scope is not None else "unprocessed"
            if processed_ids and pool_scope_key == "unprocessed":
                refreshed_rows = [
                    row for row in refreshed_rows
                    if str(row.get("candidate_id") or "") not in processed_ids
                ]
                self._literature_rows = list(refreshed_rows)
                self._pubmed_rows = list(refreshed_rows)
        except Exception as exc:
            self.extraction_log.appendPlainText(f"刷新论文状态失败，继续显示当前列表：{exc}")
        self.render_literature_rows(getattr(self, "_pubmed_rows", []))
        state_text = "已暂停，可点击继续批量任务" if task_status == "paused" else (
            "已停止，可点击继续批量任务" if task_status == "cancelled" else "已完成"
        )
        self.detail.setPlainText(
            f"批量抽取{state_text}：{profile_label} · 处理 {processed} 篇，"
            f"重试 {result.get('retry_count', 0)} 篇，成功 {processed} 篇，跳过 {skipped} 篇，失败 {failed} 篇。\n"
            f"当前未抽取文献池剩余 {len(getattr(self, '_pubmed_rows', []))} 篇；"
            f"本次任务尚未处理 {len(self._batch_resume_ids)} 篇；旧运行记录和候选结果已保留。\n"
            "候选字段和论文观察已进入待确认组。"
        )
        self._expand_paper_details()
        publication_page = getattr(self.window, "publication_page", None)
        if publication_page is not None:
            publication_page.refresh()

    def batch_extract_failed(self, error):
        elapsed = self._format_elapsed(self._extraction_elapsed_seconds)
        self.batch_extract_button.setEnabled(True)
        self.pause_batch_button.setEnabled(False)
        self._set_stop_action_enabled(False)
        message = str(error or "未知错误")
        cancelled = any(marker in message for marker in ("用户请求停止", "用户已请求停止", "强制结束后台任务"))
        if cancelled:
            # A forced Worker termination cannot return the backend summary.
            # Keep the selected scope resumable; already completed rows are
            # idempotent and will be skipped on the next run.
            request = getattr(self, "_batch_request", None) or {}
            self._batch_resume_ids = list(request.get("scope_ids") or [])
            self.resume_batch_button.setEnabled(bool(self._batch_resume_ids))
            self._stop_extraction_clock("批量任务已停止")
            self.extraction_status.setText(
                f"批量已停止：{self.current_data_profile_label()} · 可继续 {len(self._batch_resume_ids)} 篇"
            )
            self._append_extraction_log(f"批量任务已停止（总用时 {elapsed}）：{message}")
            self.detail.setPlainText(
                "批量抽取已停止，正式数据库未被修改。\n"
                f"已完成的结果仍保留；当前范围内 {len(self._batch_resume_ids)} 篇可点击“继续批量任务”恢复。"
            )
            self.window.notify_task_finished("论文批量抽取", "cancelled", message)
            self.extraction_section.set_expanded(True)
            self._expand_paper_details()
            return
        self.resume_batch_button.setEnabled(False)
        self._stop_extraction_clock("批量任务失败")
        self.extraction_status.setText("批量任务失败")
        self._append_extraction_log(f"批量任务异常终止（总用时 {elapsed}）：{message}")
        self.detail.setPlainText(f"批量抽取失败：\n{message}")
        self.window.notify_task_finished("论文批量抽取", "failed", message)
        self.extraction_section.set_expanded(True)
        self._expand_paper_details()

    def search_pubmed_failed(self, error):
        elapsed = self._format_elapsed(self._extraction_elapsed_seconds)
        self.pubmed_search_button.setEnabled(True)
        self.extraction_progress.setRange(0, 1)
        self.extraction_progress.setValue(0)
        self.extraction_progress.setFormat("检索失败")
        self._set_stop_action_enabled(False)
        self._stop_extraction_clock("PubMed 检索失败")
        self.extraction_status.setText("PubMed 检索失败")
        self._append_extraction_log(f"PubMed 检索失败（总用时 {elapsed}）：{error}")
        self.detail.setPlainText(f"PubMed 检索失败：\n{error}")
        self.window.notify_task_finished("PubMed 检索", "failed", str(error))
        self.extraction_section.set_expanded(True)
        self._expand_paper_details()

    def select_pubmed_result(self, row, _column):
        if row >= len(getattr(self, "_pubmed_rows", [])):
            return
        article = self._pubmed_rows[row]
        self._selected_literature_candidate_id = str(article.get("candidate_id") or "")
        pmid = str(article.get("pmid", ""))
        self.pmid.setText(pmid)
        fulltext_url = str(article.get("fulltext_url", ""))
        downloaded_path = str(article.get("downloaded_path") or "").strip()
        # Prefer the verified local cache created by the batch downloader. A
        # cached paper can therefore be sent to single-paper extraction
        # without asking the user to enter its PMID again.
        if downloaded_path and Path(downloaded_path).exists():
            self.path.setText(downloaded_path)
        else:
            self.path.setText(fulltext_url if fulltext_url and article.get("open_access") else "")
        field_lines = []
        candidate_id = str(article.get("candidate_id") or "")
        field_status_labels = {
            "not_processed": "未处理", "not_accessible": "全文不可获取",
            "abstract_only": "仅摘要", "candidate_evidence": "已有候选证据",
            "not_found_in_processed_text": "正文未找到", "needs_review": "需人工核查",
            "failed": "处理失败",
        }
        if candidate_id:
            try:
                field_status = get_literature_field_status(candidate_id, self.current_data_profile())
                for field_name, item in (field_status.get("fields") or {}).items():
                    # The paper's own type wording is shown only in the
                    # selected observation summary.  This status list uses
                    # the controlled classification column instead.
                    if str(field_name or "").strip().lower() == "peptide_type":
                        continue
                    status = str(item.get("status") or "unknown")
                    field_lines.append(
                        f"{proposal_field_label(field_name)}：{field_status_labels.get(status, status)}"
                    )
            except Exception:
                field_lines = []
        label_lines = []
        if candidate_id:
            try:
                assignments = list_label_assignments("literature_candidate", candidate_id, current_only=True, limit=200)
                for item in assignments:
                    label_lines.append(
                        f"{item.get('label_name') or item.get('label_key')}: AI {item.get('ai_confidence', 'weak')} / "
                        f"证据 {item.get('evidence_strength', 'unknown')} / 定位 {item.get('locator_status', 'missing')} / "
                        f"状态 {item.get('review_status', 'suggested')}"
                    )
            except Exception:
                label_lines = []
        self.detail.setPlainText(
            f"已选择文献：{pmid or article.get('doi', article.get('external_id', ''))}\n"
            f"标题：{article.get('title', '')}\n"
            f"期刊：{article.get('journal', '')}\n\n"
            "点击“抽取候选字段”后，软件会自动读取可用全文或摘要，保存页面级证据并提取肽及相关字段。\n"
            f"证据覆盖：{article.get('evidence_coverage_status') or '未处理'} "
            f"({article.get('evidence_coverage_count') or 0}/{article.get('evidence_coverage_total') or 0})"
            + ("\n字段状态：\n" + "\n".join(field_lines) if field_lines else "")
            + ("\n标签建议：\n" + "\n".join(label_lines) if label_lines else "")
        )
        self.refresh_new_label_proposals()
        self._expand_paper_details()

    def metadata(self):
        if not self.pmid.text().strip():
            QMessageBox.warning(self, "缺少 PMID", "请先填写 PMID。")
            return
        self.worker = Worker(fetch_article_metadata, self.pmid.text().strip())
        self.worker.completed.connect(self.metadata_done)
        self.worker.failed.connect(lambda e: QMessageBox.critical(self, "PubMed 失败", e))
        self.worker.start()

    def metadata_done(self, result):
        self.detail.setPlainText(json.dumps(result, ensure_ascii=False, indent=2))
        self._expand_paper_details()
        self.refresh_studies(clear_filter=False)
        self.refresh_lists()

    def refresh_studies(self, clear_filter=True):
        try:
            studies = list_studies("", 200)
        except Exception as exc:
            self.detail.setPlainText(f"读取研究目录失败：{exc}")
            return
        self.study_table.setRowCount(len(studies))
        for index, study in enumerate(studies):
            values = [study.get("pmid", ""), study.get("journal", ""), study.get("year", ""), study.get("title", ""), study.get("status", "")]
            for column, value in enumerate(values):
                self.study_table.setItem(index, column, QTableWidgetItem(str(value)))
        self.study_table.resizeColumnsToContents()

    def select_study(self, row, _column):
        item = self.study_table.item(row, 0)
        if not item:
            return
        pmid = item.text().strip()
        self.pmid.setText(pmid)
        self.detail.setPlainText(f"已选择 PMID：{pmid}\n点击‘获取 PubMed 元数据’可刷新标题、期刊和年份。")
        self._expand_paper_details()
        self.refresh_lists()

    def extract_candidates(self, resume_run_id=""):
        active_worker = getattr(self, "worker", None)
        if active_worker is not None and active_worker.isRunning():
            self._append_extraction_log("当前已有抽取任务正在运行，忽略重复启动请求。")
            self.extraction_status.setText("已有抽取任务进行中")
            return
        # QPushButton.clicked may pass a boolean when connected directly;
        # only an explicit run ID requests evidence-resume mode.
        resume_key = "" if isinstance(resume_run_id, bool) else str(resume_run_id or "").strip()
        pending_resume = getattr(self, "_single_resume_request", None) or {}
        path = self.path.text().strip()
        pmid = self.pmid.text().strip()
        if not path and not pmid and not (resume_key and pending_resume.get("source")):
            QMessageBox.warning(self, "缺少文献来源", "请先选择本地 PDF/XML/TXT、填写 PMID/DOI，或从已下载论文列表中选择一篇。")
            self.detail.setPlainText("尚未选择文献。请点击“选择文件”，或在上方论文列表中选择已下载的论文。PMID/DOI 不是必填项。")
            self._expand_paper_details()
            return
        agent_page = getattr(self.window, "agent_page", None)
        if agent_page is not None:
            agent_page.apply_credentials()
        if not os.getenv("OPENAI_API_KEY"):
            self.detail.setPlainText(
                "无法开始抽取：当前没有可用的 API 密钥。\n"
                "请先打开“Agent 控制台 → 连接与任务设置”，配置 CodeBestie/OpenAI 兼容接口和 API 密钥，"
                "再返回这里点击“抽取候选字段”。本地 PDF 已选择，无需填写 PMID。"
            )
            self._expand_paper_details()
            return
        # The backend accepts local files, URLs, PMID and DOI. Passing the raw
        # identifier lets it normalize DOI references as well as PubMed IDs.
        source = str(pending_resume.get("source") or path or pmid) if resume_key else (path or pmid)
        study_id = str(pending_resume.get("study_id") or self.study_id(path)) if resume_key else self.study_id(path)
        self.detail.setPlainText(
            "正在开始抽取候选字段……\n"
            f"来源：{source}\n"
            "软件会先读取论文文本并保存证据定位，然后请求 Agent 提取肽及相关信息。"
        )
        self._expand_paper_details()
        self.extraction_section.set_expanded(True)
        self.extraction_progress.setRange(0, 0)
        self.extraction_progress.setFormat("单篇处理中…")
        self.extraction_status.setText("准备读取论文全文")
        self._start_extraction_clock("single", phase="读取论文全文")
        if resume_key:
            self._append_extraction_log(f"继续单篇抽取：{source}")
            self._append_extraction_log("恢复当前运行已保存的原文证据；不会重新下载或重复保存证据。")
        else:
            self.extraction_log.clear()
            self._extraction_trace_items = []
            self.extraction_trace_view.clear()
            self._append_extraction_log(f"单篇抽取开始：{source}")
            self._append_extraction_log("读取论文文本并建立原文证据；此阶段不会调用模型。")
        self.extract_button.setEnabled(False)
        self._single_resume_request = {"source": source, "study_id": study_id, "run_id": resume_key}
        model = agent_page.model.currentText().strip() if agent_page else default_model_for_provider("openai")
        base_url = agent_page.base_url.text().strip() if agent_page else os.getenv("OPENAI_BASE_URL", "")
        provider = agent_page.provider_key() if agent_page else "openai"
        protocol = agent_page.protocol.currentData() if agent_page else "auto"
        reasoning_effort = agent_page.reasoning_effort.currentData() if agent_page else "auto"
        self.worker = Worker(
            extract_candidate_fields_from_document,
            source,
            study_id,
            "candidate",
            provider,
            model,
            base_url or None,
            protocol or "auto",
            self.selected_evidence_tags(),
            "",
            reasoning_effort or "auto",
            resume_run_id=resume_key or None,
            _emit_progress=True,
            _control_callbacks=True,
        )
        self.worker.completed.connect(self.extract_done)
        self.worker.failed.connect(self.extract_failed)
        self.worker.progress.connect(self.extract_progress)
        self.pause_batch_button.setEnabled(False)
        self.resume_batch_button.setEnabled(False)
        self._set_stop_action_enabled(True)
        self.worker.start()

    def extract_progress(self, event):
        """Show public extraction progress without exposing hidden model reasoning."""
        if not isinstance(event, dict):
            return
        title = str(event.get("title") or "抽取处理中")
        detail = str(event.get("detail") or "")
        status = str(event.get("status") or "running")
        self._update_extraction_trace(event)
        run_id = str(event.get("run_id") or "")
        status_labels = {
            "running": "进行中", "completed": "已完成", "failed": "失败",
            "needs_review": "需审核", "paused": "已暂停",
        }
        status_label = status_labels.get(status, status)
        self._set_extraction_phase(f"{title}（{status_label}）", run_id)
        self.extraction_status.setText(f"{title} · {status_label}")
        if self.extraction_progress.minimum() == self.extraction_progress.maximum():
            self.extraction_progress.setFormat("单篇处理中…")
        log_line = title
        if detail:
            log_line += f"：{detail[:2000]}"
        if run_id:
            log_line += f" | 运行 ID：{run_id}"
        self._append_extraction_log(log_line)
        lines = [f"{title}（{status_label}）"]
        if run_id:
            lines.append(f"运行 ID：{run_id}")
        if detail:
            lines.append(detail[:2000])
        lines.append(
            f"已运行：{self._format_elapsed(self._extraction_elapsed_seconds)}。"
            "原文证据会先保存；模型返回后才会出现字段候选和肽观察。"
        )
        self.detail.setPlainText("\n".join(lines))
        self._expand_paper_details()
        self.window.statusBar().showMessage(f"{title}：{detail[:100]}")

    def extract_failed(self, error):
        self.extract_button.setEnabled(True)
        self._set_stop_action_enabled(False)
        message = str(error or "未知错误")
        lower_message = message.lower()
        cancelled = any(marker in message for marker in ("用户请求停止", "用户已请求停止", "任务已取消", "任务已停止"))
        if cancelled:
            elapsed = self._format_elapsed(self._extraction_elapsed_seconds)
            self._stop_extraction_clock("单篇任务已停止")
            self.extraction_progress.setRange(0, 1)
            self.extraction_progress.setValue(0)
            self.extraction_progress.setFormat("已停止")
            self.extraction_status.setText("单篇任务已停止，已完成内容已保留")
            self._append_extraction_log(f"单篇任务已停止（总用时 {elapsed}）；已完成内容已保留，可稍后重试。")
            self.detail.setPlainText(
                "单篇任务已停止，正式数据库未被修改。\n\n"
                "已保存的原文证据和已完成的候选结果仍然保留；再次执行时可以继续处理。"
            )
            self._expand_paper_details()
            return
        if "524" in lower_message or "origin_response_timeout" in lower_message or "timed out" in lower_message:
            user_message = (
                "模型请求超时（CodeBestie 524）。原文证据已经保存，"
                "重试时会复用本地证据，不会重复下载论文。"
            )
        else:
            user_message = message[:1200]
        elapsed = self._format_elapsed(self._extraction_elapsed_seconds)
        self._stop_extraction_clock("抽取失败")
        self.extraction_progress.setRange(0, 1)
        self.extraction_progress.setValue(0)
        self.extraction_progress.setFormat("失败")
        self.extraction_status.setText("单篇抽取失败")
        self._append_extraction_log(f"抽取失败（总用时 {elapsed}）：{user_message}")
        self._append_extraction_log(f"详细错误：{message[:4000]}")
        self._append_extraction_log("正式数据库未被修改；可以更换模型或稍后重试。")
        self.detail.setPlainText(
            "候选字段抽取失败，正式数据库未被修改。\n\n"
            f"失败原因：{user_message}\n\n"
            f"本次运行时间：{elapsed}\n"
            "详细错误已记录在上方执行日志。请检查 API 密钥、模型和接口地址；"
            "确认后可再次点击“抽取候选字段”重试。"
        )
        self._expand_paper_details()
        if not getattr(self.window, "_close_after_workers", False):
            QMessageBox.warning(self, "候选抽取失败", user_message)

    def study_id(self, path):
        reference = self.pmid.text().strip()
        if reference:
            doi = re.fullmatch(r"(?:DOI\s*[:：]?\s*)?(10\.\d{4,9}/\S+)", reference, re.IGNORECASE)
            if doi:
                return f"DOI:{doi.group(1).rstrip('.,;)')}"
            if re.fullmatch(r"(?:PMID\s*[:：]?\s*)?\d{5,}", reference, re.IGNORECASE):
                return f"PMID:{re.sub(r'^PMID\s*[:：]?\s*', '', reference, flags=re.IGNORECASE)}"
            return f"REF:{reference}"
        return f"LOCAL:{Path(path).name}"

    def refresh_evidence_tag_controls(self, checked_keys=None):
        """Render built-in and confirmed dynamic labels inside the compact tag area."""
        if not hasattr(self, "evidence_tag_layout"):
            return
        previous = set(checked_keys or [])
        if not previous:
            previous = {
                key for key, check in getattr(self, "evidence_tag_checks", {}).items()
                if check.isChecked()
            }
        while self.evidence_tag_layout.count():
            item = self.evidence_tag_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        catalogue = []
        seen = set()
        for key, name in EVIDENCE_TAGS.items():
            key, name = str(key), str(name)
            if key and key not in seen:
                catalogue.append((key, name))
                seen.add(key)
        try:
            definitions = list_label_definitions(active_only=True)
        except Exception:
            definitions = []
        for item in definitions:
            key = str(item.get("label_key") or "").strip()
            name = str(item.get("label_name") or key).strip()
            if key and key not in seen:
                catalogue.append((key, name))
                seen.add(key)
        self.evidence_tag_checks = {}
        self._evidence_tag_catalogue = catalogue
        for index, (key, name) in enumerate(catalogue):
            check = QCheckBox(name)
            check.setToolTip(key)
            check.setChecked(key in previous)
            self.evidence_tag_checks[key] = check
            self.evidence_tag_layout.addWidget(check, index // 4, index % 4)

    def add_custom_evidence_tag(self):
        name = self.custom_evidence_tag_edit.text().strip()
        if not name:
            QMessageBox.information(self, "标签名称为空", "请输入文章中需要补充的标签名称。")
            return
        key = "custom_" + hashlib.sha256(name.encode("utf-8")).hexdigest()[:12]
        try:
            definition = save_label_definition(
                key, name, "custom",
                "用户根据论文内容人工补充的标签；确认后可用于后续筛选。",
                "both", aliases=[], criteria={"source": "user"}, actor="gui_user",
            )
            if not bool(definition.get("active", 1)):
                set_label_definition_active(str(definition.get("label_id") or ""), True, "gui_user")
        except Exception as exc:
            QMessageBox.warning(self, "添加标签失败", str(exc))
            return
        self.refresh_evidence_tag_controls(checked_keys={*self.selected_evidence_tags(), key})
        self.custom_evidence_tag_edit.clear()
        self.evidence_tag_section.set_expanded(True)
        self.detail.setPlainText(f"已添加自定义标签：{name}\n标签键：{key}\n当前只加入标签定义和复选框，未自动确认论文证据或发布正式数据。")
        self._expand_paper_details()

    def _current_label_subject_ids(self, study_id=""):
        ids = []
        for value in (study_id, getattr(self, "_selected_literature_candidate_id", "")):
            key = str(value or "").strip()
            if key and key not in ids:
                ids.append(key)
        return ids

    def refresh_new_label_proposals(self, study_id=""):
        """Load pending new-label candidates for the selected paper."""
        if isinstance(study_id, bool):
            study_id = ""
        if not hasattr(self, "new_label_proposal_table"):
            return
        if str(study_id or "").strip():
            current_study_id = str(study_id).strip()
        elif self.path.text().strip() or self.pmid.text().strip():
            current_study_id = self.study_id(self.path.text().strip())
        else:
            current_study_id = ""
        rows = []
        seen = set()
        for subject_id in self._current_label_subject_ids(current_study_id):
            try:
                items = list_label_proposals(subject_id=subject_id, review_status="suggested", limit=500)
            except Exception:
                items = []
            for item in items:
                proposal_id = str(item.get("proposal_id") or "")
                if proposal_id and proposal_id not in seen:
                    rows.append(item)
                    seen.add(proposal_id)
        self._new_label_proposal_rows = rows
        self.new_label_proposal_table.setRowCount(len(rows))
        relation_labels = {"new": "新概念", "synonym": "疑似同义", "overlap": "部分重合", "independent": "独立"}
        locator_labels = {"fulltext": "正文", "supplement": "补充材料", "abstract": "摘要", "metadata": "元数据", "missing": "缺少定位"}
        confidence_labels = {"weak": "弱", "medium": "中", "strong": "强", "unknown": "未知"}
        for index, item in enumerate(rows):
            relation = item.get("relation") if isinstance(item.get("relation"), dict) else {}
            matches = relation.get("matches") if isinstance(relation.get("matches"), list) else []
            best = matches[0] if matches else {}
            relation_text = relation_labels.get(str(relation.get("suggested") or "new"), str(relation.get("suggested") or "新概念"))
            if best:
                relation_text += f"：{best.get('label_name') or best.get('label_key')}"
            values = [
                item.get("proposed_name") or item.get("proposed_key", ""),
                LABEL_GROUPS.get(str(item.get("group_key") or "custom"), str(item.get("group_key") or "自定义")), relation_text,
                f"{locator_labels.get(str(item.get('locator_status') or 'missing'), str(item.get('locator_status') or '缺少定位'))} · {item.get('locator', '')}",
                f"AI {confidence_labels.get(str(item.get('ai_confidence') or 'weak'), '弱')} / 证据 {confidence_labels.get(str(item.get('evidence_strength') or 'unknown'), '未知')}",
                "待审核",
            ]
            for column, value in enumerate(values):
                self.new_label_proposal_table.setItem(index, column, QTableWidgetItem(str(value)))
        self.new_label_proposal_table.resizeColumnsToContents()
        self.new_label_proposal_table.setColumnWidth(2, 180)
        self.new_label_proposal_table.setColumnWidth(3, 260)
        self.new_label_proposal_table.setColumnWidth(4, 150)
        self.new_label_proposal_detail.setText(
            f"当前论文有 {len(rows)} 条待审核新标签候选。选择一条后可确认新增、并入已有标签或拒绝。"
        )
        self._set_new_label_action_state(False)

    def _set_new_label_action_state(self, enabled):
        for control in (getattr(self, "accept_new_label_button", None), getattr(self, "merge_new_label_button", None), getattr(self, "reject_new_label_button", None)):
            if control is not None:
                control.setEnabled(bool(enabled))

    def select_new_label_proposal(self, row, _column):
        if row < 0 or row >= len(getattr(self, "_new_label_proposal_rows", [])):
            self._set_new_label_action_state(False)
            return
        self.selected_new_label_proposal = self._new_label_proposal_rows[row]
        item = self.selected_new_label_proposal
        relation = item.get("relation") if isinstance(item.get("relation"), dict) else {}
        matches = relation.get("matches") if isinstance(relation.get("matches"), list) else []
        relation_labels = {"new": "新概念", "synonym": "疑似同义", "overlap": "部分重合", "independent": "独立"}
        match_text = "；".join(
            f"{match.get('label_name') or match.get('label_key')}（{relation_labels.get(str(match.get('relation') or 'independent'), '独立')}，相似度 {match.get('similarity', '')}）"
            for match in matches[:5]
        ) or "未发现明显重合"
        self.new_label_proposal_detail.setText(
            f"标签：{item.get('proposed_name', '')}\n定义：{item.get('description', '')}\n"
            f"为什么需要新标签：{item.get('rationale', '')}\n原文定位：{locator_label(item.get('locator_status', 'missing'))} · {item.get('locator', '')}\n"
            f"原文摘录：{item.get('quote', '')}\n与旧标签比较：{match_text}"
        )
        self._set_new_label_action_state(True)

    def review_selected_new_label(self, action):
        item = getattr(self, "selected_new_label_proposal", None)
        if not item:
            QMessageBox.information(self, "未选择候选", "请先选择一条新标签候选。")
            return
        target_key = ""
        if action == "merge_existing":
            relation = item.get("relation") if isinstance(item.get("relation"), dict) else {}
            matches = relation.get("matches") if isinstance(relation.get("matches"), list) else []
            choices = [f"{match.get('label_name') or match.get('label_key')} [{match.get('label_key')}]" for match in matches]
            if not choices:
                QMessageBox.information(self, "没有可并入的标签", "未发现足够相似的旧标签，请确认新增或拒绝候选。")
                return
            choice, ok = QInputDialog.getItem(self, "选择并入标签", "并入已有标签：", choices, 0, False)
            if not ok:
                return
            target_key = choices[choices.index(choice)].rsplit("[", 1)[-1].rstrip("]")
        try:
            result = review_new_label_proposal(str(item.get("proposal_id") or ""), action, "gui_user", target_key)
        except Exception as exc:
            QMessageBox.warning(self, "审核新标签失败", str(exc))
            return
        self.selected_new_label_proposal = None
        self.refresh_evidence_tag_controls()
        self.refresh_new_label_proposals()
        self.detail.setPlainText(
            f"已处理新标签候选：{item.get('proposed_name', '')}\n结果：{result.get('status', '')}\n"
            "标签定义和当前论文赋值已保留审计记录；正式数据仍需在观察审核/发布页面确认。"
        )
        self._expand_paper_details()

    def refresh_lists(self):
        path = self.path.text().strip()
        study_id = self.study_id(path) if (path or self.pmid.text().strip()) else ""
        last_result = getattr(self, "_last_extraction_result", {})
        if str(getattr(self, "_last_extraction_study_id", "") or "") != str(study_id or ""):
            last_result = {}
        if not last_result and study_id:
            try:
                last_result = get_latest_document_run(study_id)
            except Exception:
                last_result = {}
        self._evidence_study_id = study_id
        self._evidence_offset = 0
        self._evidence_total = count_evidence(study_id) if study_id else 0
        evidence = list_evidence(study_id, self._evidence_page_size, 0) if study_id else []
        self._evidence_rows = evidence
        self._render_evidence_rows()

        proposals = list_proposals_for_study(study_id, 500) if study_id else []
        # ``peptide_type`` is the paper's terminology, not the controlled
        # classification shown in lists and review tables.  Keep the value
        # persisted for the selected observation summary, but do not expose
        # it as a second type field on the paper page.
        visible_proposals = [
            item for item in proposals
            if str(item.get("field_name") or "").strip().lower() != "peptide_type"
        ]
        candidate_observations = list_candidate_observations("", study_id, 500) if study_id else []
        self.proposal_table.setRowCount(len(visible_proposals))
        for index, item in enumerate(visible_proposals):
            values = [
                proposal_field_label(item.get("field_name", "")),
                self._display_summary_value(self._proposal_value(item)),
                item.get("locator", ""),
                proposal_status_label(item.get("status", "")),
                item.get("proposal_id", ""),
            ]
            for column, value in enumerate(values):
                self.proposal_table.setItem(index, column, QTableWidgetItem(str(value)))
        self.proposal_table.resizeColumnsToContents()

        self._proposal_rows = visible_proposals
        if hasattr(self, "proposal_title"):
            self.proposal_title.setText(f"结构化字段候选（{len(visible_proposals)} 条）")
        self._render_extraction_summary(proposals, candidate_observations, last_result)
        if hasattr(self, "proposal_hint"):
            if visible_proposals:
                self.proposal_hint.setText(
                    f"已生成 {len(visible_proposals)} 条字段候选；字段只在论文待确认观察中统一审核。"
                )
            elif self._evidence_total:
                self.proposal_hint.setText(
                    "当前已有原文证据，但尚未生成字段候选。若抽取仍在进行，请等待模型返回；若任务失败，请根据下方错误重试。"
                )
            else:
                self.proposal_hint.setText(
                    "字段只在论文待确认观察中统一审核；此处用于查看字段值、证据定位和不确定性。"
                )
        self.refresh_new_label_proposals(study_id)

    def _render_evidence_rows(self):
        """Render only the loaded page while keeping the total count visible."""
        evidence = list(getattr(self, "_evidence_rows", []))
        self.evidence_table.setRowCount(len(evidence))
        for index, item in enumerate(evidence):
            tags = "、".join(EVIDENCE_TAGS.get(tag, tag) for tag in item.get("evidence_tags", []))
            values = [item.get("locator", ""), evidence_type_label(item.get("evidence_type", "")), tags, str(item.get("quote", ""))[:180], item.get("evidence_id", "")]
            for column, value in enumerate(values):
                self.evidence_table.setItem(index, column, QTableWidgetItem(str(value)))
        self.evidence_table.resizeColumnsToContents()
        self.evidence_table.setColumnWidth(3, 300)
        loaded = len(evidence)
        total = int(getattr(self, "_evidence_total", 0) or 0)
        if total:
            self.evidence_count_label.setText(f"已显示 {loaded} / 共 {total} 条")
        else:
            self.evidence_count_label.setText("暂无证据条目")
        self.load_more_evidence_button.setEnabled(bool(total and loaded < total))
        if total and loaded >= total:
            self.load_more_evidence_button.setText("已全部加载")
        else:
            self.load_more_evidence_button.setText("加载更多证据")

    def load_more_evidence(self):
        study_id = str(getattr(self, "_evidence_study_id", "") or "")
        if not study_id:
            return
        current = len(getattr(self, "_evidence_rows", []))
        if current >= int(getattr(self, "_evidence_total", 0) or 0):
            return
        try:
            page = list_evidence(study_id, self._evidence_page_size, current)
        except Exception as exc:
            QMessageBox.warning(self, "读取证据失败", str(exc))
            return
        if not page:
            self._evidence_total = current
        else:
            self._evidence_rows.extend(page)
            self._evidence_offset = len(self._evidence_rows)
        self._render_evidence_rows()

    @staticmethod
    def _display_summary_value(value, limit=180):
        """Convert a stored candidate value to a short readable Chinese UI value."""
        if value is None or value == "":
            return ""
        if isinstance(value, (dict, list, tuple)):
            text = json.dumps(value, ensure_ascii=False, separators=(", ", ": "))
        else:
            text = str(value)
        text = re.sub(r"\s+", " ", text).strip()
        return text if len(text) <= limit else text[: max(0, limit - 1)] + "…"

    @staticmethod
    def _proposal_value(item):
        raw = item.get("proposed_value") if isinstance(item, dict) else ""
        if not isinstance(raw, str):
            return raw
        try:
            return json.loads(raw)
        except (TypeError, ValueError, json.JSONDecodeError):
            return raw

    def _render_extraction_summary(self, proposals, candidates, result=None):
        """Render the paper-level result before the user opens row details."""
        proposals = [item for item in (proposals or []) if isinstance(item, dict)]
        candidates = [item for item in (candidates or []) if isinstance(item, dict)]
        result = result if isinstance(result, dict) else {}
        rows = []
        if candidates:
            preferred = (
                "peptide", "peptide_sequence", "peptide_variant", "wild_type_peptide",
                "source_gene", "source_protein", "mutation", "mutation_type", "mutation_evidence_scope",
                "tumor_type", "mhc_allele",
                "tcr_alpha_cdr3", "tcr_beta_cdr3", "assay", "binding_outcome_as_reported",
                "immunogenicity_result", "functional_result", "cytotoxicity_result",
                "provisional_class", "classification_parent", "classification_confidence",
                "classification_locator", "classification_quote",
            )
            for candidate in candidates:
                payload = candidate.get("payload") if isinstance(candidate.get("payload"), dict) else {}
                peptide_info = peptide_information(payload, candidate)
                fields = [key for key in preferred if self._display_summary_value(payload.get(key))]
                fields += [
                    str(key) for key, value in payload.items()
                    if key not in fields and key not in {"entity_id", "study_id", "data_profile", "source_type", "source_reference", "pair_key", "peptide_key", "observation_key", "peptide_type"}
                    and self._display_summary_value(value)
                ]
                object_name = (
                    f"{peptide_info['peptide_id']} · {peptide_info['sequence']}"
                    if peptide_info["sequence"] != "未提取"
                    else f"观察对象 {payload.get('entity_id') or candidate.get('candidate_id') or '未命名'}"
                )
                value_parts = []
                for key in fields[:8]:
                    raw_value = payload.get(key)
                    if key in {"provisional_class", "confirmed_class", "classification_parent"}:
                        display_value = peptide_classification_label(raw_value)
                    elif key == "classification_confidence":
                        display_value = confidence_label(raw_value)
                    else:
                        display_value = self._display_summary_value(raw_value, 70)
                    value_parts.append(f"{proposal_field_label(key)}：{display_value}")
                rows.append((
                    object_name,
                    "、".join(proposal_field_label(key) for key in fields) or "暂无字段",
                    "；".join([
                        f"研究用途：{peptide_info['research_use']}",
                        f"来源：{peptide_info['source_article']}",
                        f"证据位置：{peptide_info['evidence_locator']}",
                    ] + value_parts[:4]) or "暂无可显示字段值",
                    proposal_status_label(candidate.get("review_status", "pending")),
                ))
        else:
            grouped = {}
            for item in proposals:
                if str(item.get("field_name") or "").strip().lower() == "peptide_type":
                    continue
                entity_id = str(item.get("entity_id") or "未命名观察")
                grouped.setdefault(entity_id, []).append(item)
            for entity_id, items in grouped.items():
                value_parts = []
                field_names = []
                for item in items:
                    field_name = str(item.get("field_name") or "")
                    field_names.append(proposal_field_label(field_name))
                    value_parts.append(
                        f"{proposal_field_label(field_name)}：{self._display_summary_value(self._proposal_value(item), 70)}"
                    )
                rows.append((
                    entity_id,
                    "、".join(dict.fromkeys(field_names)),
                    "；".join(value_parts),
                    proposal_status_label(items[0].get("status", "candidate")),
                ))

        # Never leave the result table visually empty. A blank table makes the
        # evidence list look like the extracted data even when the model did
        # not return a structured peptide field.
        if not rows:
            paused = str(result.get("status") or "").lower() == "paused" or bool(result.get("auto_paused"))
            failures = result.get("model_chunk_failures") if isinstance(result.get("model_chunk_failures"), list) else []
            conflicts = result.get("conflicts") if isinstance(result.get("conflicts"), list) else []
            if paused:
                reason = str(result.get("pause_reason") or "连续模型请求超时，任务已暂停；可点击继续任务。")
                status = "已暂停"
            elif failures:
                reason = "部分 AI 肽信息组未完成，已保留本地序列和原文证据；可继续任务。"
                status = "需重试"
            elif conflicts:
                first = conflicts[0] if isinstance(conflicts[0], dict) else {}
                reason = str(first.get("message") or first.get("detail") or "模型结果未通过结构化字段校验。")
                status = "需重试"
            elif result:
                reason = (
                    "本地规则未识别到明确的氨基酸序列；请检查论文是否把序列放在图片或不可复制表格中。"
                    if result.get("local_extraction") else
                    "模型请求已返回，但没有生成可审核的肽字段；请查看执行日志并重试。"
                )
                status = "无结构化结果"
            elif int(getattr(self, "_evidence_total", 0) or 0):
                reason = "当前仅保存了原文证据，模型尚未生成字段候选。"
                status = "等待抽取"
            else:
                reason = "选择论文并点击‘抽取候选字段’后，结构化结果会显示在这里。"
                status = "未开始"
            rows.append(("无肽观察", "0 条结构化字段", reason, status))

        self.extraction_summary_table.setRowCount(len(rows))
        for row_index, values in enumerate(rows):
            for column, value in enumerate(values):
                self.extraction_summary_table.setItem(row_index, column, QTableWidgetItem(str(value)))
        self.extraction_summary_table.setColumnWidth(0, 170)
        self.extraction_summary_table.setColumnWidth(1, 260)
        self.extraction_summary_table.setColumnWidth(2, 520)
        self.extraction_summary_table.setColumnWidth(3, 90)
        evidence_total = int(getattr(self, "_evidence_total", 0) or 0)
        if candidates:
            self.extraction_summary_label.setText(
                f"已形成 {len(candidates)} 条肽观察，显示其已提取字段和值；这些内容仍需在‘论文待确认观察’中核对原文后确认。"
            )
        elif proposals:
            self.extraction_summary_label.setText(
                f"已生成 {len(proposals)} 条字段候选，但尚未形成完整肽观察；下表按观察对象合并显示候选字段。"
            )
        elif evidence_total and result:
            if str(result.get("status") or "").lower() == "paused" or result.get("auto_paused"):
                self.extraction_summary_label.setText(
                    f"已保存 {evidence_total} 条原文证据，但本次结构化抽取已暂停；没有形成肽观察。可点击‘继续任务’重试未完成阶段。"
                )
            elif result.get("model_chunk_failures"):
                self.extraction_summary_label.setText(
                    f"已保存 {evidence_total} 条原文证据；部分模型请求失败，尚未形成肽观察。请查看执行日志后重试。"
                )
            else:
                self.extraction_summary_label.setText(
                    f"已保存 {evidence_total} 条原文证据，但模型没有返回结构化字段候选；因此当前没有可审核的肽观察。"
                )
        elif evidence_total:
            self.extraction_summary_label.setText(
                f"当前只有 {evidence_total} 条原文证据，结构化字段候选为 0 条。证据条目是论文片段，不是抽取结果；请在执行日志确认模型是否返回候选，必要时重试。"
            )
        else:
            self.extraction_summary_label.setText(
                "尚未加载本篇论文的抽取结果。选择论文并完成‘抽取候选字段’后，这里会按肽观察显示结构化数据。"
            )

    def extract_done(self, result):
        self.extract_button.setEnabled(True)
        self._set_stop_action_enabled(False)
        result = result if isinstance(result, dict) else {}
        self._last_extraction_result = result
        self._last_extraction_study_id = self.study_id(self.path.text().strip()) if (self.path.text().strip() or self.pmid.text().strip()) else ""
        elapsed = self._format_elapsed(self._extraction_elapsed_seconds)
        run_id = str(result.get("run_id") or self._extraction_run_id or "")
        cancelled = str(result.get("status") or "") == "cancelled" or bool(result.get("cancelled"))
        paused = (str(result.get("status") or "") == "paused" or bool(result.get("auto_paused"))) and not cancelled
        self._stop_extraction_clock(
            "任务已停止，等待继续" if cancelled else
            "自动暂停，等待继续" if paused else
            "抽取完成"
        )
        self.extraction_progress.setRange(0, 1)
        self.extraction_progress.setValue(0 if paused or cancelled else 1)
        self.extraction_progress.setFormat(
            "已停止" if cancelled else "已自动暂停" if paused else "已完成"
        )
        partial = bool(result.get("model_chunk_failures"))
        local_mode = bool(result.get("local_extraction"))
        empty_result = not result.get("proposal_ids") and not result.get("candidate_observation_ids") and not paused and not cancelled and not partial
        pause_reason = str(result.get("pause_reason") or "连续模型请求超时，任务已自动暂停；原文证据和已完成结果已保留。")
        cancel_reason = str(result.get("cancel_reason") or "用户已请求停止；此前完成的证据和阶段结果已保留。")
        if cancelled:
            self.extraction_status.setText("单篇任务已停止，已完成内容已保留")
            self._single_resume_request = {
                **(getattr(self, "_single_resume_request", None) or {}),
                "run_id": run_id,
            }
            self.resume_batch_button.setEnabled(bool(run_id))
            self._set_extraction_phase("任务已停止，可继续", run_id)
        elif paused:
            self.extraction_status.setText("服务商限制或连续超时，已自动暂停，可继续任务")
            self._single_resume_request = {
                **(getattr(self, "_single_resume_request", None) or {}),
                "run_id": run_id,
            }
            self.resume_batch_button.setEnabled(bool(run_id))
            self._set_extraction_phase("连续超时，已自动暂停", run_id)
        else:
            self.resume_batch_button.setEnabled(False)
            self._single_resume_request = None
            self.extraction_status.setText(
                "本地规则完成，但没有识别到肽序列" if local_mode and empty_result else
                "抽取完成，但没有结构化字段" if empty_result else
                "单篇抽取部分完成，需审核" if partial else "单篇抽取完成"
            )
            self._set_extraction_phase(
                "完成但无结构化结果" if empty_result else
                "抽取部分完成，需审核" if partial else "抽取完成", run_id
            )
        self._append_extraction_log(
            f"单篇抽取{('已停止' if cancelled else '自动暂停' if paused else '部分完成' if partial else '完成')}（总用时 {elapsed}）：字段提案 {len(result.get('proposal_ids', []))} 条，"
            f"候选观察 {len(result.get('candidate_observation_ids', []))} 条。"
        )
        if cancelled:
            self._append_extraction_log(
                f"{cancel_reason} 点击“继续任务”只重试未完成的肽信息组。"
            )
        elif paused:
            self._append_extraction_log(
                f"{pause_reason} 点击“继续任务”只重试未完成的肽信息组。"
            )
        self.refresh_lists()
        self.refresh_new_label_proposals()
        candidate_ids = result.get("candidate_observation_ids", [])
        chunk_summary = ""
        if result.get("model_chunked"):
            chunk_summary = (
                f"模型已分组分析 {result.get('model_chunk_count', 0)} 个肽信息组，"
                f"失败组 {len(result.get('model_chunk_failures', []) or [])} 个。\n"
            )
        result_state = (
            "任务已停止；已完成内容已保留。" if cancelled else
            "任务已自动暂停。" if paused else
            "本地规则未识别到明确肽序列。" if local_mode and empty_result else
            "模型已返回，但没有结构化字段候选。" if empty_result else
            "已完成候选字段抽取。"
        )
        conflict_text = ""
        conflicts = result.get("conflicts") if isinstance(result.get("conflicts"), list) else []
        if conflicts:
            conflict_text = "\n结果校验提示：\n" + "\n".join(
                str(item.get("message") or item.get("detail") or item)[:600]
                for item in conflicts[:3]
                if isinstance(item, dict)
            ) + "\n"
        self.detail.setPlainText(
            f"{result_state}\n运行 ID：{result.get('run_id', '')}\n原文证据：{self._evidence_total} 条\n"
            f"字段候选：{len(result.get('proposal_ids', []))} 条\n候选肽观察：{len(candidate_ids)} 条\n\n"
            + chunk_summary
            + f"已形成论文待确认观察：{len(candidate_ids)} 条。\n"
            + f"发现新标签候选：{len(result.get('new_label_proposal_ids', []))} 条；请在‘论文发现的新标签候选’区域判断是否与旧标签重合。\n"
            + conflict_text
            + (f"{cancel_reason} 点击‘继续任务’可恢复已保存证据。\n" if cancelled else
               f"{pause_reason} 点击‘继续任务’可恢复已保存证据。\n" if paused else "")
            + ("本次仅使用本地规则，未调用模型；" if local_mode else
               "本次先用本地规则定位序列，再由 AI 根据附近原文补充字段；" if result.get("hybrid_extraction") else "")
            + "请在‘发布与审计 → 论文待确认观察’中核对字段证据并统一确认后发布。"
        )
        self._expand_paper_details()
        publication_page = getattr(self.window, "publication_page", None)
        if publication_page is not None:
            publication_page.refresh()

    def select_evidence(self, row, _column):
        if row >= len(getattr(self, "_evidence_rows", [])):
            return
        self.selected_evidence = self._evidence_rows[row]
        item = self.selected_evidence
        self.detail.setPlainText(
            f"定位：{item.get('locator', '')}\n"
            f"证据类型：{evidence_type_label(item.get('evidence_type', ''))}\n"
            f"证据标签：{'、'.join(EVIDENCE_TAGS.get(tag, tag) for tag in item.get('evidence_tags', []))}\n"
            f"来源：{item.get('source_path') or item.get('source_url', '')}\n"
            f"证据编号：{item.get('evidence_id', '')}\n\n"
            f"{item.get('quote', '')}"
        )
        self._expand_paper_details()

    def selected_evidence_tags(self):
        return [tag for tag, check in self.evidence_tag_checks.items() if check.isChecked()]

    def select_proposal(self, row, _column):
        if row >= len(getattr(self, "_proposal_rows", [])):
            return
        self.selected_proposal = self._proposal_rows[row]
        item = self.selected_proposal
        self.detail.setPlainText(
            f"字段：{proposal_field_label(item.get('field_name', ''))}\n"
            f"候选值：{self._display_summary_value(self._proposal_value(item))}\n"
            f"原值：{self._display_summary_value(self._proposal_value({**item, 'proposed_value': item.get('original_value', '')}))}\n"
            f"状态：{proposal_status_label(item.get('status', ''))}\n"
            f"证据编号：{item.get('evidence_ids', '')}\n\n"
            f"理由：{item.get('rationale', '')}\n"
            f"不确定性：{item.get('uncertainty', '')}\n"
            "字段不会单独确认或发布；请回到论文待确认观察统一审核。"
        )
        self._expand_paper_details()


class ScorePage(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window = window
        self.rows = []
        self.selected = None
        layout = QVBoxLayout(self)
        title = QLabel("真实性评分")
        title.setObjectName("pageTitle")
        layout.addWidget(title)
        subtitle = QLabel("真实性评分与结合强弱、功能强弱和治疗价值分开。当前修改先保存为候选评分。")
        subtitle.setObjectName("muted")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)
        row = QHBoxLayout()
        self.query = QLineEdit()
        self.query.setPlaceholderText("输入 source_record_id、TCR、肽或 MHC")
        row.addWidget(self.query, 1)
        row.addWidget(button("定位记录", self.search))
        layout.addLayout(row)

        splitter = QSplitter()
        splitter.setChildrenCollapsible(False)
        self.records = QListWidget()
        self.records.itemClicked.connect(self.select_record)
        splitter.addWidget(self.records)

        editor = QWidget()
        editor_layout = QVBoxLayout(editor)
        self.selected_label = QLabel("尚未选择记录")
        self.selected_label.setObjectName("sectionTitle")
        editor_layout.addWidget(self.selected_label)
        self.summary = QLabel("总分：6 / 18 · 待审核")
        self.summary.setObjectName("scoreSummary")
        editor_layout.addWidget(self.summary)
        self.form = QFormLayout()
        self.spins = {}
        self.score_labels = {
            "source_traceability": "来源可追溯性",
            "identity_completeness": "身份完整性",
            "association_certainty": "三者关联确定性",
            "result_fidelity": "结果忠实性",
            "method_metadata_completeness": "实验方法完整性",
            "independent_verification": "独立验证程度",
        }
        for field in SCORE_FIELDS:
            spin = QSpinBox()
            spin.setRange(0, 3)
            spin.setValue(1)
            spin.valueChanged.connect(self.update_summary)
            self.spins[field] = spin
            self.form.addRow(self.score_labels.get(field, field), spin)
        editor_layout.addLayout(self.form)
        self.notes = QPlainTextEdit()
        self.notes.setPlaceholderText("评分理由和证据说明")
        self.notes.setMaximumHeight(100)
        editor_layout.addWidget(self.notes)
        self.score_evidence_ids = QLineEdit()
        self.score_evidence_ids.setPlaceholderText("证据 ID（可填多个，用逗号或空格分隔；正式发布必须填写）")
        editor_layout.addWidget(self.score_evidence_ids)
        actions = QHBoxLayout()
        actions.addWidget(button("保存候选评分", self.save))
        self.agent_button = button("让 Agent 提出评分", self.agent_score)
        actions.addWidget(self.agent_button)
        editor_layout.addLayout(actions)
        self.agent_output = QPlainTextEdit()
        self.agent_output.setReadOnly(True)
        self.agent_output.setMaximumHeight(130)
        self.agent_output.setPlaceholderText("Agent 的建议理由和证据要求")
        editor_layout.addWidget(self.agent_output)
        splitter.addWidget(editor)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 2)
        layout.addWidget(splitter, 1)

    def search(self):
        query = self.query.text().strip()
        if not query:
            return
        self.worker = Worker(search_all_records, query, "", 100)
        self.worker.completed.connect(self.populate)
        self.worker.start()

    def populate(self, rows):
        self.rows = rows
        self.records.clear()
        for row in rows:
            self.records.addItem(f"{row.get('source_database')} | {row.get('source_record_id')} | {row.get('peptide')} | {row.get('mhc_allele')}")

    def select_record(self, item):
        index = self.records.row(item)
        self.selected = self.rows[index]
        self.selected_label.setText(
            f"{self.selected.get('source_database', '')} / {self.selected.get('source_record_id', '')}"
        )
        for field, spin in self.spins.items():
            spin.setValue(int(self.selected.get(field) or 1))
        self.update_summary()

    def update_summary(self):
        total = sum(spin.value() for spin in self.spins.values())
        self.summary.setText(f"总分：{total} / 18 · 候选评分")

    def save(self):
        if not self.selected:
            QMessageBox.warning(self, "未选择记录", "请先定位并选择一条记录。")
            return
        from agent_backend import create_run
        run_id = create_run("manual_score", "candidate", "gui", "", self.selected.get("source_record_id", ""))
        scores = {field: spin.value() for field, spin in self.spins.items()}
        entity_id = f"{self.selected.get('source_database')}:{self.selected.get('source_record_id')}"
        evidence_ids = [item for item in self.score_evidence_ids.text().replace(",", " ").split() if item]
        save_score_proposal(entity_id, run_id, scores, self.notes.toPlainText(), "candidate", "gui_user", "candidate", evidence_ids)
        QMessageBox.information(self, "已保存", f"候选评分已保存。\n运行 ID：{run_id}")

    def agent_score(self):
        if not self.selected:
            QMessageBox.warning(self, "未选择记录", "请先定位并选择一条记录。")
            return
        agent_page = getattr(self.window, "agent_page", None)
        if agent_page is not None:
            agent_page.apply_credentials()
        if not os.getenv("OPENAI_API_KEY"):
            self.agent_output.setPlainText("未检测到 OPENAI_API_KEY，无法请求 Agent 评分建议。")
            return
        model = agent_page.model.currentText().strip() if agent_page else os.getenv("OPENAI_MODEL", "gpt-5-mini")
        base_url = agent_page.base_url.text().strip() if agent_page else os.getenv("OPENAI_BASE_URL", "")
        provider = agent_page.provider_key() if agent_page else "openai"
        protocol = agent_page.protocol.currentData() if agent_page else "auto"
        reasoning_effort = agent_page.reasoning_effort.currentData() if agent_page else "auto"
        self.agent_button.setEnabled(False)
        self.agent_output.setPlainText("正在根据来源记录和证据生成评分建议...")
        self.worker = Worker(
            run_agent,
            "propose_score_components",
            {"scope": self.selected.get("source_record_id", ""), "records": [self.selected]},
            "candidate",
            provider,
            model,
            None,
            base_url or None,
            protocol or "auto",
            reasoning_effort or "auto",
            _control_callbacks=True,
        )
        self.worker.completed.connect(self.agent_score_done)
        self.worker.failed.connect(self.agent_score_failed)
        self.window.set_operation_stop_enabled(True)
        self.worker.start()

    def agent_score_done(self, result):
        self.agent_button.setEnabled(True)
        self.window.set_operation_stop_enabled(False)
        self.agent_output.setPlainText(json.dumps(result, ensure_ascii=False, indent=2))

    def agent_score_failed(self, error):
        self.agent_button.setEnabled(True)
        self.window.set_operation_stop_enabled(False)
        self.agent_output.setPlainText(f"Agent 评分建议失败：\n{error}")


class ReviewQueuePage(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window = window
        self.rows = []
        self.selected_group = ""
        self.queue = QComboBox()
        self.queue.addItems(["结果冲突", "跨来源重叠"])
        self.queue.currentTextChanged.connect(self.queue_changed)
        self.status_values = []

        layout = QVBoxLayout(self)
        title = QLabel("冲突与重叠审核")
        title.setObjectName("pageTitle")
        layout.addWidget(title)
        subtitle = QLabel("批量处理结果方向冲突和跨来源重叠组，保留人工判断、备注和更新时间。")
        subtitle.setObjectName("muted")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        filters = QHBoxLayout()
        filters.addWidget(QLabel("队列"))
        filters.addWidget(self.queue)
        filters.addWidget(QLabel("状态"))
        self.status_filter = QComboBox()
        self.status_filter.currentTextChanged.connect(self.filter_queue)
        filters.addWidget(self.status_filter)
        self.query = QLineEdit()
        self.query.setPlaceholderText("搜索 group_id、pair_key、来源、结果或引用")
        filters.addWidget(self.query, 1)
        filters.addWidget(button("刷新队列", self.refresh))
        layout.addLayout(filters)
        self.count_label = QLabel("未载入队列")
        self.count_label.setObjectName("muted")
        layout.addWidget(self.count_label)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["Group ID", "Pair key", "记录数", "来源", "结果", "当前状态"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.cellClicked.connect(self.select_row)
        layout.addWidget(self.table, 2)

        bottom = QSplitter()
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setPlaceholderText("选择队列项目查看来源记录、行号和处理建议")
        bottom.addWidget(self.detail)

        editor = QWidget()
        editor_layout = QVBoxLayout(editor)
        self.review_status = QComboBox()
        self.reviewer = QLineEdit()
        self.notes = QPlainTextEdit()
        self.notes.setPlaceholderText("冲突解释、来源核对结果或后续工作")
        self.notes.setMaximumHeight(130)
        form = QFormLayout()
        form.addRow("审核状态", self.review_status)
        form.addRow("审核人", self.reviewer)
        form.addRow("审核备注", self.notes)
        editor_layout.addLayout(form)
        editor_layout.addWidget(button("保存当前组", self.save_current))
        editor_layout.addWidget(button("批量应用当前状态", self.save_batch))
        editor_layout.addStretch()
        bottom.addWidget(editor)
        bottom.setStretchFactor(0, 3)
        bottom.setStretchFactor(1, 1)
        layout.addWidget(bottom, 1)
        self.queue_changed(self.queue.currentText())

    def queue_changed(self, label):
        if label == "结果冲突":
            self.status_values = ["未审核", "已核对来源", "标签差异已解释", "真实方向冲突保留", "需要补充原文"]
        else:
            self.status_values = ["未审核", "保留为独立观察", "确认同一来源记录", "确认不同实验", "需要补充来源"]
        self.review_status.clear()
        self.review_status.addItems(self.status_values)
        self.status_filter.blockSignals(True)
        self.status_filter.clear()
        self.status_filter.addItem("全部")
        self.status_filter.addItems(self.status_values)
        self.status_filter.blockSignals(False)
        self.refresh()

    def action_type(self):
        return "conflict" if self.queue.currentText() == "结果冲突" else "overlap"

    def register_path(self):
        return CONFLICT_REGISTER if self.action_type() == "conflict" else OVERLAP_REGISTER

    def refresh(self):
        path = self.register_path()
        if not path.exists():
            self.detail.setPlainText(f"找不到审核文件：{path}")
            return
        self.window.statusBar().showMessage("正在读取审核队列...")
        self.worker = Worker(read_review_register, path, self.query.text().strip(), 500)
        self.worker.completed.connect(self.populate)
        self.worker.failed.connect(lambda error: QMessageBox.critical(self, "读取队列失败", error))
        self.worker.start()

    def review_for(self, group_id):
        return getattr(self, "review_map", {}).get(group_id, {
            "status": "未审核", "reviewer": "", "notes": "", "updated_at": "",
        })

    def filter_queue(self, _label):
        if hasattr(self, "_loaded_rows"):
            self.populate(self._loaded_rows)

    def populate(self, rows):
        self._loaded_rows = rows
        group_ids = [row.get("group_id", "") for row in rows if row.get("group_id", "")]
        self.review_map = list_review_statuses(self.action_type(), group_ids)
        selected_status = self.status_filter.currentText() or "全部"
        self.rows = [row for row in rows if selected_status == "全部" or self.review_for(row.get("group_id", "")).get("status", "未审核") == selected_status]
        self.table.setRowCount(len(self.rows))
        for index, row in enumerate(self.rows):
            group_id = row.get("group_id", "")
            review = self.review_for(group_id)
            values = [
                group_id,
                row.get("pair_key", ""),
                row.get("record_count", ""),
                row.get("source_databases", ""),
                row.get("outcomes", ""),
                review.get("status", "未审核"),
            ]
            for column, value in enumerate(values):
                self.table.setItem(index, column, QTableWidgetItem(str(value)))
        self.table.resizeColumnsToContents()
        self.count_label.setText(f"显示 {len(self.rows)} / {len(rows)} 个项目 · 状态读取已批量完成")
        self.window.statusBar().showMessage(f"已载入 {len(self.rows)} 个审核项目")

    def select_row(self, row, _column):
        if row >= len(self.rows):
            return
        item = self.rows[row]
        self.selected_group = item.get("group_id", "")
        review = self.review_for(self.selected_group)
        if review.get("status") in self.status_values:
            self.review_status.setCurrentText(review.get("status"))
        self.reviewer.setText(review.get("reviewer", ""))
        self.notes.setPlainText(review.get("notes", ""))
        lines = [
            f"Group ID：{self.selected_group}",
            f"Pair key：{item.get('pair_key', '')}",
            f"记录数：{item.get('record_count', '')}",
            f"来源：{item.get('source_databases', '')}",
            f"来源视图：{item.get('source_views', '')}",
            f"结果：{item.get('outcomes', '')}",
            f"来源引用：{item.get('source_references', '')}",
            f"来源行号：{item.get('source_rows', '')}",
            f"记录 ID：{item.get('record_ids', '')}",
            f"处理建议：{item.get('handling', '')}",
        ]
        self.detail.setPlainText("\n".join(lines))

    def save_current(self):
        if not self.selected_group:
            QMessageBox.warning(self, "未选择项目", "请先选择一个审核组。")
            return
        save_review(
            self.action_type(),
            self.selected_group,
            self.review_status.currentText(),
            self.reviewer.text().strip() or "gui_user",
            self.notes.toPlainText().strip(),
        )
        self.refresh()
        self.window.statusBar().showMessage("当前审核组已保存")

    def save_batch(self):
        selected_indexes = self.table.selectionModel().selectedRows()
        if not selected_indexes:
            QMessageBox.warning(self, "未选择项目", "请在列表中选择一个或多个审核组。")
            return
        reviewer = self.reviewer.text().strip() or "gui_user"
        notes = self.notes.toPlainText().strip()
        for index in selected_indexes:
            row = index.row()
            if row < len(self.rows):
                save_review(
                    self.action_type(),
                    self.rows[row].get("group_id", ""),
                    self.review_status.currentText(),
                    reviewer,
                    notes,
                )
        self.refresh()
        self.window.statusBar().showMessage(f"已批量保存 {len(selected_indexes)} 个审核组")


class PublicationPage(QWidget):
    """Publish reviewed candidates and inspect the audit trail from the GUI."""

    def __init__(self, window):
        super().__init__()
        self.window = window
        # Field proposals are shown inside the selected paper observation.
        # They remain persisted separately for evidence/audit, but are not a
        # second review queue for users.
        self.proposals = []
        self.candidate_observations = []
        self.scores = []
        self.audit = []
        self.selected_candidate_observation = None
        self.selected_score = None
        self.selected_audit = None
        self.selected_label_assignment = None
        self.publish_all_worker = None
        self.publish_all_in_progress = False
        self.classifier_worker = None
        layout = QVBoxLayout(self)
        title = QLabel("发布与审计")
        title.setObjectName("pageTitle")
        layout.addWidget(title)
        subtitle = QLabel("候选结果先审核，再由人工明确发布。所有正式修改都保留旧值、新值、证据和运行 ID。")
        subtitle.setObjectName("muted")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        bulk_actions = QVBoxLayout()
        bulk_button_row = QHBoxLayout()
        self.approve_all_button = button("全部确认（不发布）", self.approve_all_pending)
        self.approve_all_button.setToolTip("确认当前所有待确认论文观察（含字段证据）和评分；不会自动写入正式库。")
        bulk_button_row.addWidget(self.approve_all_button)
        self.publish_all_button = button("全部发布（已确认项）", self.publish_all_approved)
        self.publish_all_button.setToolTip("发布所有已经人工确认且证据完整的论文观察和评分；观察中的字段会一起发布。")
        bulk_button_row.addWidget(self.publish_all_button)
        bulk_button_row.addStretch(1)
        bulk_actions.addLayout(bulk_button_row)
        bulk_meta_row = QHBoxLayout()
        bulk_hint = QLabel("论文观察和其中的字段证据作为一个审核单元；批量发布仅处理已确认项。")
        bulk_hint.setObjectName("muted")
        bulk_hint.setWordWrap(True)
        bulk_meta_row.addWidget(bulk_hint, 1)
        self.bulk_count_label = QLabel("待确认 0 条；可发布 0 条")
        self.bulk_count_label.setObjectName("muted")
        bulk_meta_row.addWidget(self.bulk_count_label)
        bulk_actions.addLayout(bulk_meta_row)
        layout.addLayout(bulk_actions)

        tabs = QTabWidget()

        candidate_page = QWidget()
        candidate_layout = QVBoxLayout(candidate_page)
        candidate_hint = QLabel("论文抽取形成整条观察，并在详情中显示字段建议、证据定位和不确定性。确认观察时会同时确认其中字段，确认后才可发布。")
        candidate_hint.setObjectName("muted")
        candidate_hint.setWordWrap(True)
        candidate_layout.addWidget(candidate_hint)
        classifier_box = QGroupBox(translated_text("肽来源机器学习分类器", self.window.language))
        classifier_row = QHBoxLayout(classifier_box)
        self.classifier_status_label = QLabel("正在读取 Agent 阶段信息和分类标签…")
        self.classifier_status_label.setWordWrap(True)
        self.classifier_status_label.setObjectName("muted")
        classifier_row.addWidget(self.classifier_status_label, 1)
        self.train_classifier_button = button(
            translated_text("训练/更新分类器", self.window.language), self.train_classifier,
        )
        self.train_classifier_button.setEnabled(False)
        classifier_row.addWidget(self.train_classifier_button)
        candidate_layout.addWidget(classifier_box)
        classifier_policy = QLabel(translated_text(
            "训练使用 Agent 阅读阶段生成的信息和证据支持的弱标签；无标签记录参与自训练。指标表示对已有标签的一致性，不代表独立生物学准确率。模型建议不会改写主分类，也不会自动发布。",
            self.window.language,
        ))
        classifier_policy.setObjectName("muted")
        classifier_policy.setWordWrap(True)
        candidate_layout.addWidget(classifier_policy)
        candidate_filter_row = QHBoxLayout()
        candidate_filter_row.addWidget(QLabel("观察状态"))
        self.candidate_status_filter = QComboBox()
        self.candidate_status_filter.addItem("待审核和待发布", "actionable")
        self.candidate_status_filter.addItem("已发布", "published")
        self.candidate_status_filter.addItem("全部状态", "all")
        self.candidate_status_filter.currentIndexChanged.connect(self.refresh)
        candidate_filter_row.addWidget(self.candidate_status_filter)
        candidate_filter_row.addWidget(QLabel("已发布观察不会参与批量确认或批量发布。"))
        candidate_filter_row.addStretch()
        candidate_layout.addLayout(candidate_filter_row)
        self.candidate_table = QTableWidget(0, 11)
        self.candidate_table.setHorizontalHeaderLabels(["肽 ID", "肽序列", "分类类型", translated_text("分类器建议", self.window.language), "研究用途", "信息完整度", "抽取状态", "来源状态", "来源文章（PMID/标题/期刊）", "证据位置", "审核状态"])
        self.candidate_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.candidate_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.candidate_table.cellClicked.connect(self.select_candidate_observation)
        candidate_layout.addWidget(self.candidate_table)
        self.observation_summary_box = QGroupBox("选中肽观察摘要")
        summary_layout = QGridLayout(self.observation_summary_box)
        summary_layout.setHorizontalSpacing(12)
        summary_layout.setVerticalSpacing(5)
        self.observation_summary_labels = {}
        for row, (key, label) in enumerate((
            ("peptide_id", "肽 ID"),
            ("peptide", "肽序列"),
            ("peptide_type", "肽类型"),
            ("provisional_class", "候选主分类"),
            ("origin_classifier", translated_text("机器学习分类建议", self.window.language)),
            ("confirmed_class", "正式主分类"),
            ("classification_parent", "分类父类"),
            ("extraction_status", "抽取状态"),
            ("classification_status", "来源分类状态"),
            ("classification_basis", "分类依据"),
            ("classification_confidence", "分类置信度"),
            ("classification_locator", "分类证据定位"),
            ("classification_quote", "分类原文摘录"),
            ("classification_rationale", "分类判定理由"),
            ("classification_evidence_ids", "分类证据 ID"),
            ("mutation_evidence_scope", "突变对应作用域"),
            ("mutation_locator", "突变证据定位"),
            ("mutation_quote", "突变原文摘录"),
            ("research_use", "研究用途"),
            ("completeness", "信息完整度"),
            ("confidence", "信息置信度"),
            ("source", "来源论文"),
            ("evidence_locator", "证据位置"),
            ("tumor_type", "肿瘤类型"),
            ("source_gene", "来源基因"),
            ("mhc_allele", "MHC/HLA"),
            ("tcr_alpha_cdr3", "TCR α CDR3"),
            ("tcr_beta_cdr3", "TCR β CDR3"),
            ("assay", "实验/检测"),
            ("status", "审核状态"),
            ("evidence", "证据概况"),
        )):
            label_widget = QLabel(label)
            label_widget.setObjectName("muted")
            value_widget = QLabel("选择上方一条观察后显示")
            value_widget.setWordWrap(True)
            value_widget.setTextInteractionFlags(Qt.TextSelectableByMouse)
            value_widget.setToolTip("")
            self.observation_summary_labels[key] = value_widget
            column = (row % 2) * 2
            grid_row = row // 2
            summary_layout.addWidget(label_widget, grid_row, column)
            summary_layout.addWidget(value_widget, grid_row, column + 1)
        summary_layout.setColumnStretch(1, 1)
        summary_layout.setColumnStretch(3, 1)
        candidate_layout.addWidget(self.observation_summary_box)
        self.candidate_fields_table = QTableWidget(0, 5)
        self.candidate_fields_table.setHorizontalHeaderLabels(["字段", "候选值", "证据定位", "不确定性", "状态"])
        self.candidate_fields_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.candidate_fields_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.candidate_fields_table.setMaximumHeight(185)
        candidate_layout.addWidget(QLabel("字段证据明细（随论文观察审核）"))
        candidate_layout.addWidget(self.candidate_fields_table)
        candidate_layout.addWidget(QLabel("肽观察标签（AI 建议与原文支持强度分开保存）"))
        self.candidate_labels_table = QTableWidget(0, 6)
        self.candidate_labels_table.setHorizontalHeaderLabels(["标签", "AI 置信度", "证据支持", "定位", "审核状态", "证据 ID"])
        self.candidate_labels_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.candidate_labels_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.candidate_labels_table.setMaximumHeight(170)
        self.candidate_labels_table.cellClicked.connect(self.select_candidate_label)
        candidate_layout.addWidget(self.candidate_labels_table)
        candidate_actions = QHBoxLayout()
        self.approve_candidate_observation_button = button("确认选中观察", self.approve_candidate_observation)
        candidate_actions.addWidget(self.approve_candidate_observation_button)
        self.edit_classification_button = button("修改主分类", self.edit_selected_classification)
        self.edit_classification_button.setEnabled(False)
        candidate_actions.addWidget(self.edit_classification_button)
        self.publish_candidate_observation_button = button("发布选中观察", self.publish_selected_candidate_observation)
        self.publish_candidate_observation_button.setEnabled(False)
        candidate_actions.addWidget(self.publish_candidate_observation_button)
        self.confirm_label_button = button("确认标签", self.confirm_selected_label)
        self.confirm_label_button.setEnabled(False)
        candidate_actions.addWidget(self.confirm_label_button)
        self.edit_label_button = button("修改标签强度", self.edit_selected_label_strength)
        self.edit_label_button.setEnabled(False)
        candidate_actions.addWidget(self.edit_label_button)
        self.remove_label_button = button("移除当前标签", self.remove_selected_label)
        self.remove_label_button.setEnabled(False)
        candidate_actions.addWidget(self.remove_label_button)
        self.add_label_button = button("添加标签", self.add_manual_label)
        self.add_label_button.setEnabled(False)
        candidate_actions.addWidget(self.add_label_button)
        self.mark_conflict_button = button("标记冲突", self.mark_label_conflict)
        self.mark_conflict_button.setEnabled(False)
        candidate_actions.addWidget(self.mark_conflict_button)
        self.mark_evidence_pending_button = button("待补证据", self.mark_evidence_pending)
        self.mark_evidence_pending_button.setEnabled(False)
        candidate_actions.addWidget(self.mark_evidence_pending_button)
        candidate_actions.addStretch()
        candidate_layout.addLayout(candidate_actions)
        tabs.addTab(candidate_page, "论文待确认观察")

        score_page = QWidget()
        score_layout = QVBoxLayout(score_page)
        self.score_table = QTableWidget(0, 5)
        self.score_table.setHorizontalHeaderLabels(["实体", "总分", "证据 ID", "状态", "更新时间"])
        self.score_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.score_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.score_table.cellClicked.connect(self.select_score)
        score_layout.addWidget(self.score_table)
        score_actions = QHBoxLayout()
        self.approve_score_button = button("确认选中评分", self.approve_selected_score)
        self.approve_score_button.setEnabled(False)
        score_actions.addWidget(self.approve_score_button)
        score_actions.addWidget(button("发布选中评分", self.publish_selected_score))
        score_actions.addStretch()
        score_layout.addLayout(score_actions)
        tabs.addTab(score_page, "评分候选")

        audit_page = QWidget()
        audit_layout = QVBoxLayout(audit_page)
        self.audit_table = QTableWidget(0, 6)
        self.audit_table.setHorizontalHeaderLabels(["时间", "类型", "实体", "字段", "操作者", "理由"])
        self.audit_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.audit_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.audit_table.cellClicked.connect(self.select_audit)
        audit_layout.addWidget(self.audit_table)
        audit_actions = QHBoxLayout()
        audit_actions.addWidget(button("回滚选中实体", self.rollback_selected))
        audit_actions.addWidget(button("导出审计报告", self.export_report))
        audit_actions.addWidget(button("导出正式数据库版本", self.export_release))
        audit_actions.addStretch()
        audit_layout.addLayout(audit_actions)
        tabs.addTab(audit_page, "审计记录")
        layout.addWidget(tabs, 1)

        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setMaximumHeight(145)
        self.detail.setPlaceholderText("选择候选、评分或审计记录查看详情")
        layout.addWidget(self.detail)
        self.detail_toggle = button("查看详细数据", self.toggle_detail)
        self.detail_toggle.setObjectName("secondaryButton")
        self.detail_toggle.setCheckable(True)
        self.detail_toggle.setChecked(False)
        self.detail_toggle.setEnabled(False)
        layout.addWidget(self.detail_toggle)
        self.raw_detail = QPlainTextEdit()
        self.raw_detail.setReadOnly(True)
        self.raw_detail.setMaximumHeight(280)
        self.raw_detail.setPlaceholderText("原始 JSON、运行 ID、证据 ID 和定位信息")
        self.raw_detail.setVisible(False)
        layout.addWidget(self.raw_detail)
        self.refresh()

    def _classifier_prediction_label(self, payload):
        prediction = payload.get("origin_classifier") if isinstance(payload, dict) else None
        prediction = prediction if isinstance(prediction, dict) else {}
        language = getattr(self.window, "language", "zh")
        status = str(prediction.get("status") or "not_computed")
        class_key = str(prediction.get("suggested_class") or prediction.get("top_class") or "")
        if status == "suggested" and class_key:
            label = class_key if language == "en" else peptide_classification_label(class_key)
            return f"{label} · {float(prediction.get('probability') or 0):.0%}"
        if status == "abstained":
            top = class_key if language == "en" else peptide_classification_label(class_key)
            score = float(prediction.get("probability") or 0)
            return f"Abstained · top {top} {score:.0%}" if language == "en" else f"弃权 · 最高 {top} {score:.0%}"
        labels = {
            "not_trained": ("分类器未训练", "Not trained"),
            "not_computed": ("未计算", "Not computed"),
            "invalid": ("模型文件无效", "Invalid model"),
            "error": ("预测失败", "Prediction failed"),
        }
        return labels.get(status, (status, status))[1 if language == "en" else 0]

    def refresh_classifier_status(self):
        try:
            state = get_peptide_origin_classifier_status()
        except Exception as exc:
            self.classifier_status_label.setText(f"分类器状态读取失败：{exc}")
            self.train_classifier_button.setEnabled(False)
            return
        readiness = state.get("readiness") or {}
        diagnostics = state.get("diagnostics") or {}
        model = state.get("model") or {}
        counts = readiness.get("class_counts") or {}
        label_sources = readiness.get("label_source_counts") or {}
        language = getattr(self.window, "language", "zh")
        if language == "en":
            summary = "; ".join(
                f"{key}: {counts.get(key, {}).get('examples', 0)} examples / {counts.get(key, {}).get('papers', 0)} papers"
                for key in PEPTIDE_CLASSIFICATION_CLASSES if key != "unclassified"
            )
            message = (
                f"Training labels: {label_sources.get('human_confirmed', 0)} human-confirmed + "
                f"{label_sources.get('agent_weak', 0)} Agent evidence-backed weak labels; "
                f"{readiness.get('unlabeled_examples', 0)} unlabeled records available for self-training. "
                f"Per class: {summary}. Minimum: 10 labeled examples and 5 papers per class."
            )
            if int(diagnostics.get("excluded_missing_agent_context") or 0):
                message += f" Excluded {diagnostics['excluded_missing_agent_context']} records without saved Agent-stage context."
            if model.get("status") == "ready":
                cv = (model.get("report") or {}).get("cross_validation") or {}
                message = f"Model {model.get('model_version')} · paper-grouped label-agreement macro-F1 {float(cv.get('macro_f1') or 0):.3f}. " + message
            elif not readiness.get("ready"):
                message = "Not trained. " + message
        else:
            summary = "；".join(
                f"{peptide_classification_label(key)} {counts.get(key, {}).get('examples', 0)}条/{counts.get(key, {}).get('papers', 0)}篇"
                for key in PEPTIDE_CLASSIFICATION_CLASSES if key != "unclassified"
            )
            message = (
                f"训练标签：人工确认 {label_sources.get('human_confirmed', 0)} 条 + "
                f"Agent 证据弱标签 {label_sources.get('agent_weak', 0)} 条；"
                f"未标注 {readiness.get('unlabeled_examples', 0)} 条可参与自训练。"
                f"各类：{summary}。每类至少需要 10 条带标签记录、5 篇独立论文。"
            )
            if int(diagnostics.get("excluded_missing_agent_context") or 0):
                message += f"另有 {diagnostics['excluded_missing_agent_context']} 条缺少已保存的 Agent 阶段信息，未纳入训练。"
            if model.get("status") == "ready":
                cv = (model.get("report") or {}).get("cross_validation") or {}
                message = f"模型 {model.get('model_version')} · 按论文分组标签一致性 macro-F1 {float(cv.get('macro_f1') or 0):.3f}。" + message
            elif model.get("status") == "invalid":
                message = f"模型文件无效：{model.get('error', '未知错误')}。" + message
            else:
                message = "尚未训练。" + message
        self.classifier_status_label.setText(message)
        self.classifier_status_label.setToolTip("\n".join(readiness.get("reasons") or []))
        worker_running = bool(self.classifier_worker and self.classifier_worker.isRunning())
        self.train_classifier_button.setEnabled(bool(readiness.get("ready")) and not worker_running)

    def train_classifier(self):
        if self.classifier_worker and self.classifier_worker.isRunning():
            return
        self.train_classifier_button.setEnabled(False)
        self.classifier_status_label.setText("正在执行按论文分组验证并训练分类器…")
        self.classifier_worker = Worker(train_peptide_origin_classifier)
        self.classifier_worker.completed.connect(self.classifier_training_completed)
        self.classifier_worker.failed.connect(self.classifier_training_failed)
        self.classifier_worker.finished.connect(self.classifier_worker_finished)
        self.classifier_worker.start()

    def classifier_training_completed(self, result):
        if result.get("status") == "trained":
            counts = result.get("suggestions") or {}
            self.classifier_status_label.setText(
                f"分类器训练完成；生成建议 {counts.get('suggested', 0)} 条，"
                f"弃权 {counts.get('abstained', 0)} 条，跳过 {counts.get('skipped', 0)} 条。"
            )
            QMessageBox.information(self, "分类器训练完成", self.classifier_status_label.text())
        else:
            reasons = result.get("reasons") or (result.get("readiness") or {}).get("reasons") or []
            detail = result.get("message") or "\n".join(reasons) or result.get("status") or "训练未完成"
            QMessageBox.information(self, "分类器暂不可训练", str(detail))
        self.refresh()

    def classifier_training_failed(self, error):
        self.classifier_status_label.setText(f"分类器训练失败：{error}")
        QMessageBox.warning(self, "分类器训练失败", str(error))

    def classifier_worker_finished(self):
        self.classifier_worker = None
        self.refresh_classifier_status()

    def refresh(self):
        all_candidate_observations = list_candidate_observations("", "", 500)
        pending_count = sum(
            1 for row in all_candidate_observations
            if str(row.get("review_status") or "pending") == "pending"
        )
        approved_count = sum(
            1 for row in all_candidate_observations
            if str(row.get("review_status") or "") == "approved"
        )
        published_count = sum(
            1 for row in all_candidate_observations
            if str(row.get("review_status") or "") == "published"
        )
        status_filter = self.candidate_status_filter.currentData()
        if status_filter == "published":
            self.candidate_observations = [
                row for row in all_candidate_observations
                if str(row.get("review_status") or "") == "published"
            ]
        elif status_filter == "all":
            self.candidate_observations = all_candidate_observations
        else:
            self.candidate_observations = [
                row for row in all_candidate_observations
                if str(row.get("review_status") or "pending") in {"pending", "approved"}
            ]
        self.candidate_table.setRowCount(len(self.candidate_observations))
        for i, row in enumerate(self.candidate_observations):
            payload = row.get("payload", {})
            info = peptide_information(payload, row)
            field_summary = "、".join(
                f"{proposal_field_label(key)}={str(value)[:45]}"
                for key, value in payload.items()
                if key not in {"entity_id", "study_id", "source_type", "journal", "source_reference", "pair_key"}
            )
            effective_class = payload.get("confirmed_class") or payload.get("provisional_class")
            values = [info["peptide_id"], info["sequence"], peptide_classification_label(effective_class),
                      self._classifier_prediction_label(payload), info["research_use"], info["completeness"],
                      extraction_status_label(row.get("extraction_status") or payload.get("extraction_status")),
                      classification_status_label(row.get("classification_status") or payload.get("classification_status")),
                      info["source_article"], info["evidence_locator"],
                      proposal_status_label(row.get("review_status", "pending"))]
            for j, value in enumerate(values):
                self.candidate_table.setItem(i, j, QTableWidgetItem(str(value)))
        self.candidate_table.resizeColumnsToContents()
        self.candidate_table.setColumnWidth(8, 460)

        # Field proposals are loaded for the selected parent observation only.
        # Do not expose a second global approval queue.
        self.proposals = []
        self.candidate_field_rows = []
        self.candidate_fields_table.setRowCount(0)
        for value_widget in self.observation_summary_labels.values():
            value_widget.setText("选择上方一条观察后显示")
            value_widget.setToolTip("")

        self.scores = list_score_components(500)
        self.score_table.setRowCount(len(self.scores))
        for i, row in enumerate(self.scores):
            total = sum(int(row.get(field) or 0) for field in SCORE_FIELDS)
            values = [row.get("entity_id", ""), f"{total}/18", row.get("evidence_ids", "[]"), row.get("review_status", ""), row.get("updated_at", "")]
            for j, value in enumerate(values):
                self.score_table.setItem(i, j, QTableWidgetItem(str(value)))
        self.score_table.resizeColumnsToContents()

        self.audit = list_audit_log(500)
        self.audit_table.setRowCount(len(self.audit))
        for i, row in enumerate(self.audit):
            values = [row.get("created_at", ""), row.get("entity_type", ""), row.get("entity_id", ""), row.get("field_name", ""), row.get("actor", ""), row.get("reason", "")]
            for j, value in enumerate(values):
                self.audit_table.setItem(i, j, QTableWidgetItem(str(value)))
        self.audit_table.resizeColumnsToContents()

        pending_review_count = pending_count
        pending_review_count += sum(
            1 for row in self.scores
            if str(row.get("review_status") or "candidate") in {"candidate", "pending"}
        )
        self.pending_review_count = pending_review_count
        self.approve_all_button.setEnabled(not self.publish_all_in_progress)
        approved_publish_count = approved_count
        approved_publish_count += sum(
            1 for row in self.scores
            if str(row.get("review_status") or "") == "approved"
        )
        self.approved_publish_count = approved_publish_count
        self.publish_all_button.setEnabled(not self.publish_all_in_progress)
        self.bulk_count_label.setText(
            f"待确认 {pending_count} 条；可发布 {approved_count} 条；已发布 {published_count} 条"
        )
        self.refresh_classifier_status()

    def approve_all_pending(self):
        """Confirm all pending review items, without publishing them."""
        if not self.approve_all_button.isEnabled():
            return
        if getattr(self, "pending_review_count", 0) <= 0:
            QMessageBox.information(
                self,
                "没有待确认项目",
                "当前没有状态为“待确认”的论文观察或评分。\n"
                "新的论文抽取任务完成后，候选观察会出现在这里。",
            )
            return
        answer = QMessageBox.question(
            self,
            "确认全部待审核内容",
            "将把所有待确认的论文观察（含其中字段证据）和评分候选改为“已确认”。\n"
            "这不会发布到正式数据库，也不会导出正式版本。是否继续？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        try:
            result = approve_all_pending_reviews("gui_user", "发布与审计页面全部确认")
        except Exception as exc:
            QMessageBox.warning(self, "全部确认失败", str(exc))
            return
        self.refresh()
        self.detail.setPlainText(
            "全部确认完成（未发布）\n"
            f"论文观察：{result.get('candidate_observations', 0)} 条（字段同步确认 {result.get('proposals', 0)} 条）\n"
            f"评分候选：{result.get('scores', 0)} 条\n"
            f"合计：{result.get('total', 0)} 条\n\n"
            "所有状态变更已写入审计记录。正式发布仍需使用各页的发布按钮。"
        )
        self.window.statusBar().showMessage(f"已确认 {result.get('total', 0)} 条待审核记录，未发布")

    def publish_all_approved(self):
        """Publish all already-approved candidates after explicit confirmation."""
        if not self.publish_all_button.isEnabled():
            return
        if getattr(self, "approved_publish_count", 0) <= 0:
            QMessageBox.information(
                self,
                "没有可发布项目",
                "当前没有状态为“已确认”的论文观察或评分。\n"
                "请先确认待审核观察，或等待新的抽取任务完成。",
            )
            return
        answer = QMessageBox.question(
            self,
            "确认全部发布",
            "将发布所有已经人工确认（approved）的论文观察和评分候选；论文观察中的字段会一起发布。\n"
            "待确认项目不会发布；发布后会写入正式数据库并保留审计记录。是否继续？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        self.publish_all_in_progress = True
        self.publish_all_button.setEnabled(False)
        self.approve_all_button.setEnabled(False)
        self.detail.setPlainText("正在批量发布已确认项目，请稍候……\n界面仍可响应。")
        self.window.statusBar().showMessage("正在批量发布已确认项目……")
        self.publish_all_worker = Worker(
            publish_all_approved_reviews, "gui_user", "发布与审计页面全部发布"
        )
        self.publish_all_worker.completed.connect(self.publish_all_done)
        self.publish_all_worker.failed.connect(self.publish_all_failed)
        self.publish_all_worker.start()

    def publish_all_done(self, result):
        self.publish_all_in_progress = False
        self.refresh()
        failures = result.get("failures") or []
        summary = (
            "全部发布完成\n"
            f"论文观察：{result.get('candidate_observations', 0)} 条（字段同步发布 {result.get('proposals', 0)} 条）\n"
            f"评分候选：{result.get('scores', 0)} 条\n"
            f"成功：{result.get('total', 0)} 条；失败：{result.get('failed', 0)} 条"
        )
        if failures:
            summary += "\n\n失败项目：\n" + "\n".join(
                f"{item.get('entity_type')} / {item.get('entity_id')}：{item.get('error')}"
                for item in failures[:20]
            )
            if len(failures) > 20:
                summary += f"\n（其余 {len(failures) - 20} 条请查看审计记录或逐条重试。）"
        self.detail.setPlainText(summary)
        self.window.statusBar().showMessage(
            f"已批量发布 {result.get('total', 0)} 条；失败 {result.get('failed', 0)} 条"
        )

    def publish_all_failed(self, error):
        self.publish_all_in_progress = False
        self.refresh()
        self.detail.setPlainText(f"全部发布失败：\n{error}")
        self.window.statusBar().showMessage("全部发布失败")
        QMessageBox.warning(self, "全部发布失败", str(error))

    def select_candidate_observation(self, row, _column):
        if row >= len(self.candidate_observations):
            return
        self.selected_candidate_observation = self.candidate_observations[row]
        item = self.selected_candidate_observation
        payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
        status = str(item.get("review_status") or "pending")
        extraction_status = str(item.get("extraction_status") or payload.get("extraction_status") or "incomplete")
        extraction_complete = extraction_status_label(extraction_status) == "抽取完成"
        self.approve_candidate_observation_button.setEnabled(status == "pending" and extraction_complete)
        self.approve_candidate_observation_button.setToolTip(
            "" if extraction_complete else "抽取未完成，不能确认该观察"
        )
        self.publish_candidate_observation_button.setEnabled(status == "approved")
        self.edit_classification_button.setEnabled(status in {"pending", "approved"})
        # ``peptide_type`` is the paper's own wording and belongs in the
        # observation summary.  The review table is for auditable extracted
        # fields, so show the controlled classification there instead of
        # presenting two competing type labels.  Keep the complete proposal
        # list in memory for evidence counts and raw detail export.
        self.candidate_field_rows = list_candidate_field_proposals(item.get("candidate_id", ""), 500)
        visible_field_rows = [
            field for field in self.candidate_field_rows
            if str(field.get("field_name") or "").strip().lower() != "peptide_type"
        ]
        self.candidate_fields_table.setRowCount(len(visible_field_rows))
        for index, field in enumerate(visible_field_rows):
            value = field.get("proposed_value")
            if isinstance(value, (dict, list)):
                value = json.dumps(value, ensure_ascii=False)
            evidence_ids = field.get("evidence_ids") or []
            if isinstance(evidence_ids, list):
                evidence_ids = ", ".join(str(value) for value in evidence_ids)
            values = [
                proposal_field_label(field.get("field_name", "")),
                value if value not in (None, "") else "未提取",
                field.get("locator", "") or "未定位",
                field.get("uncertainty", "") or "未说明",
                proposal_status_label(field.get("status", "candidate") or "candidate"),
            ]
            for column, value in enumerate(values):
                self.candidate_fields_table.setItem(index, column, QTableWidgetItem(str(value)))
        self.candidate_fields_table.resizeColumnsToContents()
        entity_id = str(payload.get("entity_id") or item.get("candidate_id") or "")
        self.candidate_label_rows = list_label_assignments("peptide_observation", entity_id, current_only=True, limit=200)
        if not self.candidate_label_rows and entity_id != str(item.get("candidate_id") or ""):
            self.candidate_label_rows = list_label_assignments("literature_candidate", str(item.get("candidate_id") or ""), current_only=True, limit=200)
        self.candidate_labels_table.setRowCount(len(self.candidate_label_rows))
        for index, label in enumerate(self.candidate_label_rows):
            evidence_ids = label.get("evidence_ids") or []
            values = [
                label.get("label_name") or label.get("label_key", ""),
                confidence_label(label.get("ai_confidence", "weak")),
                confidence_label(label.get("evidence_strength", "unknown")),
                locator_label(label.get("locator_status", "missing")) + (f" · {label.get('locator')}" if label.get("locator") else ""),
                proposal_status_label(label.get("review_status", "suggested")),
                ", ".join(str(value) for value in evidence_ids),
            ]
            for column, value in enumerate(values):
                self.candidate_labels_table.setItem(index, column, QTableWidgetItem(str(value)))
        self.candidate_labels_table.resizeColumnsToContents()
        self.selected_label_assignment = None
        self.confirm_label_button.setEnabled(False)
        self.edit_label_button.setEnabled(False)
        self.remove_label_button.setEnabled(False)
        self.add_label_button.setEnabled(bool(self.selected_candidate_observation))
        self.mark_conflict_button.setEnabled(bool(self.selected_candidate_observation))
        self.mark_evidence_pending_button.setEnabled(bool(self.selected_candidate_observation))
        status_labels = {"pending": "待确认", "approved": "已确认", "published": "已发布", "rejected": "已拒绝"}
        status_label = status_labels.get(status, status or "待确认")
        evidence_count = len(item.get("evidence_ids") or [])
        evidence_rows = [{"locator": field.get("locator", "")} for field in self.candidate_field_rows]
        peptide_info = peptide_information(payload, item, evidence_rows)
        classifier_prediction = payload.get("origin_classifier") if isinstance(payload.get("origin_classifier"), dict) else {}
        classifier_evidence = classifier_prediction.get("evidence") if isinstance(classifier_prediction.get("evidence"), dict) else {}
        summary_values = {
            **peptide_info,
            "peptide": payload.get("peptide") or payload.get("peptide_sequence") or "未提取",
            "provisional_class": peptide_classification_label(payload.get("provisional_class")),
            "origin_classifier": self._classifier_prediction_label(payload),
            "confirmed_class": peptide_classification_label(payload.get("confirmed_class")) if payload.get("confirmed_class") else "未确认",
            "classification_parent": peptide_classification_label(payload.get("classification_parent")),
            "extraction_status": extraction_status_label(extraction_status),
            "classification_status": classification_status_label(
                item.get("classification_status") or payload.get("classification_status")
            ),
            "classification_basis": payload.get("classification_basis") or "未说明",
            "classification_confidence": confidence_label(payload.get("classification_confidence") or "unknown"),
            "classification_locator": payload.get("classification_locator") or "未定位",
            "classification_quote": payload.get("classification_quote") or "未摘录",
            "classification_rationale": payload.get("classification_rationale") or "未说明",
            "classification_evidence_ids": ", ".join(str(value) for value in (payload.get("classification_evidence_ids") or [])) or "未记录",
            "source": peptide_info.get("source_article") or "未标注",
            "tumor_type": payload.get("tumor_type") or payload.get("cancer_type") or "未提取",
            "source_gene": payload.get("source_gene") or "未提取",
            "mhc_allele": payload.get("mhc_allele") or payload.get("hla_allele") or "未提取",
            "tcr_alpha_cdr3": payload.get("tcr_alpha_cdr3") or "未提取",
            "tcr_beta_cdr3": payload.get("tcr_beta_cdr3") or "未提取",
            "assay": payload.get("assay") or payload.get("assay_method") or "未提取",
            "status": status_label,
            "evidence": f"{evidence_count} 条原文证据 · {len(self.candidate_field_rows)} 个字段 · {len(self.candidate_label_rows)} 个标签",
        }
        for key, value_widget in self.observation_summary_labels.items():
            value = str(summary_values.get(key, "未提取") or "未提取")
            value_widget.setText(value)
            value_widget.setToolTip(value)
        lines = [
            "论文待确认观察",
            f"肽 ID：{summary_values.get('peptide_id', '未生成')}",
            f"肽序列：{summary_values.get('sequence', '未提取')}",
            f"肽类型：{summary_values.get('peptide_type', '未报告')}",
            f"抽取状态：{summary_values.get('extraction_status', '抽取状态未知')}",
            f"候选主分类：{peptide_classification_label(payload.get('provisional_class'))}",
            f"机器学习分类建议：{summary_values.get('origin_classifier', '未计算')}（模型建议，仅供人工审核）",
            f"分类器模型版本：{classifier_prediction.get('model_version') or '无'}",
            f"正式主分类：{peptide_classification_label(payload.get('confirmed_class'))}（{summary_values.get('classification_status', '来源分类状态未知')}）",
            f"分类父类：{summary_values.get('classification_parent', '未分类')}",
            f"分类依据：{summary_values.get('classification_basis', '未说明')}",
            f"分类置信度：{summary_values.get('classification_confidence', '未知')}",
            f"分类证据定位：{summary_values.get('classification_locator', '未定位')}",
            f"分类原文摘录：{summary_values.get('classification_quote', '未摘录')}",
            f"分类判定理由：{summary_values.get('classification_rationale', '未说明')}",
            f"分类证据 ID：{summary_values.get('classification_evidence_ids', '未记录')}",
            f"分类器各类模型分数：{'; '.join(f'{key}={float(value):.3f}' for key, value in (classifier_prediction.get('probabilities') or {}).items()) or '未计算'}",
            f"{translated_text('模型读取过的原文证据（仅供人工复核）', getattr(self.window, 'language', 'zh'))}："
            f"ID {', '.join(classifier_evidence.get('evidence_ids') or []) or '无'}；"
            f"定位 {'；'.join(classifier_evidence.get('locations') or []) or '无'}",
            *[f"模型输入摘录：{quote}" for quote in (classifier_evidence.get('quotes') or [])[:3]],
            f"研究用途：{summary_values.get('research_use', '未报告')}",
            f"信息完整度：{summary_values.get('completeness', '未评估')}",
            f"信息置信度：{summary_values.get('confidence', '未评估')}",
            f"来源论文：{summary_values.get('source', '未标注')}",
            f"证据位置：{summary_values.get('evidence_locator', '未定位')}",
            f"期刊：{item.get('journal') or payload.get('journal') or '未标注'}",
            f"审核状态：{status_label}",
            "",
            f"TCR α CDR3：{payload.get('tcr_alpha_cdr3') or '未提取'}",
            f"TCR β CDR3：{payload.get('tcr_beta_cdr3') or '未提取'}",
            f"肽段：{payload.get('peptide') or '未提取'}",
            f"肽变体/野生型：{payload.get('peptide_variant') or '未提取'} / {payload.get('wild_type_peptide') or '未提取'}",
            f"来源基因/蛋白：{payload.get('source_gene') or '未提取'} / {payload.get('source_protein') or '未提取'}",
            f"突变/修饰：{payload.get('mutation') or '未提取'} / {payload.get('post_translational_modification') or '未提取'}",
            f"MHC/HLA：{payload.get('mhc_allele') or '未提取'}",
            f"呈递证据：{payload.get('presentation_evidence') or '未提取'}",
            f"克隆：{payload.get('clone') or '未提取'}",
            f"结果方向：{payload.get('binding_outcome_as_reported') or '未提取'}",
            f"结合亲和力：{payload.get('binding_affinity') or '未提取'} {payload.get('binding_measurement') or ''}".rstrip(),
            f"免疫原性/功能/细胞毒性：{payload.get('immunogenicity_result') or '未提取'} / {payload.get('functional_result') or '未提取'} / {payload.get('cytotoxicity_result') or '未提取'}",
            f"实验：{payload.get('assay') or '未提取'}",
            f"实验方法：{payload.get('assay_method') or '未提取'}",
            "",
            f"字段证据明细：{len(self.candidate_field_rows)} 条；证据数量：{len(item.get('evidence_ids') or [])} 条",
            f"标签建议：{len(self.candidate_label_rows)} 条；每条标签同时保存 AI 置信度和文献证据支持强度。",
            "下一步：核对字段、原文定位和证据后，确认整条论文观察；字段不再单独审核。",
        ]
        raw = dict(item)
        raw["field_proposals"] = self.candidate_field_rows
        self.set_detail_summary("\n".join(lines), raw)

    def select_candidate_label(self, row, _column):
        if row >= len(getattr(self, "candidate_label_rows", [])):
            return
        self.selected_label_assignment = self.candidate_label_rows[row]
        status = str(self.selected_label_assignment.get("review_status") or "suggested")
        self.confirm_label_button.setEnabled(status == "suggested")
        self.edit_label_button.setEnabled(status not in {"superseded", "rejected"})
        self.remove_label_button.setEnabled(status not in {"superseded"})

    def _selected_label_subject(self):
        item = self.selected_candidate_observation or {}
        payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
        entity_id = str(payload.get("entity_id") or item.get("candidate_id") or "").strip()
        if not entity_id:
            return "", ""
        if payload.get("entity_id"):
            return "peptide_observation", entity_id
        return "literature_candidate", entity_id

    def _save_manual_label(self, label_key: str, reason: str):
        subject_type, subject_id = self._selected_label_subject()
        if not subject_id:
            raise ValueError("当前没有可操作的肽观察")
        return save_label_assignment(
            subject_type, subject_id, label_key,
            source="human", ai_confidence="strong", evidence_strength="unknown",
            locator_status="missing", evidence_ids=[], rationale=reason,
            uncertainty="需要人工补充或核对原文证据", review_status="suggested",
            run_id="", reviewer="",
        )

    def add_manual_label(self):
        if not self.selected_candidate_observation:
            QMessageBox.warning(self, "未选择观察", "请先选择一条论文待确认观察。")
            return
        definitions = list_label_definitions(active_only=True)
        options = [f"{item.get('label_name') or item.get('label_key')}（{item.get('label_key')}）" for item in definitions]
        if not options:
            QMessageBox.information(self, "暂无可用标签", "请先在设置中启用或新增标签。")
            return
        selected, accepted = QInputDialog.getItem(self, "添加标签", "选择标签", options, 0, False)
        if not accepted:
            return
        index = options.index(selected)
        try:
            self._save_manual_label(str(definitions[index].get("label_key") or ""), "人工添加标签，待补充原文证据")
        except Exception as exc:
            QMessageBox.warning(self, "添加标签失败", str(exc))
            return
        self.refresh()

    def mark_label_conflict(self):
        if not self.selected_candidate_observation:
            QMessageBox.warning(self, "未选择观察", "请先选择一条论文待确认观察。")
            return
        try:
            self._save_manual_label("label_conflict", "人工标记：不同来源或证据对标签结论存在冲突")
        except Exception as exc:
            QMessageBox.warning(self, "标记冲突失败", str(exc))
            return
        self.refresh()

    def mark_evidence_pending(self):
        if not self.selected_candidate_observation:
            QMessageBox.warning(self, "未选择观察", "请先选择一条论文待确认观察。")
            return
        try:
            self._save_manual_label("evidence_pending", "人工标记：标签或字段仍需补充原文证据定位")
        except Exception as exc:
            QMessageBox.warning(self, "标记待补证据失败", str(exc))
            return
        self.refresh()

    def confirm_selected_label(self):
        if not self.selected_label_assignment:
            return
        try:
            review_label_assignment(self.selected_label_assignment["assignment_id"], "confirmed", "gui_user", "肽观察标签人工确认")
        except Exception as exc:
            QMessageBox.warning(self, "确认标签失败", str(exc))
            return
        self.refresh()

    def edit_selected_label_strength(self):
        if not self.selected_label_assignment:
            return
        assignment = self.selected_label_assignment
        ai_value, accepted = QInputDialog.getItem(self, "修改 AI 置信度", "选择等级", ["weak", "medium", "strong"], ["weak", "medium", "strong"].index(str(assignment.get("ai_confidence") or "weak")), False)
        if not accepted:
            return
        evidence_value, accepted = QInputDialog.getItem(self, "修改证据支持强度", "选择等级", ["unknown", "weak", "medium", "strong"], ["unknown", "weak", "medium", "strong"].index(str(assignment.get("evidence_strength") or "unknown")), False)
        if not accepted:
            return
        try:
            new_id = save_label_assignment(
                str(assignment.get("subject_type") or "peptide_observation"), str(assignment.get("subject_id") or ""),
                str(assignment.get("label_key") or ""), source="human", ai_confidence=ai_value,
                evidence_strength=evidence_value, locator_status=str(assignment.get("locator_status") or "missing"),
                evidence_ids=assignment.get("evidence_ids") or [], locator=str(assignment.get("locator") or ""),
                quote=str(assignment.get("quote") or ""), rationale="人工修改标签强度", uncertainty=str(assignment.get("uncertainty") or ""),
                review_status="suggested", run_id=str(assignment.get("run_id") or ""), reviewer="gui_user",
            )
            review_label_assignment(new_id, "confirmed", "gui_user", "人工修改标签强度后确认")
        except Exception as exc:
            QMessageBox.warning(self, "修改标签失败", str(exc))
            return
        self.refresh()

    def remove_selected_label(self):
        if not self.selected_label_assignment:
            return
        try:
            supersede_label_assignment(self.selected_label_assignment["assignment_id"], "gui_user", "从当前肽观察移除标签赋值")
        except Exception as exc:
            QMessageBox.warning(self, "移除标签失败", str(exc))
            return
        self.refresh()

    def set_detail_summary(self, summary, raw):
        self.detail.setPlainText(str(summary or ""))
        self.raw_detail.setPlainText(json.dumps(raw, ensure_ascii=False, indent=2, default=str))
        self.detail_toggle.setEnabled(bool(raw))
        self.detail_toggle.setChecked(False)
        self.raw_detail.setVisible(False)
        self.detail_toggle.setText(translated_text("查看详细数据", self.window.language))

    def toggle_detail(self, checked=None):
        visible = bool(self.detail_toggle.isChecked())
        self.raw_detail.setVisible(visible)
        text = "收起详细数据" if visible else "查看详细数据"
        self.detail_toggle.setText(translated_text(text, self.window.language))
        host = getattr(self.window, "route_hosts", {}).get("publication")
        if host is not None:
            host._schedule_sync()

    def approve_candidate_observation(self):
        if not self.selected_candidate_observation:
            QMessageBox.warning(self, "未选择观察", "请先选择一条论文待确认观察。")
            return
        if self.selected_candidate_observation.get("review_status") != "pending":
            QMessageBox.information(self, "无需确认", "只有状态为“待确认”的观察可以确认。已发布观察请在数据检索或审计记录中查看。")
            return
        try:
            review_candidate_observation(
                self.selected_candidate_observation["candidate_id"], "approved", "gui_user", "论文待确认观察人工确认",
            )
        except Exception as exc:
            QMessageBox.warning(self, "确认失败", str(exc))
            return
        self.refresh()
        self.window.statusBar().showMessage("论文观察已确认，仍需发布才进入正式库")

    def edit_selected_classification(self):
        if not self.selected_candidate_observation:
            QMessageBox.warning(self, "未选择观察", "请先选择一条论文待确认观察。")
            return
        payload = self.selected_candidate_observation.get("payload") or {}
        option_keys = list(PEPTIDE_CLASSIFICATION_CLASSES)
        options = [peptide_classification_label(key) for key in option_keys]
        current = str(payload.get("confirmed_class") or payload.get("provisional_class") or "unclassified")
        current_index = option_keys.index(current) if current in option_keys else option_keys.index("unclassified")
        selected, accepted = QInputDialog.getItem(self, "修改主分类", "选择人工确认分类", options, current_index, False)
        if not accepted:
            return
        selected_key = option_keys[options.index(selected)] if selected in options else "unclassified"
        try:
            review_candidate_classification(
                str(self.selected_candidate_observation.get("candidate_id") or ""), selected_key,
                "gui_user", "人工修改并确认肿瘤抗原肽主分类",
            )
        except Exception as exc:
            QMessageBox.warning(self, "修改分类失败", str(exc))
            return
        self.refresh()
        self.window.statusBar().showMessage(f"主分类已确认：{selected_key}")

    def publish_selected_candidate_observation(self):
        if not self.selected_candidate_observation:
            QMessageBox.warning(self, "未选择观察", "请先选择一条论文待确认观察。")
            return
        if self.selected_candidate_observation.get("review_status") != "approved":
            QMessageBox.warning(self, "无法发布", "必须先确认观察，状态为 approved 后才能发布。")
            return
        try:
            observation_id = publish_candidate_observation(
                self.selected_candidate_observation["candidate_id"], "gui_user", "论文待确认观察人工发布",
            )
        except Exception as exc:
            QMessageBox.warning(self, "发布失败", str(exc))
            return
        self.refresh()
        self.window.statusBar().showMessage(f"论文观察已发布：{observation_id}")

    def select_score(self, row, _column):
        if row >= len(self.scores):
            return
        self.selected_score = self.scores[row]
        self.approve_score_button.setEnabled(self.selected_score.get("review_status") not in {"approved", "published"})
        score_total = sum(int(self.selected_score.get(field) or 0) for field in SCORE_FIELDS)
        self.set_detail_summary(
            "真实性评分候选\n"
            f"对象：{self.selected_score.get('entity_id') or '未标注'}\n"
            f"总分：{score_total}/18\n"
            f"状态：{self.selected_score.get('review_status') or '待确认'}\n"
            "下一步：核对六个分项和证据后确认评分。",
            self.selected_score,
        )

    def approve_selected_score(self):
        if not self.selected_score:
            QMessageBox.warning(self, "未选择评分", "请先选择评分记录。")
            return
        try:
            approve_score(self.selected_score["entity_id"], "gui_user", "发布页人工确认评分")
        except Exception as exc:
            QMessageBox.warning(self, "确认评分失败", str(exc))
            return
        self.refresh()
        self.window.statusBar().showMessage("评分已确认，仍需关联证据后发布")

    def select_audit(self, row, _column):
        if row >= len(self.audit):
            return
        self.selected_audit = self.audit[row]
        self.set_detail_summary(
            "审计记录\n"
            f"时间：{self.selected_audit.get('created_at') or '未标注'}\n"
            f"对象：{self.selected_audit.get('entity_id') or '未标注'}\n"
            f"字段：{self.selected_audit.get('field_name') or '未标注'}\n"
            f"操作者：{self.selected_audit.get('actor') or '未标注'}\n"
            f"变更理由：{self.selected_audit.get('reason') or '未标注'}",
            self.selected_audit,
        )

    def publish_selected_score(self):
        if not self.selected_score:
            QMessageBox.warning(self, "未选择评分", "请先选择评分记录。")
            return
        if self.selected_score.get("review_status") != "approved":
            QMessageBox.warning(self, "无法发布评分", "必须先人工确认评分，状态为 approved 后才能发布。")
            return
        row = self.selected_score
        scores = {field: int(row.get(field) or 0) for field in SCORE_FIELDS}
        try:
            evidence_ids = json.loads(row.get("evidence_ids") or "[]")
        except (TypeError, ValueError, json.JSONDecodeError):
            evidence_ids = []
        if not evidence_ids:
            QMessageBox.warning(self, "无法发布评分", "正式真实性评分必须至少关联一个 evidence_id。")
            return
        try:
            publish_score(row["entity_id"], scores, "gui_user", "发布页人工发布评分", evidence_ids, row.get("run_id", ""), "direct_write")
        except Exception as exc:
            QMessageBox.warning(self, "无法发布评分", str(exc))
            return
        self.refresh()
        self.window.statusBar().showMessage("评分已发布并写入审计记录")

    def select_audit_entity(self):
        return self.selected_audit.get("entity_type", ""), self.selected_audit.get("entity_id", "")

    def rollback_selected(self):
        if not self.selected_audit:
            QMessageBox.warning(self, "未选择审计记录", "请先选择一条审计记录。")
            return
        entity_type, entity_id = self.select_audit_entity()
        if entity_type not in {"score", "observation"}:
            QMessageBox.warning(self, "无法回滚", "当前记录类型不支持自动回滚。")
            return
        rollback_change(entity_type, entity_id, "gui_user", "发布页人工回滚")
        self.refresh()
        self.window.statusBar().showMessage("已回滚选中实体的最近修改")

    def export_report(self):
        path = QFileDialog.getExistingDirectory(self, "选择审计报告目录")
        if not path:
            return
        export_audit_report(path)
        self.window.statusBar().showMessage(f"审计报告已导出：{path}")

    def export_release(self):
        path = QFileDialog.getExistingDirectory(self, "选择正式版本导出目录")
        if not path:
            return
        label, accepted = QInputDialog.getText(self, "正式数据库版本", "版本标签（留空自动生成）：")
        if not accepted:
            return
        try:
            result = export_database_release(path, label)
        except Exception as exc:
            QMessageBox.warning(self, "导出正式版本失败", str(exc))
            return
        self.detail.setPlainText(json.dumps(result, ensure_ascii=False, indent=2))
        self.window.statusBar().showMessage(f"正式数据库版本已导出：{result.get('release_dir', '')}")


class TasksPage(QWidget):
    def __init__(self, window=None):
        super().__init__()
        self.window = window
        self.rows = []
        self.selected_task = None
        # Queue workers are keyed by task ID so several approved tasks can run
        # at once while the table switches the detail view between them.
        self.workers: dict[str, Worker] = {}
        self.plan_rows = []
        self.selected_plan = None
        self._stale_recovery_done = False
        self._plan_stale_recovery_done = False
        self._last_progress_event = {}
        layout = QVBoxLayout(self)
        title = QLabel("任务队列")
        title.setObjectName("pageTitle")
        layout.addWidget(title)
        subtitle = QLabel("任务可并行运行。选择任意任务查看详情，暂停按钮只作用于当前选中的任务；阶段、心跳和结果会持续保存。")
        subtitle.setObjectName("muted")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)
        self.live_status = QLabel("正在读取任务状态…")
        self.live_status.setObjectName("taskLiveStatus")
        self.live_status.setWordWrap(True)
        texture = DATA_ROOT / "data" / "ui" / "workbench_texture.png"
        if texture.exists():
            self.live_status.setStyleSheet(
                "QLabel#taskLiveStatus {"
                " background-color: #edf7f0;"
                f" background-image: url({texture.as_posix()});"
                " background-position: center; background-repeat: no-repeat;"
                " border: 1px solid #c9dfd0; border-radius: 7px; padding: 8px 10px;"
                " color: #236b4d; }"
            )
        layout.addWidget(self.live_status)
        self.live_progress = QProgressBar()
        self.live_progress.setTextVisible(True)
        self.live_progress.setMinimumHeight(20)
        layout.addWidget(self.live_progress)
        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels(["任务 ID", "类型", "模式", "状态", "进度", "运行 ID", "更新时间", "错误"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.cellClicked.connect(self.select_row)
        layout.addWidget(self.table, 2)

        plan_box = QGroupBox("计划队列")
        plan_layout = QVBoxLayout(plan_box)
        self.plan_table = QTableWidget(0, 5)
        self.plan_table.setHorizontalHeaderLabels(["计划编号", "状态", "步骤", "运行 ID", "更新时间"])
        self.plan_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.plan_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.plan_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.plan_table.cellClicked.connect(self.select_plan_row)
        self.plan_table.setMaximumHeight(170)
        plan_layout.addWidget(self.plan_table)
        plan_actions = QHBoxLayout()
        plan_actions.addWidget(button("刷新计划", self.refresh_plans))
        self.pause_plan_button = button("暂停计划", self.pause_selected_plan)
        self.resume_plan_button = button("恢复计划", self.resume_selected_plan)
        self.cancel_plan_button = button("取消计划", self.cancel_selected_plan)
        plan_actions.addWidget(self.pause_plan_button)
        plan_actions.addWidget(self.resume_plan_button)
        plan_actions.addWidget(self.cancel_plan_button)
        self.open_plan_button = button("打开计划", self.open_selected_plan)
        plan_actions.addWidget(self.open_plan_button)
        plan_actions.addStretch()
        plan_layout.addLayout(plan_actions)
        layout.addWidget(plan_box)

        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setMaximumHeight(130)
        self.detail.setPlaceholderText("选择任务查看输入范围和错误信息")
        layout.addWidget(self.detail)

        actions = QHBoxLayout()
        actions.addWidget(button("刷新", self.refresh))
        self.pause_button = button("暂停", self.pause)
        self.resume_button = button("恢复", self.resume)
        self.recover_button = button("恢复中断任务", self.recover)
        self.run_button = button("运行/重试", self.run)
        actions.addWidget(self.pause_button)
        actions.addWidget(self.resume_button)
        actions.addWidget(self.recover_button)
        self.approve_task_button = button("确认任务", self.approve_task)
        actions.addWidget(self.approve_task_button)
        actions.addWidget(self.run_button)
        actions.addStretch()
        layout.addLayout(actions)
        self.refresh_timer = QTimer(self)
        self.refresh_timer.setInterval(1500)
        self.refresh_timer.timeout.connect(self.refresh)
        self.refresh_timer.start()
        self.refresh()

    def refresh_plans(self):
        if not self._plan_stale_recovery_done:
            try:
                recover_stale_execution_plans(900, actor="启动任务队列")
            except Exception:
                pass
            self._plan_stale_recovery_done = True
        self.plan_rows = list_execution_plans(100, ["draft", "approved", "executing", "paused", "failed"])
        selected_plan_id = str((self.selected_plan or {}).get("plan_id", ""))
        self.selected_plan = next(
            (row for row in self.plan_rows if str(row.get("plan_id", "")) == selected_plan_id),
            None,
        ) if selected_plan_id else None
        self.plan_table.setRowCount(len(self.plan_rows))
        for i, row in enumerate(self.plan_rows):
            steps = list_plan_steps(str(row.get("plan_id", "")))
            structured_steps = [step for step in steps if step.get("step_key") != "__route__"]
            visible_steps = structured_steps or steps
            values = [
                row.get("plan_id", ""), row.get("status", ""),
                f"{sum(1 for step in visible_steps if step.get('status') == 'completed')}/{len(visible_steps)}",
                row.get("execution_run_id", "") or row.get("plan_run_id", ""),
                row.get("updated_at", ""),
            ]
            for column, value in enumerate(values):
                self.plan_table.setItem(i, column, QTableWidgetItem(str(value)))
        self.plan_table.resizeColumnsToContents()
        self.update_plan_actions()

    def select_plan_row(self, row, _column):
        if row < len(self.plan_rows):
            self.selected_plan = self.plan_rows[row]
            plan_id = str(self.selected_plan.get("plan_id", ""))
            steps = list_plan_steps(plan_id)
            self.detail.setPlainText(json.dumps({
                "plan_id": plan_id,
                "status": self.selected_plan.get("status", ""),
                "steps": steps,
            }, ensure_ascii=False, indent=2, default=str))
        self.update_plan_actions()

    def update_plan_actions(self):
        status = str((self.selected_plan or {}).get("status", ""))
        self.pause_plan_button.setEnabled(status == "executing")
        self.resume_plan_button.setEnabled(status in {"paused", "failed"})
        self.cancel_plan_button.setEnabled(status in {"draft", "approved", "executing", "paused", "failed"})
        self.open_plan_button.setEnabled(bool(self.selected_plan))

    def pause_selected_plan(self):
        plan_id = str((self.selected_plan or {}).get("plan_id", ""))
        if plan_id:
            request_plan_pause(plan_id)
            self.refresh_plans()

    def resume_selected_plan(self):
        plan_id = str((self.selected_plan or {}).get("plan_id", ""))
        if plan_id:
            resume_plan(plan_id)
            self.refresh_plans()

    def cancel_selected_plan(self):
        plan_id = str((self.selected_plan or {}).get("plan_id", ""))
        if plan_id:
            cancel_plan(plan_id)
            self.refresh_plans()

    def open_selected_plan(self):
        if not self.selected_plan:
            return
        agent_page = getattr(self.window, "agent_page", None)
        if agent_page is None:
            return
        row = self.selected_plan
        try:
            plan = json.loads(row.get("plan_json") or "{}")
            route = json.loads(row.get("route_json") or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            QMessageBox.warning(self, "计划损坏", "该计划记录无法解析。")
            return
        agent_page.show_plan_review({
            "status": "plan", "plan": plan, "plan_text": row.get("original_text", ""),
            "edited_plan_text": row.get("edited_text", ""), "instruction": row.get("instruction", ""),
            "execution_route": route, "plan_id": row.get("plan_id", ""),
            "run_id": row.get("plan_run_id", ""), "plan_status": row.get("status", "draft"),
            "message": f"已打开计划（状态：{row.get('status', 'draft')}）。",
        })
        self.window.open_route("agent")

    def refresh(self):
        if not self._stale_recovery_done:
            try:
                recover_stale_tasks(900, actor="启动任务队列")
            except Exception:
                # Queue display must remain usable even if a legacy database
                # has not completed its migration yet.
                pass
            self._stale_recovery_done = True
        rows = list_tasks(100)
        self.rows = rows
        selected_task_id = str((self.selected_task or {}).get("task_id", ""))
        self.selected_task = next(
            (row for row in rows if str(row.get("task_id", "")) == selected_task_id),
            None,
        ) if selected_task_id else None
        if self.selected_task is None:
            self.selected_task = next(
                (row for row in rows if str(row.get("status", "")) in {"running", "queued", "awaiting_approval", "paused"}),
                rows[0] if rows else None,
            )
        self.table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            values = [
                row.get("task_id", ""), row.get("task_type", ""), row.get("mode", ""),
                row.get("status", ""), self._format_progress(row), row.get("run_id", ""),
                row.get("updated_at", ""), row.get("error", ""),
            ]
            for j, value in enumerate(values):
                self.table.setItem(i, j, QTableWidgetItem(str(value)))
        self.table.resizeColumnsToContents()
        # Keep the long error column from pushing the other columns out of
        # view. The full message remains available in the detail panel.
        if self.table.columnCount() >= 8:
            self.table.setColumnWidth(0, max(170, self.table.columnWidth(0)))
            self.table.setColumnWidth(7, 260)
        if self.selected_task:
            selected_index = next(
                (i for i, row in enumerate(rows)
                 if str(row.get("task_id", "")) == str(self.selected_task.get("task_id", ""))),
                -1,
            )
            if selected_index >= 0:
                self.table.selectRow(selected_index)
                self._show_task_detail(self.selected_task)
        else:
            self._update_live_view(None)
        self.update_actions()
        self.refresh_plans()

    @staticmethod
    def _progress_payload(task):
        try:
            payload = json.loads(task.get("progress_json") or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            payload = {}
        return payload if isinstance(payload, dict) else {}

    def _format_progress(self, task):
        payload = self._progress_payload(task)
        current = task.get("progress_current", payload.get("current", 0)) or 0
        total = task.get("progress_total", payload.get("total", 0)) or 0
        try:
            current = int(current)
        except (TypeError, ValueError):
            current = 0
        try:
            total = int(total)
        except (TypeError, ValueError):
            total = 0
        if total > 0:
            return f"{max(0, current)}/{total} ({min(100, int(max(0, current) * 100 / total))}%)"
        if current > 0:
            return str(current)
        return str(payload.get("title") or payload.get("event") or "-")

    def _update_live_view(self, task):
        if not task:
            self.live_status.setText("当前没有可显示的任务进度。")
            self.live_progress.setRange(0, 1)
            self.live_progress.setValue(0)
            self.live_progress.setFormat("无运行任务")
            return
        payload = self._progress_payload(task)
        current = task.get("progress_current", payload.get("current", 0)) or 0
        total = task.get("progress_total", payload.get("total", 0)) or 0
        try:
            current, total = max(0, int(current)), max(0, int(total))
        except (TypeError, ValueError):
            current, total = 0, 0
        stage = str(task.get("current_stage") or "").strip()
        detail = str(payload.get("detail") or payload.get("message") or "").strip()
        status = str(task.get("status") or "").strip()
        heartbeat = str(task.get("heartbeat_at") or task.get("updated_at") or "").strip()
        text = f"任务 {task.get('task_id', '')} · {status}"
        if stage:
            text += f" · {stage}"
        if detail:
            text += f"\n{detail}"
        if heartbeat:
            text += f"\n最近心跳：{heartbeat}"
        self.live_status.setText(text)
        if total > 0:
            self.live_progress.setRange(0, total)
            self.live_progress.setValue(min(current, total))
            self.live_progress.setFormat(f"{current}/{total} · %p%")
        elif status == "running":
            self.live_progress.setRange(0, 0)
            self.live_progress.setFormat("正在执行，等待下一条进度")
        else:
            self.live_progress.setRange(0, 1)
            self.live_progress.setValue(1 if status == "completed" else 0)
            self.live_progress.setFormat(status or "无运行任务")

    def _show_task_detail(self, task):
        if not task:
            self.detail.clear()
            self._update_live_view(None)
            return
        payload = self._progress_payload(task)
        self.detail.setPlainText(
            f"任务 ID：{task.get('task_id', '')}\n"
            f"类型：{task.get('task_type', '')}\n"
            f"Provider / 模型：{task.get('provider', '')} / {task.get('model', '')}\n"
            f"状态：{task.get('status', '')}\n"
            f"进度：{self._format_progress(task)}\n"
            f"当前阶段：{task.get('current_stage', '')}\n"
            f"最近事件：{payload.get('detail') or payload.get('title') or ''}\n"
            f"输入：{task.get('input_json', '')}\n"
            f"错误：{task.get('error', '')}"
        )
        self._update_live_view(task)

    def focus_task(self, task_id: str):
        """Refresh the queue and select a task created by another page."""
        key = str(task_id or "").strip()
        self.refresh()
        if not key:
            return
        for index, row in enumerate(self.rows):
            if str(row.get("task_id") or "").strip() == key:
                self.table.selectRow(index)
                self.select_row(index, 0)
                return

    def stop_active_task(self):
        """Stop the task currently selected in the queue view."""
        task_id = str((self.selected_task or {}).get("task_id") or "").strip()
        worker = self.workers.get(task_id)
        if not task_id or worker is None or not worker.isRunning():
            return False
        worker.request_cancel()
        self.detail.setPlainText(
            f"任务 {task_id} 已请求停止。\n"
            "当前连接释放后会保存已完成结果，其他任务继续运行。"
        )
        if self.window is not None:
            self.window.statusBar().showMessage(f"已请求停止任务：{task_id}", 5000)
        return True

    def select_row(self, row, _column):
        if row >= len(self.rows):
            return
        self.selected_task = self.rows[row]
        self._show_task_detail(self.selected_task)
        self.update_actions()

    def run_progress(self, event):
        """Render worker events immediately; the timer also replays them from SQLite."""
        payload = dict(event or {}) if isinstance(event, dict) else {}
        self._last_progress_event = payload
        task_id = str(payload.get("task_id") or "").strip()
        if task_id and self.selected_task and task_id == str(self.selected_task.get("task_id") or ""):
            self.selected_task = dict(self.selected_task)
            self.selected_task["progress_json"] = json.dumps(payload, ensure_ascii=False)
            self.selected_task["current_stage"] = " · ".join(
                part for part in (str(payload.get("stage") or ""), str(payload.get("title") or "")) if part
            )
            self.selected_task["progress_current"] = payload.get("current", payload.get("progress_current", 0)) or 0
            self.selected_task["progress_total"] = payload.get("total", payload.get("progress_total", 0)) or 0
            self.selected_task["heartbeat_at"] = payload.get("timestamp", "")
            self._show_task_detail(self.selected_task)
        # Persisted events are authoritative; a lightweight refresh keeps the
        # row status and run ID in sync without waiting for task completion.
        self.refresh()

    def update_actions(self):
        status = (self.selected_task or {}).get("status", "")
        # A queued task can be paused before it starts; a running task must
        # route the request through its live Worker so the provider receives
        # the cooperative pause callback.  Enabling the button for running
        # work makes the queue page consistent with the paper and Agent pages.
        self.pause_button.setEnabled(status in {"queued", "running"})
        self.resume_button.setEnabled(status == "paused")
        self.recover_button.setEnabled(status == "running")
        self.approve_task_button.setEnabled(status == "awaiting_approval")
        self.run_button.setEnabled(status in {"queued", "failed"})

    def approve_task(self):
        if not self.selected_task:
            return
        task_id = str(self.selected_task.get("task_id", "")).strip()
        if not task_id:
            return
        try:
            approve_agent_task(task_id)
        except Exception as exc:
            QMessageBox.warning(self, "无法确认任务", str(exc))
            return
        self.detail.setPlainText(f"任务 {task_id} 已确认，状态变为待运行。\n请点击“运行/重试”开始处理。")
        self.refresh()

    def recover(self):
        """Release a stale running task without starting a second worker."""
        if not self.selected_task:
            return
        task_id = str(self.selected_task.get("task_id", "")).strip()
        if not task_id:
            return
        try:
            recover_interrupted_task(task_id, actor="gui_user")
        except Exception as exc:
            QMessageBox.warning(self, "无法恢复任务", str(exc))
            return
        self.detail.setPlainText(
            f"任务 {task_id} 已标记为失败。\n"
            "原运行记录和中断原因已保留，现在可以点击“运行/重试”重新执行。"
        )
        self.refresh()

    def pause(self):
        if not self.selected_task:
            return
        task_id = str(self.selected_task.get("task_id") or "").strip()
        status = str(self.selected_task.get("status") or "")
        worker = self.workers.get(task_id)
        if status == "running" and isinstance(worker, QThread) and worker.isRunning():
            request_pause = getattr(worker, "request_pause", None)
            if callable(request_pause):
                request_pause()
                self.detail.setPlainText(
                    f"任务 {task_id} 已请求暂停。\n"
                    "当前模型/下载请求会在连接释放或安全检查点暂停，已完成结果会保留。"
                )
                self.pause_button.setEnabled(False)
                self.window.statusBar().showMessage("已请求暂停当前队列任务。", 5000)
                return
        if status == "queued":
            set_task_status(task_id, "paused")
        self.refresh()

    def resume(self):
        if not self.selected_task:
            return
        set_task_status(self.selected_task["task_id"], "queued")
        self.refresh()

    def run(self):
        if not self.selected_task:
            return
        task_id = self.selected_task["task_id"]
        existing_worker = self.workers.get(str(task_id))
        if existing_worker is not None and existing_worker.isRunning():
            self.window.statusBar().showMessage(f"任务 {task_id} 已在运行，可切换查看其他任务。", 4000)
            return
        self.run_button.setEnabled(False)
        self.detail.setPlainText(f"正在运行任务：{task_id}")
        worker = Worker(
            run_queued_task, task_id,
            _emit_progress=True, _control_callbacks=True,
        )
        self.workers[str(task_id)] = worker
        # Keep the legacy attribute pointing at the latest worker for pages
        # and shutdown code that still inspect ``page.worker``.
        self.worker = worker
        worker.progress.connect(self.run_progress)
        worker.completed.connect(lambda result, key=str(task_id): self.run_done(key, result))
        worker.failed.connect(lambda error, key=str(task_id): self.run_failed(key, error))
        if self.window is not None:
            self.window.set_operation_stop_enabled(True)
            self.window.operation_stage_label.setText(
                "Stage: Task queue" if self.window.language == "en" else "阶段：任务队列"
            )
            self.window.statusBar().showMessage(f"正在运行任务队列：{task_id}")
        worker.start()

    def _release_worker(self, task_id):
        worker = self.workers.pop(str(task_id), None)
        if worker is not None:
            worker.deleteLater()
        if self.window is not None and not any(item.isRunning() for item in self.workers.values()):
            self.window.set_operation_stop_enabled(False)

    def run_done(self, task_id, result):
        self._release_worker(task_id)
        self.detail.setPlainText(json.dumps(result, ensure_ascii=False, indent=2))
        if self.window is not None:
            result_status = str(result.get("status") or "completed").lower() if isinstance(result, dict) else "completed"
            self.window.notify_task_finished(task_id, result_status)
        self.refresh()

    def run_failed(self, task_id, error):
        self._release_worker(task_id)
        self.detail.setPlainText(f"任务运行失败：\n{error}")
        if self.window is not None:
            self.window.notify_task_finished(task_id, "failed", str(error))
        self.refresh()


class SettingsPage(QWidget):
    """Application preferences that affect presentation only."""

    def __init__(self, window):
        super().__init__()
        self.window = window
        self.settings = QSettings("TCR-pMHC", "Workbench")
        layout = QVBoxLayout(self)
        title = QLabel("设置")
        title.setObjectName("pageTitle")
        layout.addWidget(title)
        subtitle = QLabel("修改界面语言后，页面显示文字会立即更新；数据字段、筛选键和任务状态保持不变。")
        subtitle.setObjectName("muted")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        form = QFormLayout()
        self.language_label = QLabel("界面语言")
        self.language = QComboBox()
        self.language.addItem("中文", "zh")
        self.language.addItem("English", "en")
        current = str(self.settings.value("language", "zh") or "zh").lower()
        self.language.setCurrentIndex(1 if current == "en" else 0)
        self.language.currentIndexChanged.connect(self._language_changed)
        form.addRow(self.language_label, self.language)
        layout.addLayout(form)

        self.save_button = button("保存语言", self.save_language)
        layout.addWidget(self.save_button)
        self.status = QLabel()
        self.status.setObjectName("muted")
        layout.addWidget(self.status)
        database_box = QGroupBox("本地数据库")
        database_layout = QVBoxLayout(database_box)
        database_hint = QLabel("正式记录、待确认记录、证据和审计日志保存在以下 SQLite 文件中。数据内容请优先通过“数据检索”页面查看。")
        database_hint.setObjectName("muted")
        database_hint.setWordWrap(True)
        database_layout.addWidget(database_hint)
        self.database_path = QLabel(get_database_path())
        self.database_path.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.database_path.setWordWrap(True)
        database_layout.addWidget(self.database_path)
        database_layout.addWidget(button("打开数据库目录", self.open_database_directory))
        layout.addWidget(database_box)

        skill_box = QGroupBox("可用技能（Skills）")
        skill_layout = QVBoxLayout(skill_box)
        skill_hint = QLabel("Agent 可加载的本地工作流技能。选中一项可查看完整说明、类型与允许使用的工具。")
        skill_hint.setObjectName("muted")
        skill_hint.setWordWrap(True)
        skill_layout.addWidget(skill_hint)
        self.skill_table = QTableWidget(0, 7)
        self.skill_table.setHorizontalHeaderLabels(["名称", "技能 ID", "类型", "版本", "状态", "说明", "允许工具"])
        self.skill_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.skill_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.skill_table.doubleClicked.connect(self.show_selected_skill_detail)
        self.skill_table.setMaximumHeight(220)
        skill_layout.addWidget(self.skill_table)
        skill_actions = QHBoxLayout()
        skill_actions.addWidget(button("查看技能说明", self.show_selected_skill_detail))
        skill_actions.addWidget(button("发布版本", self.publish_selected_skill))
        skill_actions.addWidget(button("切换版本", self.activate_skill_version_ui))
        skill_actions.addWidget(button("版本历史", self.show_skill_versions))
        skill_actions.addWidget(button("刷新技能列表", self.refresh_skills))
        skill_actions.addWidget(button("打开技能目录", self.open_skills_directory))
        skill_actions.addStretch(1)
        skill_layout.addLayout(skill_actions)
        self.skill_status = QLabel()
        self.skill_status.setObjectName("muted")
        self.skill_status.setWordWrap(True)
        skill_layout.addWidget(self.skill_status)
        layout.addWidget(skill_box)
        self.refresh_skills()

        mcp_box = QGroupBox("MCP 服务器")
        mcp_layout = QVBoxLayout(mcp_box)
        mcp_hint = QLabel(
            "配置外部 MCP 服务器后，Agent 会自动发现其工具并以 mcp__服务器__工具 的形式调用。"
            "HTTP 支持 JSON-RPC 与 SSE；stdio 仅允许 python/node/npx/uvx 启动。"
        )
        mcp_hint.setObjectName("muted")
        mcp_hint.setWordWrap(True)
        mcp_layout.addWidget(mcp_hint)
        self.mcp_table = QTableWidget(0, 5)
        self.mcp_table.setHorizontalHeaderLabels(["名称", "服务器 ID", "传输", "地址/命令", "状态"])
        self.mcp_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.mcp_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.mcp_table.doubleClicked.connect(self.edit_mcp_server)
        self.mcp_table.setMaximumHeight(180)
        mcp_layout.addWidget(self.mcp_table)
        mcp_actions = QHBoxLayout()
        mcp_actions.addWidget(button("添加服务器", self.add_mcp_server))
        mcp_actions.addWidget(button("编辑", self.edit_mcp_server))
        mcp_actions.addWidget(button("删除", self.remove_mcp_server))
        mcp_actions.addWidget(button("测试连接", self.test_mcp_server))
        mcp_actions.addWidget(button("刷新", self.refresh_mcp_servers))
        mcp_actions.addStretch(1)
        mcp_layout.addLayout(mcp_actions)
        self.mcp_status = QLabel()
        self.mcp_status.setObjectName("muted")
        self.mcp_status.setWordWrap(True)
        mcp_layout.addWidget(self.mcp_status)
        layout.addWidget(mcp_box)
        self.refresh_mcp_servers()

        memory_box = QGroupBox("长期记忆与用户偏好")
        memory_layout = QVBoxLayout(memory_box)
        memory_hint = QLabel(
            "用户偏好与项目记忆会作为背景注入 Agent 提示词，不会当作当前指令或证据。"
            "相同内容的记忆会自动合并；置顶项优先注入。"
        )
        memory_hint.setObjectName("muted")
        memory_hint.setWordWrap(True)
        memory_layout.addWidget(memory_hint)
        self.memory_scope = QComboBox()
        for label, value in (("用户偏好", "user"), ("项目记忆", "project"), ("本会话", "session")):
            self.memory_scope.addItem(label, value)
        self.memory_scope.currentIndexChanged.connect(self.refresh_memory_entries)
        memory_layout.addWidget(self.memory_scope)
        self.memory_table = QTableWidget(0, 5)
        self.memory_table.setHorizontalHeaderLabels(["内容", "类别", "标签", "置顶", "更新时间"])
        self.memory_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.memory_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.memory_table.setMaximumHeight(180)
        memory_layout.addWidget(self.memory_table)
        memory_actions = QHBoxLayout()
        memory_actions.addWidget(button("添加记忆", self.add_memory_entry))
        memory_actions.addWidget(button("切换置顶", self.toggle_memory_pin))
        memory_actions.addWidget(button("删除记忆", self.remove_memory_entry))
        memory_actions.addWidget(button("刷新", self.refresh_memory_entries))
        memory_actions.addStretch(1)
        memory_layout.addLayout(memory_actions)
        self.memory_status = QLabel()
        self.memory_status.setObjectName("muted")
        self.memory_status.setWordWrap(True)
        memory_layout.addWidget(self.memory_status)
        layout.addWidget(memory_box)
        self.refresh_memory_entries()

        route_box = QGroupBox("模型路由与成本")
        route_layout = QVBoxLayout(route_box)
        route_hint = QLabel(
            "自动路由会按任务复杂度选择推理/快速模型，主模型失败时尝试兜底模型。"
            "成本为可配置单价的估算值，不代表服务商账单。"
        )
        route_hint.setObjectName("muted")
        route_hint.setWordWrap(True)
        route_layout.addWidget(route_hint)
        route_form = QFormLayout()
        self.route_mode = QComboBox()
        self.route_mode.addItem("自动路由", "auto")
        self.route_mode.addItem("手动指定", "manual")
        saved_route_mode = str(self.settings.value("agent/route_mode", "manual") or "manual")
        self.route_mode.setCurrentIndex(0 if saved_route_mode == "auto" else 1)
        self.route_reasoning = QLineEdit(str(self.settings.value("agent/route_reasoning_model", "") or ""))
        self.route_reasoning.setPlaceholderText("留空则使用当前手动模型")
        self.route_fast = QLineEdit(str(self.settings.value("agent/route_fast_model", "") or ""))
        self.route_fast.setPlaceholderText("例如 deepseek-chat")
        self.route_fallback = QLineEdit(str(self.settings.value("agent/route_fallback_model", "") or ""))
        self.route_fallback.setPlaceholderText("主模型失败时尝试")
        for label, widget in (
            ("路由模式", self.route_mode), ("推理模型", self.route_reasoning),
            ("快速模型", self.route_fast), ("兜底模型", self.route_fallback),
        ):
            route_form.addRow(label, widget)
        route_layout.addLayout(route_form)
        route_actions = QHBoxLayout()
        route_actions.addWidget(button("保存路由配置", self.save_routing_config))
        route_actions.addWidget(button("刷新用量", self.refresh_model_usage))
        route_actions.addStretch(1)
        route_layout.addLayout(route_actions)
        self.usage_summary = QLabel()
        self.usage_summary.setObjectName("muted")
        route_layout.addWidget(self.usage_summary)
        self.usage_table = QTableWidget(0, 7)
        self.usage_table.setHorizontalHeaderLabels(["时间", "模型", "路由", "输入", "输出", "估算成本", "备注"])
        self.usage_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.usage_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.usage_table.setMaximumHeight(170)
        route_layout.addWidget(self.usage_table)
        self.price_edit = QPlainTextEdit()
        self.price_edit.setPlaceholderText('{"deepseek-chat": {"input": 1.0, "output": 2.0}}')
        self.price_edit.setMaximumHeight(80)
        route_layout.addWidget(self.price_edit)
        route_layout.addWidget(button("保存估算单价", self.save_model_prices))
        layout.addWidget(route_box)
        self.refresh_model_usage()

        limit_box = QGroupBox("沙箱与工具频率限制")
        limit_layout = QVBoxLayout(limit_box)
        limit_hint = QLabel(
            "命令在工作区目录内运行，并受超时、内存/CPU 和输出上限约束。"
            "频率限制按工具名生效，超限调用会被拒绝而不是排队等待。"
        )
        limit_hint.setObjectName("muted")
        limit_hint.setWordWrap(True)
        limit_layout.addWidget(limit_hint)
        limit_form = QFormLayout()
        self.sandbox_memory = QSpinBox()
        self.sandbox_memory.setRange(64, 8192)
        self.sandbox_cpu = QSpinBox()
        self.sandbox_cpu.setRange(1, 3600)
        self.sandbox_output = QSpinBox()
        self.sandbox_output.setRange(64, 16384)
        sandbox_limits = self._sandbox_module().load_limits()
        self.sandbox_memory.setValue(sandbox_limits["max_memory_mb"])
        self.sandbox_cpu.setValue(sandbox_limits["max_cpu_seconds"])
        self.sandbox_output.setValue(sandbox_limits["max_output_bytes"] // 1024)
        limit_form.addRow("内存上限（MB）", self.sandbox_memory)
        limit_form.addRow("CPU 上限（秒）", self.sandbox_cpu)
        limit_form.addRow("输出上限（KB）", self.sandbox_output)
        limit_layout.addLayout(limit_form)
        self.limit_edit = QPlainTextEdit()
        self.limit_edit.setPlaceholderText('{"web_search": {"calls": 30, "window": 60, "concurrency": 3}}')
        self.limit_edit.setMaximumHeight(90)
        limit_layout.addWidget(self.limit_edit)
        limit_actions = QHBoxLayout()
        limit_actions.addWidget(button("保存沙箱限制", self.save_sandbox_limits))
        limit_actions.addWidget(button("保存频率限制", self.save_tool_limits))
        limit_actions.addWidget(button("显示当前状态", self.show_tool_limit_status))
        limit_actions.addStretch(1)
        limit_layout.addLayout(limit_actions)
        self.limit_status = QLabel()
        self.limit_status.setObjectName("muted")
        self.limit_status.setWordWrap(True)
        limit_layout.addWidget(self.limit_status)
        layout.addWidget(limit_box)
        self._load_tool_limits()

        label_box = QGroupBox("肿瘤抗原肽标签管理")
        label_layout = QVBoxLayout(label_box)
        label_hint = QLabel(
            "标签定义可以增加、改名、修改规则或停用。停用只影响新数据和筛选，历史标签赋值、证据和审计记录仍保留。"
        )
        label_hint.setObjectName("muted")
        label_hint.setWordWrap(True)
        label_layout.addWidget(label_hint)
        self.label_table = QTableWidget(0, 6)
        self.label_table.setHorizontalHeaderLabels(["标签键", "标签名称", "分组", "对象", "版本", "状态"])
        self.label_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.label_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.label_table.cellClicked.connect(self.select_label_definition)
        self.label_table.setMaximumHeight(220)
        label_layout.addWidget(self.label_table)
        label_form = QGridLayout()
        self.label_key_edit = QLineEdit()
        self.label_key_edit.setPlaceholderText("英文稳定键，例如 neoantigen")
        self.label_name_edit = QLineEdit()
        self.label_name_edit.setPlaceholderText("中文标签名称")
        self.label_group_combo = QComboBox()
        for group_key, group_name in LABEL_GROUPS.items():
            self.label_group_combo.addItem(group_name, group_key)
        self.label_group_combo.addItem("自定义分组", "custom")
        self.label_scope_combo = QComboBox()
        self.label_scope_combo.addItem("肽观察", "peptide")
        self.label_scope_combo.addItem("论文", "paper")
        self.label_scope_combo.addItem("两者", "both")
        self.label_description_edit = QLineEdit()
        self.label_description_edit.setPlaceholderText("标签判定说明")
        self.label_aliases_edit = QLineEdit()
        self.label_aliases_edit.setPlaceholderText("同义词，用逗号分隔")
        self.label_criteria_edit = QLineEdit()
        self.label_criteria_edit.setPlaceholderText("规则 JSON，可留空")
        label_form.addWidget(QLabel("标签键"), 0, 0)
        label_form.addWidget(self.label_key_edit, 0, 1)
        label_form.addWidget(QLabel("名称"), 0, 2)
        label_form.addWidget(self.label_name_edit, 0, 3)
        label_form.addWidget(QLabel("分组"), 1, 0)
        label_form.addWidget(self.label_group_combo, 1, 1)
        label_form.addWidget(QLabel("适用对象"), 1, 2)
        label_form.addWidget(self.label_scope_combo, 1, 3)
        label_form.addWidget(QLabel("说明"), 2, 0)
        label_form.addWidget(self.label_description_edit, 2, 1, 1, 3)
        label_form.addWidget(QLabel("同义词"), 3, 0)
        label_form.addWidget(self.label_aliases_edit, 3, 1, 1, 3)
        label_form.addWidget(QLabel("判定规则"), 4, 0)
        label_form.addWidget(self.label_criteria_edit, 4, 1, 1, 3)
        label_layout.addLayout(label_form)
        label_actions = QHBoxLayout()
        label_actions.addWidget(button("新增/保存标签", self.save_label_from_form))
        self.toggle_label_button = button("停用/恢复选中标签", self.toggle_selected_label)
        self.toggle_label_button.setEnabled(False)
        label_actions.addWidget(self.toggle_label_button)
        label_actions.addWidget(button("刷新标签列表", self.refresh_label_management))
        label_actions.addStretch(1)
        label_layout.addLayout(label_actions)
        layout.addWidget(label_box)
        self._label_definitions = []
        self._selected_label_id = ""
        self.refresh_label_management()
        layout.addStretch()

    def _language_changed(self, _index):
        self.save_language()

    def save_language(self):
        language = str(self.language.currentData() or "zh")
        self.settings.setValue("language", language)
        self.window.set_language(language)
        self.status.setText("语言已更新" if language == "zh" else "Language updated")

    def open_database_directory(self):
        path = Path(get_database_path())
        if not path.parent.exists():
            QMessageBox.warning(self, "找不到数据库目录", str(path.parent))
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))
        self.status.setText(f"已打开数据库目录：{path.parent}")

    def refresh_skills(self):
        """Reload available skills from the runtime skill directory."""
        root = skills_root()
        self._skills = load_skills(root)
        self.skill_table.setRowCount(len(self._skills))
        for row, skill in enumerate(self._skills):
            tools = skill.get("allowed_tools") or []
            tool_text = ", ".join(str(item) for item in tools) if isinstance(tools, list) else str(tools)
            values = [
                skill.get("name", ""), skill.get("skill_id", ""), skill.get("kind", ""),
                skill.get("version", "draft"), skill.get("status", "draft"),
                skill.get("description", ""), tool_text,
            ]
            for column, value in enumerate(values):
                self.skill_table.setItem(row, column, QTableWidgetItem(str(value or "")))
        self.skill_table.resizeColumnsToContents()
        if self.skill_table.columnCount() >= 6:
            self.skill_table.setColumnWidth(5, 320)
        self.skill_status.setText(f"共 {len(self._skills)} 项可用技能　目录：{root}")

    def show_selected_skill_detail(self, *_args):
        row = self.skill_table.currentRow()
        skills = getattr(self, "_skills", [])
        if row < 0 or row >= len(skills):
            QMessageBox.information(self, "技能详情", "请先选择一个技能。")
            return
        show_skill_detail(self, skills[row])

    def open_skills_directory(self):
        path = skills_root()
        if not path.exists():
            QMessageBox.warning(self, "找不到技能目录", str(path))
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        self.status.setText(f"已打开技能目录：{path}")

    def _selected_skill(self):
        row = self.skill_table.currentRow()
        skills = getattr(self, "_skills", [])
        if row < 0 or row >= len(skills):
            return None
        return skills[row]

    def publish_selected_skill(self):
        from general_agent import skills as skill_store
        skill = self._selected_skill()
        if skill is None:
            QMessageBox.information(self, "选择技能", "请先选择一个技能。")
            return
        version, ok = QInputDialog.getText(
            self, "发布技能版本", f"为“{skill.get('name')}”输入版本号：",
            text=str(skill.get("version") or "v1"),
        )
        if not ok or not version.strip():
            return
        note, _ = QInputDialog.getText(self, "发布说明", "本次发布说明（可留空）：")
        try:
            result = skill_store.publish_skill(
                str(skill.get("skill_id") or ""), version.strip(), note=str(note or ""),
                actor="gui_user", root=skills_root(),
            )
        except Exception as exc:
            QMessageBox.warning(self, "发布失败", str(exc))
            return
        self.refresh_skills()
        self.status.setText(f"技能 {result['skill_id']} 已发布版本 {result['version']}")

    def activate_skill_version_ui(self):
        from general_agent import skills as skill_store
        skill = self._selected_skill()
        if skill is None:
            QMessageBox.information(self, "选择技能", "请先选择一个技能。")
            return
        skill_id = str(skill.get("skill_id") or "")
        versions = skill_store.list_skill_versions(skill_id, root=skills_root())
        options = [str(item.get("version") or "") for item in versions if item.get("source") == "snapshot"]
        if not options:
            QMessageBox.information(self, "没有已发布版本", "请先发布一个版本。")
            return
        version, ok = QInputDialog.getItem(self, "切换技能版本", "选择要激活的版本：", options, 0, False)
        if not ok or not version:
            return
        try:
            skill_store.activate_skill_version(skill_id, version, root=skills_root())
        except Exception as exc:
            QMessageBox.warning(self, "切换失败", str(exc))
            return
        self.refresh_skills()
        self.status.setText(f"技能 {skill_id} 已切换到版本 {version}")

    def show_skill_versions(self):
        from general_agent import skills as skill_store
        skill = self._selected_skill()
        if skill is None:
            QMessageBox.information(self, "选择技能", "请先选择一个技能。")
            return
        skill_id = str(skill.get("skill_id") or "")
        versions = skill_store.list_skill_versions(skill_id, root=skills_root())
        if not versions:
            QMessageBox.information(self, "版本历史", "暂无版本记录。")
            return
        lines = []
        for item in versions:
            lines.append(
                f"{item.get('version')} · {item.get('status')} · {item.get('source')}"
                f" · {item.get('published_at') or ''} {item.get('note') or ''}"
            )
        QMessageBox.information(self, f"版本历史：{skill_id}", "\n".join(lines))

    @staticmethod
    def _mcp_module():
        from general_agent import mcp
        return mcp

    def refresh_mcp_servers(self):
        mcp = self._mcp_module()
        servers = mcp.load_servers(reload=True)
        self._mcp_servers = servers
        self.mcp_table.setRowCount(len(servers))
        for row, server in enumerate(servers):
            endpoint = server.url if server.transport == "http" else server.command
            state = "启用" if server.enabled else "停用"
            if server.auto_approve:
                state += " · 免审批"
            values = [server.name, server.server_id, server.transport, endpoint, state]
            for column, value in enumerate(values):
                self.mcp_table.setItem(row, column, QTableWidgetItem(str(value or "")))
        self.mcp_status.setText(
            f"共 {len(servers)} 个 MCP 服务器；配置保存在 {mcp.CONFIG_PATH}"
        )

    def _selected_mcp_server(self):
        row = self.mcp_table.currentRow()
        servers = getattr(self, "_mcp_servers", [])
        if row < 0 or row >= len(servers):
            return None
        return servers[row]

    def _open_mcp_editor(self, server=None):
        mcp = self._mcp_module()
        dialog = QDialog(self)
        dialog.setWindowTitle("MCP 服务器" if server is None else f"编辑 MCP：{server.name}")
        form = QFormLayout(dialog)
        server_id = QLineEdit(getattr(server, "server_id", ""))
        name = QLineEdit(getattr(server, "name", ""))
        transport = QComboBox()
        transport.addItem("HTTP (JSON-RPC / SSE)", "http")
        transport.addItem("stdio (JSON-RPC 行协议)", "stdio")
        current_transport = getattr(server, "transport", "http")
        transport.setCurrentIndex(1 if current_transport == "stdio" else 0)
        url = QLineEdit(getattr(server, "url", ""))
        url.setPlaceholderText("https://example.com/mcp")
        command = QLineEdit(getattr(server, "command", ""))
        command.setPlaceholderText("python mcp_server.py 或 npx -y some-mcp")
        headers = QLineEdit(json.dumps(getattr(server, "headers", {}), ensure_ascii=False))
        headers.setPlaceholderText('{"Authorization": "Bearer ..."}')
        enabled = QCheckBox("启用")
        enabled.setChecked(bool(getattr(server, "enabled", True)))
        auto_approve = QCheckBox("免人工审批（仅用于可信的只读服务器）")
        auto_approve.setChecked(bool(getattr(server, "auto_approve", False)))
        timeout = QSpinBox()
        timeout.setRange(3, 120)
        timeout.setValue(int(getattr(server, "timeout", 20)))
        for label, widget in (
            ("服务器 ID", server_id), ("名称", name), ("传输方式", transport),
            ("HTTP 地址", url), ("stdio 命令", command), ("请求头 JSON", headers),
            ("超时（秒）", timeout),
        ):
            form.addRow(label, widget)
        form.addRow(enabled)
        form.addRow(auto_approve)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("保存")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec_() != QDialog.Accepted:
            return
        try:
            parsed_headers = json.loads(headers.text().strip() or "{}")
            if not isinstance(parsed_headers, dict):
                raise ValueError("请求头必须是 JSON 对象")
        except (ValueError, json.JSONDecodeError) as exc:
            QMessageBox.warning(self, "配置无效", f"请求头 JSON 解析失败：{exc}")
            return
        config = {
            "server_id": server_id.text().strip(),
            "name": name.text().strip() or server_id.text().strip(),
            "transport": str(transport.currentData() or "http"),
            "url": url.text().strip(),
            "command": command.text().strip(),
            "headers": parsed_headers,
            "enabled": enabled.isChecked(),
            "auto_approve": auto_approve.isChecked(),
            "timeout": timeout.value(),
        }
        if not config["server_id"]:
            QMessageBox.warning(self, "配置无效", "请填写服务器 ID。")
            return
        try:
            mcp.save_server(config)
        except Exception as exc:
            QMessageBox.warning(self, "保存失败", str(exc))
            return
        self.refresh_mcp_servers()
        self.status.setText(f"MCP 服务器 {config['name']} 已保存")

    def add_mcp_server(self):
        self._open_mcp_editor(None)

    def edit_mcp_server(self, *_args):
        server = self._selected_mcp_server()
        if server is None:
            QMessageBox.information(self, "选择服务器", "请先选择一个 MCP 服务器。")
            return
        self._open_mcp_editor(server)

    def remove_mcp_server(self):
        server = self._selected_mcp_server()
        if server is None:
            return
        answer = QMessageBox.question(
            self, "删除 MCP 服务器", f"确认删除“{server.name}”？其工具将从 Agent 工具列表移除。",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        self._mcp_module().remove_server(server.server_id)
        self.refresh_mcp_servers()

    def test_mcp_server(self):
        server = self._selected_mcp_server()
        if server is None:
            QMessageBox.information(self, "选择服务器", "请先选择一个 MCP 服务器。")
            return
        self.status.setText(f"正在连接 MCP 服务器 {server.name}…")
        try:
            result = self._mcp_module().test_server(server.server_id)
        except Exception as exc:
            QMessageBox.warning(self, "连接失败", str(exc))
            self.status.setText(f"MCP 连接失败：{exc}")
            return
        tools = ", ".join(result.get("tools") or []) or "无工具"
        self.mcp_status.setText(
            f"{server.name}：连接成功，发现 {result['tool_count']} 个工具，耗时 {result['elapsed_seconds']} 秒。{tools}"
        )
        self.status.setText(f"MCP {server.name} 连接成功")

    @staticmethod
    def _memory_module():
        from general_agent import memory
        return memory

    def refresh_memory_entries(self, *_args):
        memory = self._memory_module()
        scope = str(self.memory_scope.currentData() or "user")
        entries = memory.list_memory(scope, limit=100)
        self._memory_entries = entries
        self.memory_table.setRowCount(len(entries))
        for row, item in enumerate(entries):
            values = [
                str(item.get("text") or ""), str(item.get("kind") or ""),
                ", ".join(str(tag) for tag in (item.get("tags") or [])),
                "是" if item.get("pinned") else "否", str(item.get("updated_at") or ""),
            ]
            for column, value in enumerate(values):
                self.memory_table.setItem(row, column, QTableWidgetItem(value))
        self.memory_status.setText(f"当前作用域共 {len(entries)} 条记忆")
        self.status.setText(f"记忆列表已刷新：{scope}")

    def _selected_memory(self):
        row = self.memory_table.currentRow()
        entries = getattr(self, "_memory_entries", [])
        if row < 0 or row >= len(entries):
            return None
        return entries[row]

    def add_memory_entry(self):
        memory = self._memory_module()
        dialog = QDialog(self)
        dialog.setWindowTitle("添加记忆")
        form = QFormLayout(dialog)
        text = QPlainTextEdit()
        text.setPlaceholderText("输入偏好、长期事实或需要在后续会话中保留的背景")
        text.setMinimumHeight(120)
        kind = QComboBox()
        kind.addItem("笔记", "note")
        kind.addItem("用户偏好", "preference")
        kind.addItem("项目事实", "fact")
        kind.addItem("约束", "constraint")
        tags = QLineEdit()
        tags.setPlaceholderText("逗号分隔的标签，例如 报告,格式")
        pinned = QCheckBox("置顶（优先注入提示词）")
        form.addRow("内容", text)
        form.addRow("类别", kind)
        form.addRow("标签", tags)
        form.addRow(pinned)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("保存")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec_() != QDialog.Accepted:
            return
        body = text.toPlainText().strip()
        if not body:
            QMessageBox.information(self, "内容为空", "请输入记忆内容。")
            return
        scope = str(self.memory_scope.currentData() or "user")
        try:
            memory.append_memory(
                body, scope=scope, kind=str(kind.currentData() or "note"),
                tags=[item.strip() for item in tags.text().split(",") if item.strip()],
                pinned=pinned.isChecked(),
            )
        except Exception as exc:
            QMessageBox.warning(self, "保存失败", str(exc))
            return
        self.refresh_memory_entries()
        self.status.setText("记忆已保存")

    def toggle_memory_pin(self):
        item = self._selected_memory()
        if item is None:
            QMessageBox.information(self, "选择记忆", "请先选择一条记忆。")
            return
        scope = str(self.memory_scope.currentData() or "user")
        try:
            self._memory_module().set_memory_pin(
                str(item.get("entry_id") or ""), not bool(item.get("pinned")), scope=scope,
            )
        except Exception as exc:
            QMessageBox.warning(self, "修改失败", str(exc))
            return
        self.refresh_memory_entries()

    def remove_memory_entry(self):
        item = self._selected_memory()
        if item is None:
            return
        answer = QMessageBox.question(
            self, "删除记忆", "确认删除这条记忆？", QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        scope = str(self.memory_scope.currentData() or "user")
        try:
            self._memory_module().forget_memory(str(item.get("entry_id") or ""), scope=scope)
        except Exception as exc:
            QMessageBox.warning(self, "删除失败", str(exc))
            return
        self.refresh_memory_entries()

    def save_routing_config(self):
        self.settings.setValue("agent/route_mode", str(self.route_mode.currentData() or "manual"))
        self.settings.setValue("agent/route_reasoning_model", self.route_reasoning.text().strip())
        self.settings.setValue("agent/route_fast_model", self.route_fast.text().strip())
        self.settings.setValue("agent/route_fallback_model", self.route_fallback.text().strip())
        agent_page = getattr(self.window, "agent_page", None)
        if agent_page is not None and self.route_mode.currentData() == "auto":
            agent_page.model.setCurrentText("自动路由")
        self.status.setText("模型路由配置已保存")

    def save_model_prices(self):
        from general_agent import model_router
        try:
            payload = json.loads(self.price_edit.toPlainText().strip() or "{}")
            if not isinstance(payload, dict):
                raise ValueError("价格表必须是 JSON 对象")
            model_router.save_prices(payload)
        except (ValueError, json.JSONDecodeError) as exc:
            QMessageBox.warning(self, "价格表无效", str(exc))
            return
        self.status.setText("估算单价已保存")
        self.refresh_model_usage()

    def refresh_model_usage(self, *_args):
        from general_agent import model_router
        from agent_backend import list_model_usage, model_usage_summary
        self.price_edit.setPlainText(json.dumps(model_router.load_prices(), ensure_ascii=False, indent=2))
        rows = list_model_usage(100)
        self.usage_table.setRowCount(len(rows))
        for row, item in enumerate(rows):
            values = [
                str(item.get("created_at") or ""), str(item.get("model") or ""),
                str(item.get("route") or ""), str(item.get("input_tokens") or 0),
                str(item.get("output_tokens") or 0),
                f"{float(item.get('estimated_cost') or 0):.6f} {item.get('currency') or 'CNY'}",
                str(item.get("note") or ""),
            ]
            for column, value in enumerate(values):
                self.usage_table.setItem(row, column, QTableWidgetItem(value))
        summary = model_usage_summary()
        self.usage_summary.setText(
            f"共 {summary['calls']} 次调用 · 输入 {summary['input_tokens']} tokens · "
            f"输出 {summary['output_tokens']} tokens · 估算 ¥{float(summary['estimated_cost']):.6f}"
        )

    @staticmethod
    def _sandbox_module():
        from general_agent import sandbox
        return sandbox

    def _load_tool_limits(self):
        from agent_tools import load_rate_limits
        self.limit_edit.setPlainText(json.dumps(load_rate_limits(), ensure_ascii=False, indent=2))

    def save_sandbox_limits(self):
        sandbox = self._sandbox_module()
        sandbox.save_limits({
            "max_memory_mb": self.sandbox_memory.value(),
            "max_cpu_seconds": self.sandbox_cpu.value(),
            "max_output_bytes": self.sandbox_output.value() * 1024,
        })
        self.status.setText("沙箱资源限制已保存")

    def save_tool_limits(self):
        from agent_tools import save_rate_limits
        try:
            payload = json.loads(self.limit_edit.toPlainText().strip() or "{}")
            if not isinstance(payload, dict):
                raise ValueError("频率限制表必须是 JSON 对象")
            save_rate_limits(payload)
        except (ValueError, json.JSONDecodeError) as exc:
            QMessageBox.warning(self, "频率限制无效", str(exc))
            return
        self._load_tool_limits()
        self.status.setText("工具频率限制已保存")

    def show_tool_limit_status(self):
        from agent_tools import rate_limit_status
        rows = rate_limit_status()
        summary = "；".join(
            f"{row['tool']} {row['recent']}/{row['calls']} ({row['window']}s)"
            for row in rows[:20]
        )
        self.limit_status.setText(summary or "暂无频率限制数据")

    def refresh_label_management(self):
        try:
            self._label_definitions = list_label_definitions(active_only=False)
        except Exception as exc:
            self.status.setText(f"读取标签定义失败：{exc}")
            return
        self.label_table.setRowCount(len(self._label_definitions))
        for row, item in enumerate(self._label_definitions):
            group_name = LABEL_GROUPS.get(str(item.get("group_key")), str(item.get("group_key") or "自定义"))
            scope_name = {"peptide": "肽观察", "paper": "论文", "both": "两者"}.get(str(item.get("scope")), str(item.get("scope")))
            values = [item.get("label_key", ""), item.get("label_name", ""), group_name, scope_name, item.get("version", 1), "启用" if item.get("active") else "停用"]
            for column, value in enumerate(values):
                self.label_table.setItem(row, column, QTableWidgetItem(str(value)))
        self.label_table.resizeColumnsToContents()
        if self.label_table.columnCount() >= 2:
            self.label_table.setColumnWidth(1, 150)

    def select_label_definition(self, row, _column):
        if row >= len(self._label_definitions):
            return
        item = self._label_definitions[row]
        self._selected_label_id = str(item.get("label_id") or "")
        self.label_key_edit.setText(str(item.get("label_key") or ""))
        self.label_name_edit.setText(str(item.get("label_name") or ""))
        self.label_description_edit.setText(str(item.get("description") or ""))
        aliases = item.get("aliases") if isinstance(item.get("aliases"), list) else []
        self.label_aliases_edit.setText(", ".join(str(value) for value in aliases))
        self.label_criteria_edit.setText(json.dumps(item.get("criteria") or {}, ensure_ascii=False))
        group_index = self.label_group_combo.findData(str(item.get("group_key") or ""))
        if group_index >= 0:
            self.label_group_combo.setCurrentIndex(group_index)
        scope_index = self.label_scope_combo.findData(str(item.get("scope") or "peptide"))
        if scope_index >= 0:
            self.label_scope_combo.setCurrentIndex(scope_index)
        self.toggle_label_button.setEnabled(True)

    def save_label_from_form(self):
        try:
            try:
                criteria = json.loads(self.label_criteria_edit.text().strip() or "{}")
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                raise ValueError(f"判定规则必须是 JSON：{exc}")
            if not isinstance(criteria, dict):
                raise ValueError("判定规则必须是 JSON 对象")
            save_label_definition(
                self.label_key_edit.text().strip(), self.label_name_edit.text().strip(),
                str(self.label_group_combo.currentData() or "custom"),
                self.label_description_edit.text().strip(), str(self.label_scope_combo.currentData() or "peptide"),
                aliases=[item.strip() for item in self.label_aliases_edit.text().split(",") if item.strip()],
                criteria=criteria, actor="gui_user", label_id=self._selected_label_id,
            )
        except Exception as exc:
            QMessageBox.warning(self, "保存标签失败", str(exc))
            return
        self.status.setText("标签定义已保存并生成新版本；历史赋值仍保留。")
        self.refresh_label_management()

    def toggle_selected_label(self):
        if not self._selected_label_id:
            return
        item = next((row for row in self._label_definitions if str(row.get("label_id")) == self._selected_label_id), None)
        if not item:
            return
        try:
            set_label_definition_active(self._selected_label_id, not bool(item.get("active")), "gui_user")
        except Exception as exc:
            QMessageBox.warning(self, "修改标签状态失败", str(exc))
            return
        self.refresh_label_management()


class CollapsibleSection(QFrame):
    """Compact page section that keeps low-frequency controls out of the first viewport."""

    toggled = pyqtSignal(bool)

    def __init__(self, title: str, content: QWidget, expanded: bool = False, parent=None):
        super().__init__(parent)
        self.setObjectName("collapsibleSection")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 2, 0, 2)
        layout.setSpacing(3)
        self.header = QToolButton()
        self.header.setText(title)
        self.header.setCheckable(True)
        self.header.setChecked(bool(expanded))
        self.header.setArrowType(Qt.DownArrow if expanded else Qt.RightArrow)
        self.header.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.header.setObjectName("sectionToggle")
        self.header.setCursor(Qt.PointingHandCursor)
        self.header.clicked.connect(self._toggle)
        layout.addWidget(self.header)
        self.body = content
        self.body.setObjectName("collapsibleSectionBody")
        self.body.setVisible(bool(expanded))
        layout.addWidget(self.body)

    def _toggle(self, checked: bool):
        self.header.setArrowType(Qt.DownArrow if checked else Qt.RightArrow)
        self.body.setVisible(bool(checked))
        self.toggled.emit(bool(checked))
        self.updateGeometry()

    def set_expanded(self, expanded: bool):
        self.header.setChecked(bool(expanded))
        self.header.setArrowType(Qt.DownArrow if expanded else Qt.RightArrow)
        self.body.setVisible(bool(expanded))
        self.updateGeometry()


class NavigationGroup(QWidget):
    """Expandable navigation section with stable route buttons."""

    toggled = pyqtSignal(str, bool)

    def __init__(self, key: str, title: str, expanded: bool = False, parent=None):
        super().__init__(parent)
        self.key = key
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 4)
        layout.setSpacing(2)
        self.header = QToolButton()
        self.header.setText(title)
        self.header.setCheckable(True)
        self.header.setChecked(expanded)
        self.header.setArrowType(Qt.DownArrow if expanded else Qt.RightArrow)
        self.header.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.header.setObjectName("navGroup")
        self.header.clicked.connect(self._toggle)
        layout.addWidget(self.header)
        self.body = QWidget()
        self.body.setObjectName("navGroupBody")
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(10, 0, 0, 0)
        self.body_layout.setSpacing(2)
        layout.addWidget(self.body)
        self.body.setVisible(expanded)

    def add_route(self, text: str, route: str, callback):
        item = QPushButton(text)
        item.setObjectName("navItem")
        item.setProperty("route", route)
        item.setCursor(Qt.PointingHandCursor)
        item.clicked.connect(_safe_button_slot(callback))
        self.body_layout.addWidget(item)
        return item

    def _toggle(self, checked: bool):
        self.header.setArrowType(Qt.DownArrow if checked else Qt.RightArrow)
        self.body.setVisible(checked)
        self.toggled.emit(self.key, checked)

    def set_expanded(self, expanded: bool):
        self.header.setChecked(expanded)
        self.header.setArrowType(Qt.DownArrow if expanded else Qt.RightArrow)
        self.body.setVisible(expanded)


class ResponsivePageHost(QScrollArea):
    """Keep a page inside the available content area at every window size.

    Some pages contain wide evidence tables and long review forms.  Adding the
    page directly to QStackedWidget makes its minimum size become the minimum
    size of the whole main window.  This host lets the page keep its natural
    layout while the viewport provides vertical and horizontal scrolling when
    the window is smaller than that layout.
    """

    def __init__(self, page: QWidget, parent=None):
        super().__init__(parent)
        self.page = page
        # Keep the page's intrinsic minimum layout size before the host starts
        # applying viewport constraints.  Otherwise a page can retain the
        # width from the previous fullscreen/maximized state and refuse to
        # shrink when the window is restored.
        self._intrinsic_min_width = max(0, page.minimumSizeHint().width())
        self._intrinsic_min_height = max(0, page.minimumSizeHint().height())
        self._sync_pending = False
        self._syncing = False
        self.setFrameShape(QFrame.NoFrame)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        # Do not let a page keep a stale minimum size after the main window is
        # maximized or moved between monitors with different DPI settings.
        # Wide tables can still request a horizontal scrollbar, while the
        # surrounding form always receives at least the current viewport width.
        page.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        page.setMinimumHeight(0)
        self.setWidget(page)
        self._schedule_sync()

    def _schedule_sync(self):
        if self._sync_pending or self._syncing:
            return
        self._sync_pending = True
        QTimer.singleShot(0, self._sync_page_geometry)

    def _sync_page_geometry(self):
        self._sync_pending = False
        if self.page is None or self._syncing:
            return
        self._syncing = True
        try:
            layout = self.page.layout()
            # Clear the size imposed by the previous viewport before measuring
            # the current layout. Otherwise Qt can keep an old scrollbar
            # visible and report a stale minimum width during a transition.
            if self.page.minimumSize() != QSize(0, 0):
                self.page.setMinimumSize(0, 0)
            if layout is not None:
                layout.activate()
            # A page can change its minimum size after construction. The
            # Agent page is a common example: expanding the plan, trace, or
            # connection panels changes the layout height after the host was
            # created. Measure the active layout each time so siblings keep
            # their own rectangle instead of being compressed into one.
            layout_min_width = layout.minimumSize().width() if layout is not None else 0
            layout_min_height = layout.minimumSize().height() if layout is not None else 0
            dynamic_hint = self.page.minimumSizeHint()
            natural_width = max(
                self._intrinsic_min_width,
                layout_min_width,
                dynamic_hint.width(),
            )
            natural_height = max(
                self._intrinsic_min_height,
                layout_min_height,
                dynamic_hint.height(),
            )
            natural_size = QSize(natural_width, natural_height)
            if self.page.minimumSize() != natural_size:
                # Only change the minimum when it actually changed. Calling
                # updateGeometry on every resize can feed a QScrollArea resize
                # event back into this method indefinitely on Qt 5.
                self.page.setMinimumSize(natural_size)
                self.page.updateGeometry()
        finally:
            self._syncing = False

    def showEvent(self, event):
        super().showEvent(event)
        self._schedule_sync()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._schedule_sync()


class WelcomePage(QWidget):
    """Wisp-style welcome/empty state shown when no conversation is active."""

    def __init__(self, window):
        super().__init__()
        self.window = window
        layout = QVBoxLayout(self)
        layout.setContentsMargins(40, 60, 40, 40)
        layout.setSpacing(10)
        layout.setAlignment(Qt.AlignHCenter | Qt.AlignTop)

        logo = QLabel("TCR·pMHC")
        logo.setObjectName("welcomeLogo")
        logo.setAlignment(Qt.AlignHCenter)
        layout.addWidget(logo)
        sub = QLabel("肿瘤抗原肽研究工作台")
        sub.setObjectName("welcomeSublogo")
        sub.setAlignment(Qt.AlignHCenter)
        layout.addWidget(sub)
        layout.addSpacing(26)

        hero = QLabel("有数据集、问题，还是想解读一篇论文？")
        hero.setObjectName("welcomeHero")
        hero.setAlignment(Qt.AlignHCenter)
        hero.setWordWrap(True)
        layout.addWidget(hero)
        hint = QLabel("抽取非突变肽信息、核对证据链、训练来源分类器——全部在本地完成。")
        hint.setObjectName("muted")
        hint.setAlignment(Qt.AlignHCenter)
        hint.setWordWrap(True)
        layout.addWidget(hint)
        layout.addSpacing(22)

        # Starter prompt cards: the mainstream empty-state convention. Clicking
        # one opens a fresh conversation with the prompt prefilled and sends it.
        cards_grid = QGridLayout()
        cards_grid.setSpacing(10)
        suggestions = (
            ("🔎", "检索一篇文献", "帮我随便找一篇肿瘤抗原肽相关的文献，先展示给我看"),
            ("🧬", "整理肽信息", "收集一篇文章的肽信息，并标出证据出处"),
            ("📊", "生成图表", "把当前数据里的肽来源分布做一张柱状图并导出"),
            ("📄", "导出报告", "把最近的检索结果整理成一份 Word 报告"),
        )
        for i, (icon, title, prompt) in enumerate(suggestions):
            card = QToolButton()
            card.setObjectName("starterCard")
            card.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            card.setText(f"{icon}  {title}")
            card.setToolTip(prompt)
            card.setCursor(Qt.PointingHandCursor)
            card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            card.setMinimumHeight(46)
            card.clicked.connect(lambda _c=False, p=prompt: self._launch_prompt(p))
            cards_grid.addWidget(card, i // 2, i % 2)
        cards_host = QWidget()
        cards_host.setMaximumWidth(620)
        cards_host.setLayout(cards_grid)
        layout.addWidget(cards_host, alignment=Qt.AlignHCenter)
        layout.addSpacing(16)

        tip_text = QLabel(
            "在对话里输入 @ 附加论文或证据，# 引用会话，/ 调用技能（如 /抽取肽信息）。"
        )
        tip_text.setObjectName("welcomeTipText")
        tip_text.setAlignment(Qt.AlignHCenter)
        tip_text.setWordWrap(True)
        layout.addWidget(tip_text)
        layout.addStretch(1)

    def _launch_prompt(self, prompt: str):
        """Open a new conversation and run a starter prompt."""
        window = self.window
        window.create_new_session()
        page = getattr(window, "agent_page", None)
        if page is None:
            return
        page.scope.setPlainText(prompt)
        page.run()


class ContextPanel(QWidget):
    """Right-side dock, primarily used to open files produced in a conversation."""

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.settings = QSettings("TCR-pMHC", "Workbench")
        self.setObjectName("contextPanel")
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Compact header with an explicit close control.  The main window
        # keeps a slim re-open rail so hiding this panel is reversible.
        header = QFrame()
        header.setObjectName("contextHeader")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(12, 8, 8, 8)
        header_layout.setSpacing(6)
        titles = QVBoxLayout()
        titles.setSpacing(0)
        title = QLabel("会话文件")
        title.setObjectName("contextHeaderTitle")
        subtitle = QLabel("打开当前对话产生的文件")
        subtitle.setObjectName("contextHeaderSubtitle")
        titles.addWidget(title)
        titles.addWidget(subtitle)
        header_layout.addLayout(titles, 1)
        self.close_button = QToolButton()
        self.close_button.setText("×")
        self.close_button.setObjectName("contextCloseButton")
        self.close_button.setToolTip("关闭右侧面板")
        self.close_button.setCursor(Qt.PointingHandCursor)
        self.close_button.clicked.connect(lambda: window.set_context_panel_visible(False))
        header_layout.addWidget(self.close_button)
        root.addWidget(header)

        self.tabs = QTabWidget()
        self.tabs.setObjectName("contextTabs")
        self.evidence_page = self._build_evidence_page()
        self.data_page = self._build_data_page()
        self.files_page = self._build_files_page()
        self.settings_page = self._build_settings_page()
        self.tabs.addTab(self.files_page, "文件")
        self.tabs.addTab(self.evidence_page, "证据")
        self.tabs.addTab(self.data_page, "数据")
        self.tabs.addTab(self.settings_page, "设置")
        self.tabs.setCurrentWidget(self.files_page)
        root.addWidget(self.tabs)
        self.refresh_files()

    def _scroll(self, widget):
        area = QScrollArea()
        area.setFrameShape(QFrame.NoFrame)
        area.setWidgetResizable(True)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        area.setWidget(widget)
        return area

    def _section(self, title):
        label = QLabel(title)
        label.setObjectName("contextSection")
        return label

    def _card(self, heading, body):
        card = QGroupBox()
        card.setObjectName("contextCard")
        box = QVBoxLayout(card)
        box.setContentsMargins(10, 8, 10, 10)
        box.setSpacing(4)
        h = QLabel(heading)
        h.setObjectName("contextCardTitle")
        box.addWidget(h)
        b = QLabel(body)
        b.setObjectName("muted")
        b.setWordWrap(True)
        b.setTextInteractionFlags(Qt.TextSelectableByMouse)
        box.addWidget(b)
        return card

    # ---------- Evidence ----------
    def _build_evidence_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        layout.addWidget(self._section("证据锚定等级"))
        layout.addWidget(self._card(
            "强锚定 · anchored",
            "引文里直接出现这条肽的序列，等于白纸黑字点名，是最硬的对应证据。",
        ))
        layout.addWidget(self._card(
            "编号回指 · row_id_only",
            "没写全序列，但有唯一行号或化合物编号能回指表格，同样可靠。",
        ))
        layout.addWidget(self._card(
            "弱关联 · weak",
            "既没序列也没编号，只有来源词，无法确认归属，不进入自动通道。",
        ))
        note = QLabel("成熟期只有前两档自动放行；弱关联一律弃权转人工。")
        note.setObjectName("contextNote")
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addStretch(1)
        return self._scroll(page)

    # ---------- Data ----------
    def _build_data_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        layout.addWidget(self._section("数据概览"))
        stats = (
            f"数据根目录：{DATA_ROOT}\n"
            f"数据库：{get_database_path()}"
        )
        layout.addWidget(self._card("存储位置", stats))
        layout.addWidget(self._card(
            "记录规模",
            "主表约 84.5 万条候选记录 + SQLite 文献层，default 视图已合并检索。",
        ))
        layout.addWidget(button("打开数据检索页", self._open_data_route))
        layout.addStretch(1)
        return self._scroll(page)

    def _open_data_route(self):
        self.window.open_route("data")

    # ---------- Files ----------
    _FILE_SUFFIXES = {
        ".json", ".csv", ".tsv", ".xlsx", ".xls", ".docx", ".txt",
        ".pdf", ".md", ".png", ".jpg", ".jpeg", ".zip",
    }

    def _build_files_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        layout.addWidget(self._section("当前会话文件"))

        intro = QLabel("这里列出当前对话产生或引用的本地文件。双击文件即可打开。")
        intro.setObjectName("muted")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        self.files_hint = QLabel("尚未扫描会话文件。")
        self.files_hint.setObjectName("contextNote")
        self.files_hint.setWordWrap(True)
        layout.addWidget(self.files_hint)

        self.files_list = QListWidget()
        self.files_list.setObjectName("contextFileList")
        self.files_list.setCursor(Qt.PointingHandCursor)
        self.files_list.itemDoubleClicked.connect(lambda _item: self._open_selected_file())
        layout.addWidget(self.files_list, 1)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        for label, slot in (
            ("打开选中", self._open_selected_file),
            ("所在文件夹", self._open_selected_file_dir),
            ("刷新", self.refresh_files),
        ):
            action_button = button(label, slot)
            action_button.setObjectName("secondaryButton")
            actions.addWidget(action_button)
        layout.addLayout(actions)

        layout.addWidget(self._section("通用工作区"))
        workspace_actions = QHBoxLayout()
        workspace_actions.setSpacing(6)
        for label, slot in (
            ("新建脚本", self._create_workspace_script),
            ("打开工作区", self._open_workspace_dir),
        ):
            workspace_button = button(label, slot)
            workspace_button.setObjectName("secondaryButton")
            workspace_actions.addWidget(workspace_button)
        layout.addLayout(workspace_actions)
        undo_button = button("撤销上次修改", self._undo_last_change)
        undo_button.setObjectName("secondaryButton")
        layout.addWidget(undo_button)

        layout.addWidget(self._section("常用目录"))
        results_button = button("打开结果目录", self._open_results_dir)
        results_button.setObjectName("secondaryButton")
        layout.addWidget(results_button)
        data_button = button("打开数据目录", self._open_data_dir)
        data_button.setObjectName("secondaryButton")
        layout.addWidget(data_button)
        layout.addStretch(1)
        return self._scroll(page)

    @staticmethod
    def _format_file_time(stamp):
        try:
            return time.strftime("%m-%d %H:%M", time.localtime(float(stamp)))
        except (OSError, TypeError, ValueError):
            return ""

    def _result_directories(self):
        """Return existing folders that may contain Agent result files."""
        candidates = []
        agent = getattr(self.window, "agent_page", None)
        resolver = getattr(agent, "_result_json_directory", None)
        if callable(resolver):
            try:
                resolved = resolver()
            except Exception:
                resolved = None
            if resolved:
                candidates.append(Path(resolved))
        candidates.extend([
            DATA_ROOT / "data" / "agent_results",
            Path.cwd() / "data" / "agent_results",
        ])
        local_root = os.getenv("LOCALAPPDATA")
        if local_root:
            candidates.append(Path(local_root) / "TCR-pMHC-Workbench" / "agent_results")

        directories = []
        seen = set()
        for candidate in candidates:
            try:
                path = Path(candidate).resolve()
                key = str(path).lower()
                if key in seen or not path.is_dir():
                    continue
                seen.add(key)
                directories.append(path)
            except (OSError, TypeError, ValueError):
                continue
        return directories

    def _add_candidate_path(self, candidates, value):
        text = str(value or "").strip()
        if not text:
            return
        if text.startswith("file://"):
            local = QUrl(text).toLocalFile()
            text = local or re.sub(r"^file://", "", text)
        text = text.strip("'\"<>[](){} ,;")
        if not text:
            return
        try:
            path = Path(text).expanduser()
        except (OSError, TypeError, ValueError):
            return
        if not path.is_absolute() or path.suffix.lower() not in self._FILE_SUFFIXES:
            return
        try:
            path = path.resolve()
        except (OSError, RuntimeError):
            pass
        if path.is_file():
            candidates.setdefault(str(path).lower(), path)

    def _scan_text_for_paths(self, text, candidates):
        value = str(text or "")
        if not value:
            return
        for match in re.findall(r"file:///[^\s)\]}\"'>]+", value, flags=re.IGNORECASE):
            self._add_candidate_path(candidates, match)
        pattern = (
            r"[A-Za-z]:[\\/][^\s)\]}\"'>]+?"
            r"\.(?:json|csv|tsv|xlsx|xls|docx|txt|pdf|md|png|jpe?g|zip)"
        )
        for match in re.findall(pattern, value, flags=re.IGNORECASE):
            self._add_candidate_path(candidates, match)

    def _walk_for_paths(self, value, candidates):
        if isinstance(value, dict):
            for item in value.values():
                self._walk_for_paths(item, candidates)
        elif isinstance(value, (list, tuple, set)):
            for item in value:
                self._walk_for_paths(item, candidates)
        elif value is not None:
            self._scan_text_for_paths(value, candidates)

    def refresh_files(self):
        """Refresh the file list from the active Agent conversation."""
        if not hasattr(self, "files_list"):
            return
        self.files_list.clear()
        candidates = {}
        agent = getattr(self.window, "agent_page", None)
        conversation_id = str(
            getattr(agent, "conversation_id", "")
            or getattr(agent, "active_run_conversation_id", "")
            or ""
        ).strip()
        conversation = None
        if conversation_id:
            try:
                conversation = get_agent_conversation(conversation_id, include_messages=True)
            except Exception:
                conversation = None
            if isinstance(conversation, dict):
                self._walk_for_paths(conversation.get("session_context", {}), candidates)
                for message in conversation.get("messages", []) or []:
                    self._walk_for_paths(message, candidates)
        last_details = getattr(agent, "last_result_details", None)
        if isinstance(last_details, dict):
            self._walk_for_paths(last_details, candidates)

        try:
            workspace_listing = workspace.list_directory("", recursive=True, limit=500)
            for entry in workspace_listing.get("entries", []) or []:
                if str(entry.get("type") or "") == "file":
                    try:
                        absolute = workspace.safe_path(
                            str(entry.get("path") or ""), base=workspace.ensure_workspace()
                        )
                        self._add_candidate_path(candidates, str(absolute))
                    except Exception:
                        continue
        except Exception:
            pass

        using_recent_fallback = not candidates
        if using_recent_fallback:
            for directory in self._result_directories():
                try:
                    entries = list(directory.iterdir())
                except OSError:
                    continue
                for entry in entries:
                    if entry.is_file() and entry.suffix.lower() in self._FILE_SUFFIXES:
                        self._add_candidate_path(candidates, str(entry))

        files = list(candidates.values())
        files.sort(key=lambda item: item.stat().st_mtime if item.exists() else 0, reverse=True)
        for path in files[:100]:
            stamp = self._format_file_time(path.stat().st_mtime) if path.exists() else ""
            item = QListWidgetItem(f"{path.name}  ·  {stamp}" if stamp else path.name)
            item.setData(Qt.UserRole, str(path))
            item.setToolTip(str(path))
            self.files_list.addItem(item)

        if conversation_id:
            title = str((conversation or {}).get("title") or conversation_id)
            self.files_hint.setText(
                f"当前会话：{title}。找到 {len(files)} 个文件，含工作区脚本与产物；双击打开。"
            )
        else:
            self.files_hint.setText(
                "尚未选择会话，当前显示工作区脚本、最近结果文件。点击左侧会话后可刷新为当前会话文件。"
            )

    def _selected_file_path(self):
        item = self.files_list.currentItem() if hasattr(self, "files_list") else None
        if item is None:
            return None
        path = Path(str(item.data(Qt.UserRole) or ""))
        return path if path.exists() else None

    def _open_selected_file(self):
        path = self._selected_file_path()
        if path is None:
            QMessageBox.information(self, "打开文件", "请先在列表中选择一个文件。")
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            QMessageBox.warning(self, "打开文件失败", str(path))

    def _open_selected_file_dir(self):
        path = self._selected_file_path()
        directory = path.parent if path is not None else (self._result_directories() or [DATA_ROOT])[0]
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory))):
            QMessageBox.warning(self, "打开目录失败", str(directory))

    def _open_results_dir(self):
        directories = self._result_directories()
        directory = directories[0] if directories else DATA_ROOT / "data" / "agent_results"
        if directory.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory)))
        else:
            QMessageBox.warning(self, "找不到目录", str(directory))

    def _create_workspace_script(self):
        name, ok = QInputDialog.getText(
            self, "新建工作区脚本", "脚本文件名（.py）：", text="agent_script.py"
        )
        if not ok or not str(name or "").strip():
            return
        filename = str(name).strip()
        if not filename.lower().endswith(".py"):
            filename += ".py"
        try:
            relative = f"scripts/{re.sub(r'[^A-Za-z0-9_.-]+', '_', filename)}"
            template = (
                "# -*- coding: utf-8 -*-\n"
                "\"\"\"Created by the Workbench general Agent workspace.\"\"\"\n\n"
                "def main():\n"
                "    print(\"hello from workspace\")\n\n\n"
                "if __name__ == \"__main__\":\n"
                "    main()\n"
            )
            created = workspace.write_file(relative, template)
        except Exception as exc:
            QMessageBox.warning(self, "创建脚本失败", str(exc))
            return
        self.refresh_files()
        self.window.statusBar().showMessage(f"已创建脚本：{created.get('path', relative)}", 5000)

    def _open_workspace_dir(self):
        path = workspace.ensure_workspace()
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            QMessageBox.warning(self, "打开工作区失败", str(path))

    def _undo_last_change(self):
        try:
            listing = workspace.list_snapshots(50)
        except Exception as exc:
            QMessageBox.warning(self, "撤销上次修改", f"读取快照失败：{exc}")
            return
        pending = [item for item in (listing.get("snapshots") or []) if not item.get("undone")]
        if not pending:
            QMessageBox.information(self, "撤销上次修改", "当前没有可撤销的修改。")
            return
        record = pending[0]
        answer = QMessageBox.question(
            self,
            "撤销上次修改",
            f"将把以下文件恢复到修改前状态：\n{record.get('path')}\n\n"
            f"修改原因：{record.get('reason')}　时间：{record.get('created_at')}\n\n继续？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        try:
            result = workspace.undo_last_change(str(record.get("path") or ""))
        except Exception as exc:
            QMessageBox.warning(self, "撤销失败", str(exc))
            return
        self.refresh_files()
        action = "已恢复" if result.get("existed") else "已移除新建文件"
        self.window.statusBar().showMessage(f"{action}：{result.get('path')}", 6000)

    def _open_data_dir(self):
        path = DATA_ROOT
        if path.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        else:
            QMessageBox.warning(self, "找不到目录", str(path))

    # ---------- Settings ----------
    def _build_settings_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        layout.addWidget(self._section("建议补充的设置"))

        # 0. Available skills
        skills = QGroupBox()
        skills.setObjectName("contextCard")
        sl = QVBoxLayout(skills)
        sl.setContentsMargins(10, 8, 10, 10)
        sl.setSpacing(4)
        sl.addWidget(self._tagged_title("可用技能", "Skills"))
        self.skills_list = QListWidget()
        self.skills_list.setMaximumHeight(180)
        self.skills_list.setToolTip("双击查看完整技能说明")
        self.skills_list.itemDoubleClicked.connect(
            lambda item: show_skill_detail(self, item.data(Qt.UserRole))
        )
        sl.addWidget(self.skills_list)
        self.skills_hint = QLabel()
        self.skills_hint.setObjectName("muted")
        self.skills_hint.setWordWrap(True)
        sl.addWidget(self.skills_hint)
        skill_actions = QHBoxLayout()
        skill_actions.addWidget(button("查看说明", self._show_skill_detail))
        skill_actions.addWidget(button("刷新", self._refresh_skills))
        skill_actions.addWidget(button("目录", self._open_skills_dir))
        sl.addLayout(skill_actions)
        self._refresh_skills()
        layout.addWidget(skills)

        # 1. Model profile + connectivity test
        profile = QGroupBox()
        profile.setObjectName("contextCard")
        pl = QVBoxLayout(profile)
        pl.setContentsMargins(10, 8, 10, 10)
        pl.setSpacing(4)
        pl.addWidget(self._tagged_title("模型配置与连接测试", "新增"))
        provider = str(self.settings.value("agent/provider", "codebestie") or "codebestie")
        model = str(self.settings.value("agent/model", "") or "").strip()
        protocol = str(self.settings.value("agent/protocol", "auto") or "auto")
        effort = str(self.settings.value("agent/reasoning_effort", "high") or "high")
        summary = QLabel(f"服务商：{provider}\n模型：{model or '（未设置）'}\n协议：{protocol}　推理：{effort}")
        summary.setObjectName("muted")
        summary.setWordWrap(True)
        summary.setTextInteractionFlags(Qt.TextSelectableByMouse)
        pl.addWidget(summary)
        pl.addWidget(button("测试连接", self._test_connection))
        layout.addWidget(profile)

        # 2. Session compaction
        compact = QGroupBox()
        compact.setObjectName("contextCard")
        cl = QVBoxLayout(compact)
        cl.setContentsMargins(10, 8, 10, 10)
        cl.addWidget(self._tagged_title("会话自动压缩", "新增"))
        self.compact_check = QCheckBox("长会话自动摘要以节省上下文")
        self.compact_check.setChecked(bool(self.settings.value("ui/auto_compact", True)))
        self.compact_check.toggled.connect(self._on_compact_toggled)
        cl.addWidget(self.compact_check)
        layout.addWidget(compact)

        # 3. Usage & storage stats
        usage = QGroupBox()
        usage.setObjectName("contextCard")
        ul = QVBoxLayout(usage)
        ul.setContentsMargins(10, 8, 10, 10)
        ul.addWidget(self._tagged_title("用量与存储统计", "新增"))
        self.usage_label = QLabel("点击刷新读取本地会话与记录统计。")
        self.usage_label.setObjectName("muted")
        self.usage_label.setWordWrap(True)
        ul.addWidget(self.usage_label)
        ul.addWidget(button("刷新统计", self._refresh_usage))
        layout.addWidget(usage)

        # 4. Runtime environment
        runtime = QGroupBox()
        runtime.setObjectName("contextCard")
        rl = QVBoxLayout(runtime)
        rl.setContentsMargins(10, 8, 10, 10)
        rl.addWidget(self._tagged_title("运行环境", "新增"))
        env = QLabel(
            f"Python：{sys.version.split()[0]}\n"
            f"代码根：{ROOT}\n"
            f"数据根：{DATA_ROOT}"
        )
        env.setObjectName("muted")
        env.setWordWrap(True)
        env.setTextInteractionFlags(Qt.TextSelectableByMouse)
        rl.addWidget(env)
        layout.addWidget(runtime)

        # 5. Theme & font
        theme = QGroupBox()
        theme.setObjectName("contextCard")
        tl = QVBoxLayout(theme)
        tl.setContentsMargins(10, 8, 10, 10)
        tl.addWidget(self._tagged_title("主题与字体", "新增"))
        font_row = QHBoxLayout()
        font_row.addWidget(QLabel("字号"))
        self.font_spin = QSpinBox()
        self.font_spin.setRange(9, 16)
        self.font_spin.setValue(int(self.settings.value("ui/font_size", 10)))
        self.font_spin.valueChanged.connect(self._on_font_changed)
        font_row.addWidget(self.font_spin)
        tl.addLayout(font_row)
        self.theme_check = QCheckBox("紧凑界面")
        self.theme_check.setChecked(bool(self.settings.value("ui/compact", False)))
        self.theme_check.toggled.connect(self._on_theme_toggled)
        tl.addWidget(self.theme_check)
        layout.addWidget(theme)

        note = QLabel("其余设置（语言、标签数据库、连接参数）仍在左侧「设置」页，未重复开发。")
        note.setObjectName("contextNote")
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addStretch(1)
        return self._scroll(page)

    def _tagged_title(self, text, tag):
        row = QWidget()
        box = QHBoxLayout(row)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(6)
        h = QLabel(text)
        h.setObjectName("contextCardTitle")
        box.addWidget(h)
        badge = QLabel(tag)
        badge.setObjectName("contextBadge")
        box.addWidget(badge)
        box.addStretch(1)
        return row

    def _test_connection(self):
        agent = getattr(self.window, "agent_page", None)
        if agent is None or not hasattr(agent, "test_connection"):
            QMessageBox.information(self, "连接测试", "请先在对话页完成连接配置。")
            return
        self.window.open_route("agent")
        agent.test_connection()

    def _on_compact_toggled(self, checked):
        self.settings.setValue("ui/auto_compact", bool(checked))

    def _refresh_usage(self):
        try:
            rows = list_agent_conversations(1000)
            count = len(rows) if isinstance(rows, list) else 0
            self.usage_label.setText(f"本地会话数：{count}\n数据库：{get_database_path()}")
        except Exception as exc:
            self.usage_label.setText(f"读取统计失败：{exc}")

    def _on_font_changed(self, size):
        self.settings.setValue("ui/font_size", int(size))
        app = QApplication.instance()
        if app is not None:
            font = app.font()
            font.setPointSize(int(size))
            app.setFont(font)

    def _on_theme_toggled(self, checked):
        self.settings.setValue("ui/compact", bool(checked))

    def _refresh_skills(self):
        root = skills_root()
        loaded = load_skills(root)
        self.skills_list.clear()
        for skill in loaded:
            name = str(skill.get("name") or skill.get("skill_id") or "技能")
            description = str(skill.get("description") or "")
            item = QListWidgetItem(f"{name}\n{description}")
            item.setData(Qt.UserRole, skill)
            item.setToolTip(
                f"{name} · {skill.get('skill_id', '')}\n{description}\n\n双击查看完整说明"
            )
            self.skills_list.addItem(item)
        self.skills_hint.setText(f"共 {len(loaded)} 项可用技能，双击查看说明。")

    def _show_skill_detail(self):
        item = self.skills_list.currentItem()
        if item is None:
            QMessageBox.information(self, "技能详情", "请先选择一个技能。")
            return
        show_skill_detail(self, item.data(Qt.UserRole))

    def _open_skills_dir(self):
        path = skills_root()
        if path.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        else:
            QMessageBox.warning(self, "找不到技能目录", str(path))


class EntityPage(QWidget):
    """Read-only cross-paper entity view backed by the domain tools.

    This page does not call a model: the observations and the normalized field
    matrix come straight from the curation database, so what the user sees is
    exactly what the Agent sees when it calls the same tools.
    """

    STATUS_LABELS = {
        "consistent": "多处一致",
        "single_source": "仅一处",
        "conflicting": "取值冲突",
        "granularity_gap": "粒度不同",
        "varying": "表述差异",
        "missing": "未报告",
    }

    def __init__(self, window):
        super().__init__()
        self.window = window
        self.current_result = None
        self.current_diff = None
        self.current_peptide = ""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(10)
        title = QLabel("跨文献实体视图")
        title.setObjectName("pageTitle")
        layout.addWidget(title)
        subtitle = QLabel(
            "按肽序列聚合所有文献中的观察，先归一化再判定差异。"
            "“取值冲突”需要人工判定；“粒度不同”和“表述差异”不等于结论矛盾。"
        )
        subtitle.setObjectName("muted")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        search_row = QHBoxLayout()
        self.entity_query = QLineEdit()
        self.entity_query.setPlaceholderText("输入肽序列、实体 ID，或将文献中的序列连同注释粘贴进来，如 SIINFEKL (OVA)")
        self.entity_query.returnPressed.connect(self.query_entity)
        search_row.addWidget(self.entity_query, 1)
        query_button = button("查询实体", self.query_entity)
        query_button.setObjectName("primaryButton")
        search_row.addWidget(query_button)
        example = button("示例 SIINFEKL", lambda: (self.entity_query.setText("SIINFEKL"), self.query_entity()))
        example.setObjectName("secondaryButton")
        search_row.addWidget(example)
        layout.addLayout(search_row)

        self.entity_summary = QLabel("输入肽序列开始查询。")
        self.entity_summary.setObjectName("muted")
        self.entity_summary.setWordWrap(True)
        layout.addWidget(self.entity_summary)

        splitter = QSplitter(Qt.Vertical)
        obs_widget = QWidget()
        obs_layout = QVBoxLayout(obs_widget)
        obs_layout.setContentsMargins(0, 0, 0, 0)
        obs_layout.addWidget(QLabel("观察列表（一个实体 · N 条带出处的观察）"))
        self.obs_table = QTableWidget(0, 8)
        self.obs_table.setHorizontalHeaderLabels([
            "肽序列", "研究 ID", "年份", "期刊", "分类", "状态", "MHC/HLA", "证据 ID",
        ])
        for column, width in enumerate([92, 165, 84, 120, 148, 72, 100, 150]):
            self.obs_table.setColumnWidth(column, width)
        self.obs_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.obs_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.obs_table.horizontalHeader().setStretchLastSection(True)
        self.obs_table.setMinimumHeight(210)
        obs_layout.addWidget(self.obs_table, 1)
        splitter.addWidget(obs_widget)

        diff_widget = QWidget()
        diff_layout = QVBoxLayout(diff_widget)
        diff_layout.setContentsMargins(0, 0, 0, 0)
        diff_layout.addWidget(QLabel("字段差异矩阵（归一化后）"))
        self.diff_table = QTableWidget(0, 6)
        self.diff_table.setHorizontalHeaderLabels([
            "字段", "判定", "取值数", "覆盖观察", "缺失", "主要取值（含出处数）",
        ])
        for column, width in enumerate([150, 90, 62, 78, 52, 240]):
            self.diff_table.setColumnWidth(column, width)
        self.diff_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.diff_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.diff_table.horizontalHeader().setStretchLastSection(True)
        self.diff_table.setMinimumHeight(210)
        diff_layout.addWidget(self.diff_table, 1)
        splitter.addWidget(diff_widget)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 1)
        layout.addWidget(splitter, 1)

        actions = QHBoxLayout()
        self.export_button = button("导出对照 Excel", self.export_entity_excel)
        self.export_button.setObjectName("secondaryButton")
        self.export_button.setEnabled(False)
        actions.addWidget(self.export_button)
        self.ask_button = button("交给 Agent 分析", self.ask_agent_about_entity)
        self.ask_button.setObjectName("secondaryButton")
        self.ask_button.setEnabled(False)
        actions.addWidget(self.ask_button)
        actions.addStretch()
        layout.addLayout(actions)

    def _fill_table(self, table: QTableWidget, rows: list[list[str]]):
        table.setRowCount(len(rows))
        for row_index, values in enumerate(rows):
            for col_index, value in enumerate(values):
                item = QTableWidgetItem(str(value or ""))
                item.setToolTip(str(value or ""))
                table.setItem(row_index, col_index, item)
        table.resizeRowsToContents()

    def query_entity(self):
        text = self.entity_query.text().strip()
        if not text:
            QMessageBox.warning(self, "缺少查询", "请输入肽序列或实体 ID。")
            return
        try:
            listed = domain_tools.list_entity_observations(text, limit=200)
            if not listed.get("matched"):
                candidates = listed.get("candidates") or []
                detail = ""
                if candidates:
                    detail = "\n候选：" + "、".join(
                        str(item.get("sequence") or item.get("entity_id") or "") for item in candidates[:8]
                    )
                self.entity_summary.setText(f"没有匹配到实体：{text}{detail}")
                self.current_result = None
                self.current_diff = None
                self.export_button.setEnabled(False)
                self.ask_button.setEnabled(False)
                self._fill_table(self.obs_table, [])
                self._fill_table(self.diff_table, [])
                return
            entity = listed.get("entity") or {}
            entity_id = str(entity.get("entity_id") or "")
            self.current_peptide = str(entity.get("sequence") or text)
            diff = domain_tools.diff_entity_across_studies(entity_id=entity_id)
            self.current_result = listed
            self.current_diff = diff
            obs_rows = []
            for item in listed.get("observations") or []:
                obs_rows.append([
                    str(entity.get("sequence") or ""),
                    str(item.get("study_id") or ""),
                    str(item.get("year") or ""),
                    str(item.get("journal") or ""),
                    str(item.get("primary_class") or ""),
                    "已发布" if item.get("published") else str(item.get("review_status") or ""),
                    str(item.get("mhc_allele") or ""),
                    ", ".join(list(item.get("evidence_ids") or [])[:3]),
                ])
            self._fill_table(self.obs_table, obs_rows)
            diff_rows = []
            for field in diff.get("fields") or []:
                values = "；".join(
                    f"{str(item.get('value') or '')[:70]} ×{item.get('count', 0)}"
                    for item in (field.get("values") or [])[:4]
                )
                diff_rows.append([
                    f"{field.get('label') or field.get('field') or ''} ({field.get('field') or ''})",
                    self.STATUS_LABELS.get(str(field.get("status") or ""), str(field.get("status") or "")),
                    str(field.get("distinct_values") or 0),
                    str(field.get("covered_observations") or 0),
                    str(field.get("missing_count") or 0),
                    values,
                ])
            self._fill_table(self.diff_table, diff_rows)
            conflicts = ", ".join(diff.get("conflict_fields") or []) or "无"
            gaps = ", ".join(diff.get("granularity_fields") or []) or "无"
            self.entity_summary.setText(
                f"{self.current_peptide} · {entity_id} · "
                f"{listed.get('observation_count', 0)} 条观察 / {listed.get('study_count', 0)} 篇研究；"
                f"取值冲突：{conflicts}；粒度不同：{gaps}。"
            )
            self.export_button.setEnabled(True)
            self.ask_button.setEnabled(True)
        except Exception as exc:
            self.entity_summary.setText(f"查询失败：{exc}")
            self.window.statusBar().showMessage(f"实体查询失败：{exc}", 6000)

    def _export_rows(self):
        obs_rows = [[
            "肽序列", "研究 ID", "年份", "期刊", "分类", "审核状态", "MHC/HLA", "证据 ID",
        ]]
        for row_index in range(self.obs_table.rowCount()):
            obs_rows.append([
                self.obs_table.item(row_index, col).text() if self.obs_table.item(row_index, col) else ""
                for col in range(self.obs_table.columnCount())
            ])
        diff_rows = [["字段", "判定", "取值数", "覆盖观察", "缺失", "主要取值"]]
        for row_index in range(self.diff_table.rowCount()):
            diff_rows.append([
                self.diff_table.item(row_index, col).text() if self.diff_table.item(row_index, col) else ""
                for col in range(self.diff_table.columnCount())
            ])
        return obs_rows, diff_rows

    def export_entity_excel(self):
        if not self.current_result:
            return
        obs_rows, diff_rows = self._export_rows()
        safe_name = re.sub(r"[^A-Za-z0-9\u4e00-\u9fff_-]+", "_", self.current_peptide)[:60] or "entity"
        try:
            result = general_tools.export_xlsx(
                path=f"reports/实体对照_{safe_name}.xlsx",
                title=f"{self.current_peptide} 跨文献实体对照",
                sheets=[
                    {"name": "观察列表", "rows": obs_rows},
                    {"name": "字段差异", "rows": diff_rows},
                ],
            )
            self.window.statusBar().showMessage(f"已导出：{result['path']}", 6000)
        except Exception as exc:
            QMessageBox.warning(self, "导出失败", str(exc))

    def ask_agent_about_entity(self):
        if not self.current_result:
            return
        question = (
            f"请分析 {self.current_peptide} 的跨文献实体对照结果："
            "哪些字段是真冲突、哪些只是归一化粒度或措辞差异？"
            "对每一处冲突给出应保留的原始表述、出处和人工复核建议。"
        )
        page = getattr(self.window, "agent_page", None)
        if page is not None:
            page.scope.setPlainText(question)
            self.window.open_route("agent")


class FullTextDialog(QDialog):
    """FTS5 search dialog so the UI is not limited to LIKE substring filters."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("全文检索（FTS5）")
        self.resize(980, 560)
        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        self.query = QLineEdit()
        self.query.setPlaceholderText("词、短语、序列、HLA 等位基因，如 HLA-A*02:01 或 granzyme B")
        self.query.returnPressed.connect(self.search)
        row.addWidget(self.query, 1)
        self.mode = QComboBox()
        for label, value in (("短语", "phrase"), ("任意词", "any"), ("全部词", "all"), ("前缀", "prefix")):
            self.mode.addItem(label, value)
        row.addWidget(self.mode)
        search_button = button("检索", self.search)
        search_button.setObjectName("primaryButton")
        row.addWidget(search_button)
        layout.addLayout(row)
        self.summary = QLabel(
            "索引覆盖候选观察的全部 payload 字段、研究标题/期刊与肽序列；少于 3 字符自动退回子串匹配。"
        )
        self.summary.setObjectName("muted")
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["肽序列", "研究 ID", "分类", "来源", "期刊", "命中片段 / 证据"])
        for column, width in enumerate([110, 165, 150, 110, 130, 300]):
            self.table.setColumnWidth(column, width)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table, 1)
        actions = QHBoxLayout()
        export_button = button("导出 Excel", self.export_results)
        export_button.setObjectName("secondaryButton")
        actions.addWidget(export_button)
        actions.addStretch()
        actions.addWidget(button("关闭", self.accept))
        layout.addLayout(actions)

    def search(self):
        text = self.query.text().strip()
        if not text:
            QMessageBox.warning(self, "缺少查询词", "请输入检索词。")
            return
        try:
            result = domain_tools.search_peptides_fulltext(
                text, limit=200, mode=self.mode.currentData() or "phrase"
            )
        except Exception as exc:
            QMessageBox.warning(self, "检索失败", str(exc))
            return
        rows = result.get("records") or []
        self.table.setRowCount(len(rows))
        for index, item in enumerate(rows):
            values = [
                str(item.get("sequence") or ""),
                str(item.get("study_id") or ""),
                str(item.get("primary_class") or ""),
                str(item.get("source") or ""),
                str(item.get("journal") or ""),
                f"{item.get('snippet') or ''} [{', '.join(item.get('evidence_ids') or [])[:80]}]",
            ]
            for col, value in enumerate(values):
                cell = QTableWidgetItem(value)
                cell.setToolTip(value)
                self.table.setItem(index, col, cell)
        self.summary.setText(
            f"“{text}” · {result.get('engine')} · {result.get('count')} 条 / 索引 {result.get('index_documents')} 条。"
            "结果是候选观察，正式结论仍需证据核验。"
        )

    def export_results(self):
        rows = [["肽序列", "研究 ID", "分类", "来源", "期刊", "命中片段 / 证据"]]
        for index in range(self.table.rowCount()):
            rows.append([
                self.table.item(index, col).text() if self.table.item(index, col) else ""
                for col in range(self.table.columnCount())
            ])
        try:
            result = general_tools.export_xlsx(
                title="全文检索结果",
                sheets=[{"name": "检索结果", "rows": rows}],
            )
            QMessageBox.information(self, "已导出", result["path"])
        except Exception as exc:
            QMessageBox.warning(self, "导出失败", str(exc))


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.settings = QSettings("TCR-pMHC", "Workbench")
        self.language = str(self.settings.value("language", "zh") or "zh").lower()
        if self.language not in {"zh", "en"}:
            self.language = "zh"
        self._applying_language = False
        self.setWindowTitle("肿瘤抗原肽数据库智能工作台")
        self.resize(1380, 860)
        saved_geometry = self.settings.value("window/geometry")
        if saved_geometry:
            restored = self.restoreGeometry(saved_geometry)
            # Offscreen smoke tests and interrupted window-manager restores
            # can persist a tiny placeholder geometry (for example 50x50).
            # Restoring that value hides the fixed stop action and makes the
            # running task appear impossible to control.  Treat undersized
            # geometry as invalid and return to the normal workbench size.
            if not restored or self.width() < 800 or self.height() < 500:
                self.resize(1380, 860)
        self.route_pages = {}
        self.route_hosts = {}
        self.route_buttons = {}
        self.route_groups = {}
        self.stack = QStackedWidget()
        self.stack.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

        # ---------- Top menu bar ----------
        self._build_menu_bar()

        # ---------- Left sidebar: sessions + workspace ----------
        self.sidebar = QFrame()
        self.sidebar.setObjectName("navigationSidebar")
        self.sidebar.setFixedWidth(268)
        side_root = QVBoxLayout(self.sidebar)
        side_root.setContentsMargins(0, 0, 0, 0)
        side_root.setSpacing(0)

        proj = QFrame()
        proj.setObjectName("sideProject")
        proj_layout = QHBoxLayout(proj)
        proj_layout.setContentsMargins(14, 12, 14, 12)
        back = QToolButton()
        back.setText("‹")
        back.setObjectName("sideProjectBack")
        proj_name = QLabel("研究工作台")
        proj_name.setObjectName("sideProjectName")
        chevron = QToolButton()
        chevron.setText("⌄")
        chevron.setObjectName("sideProjectBack")
        proj_layout.addWidget(back)
        proj_layout.addWidget(proj_name, 1)
        proj_layout.addWidget(chevron)
        side_root.addWidget(proj)

        quick = QWidget()
        quick_layout = QVBoxLayout(quick)
        quick_layout.setContentsMargins(8, 6, 8, 6)
        quick_layout.setSpacing(1)
        self.new_session_button = QPushButton("＋  新建会话")
        self.new_session_button.setObjectName("sideQuickNew")
        self.new_session_button.setCursor(Qt.PointingHandCursor)
        self.new_session_button.clicked.connect(_safe_button_slot(self.create_new_session))
        quick_layout.addWidget(self.new_session_button)
        # Data search is a primary destination, not a buried workspace page.
        # It sits directly above Settings so it stays visible in the session
        # view (the main page) instead of requiring a tab switch.
        for label, slot, route in (("⌕  搜索", self.focus_session_search, None),
                                  ("▤  工作区", self.show_workspace_view, None),
                                  ("▦  数据检索", lambda: self.open_route("data"), "data"),
                                  ("⚙  设置", lambda: self.open_route("settings"), None)):
            item = QPushButton(label)
            item.setObjectName("sideQuickItem")
            item.setCursor(Qt.PointingHandCursor)
            item.clicked.connect(_safe_button_slot(slot))
            if route:
                item.setProperty("route", route)
                item.setProperty("primaryNav", True)
                self.route_buttons[route] = item
            quick_layout.addWidget(item)
        side_root.addWidget(quick)

        # Session / workspace view tabs
        tabs = QWidget()
        tabs_layout = QHBoxLayout(tabs)
        tabs_layout.setContentsMargins(14, 8, 14, 8)
        tabs_layout.setSpacing(6)
        self.session_tab = QPushButton("会话")
        self.workspace_tab = QPushButton("工作区")
        for tab in (self.session_tab, self.workspace_tab):
            tab.setObjectName("sideViewTab")
            tab.setCheckable(True)
            tab.setCursor(Qt.PointingHandCursor)
        self.session_tab.setChecked(True)
        self.session_tab.clicked.connect(_safe_button_slot(self.show_session_view))
        self.workspace_tab.clicked.connect(_safe_button_slot(self.show_workspace_view))
        tabs_layout.addWidget(self.session_tab)
        tabs_layout.addWidget(self.workspace_tab)
        side_root.addWidget(tabs)

        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        side_root.addWidget(scroll, 1)

        # Session view
        self.session_view = QWidget()
        session_layout = QVBoxLayout(self.session_view)
        session_layout.setContentsMargins(8, 0, 8, 8)
        session_layout.setSpacing(2)
        self.session_search_edit = QLineEdit()
        self.session_search_edit.setObjectName("sideSessionSearch")
        self.session_search_edit.setPlaceholderText("搜索会话")
        self.session_search_edit.textChanged.connect(self._filter_session_list)
        session_layout.addWidget(self.session_search_edit)
        self.session_list = QListWidget()
        self.session_list.setObjectName("sideSessionList")
        self.session_list.setCursor(Qt.PointingHandCursor)
        self.session_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.session_list.setWordWrap(True)
        self.session_list.itemClicked.connect(self._on_session_clicked)
        session_layout.addWidget(self.session_list, 1)

        # Workspace view (existing routes)
        self.workspace_view = QWidget()
        workspace_layout = QVBoxLayout(self.workspace_view)
        workspace_layout.setContentsMargins(8, 0, 8, 8)
        workspace_layout.setSpacing(3)
        workspace_layout.setAlignment(Qt.AlignTop)

        self.left_view_stack = QStackedWidget()
        self.left_view_stack.setObjectName("leftViewStack")
        self.left_view_stack.addWidget(self.session_view)
        scroll.setWidget(self.left_view_stack)
        self.scroll_host = scroll
        self._workspace_layout = workspace_layout
        self._workspace_built = False

        # Register existing routes into the workspace layout
        self._workspace_target = workspace_layout
        self._register_route("dashboard", DashboardPage(self), "工作台", workspace_layout)
        self.import_page = ImportPage(self)
        self._register_route("import", self.import_page, "导入与待确认", workspace_layout)
        self.data_page = DataPage(self)
        self._register_route("data", self.data_page, "数据检索", workspace_layout, add_nav=False)
        self.entity_page = EntityPage(self)
        self._register_route("entities", self.entity_page, "跨文献实体视图", workspace_layout)
        self.agent_page = AgentPage(self)
        self._register_route("agent", self.agent_page, "对话", workspace_layout)
        self.pair_page = PairPage(self)
        self._register_route("pair", self.pair_page, "配对审核", workspace_layout)
        self.paper_page = PaperPage(self)
        self._register_route("paper", self.paper_page, "论文审核", workspace_layout)
        self._register_route("settings", SettingsPage(self), "设置", workspace_layout)

        self._add_navigation_group(
            "review_advanced", "评分与冲突", workspace_layout,
            [("score", "真实性评分", ScorePage(self)),
             ("conflicts", "冲突与重叠", None)],
            expanded=False,
        )
        self.review_queue_page = ReviewQueuePage(self)
        self.route_pages["conflicts"] = self.review_queue_page
        self.route_hosts["conflicts"] = ResponsivePageHost(self.review_queue_page)
        self.stack.addWidget(self.route_hosts["conflicts"])
        self.publication_page = PublicationPage(self)
        self._add_navigation_group(
            "operations", "发布与运维", workspace_layout,
            [("publication", "发布与审计", self.publication_page),
             ("tasks", "任务队列", None)],
            expanded=False,
        )
        self.tasks_page = TasksPage(self)
        self.route_pages["tasks"] = self.tasks_page
        self.route_hosts["tasks"] = ResponsivePageHost(self.tasks_page)
        self.stack.addWidget(self.route_hosts["tasks"])
        self.settings_page = self.route_pages["settings"]
        self._workspace_built = True
        self.left_view_stack.addWidget(self.workspace_view)

        side_foot = QFrame()
        side_foot.setObjectName("sideFoot")
        foot_layout = QHBoxLayout(side_foot)
        foot_layout.setContentsMargins(12, 8, 12, 8)
        foot_layout.setSpacing(8)
        avatar = QLabel("研")
        avatar.setObjectName("sideAvatar")
        avatar.setAlignment(Qt.AlignCenter)
        avatar.setFixedSize(30, 30)
        foot_layout.addWidget(avatar)
        account = QVBoxLayout()
        account.setSpacing(0)
        account_name = QLabel("研究工作台")
        account_name.setObjectName("sideAccountName")
        account.addWidget(account_name)
        account_sub = QLabel("本地工作区")
        account_sub.setObjectName("sideAccountSub")
        account.addWidget(account_sub)
        foot_layout.addLayout(account, 1)
        # Account overflow menu replaces the traditional File/View/Help menu bar.
        self.account_menu_button = QToolButton()
        self.account_menu_button.setObjectName("accountMenu")
        self.account_menu_button.setText("⋯")
        self.account_menu_button.setToolTip("更多")
        self.account_menu_button.setPopupMode(QToolButton.InstantPopup)
        self.account_menu_button.setCursor(Qt.PointingHandCursor)
        account_menu = QMenu(self.account_menu_button)
        account_menu.addAction("新建会话", self.create_new_session)
        account_menu.addAction("打开工作区", self.show_workspace_view)
        account_menu.addAction("打开工作区目录", self._open_workspace_root)
        account_menu.addSeparator()
        self._account_context_action = account_menu.addAction("右侧文件面板", self.toggle_context_panel)
        self._account_context_action.setCheckable(True)
        account_menu.addSeparator()
        account_menu.addAction("关于", self._show_about)
        account_menu.addAction("退出", self.close)
        self.account_menu_button.setMenu(account_menu)
        foot_layout.addWidget(self.account_menu_button)
        side_root.addWidget(side_foot)

        # ---------- Center: welcome + routed pages ----------
        self.center_stack = QStackedWidget()
        self.center_stack.setObjectName("centerStack")
        self.welcome_page = WelcomePage(self)
        self.center_stack.addWidget(self.welcome_page)
        self.center_stack.addWidget(self.stack)

        # ---------- Right: context dock ----------
        # Mainstream chat clients do not pin a third column by default; the
        # file/evidence panel stays available from the edge toggle or View menu.
        saved_visibility = self.settings.value("ui/context_panel_visible", False)
        if isinstance(saved_visibility, str):
            saved_visibility = saved_visibility.lower() in {"1", "true", "yes"}
        self._context_panel_visible = bool(saved_visibility)

        self.context_panel = ContextPanel(self)
        self.context_panel.setFixedWidth(320)
        self.context_dock = QFrame()
        self.context_dock.setObjectName("contextDock")
        dock_layout = QHBoxLayout(self.context_dock)
        dock_layout.setContentsMargins(0, 0, 0, 0)
        dock_layout.setSpacing(0)
        dock_layout.addWidget(self.context_panel)

        # A narrow rail remains when the dock is closed so it can be re-opened
        # without going through the menu.
        self.context_toggle = QToolButton()
        self.context_toggle.setObjectName("contextToggle")
        self.context_toggle.setCursor(Qt.PointingHandCursor)
        self.context_toggle.clicked.connect(_safe_button_slot(self.toggle_context_panel))

        root = QWidget()
        root_layout = QHBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)
        root_layout.addWidget(self.sidebar)
        root_layout.addWidget(self.center_stack, 1)
        root_layout.addWidget(self.context_dock)
        root_layout.addWidget(self.context_toggle)
        self.setCentralWidget(root)
        self.set_context_panel_visible(self._context_panel_visible, save=False)
        self._refresh_session_list()
        self.setStatusBar(QStatusBar())
        # Keep a stop action visible even when the paper page is scrolled or
        # its execution section is collapsed.  The paper page synchronizes
        # this button with its worker state.
        self.operation_stop_button = button("停止当前任务", self.stop_active_task)
        self.operation_stop_button.setObjectName("stopTaskButton")
        self.operation_stop_button.setEnabled(False)
        self.operation_stop_button.setToolTip("停止当前论文任务并保留已完成进度")
        # Keep long-running literature work visible even when the paper page
        # is scrolled.  The page-specific progress panel contains the same
        # detail, while these permanent widgets provide a stable stage and
        # ticking runtime for every route.
        self.operation_stage_label = QLabel(
            "Stage: Ready" if self.language == "en" else "阶段：就绪"
        )
        self.operation_stage_label.setObjectName("muted")
        self.operation_stage_label.setMinimumWidth(330)
        self.operation_runtime_label = QLabel(
            "Runtime: 00:00" if self.language == "en" else "运行时间：00:00"
        )
        self.operation_runtime_label.setObjectName("muted")
        self.operation_runtime_label.setMinimumWidth(110)
        # The status bar remains as a lightweight message surface, but the
        # engineering widgets (stage/runtime/stop) are no longer permanently
        # pinned: mainstream chat clients keep progress inside the transcript
        # and the composer. Objects stay alive for pages that still sync them.
        self.operation_stop_button.hide()
        self.operation_stage_label.hide()
        self.operation_runtime_label.hide()
        self.statusBar().showMessage("就绪")
        self._install_chat_shortcuts()
        # Keep the welcome empty-state on first launch; sessions/routes are
        # entered from the left dock.  apply_language still runs so existing
        # translated widgets are initialised correctly.
        self.apply_language()

    def _register_route(self, route: str, page: QWidget, label: str, sidebar_layout: QVBoxLayout,
                        add_nav: bool = True):
        self.route_pages[route] = page
        self.route_hosts[route] = ResponsivePageHost(page)
        self.stack.addWidget(self.route_hosts[route])
        if not add_nav:
            # The page still needs a stack host and a route entry; only its
            # duplicate button inside the workspace list is suppressed.
            return
        item = QPushButton(label)
        item.setObjectName("navItem")
        item.setProperty("route", route)
        item.setCursor(Qt.PointingHandCursor)
        item.clicked.connect(lambda _checked=False, value=route: self.open_route(value))
        sidebar_layout.addWidget(item)
        self.route_buttons[route] = item

    def _add_navigation_group(self, key, title, sidebar_layout, routes, expanded=False):
        saved = self.settings.value(f"navigation/{key}", expanded)
        if isinstance(saved, str):
            saved = saved.lower() in {"1", "true", "yes"}
        group = NavigationGroup(key, title, bool(saved), self.sidebar)
        group.toggled.connect(self._save_navigation_group)
        sidebar_layout.addWidget(group)
        self.navigation_groups = getattr(self, "navigation_groups", {})
        self.navigation_groups[key] = group
        for route, label, page in routes:
            if page is not None:
                self.route_pages[route] = page
                self.route_hosts[route] = ResponsivePageHost(page)
                self.stack.addWidget(self.route_hosts[route])
            item = group.add_route(label, route, lambda _checked=False, value=route: self.open_route(value))
            self.route_buttons[route] = item
            self.route_groups[route] = group

    def _save_navigation_group(self, key, expanded):
        self.settings.setValue(f"navigation/{key}", bool(expanded))

    # ---------------- Three-column shell helpers ----------------
    def toggle_context_panel(self):
        """Toggle the right-side conversation-file panel."""
        self.set_context_panel_visible(not getattr(self, "_context_panel_visible", True))

    def set_context_panel_visible(self, visible, *, save=True):
        """Show or hide the right dock and keep the re-open control in sync."""
        visible = bool(visible)
        self._context_panel_visible = visible
        if hasattr(self, "context_dock"):
            self.context_dock.setVisible(visible)
        if hasattr(self, "context_toggle"):
            self.context_toggle.setVisible(not visible)
            self.context_toggle.setText("›" if not visible else "‹")
            self.context_toggle.setToolTip(
                "显示右侧文件面板" if not visible else "隐藏右侧文件面板"
            )
        for attr in ("view_context_action", "_account_context_action"):
            action = getattr(self, attr, None)
            if action is not None and action.isCheckable():
                action.setChecked(visible)
        if visible:
            panel = getattr(self, "context_panel", None)
            if panel is not None and hasattr(panel, "refresh_files"):
                panel.refresh_files()
        if save:
            self.settings.setValue("ui/context_panel_visible", visible)

    def _open_workspace_root(self):
        path = workspace.ensure_workspace()
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            self.statusBar().showMessage(f"无法打开工作区目录：{path}", 5000)

    def _build_menu_bar(self):
        menubar = self.menuBar()
        menubar.setObjectName("appMenuBar")
        file_menu = menubar.addMenu("文件")
        file_menu.addAction("新建会话", self.create_new_session)
        file_menu.addAction("打开工作区", self.show_workspace_view)
        file_menu.addAction("打开工作区目录", self._open_workspace_root)
        file_menu.addSeparator()
        file_menu.addAction("退出", self.close)
        view_menu = menubar.addMenu("视图")
        view_menu.addAction("会话视图", self.show_session_view)
        view_menu.addAction("工作区视图", self.show_workspace_view)
        self.view_context_action = view_menu.addAction("右侧文件面板", self.toggle_context_panel)
        self.view_context_action.setCheckable(True)
        self.view_context_action.setChecked(False)
        help_menu = menubar.addMenu("帮助")
        help_menu.addAction("关于", self._show_about)
        # Mainstream clients keep these actions in the sidebar account menu,
        # not in a traditional File/View/Help bar. The object stays alive so
        # view_context_action and existing callers remain valid.
        menubar.hide()

    def _show_about(self):
        QMessageBox.information(
            self, "关于",
            "肿瘤抗原肽研究工作台\n\n"
            "对话式工作台：左侧会话与工作区、主区对话、右侧按需文件面板。\n"
            "Enter 发送 · Shift+Enter 换行 · Esc 停止 · Ctrl+N 新建会话。\n"
            "数据检索在左侧主导航（设置上方），其余领域功能页与配置在「工作区」。",
        )

    def show_session_view(self):
        self.session_tab.setChecked(True)
        self.workspace_tab.setChecked(False)
        self.left_view_stack.setCurrentWidget(self.session_view)
        self._refresh_session_list()

    def show_workspace_view(self):
        self.session_tab.setChecked(False)
        self.workspace_tab.setChecked(True)
        self.left_view_stack.setCurrentWidget(self.workspace_view)

    def focus_session_search(self):
        self.show_session_view()
        self.session_search_edit.setFocus()

    def _refresh_session_list(self):
        try:
            rows = list_agent_conversations(100)
        except Exception:
            rows = []
        if not rows:
            rows = [{"conversation_id": "", "title": "新对话", "status": "active", "updated_at": ""}]
        self._all_session_rows = rows
        query = self.session_search_edit.text().strip() if hasattr(self, "session_search_edit") else ""
        self.session_list.clear()

        # Group by recency, like mainstream chat sidebars. Buckets are ordered
        # and only emitted when they contain at least one matching session.
        now = datetime.now(timezone.utc)
        today = now.date()
        week_ago = (now - timedelta(days=7)).date()

        def bucket_of(row):
            raw = str(row.get("updated_at") or "")
            try:
                moment = datetime.fromisoformat(raw)
                if moment.tzinfo is None:
                    moment = moment.replace(tzinfo=timezone.utc)
                day = moment.astimezone().date()
            except (ValueError, TypeError):
                return 2
            if day >= today:
                return 0
            if day >= week_ago:
                return 1
            return 2

        labels = ("今天", "近 7 天", "更早") if self.language != "en" else ("Today", "Previous 7 days", "Older")
        grouped: list[list[dict]] = [[], [], []]
        for row in rows:
            title = str(row.get("title") or "新对话")
            if query and query.lower() not in title.lower():
                continue
            grouped[bucket_of(row)].append(row)

        font = QFont()
        font.setPointSize(8)
        font.setBold(True)
        for index, bucket in enumerate(grouped):
            if not bucket:
                continue
            header = QListWidgetItem(labels[index])
            header.setFlags(Qt.NoItemFlags)
            header.setFont(font)
            header.setForeground(QColor("#9aa3ad"))
            self.session_list.addItem(header)
            for row in bucket:
                title = str(row.get("title") or "新对话")
                status = str(row.get("status") or "active")
                suffix = {"running": " · 进行中", "failed": " · 失败", "completed": " · 已完成"}.get(status, "")
                item = QListWidgetItem("  " + title + suffix)
                item.setData(Qt.UserRole, str(row.get("conversation_id", "")))
                item.setToolTip(f"最近更新：{row.get('updated_at', '')}")
                self.session_list.addItem(item)

    def _filter_session_list(self, _text=None):
        self._refresh_session_list()

    def _install_chat_shortcuts(self):
        """Mainstream chat shortcuts + per-session context menu."""
        QShortcut(QKeySequence("Ctrl+N"), self, activated=self.create_new_session)
        QShortcut(QKeySequence("Ctrl+K"), self, activated=self.focus_session_search)
        QShortcut(QKeySequence("Esc"), self, activated=self._stop_from_shortcut)
        # Session list: right-click to rename / delete, like a modern client.
        self.session_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.session_list.customContextMenuRequested.connect(self._session_context_menu)

    def _stop_from_shortcut(self):
        page = getattr(self, "agent_page", None)
        if page is not None and hasattr(page, "stop_active_task"):
            page.stop_active_task()

    def _session_context_menu(self, pos):
        item = self.session_list.itemAt(pos)
        menu = QMenu(self.session_list)
        new_action = menu.addAction("新建会话")
        conversation_id = str(item.data(Qt.UserRole) or "") if item is not None else ""
        if not conversation_id:
            new_action.triggered.connect(self.create_new_session)
            menu.exec_(self.session_list.viewport().mapToGlobal(pos))
            return
        rename_action = menu.addAction("重命名")
        delete_action = menu.addAction("删除会话")
        action = menu.exec_(self.session_list.viewport().mapToGlobal(pos))
        if action == rename_action:
            self._rename_session_from_list(item, conversation_id)
        elif action == delete_action:
            self._delete_session_from_list(conversation_id)

    def _rename_session_from_list(self, item, conversation_id):
        old = str(item.text() or "新对话").strip().split(" · ")[0].strip()
        text, ok = QInputDialog.getText(
            self, "重命名会话", "会话名称：", QLineEdit.Normal, old
        )
        if not ok or not str(text).strip():
            return
        update_agent_conversation(conversation_id, title=str(text).strip()[:160])
        self._refresh_session_list()
        if str(getattr(self.agent_page, "conversation_id", "")) == conversation_id:
            self.agent_page.session_title.setText(str(text).strip()[:160])

    def _delete_session_from_list(self, conversation_id):
        reply = QMessageBox.question(
            self, "删除会话", "确定删除这个会话吗？对话记录会从列表中移除。",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return
        archive_agent_conversation(conversation_id)
        if str(getattr(self.agent_page, "conversation_id", "")) == conversation_id:
            self.create_new_session()
        else:
            self._refresh_session_list()

    def _on_session_clicked(self, item):
        conversation_id = str(item.data(Qt.UserRole) or "") if item is not None else ""
        if not conversation_id:
            return  # group header / placeholder
        self.open_route("agent")
        if hasattr(self.agent_page, "load_conversation"):
            self.agent_page.load_conversation(conversation_id)
        panel = getattr(self, "context_panel", None)
        if panel is not None and hasattr(panel, "refresh_files"):
            panel.refresh_files()

    def create_new_session(self):
        self.open_route("agent")
        if hasattr(self.agent_page, "new_conversation"):
            self.agent_page.new_conversation()
        self._refresh_session_list()

    def open_route(self, route: str):
        page = self.route_pages.get(route)
        if page is None:
            return
        if route == "tasks" and hasattr(page, "refresh"):
            # Tasks can be created from the Agent page after the queue page
            # was constructed. Refresh on every entry so newly approved work
            # is never hidden behind the initial empty table.
            page.refresh()
        group = self.route_groups.get(route)
        if group is not None and not group.header.isChecked():
            group.set_expanded(True)
            self._save_navigation_group(group.key, True)
        # Three-column shell: any route switch leaves the welcome page.
        center = getattr(self, "center_stack", None)
        if center is not None and center.count() > 1:
            if center.currentWidget() != self.stack:
                center.setCurrentWidget(self.stack)
        primary_button = self.route_buttons.get(route)
        if route == "agent":
            self.show_session_view()
        elif primary_button is not None and primary_button.property("primaryNav"):
            # A pinned primary entry keeps the session list visible; it should
            # not swap the whole navigation pane like a workspace sub-page.
            pass
        else:
            self.show_workspace_view()
        host = self.route_hosts.get(route)
        if host is not None:
            self.stack.setCurrentWidget(host)
            # The stacked widget can resize a newly shown host one event loop
            # turn after setCurrentWidget().  Schedule a second pass so a
            # fullscreen transition and a route change cannot leave stale
            # child geometries on screen.
            host._schedule_sync()
        for key, item in self.route_buttons.items():
            item.setProperty("active", key == route)
            item.style().unpolish(item)
            item.style().polish(item)

    def set_language(self, language):
        language = str(language or "zh").lower()
        if language not in {"zh", "en"}:
            language = "zh"
        self.language = language
        self.settings.setValue("language", language)
        self.apply_language()

    def stop_active_task(self):
        """Stop whichever cancellable task currently owns the global action."""
        # Every page owns its own Worker. The fixed stop button must reach
        # model work started from Pair/Score and future route pages as well as
        # the Agent, paper, and queue pages.
        pages = []
        for page in (
            getattr(self, "agent_page", None), getattr(self, "paper_page", None),
            getattr(self, "tasks_page", None), getattr(self, "pair_page", None),
        ):
            if page is not None:
                pages.append(page)
        for page in getattr(self, "route_pages", {}).values():
            if page is not None and page not in pages:
                pages.append(page)
        seen_workers = set()
        for page in pages:
            if page is getattr(self, "tasks_page", None):
                stop_handler = getattr(page, "stop_active_task", None)
                if callable(stop_handler) and stop_handler():
                    self.set_operation_stop_enabled(False)
                    return
            worker = getattr(page, "worker", None)
            if not isinstance(worker, QThread) or not worker.isRunning() or id(worker) in seen_workers:
                continue
            seen_workers.add(id(worker))
            stop_handler = getattr(page, "stop_active_task", None)
            if callable(stop_handler) and stop_handler():
                return
            paper_handler = getattr(page, "stop_batch_extract", None)
            if callable(paper_handler):
                paper_handler()
                return
            request_cancel = getattr(worker, "request_cancel", None)
            if callable(request_cancel):
                request_cancel()
                self.set_operation_stop_enabled(False)
                self.statusBar().showMessage("已请求停止当前任务，正在关闭连接。", 5000)
                self.operation_stage_label.setText(
                    "Stage: Stopping" if self.language == "en" else "阶段：正在停止"
                )
                return
        self.set_operation_stop_enabled(False)

    def notify_task_finished(self, task_id, status="completed", detail=""):
        """Surface completion while the user is viewing another route/task."""
        status_key = str(status or "completed").strip().lower()
        labels = {
            "completed": "已完成",
            "failed": "失败",
            "paused": "已暂停",
            "cancelled": "已停止",
        }
        label = labels.get(status_key, status_key or "已结束")
        message = f"任务 {task_id} {label}"
        if detail:
            message += f"：{str(detail)[:180]}"
        self.statusBar().showMessage(message, 12000)
        QApplication.beep()

    def set_operation_stop_enabled(self, enabled: bool):
        button_widget = getattr(self, "operation_stop_button", None)
        if button_widget is not None:
            button_widget.setEnabled(bool(enabled))

    def apply_language(self):
        """Translate display-only widgets without changing internal values."""
        if self._applying_language:
            return
        self._applying_language = True
        try:
            self.setWindowTitle(translated_text("肿瘤抗原肽数据库智能工作台", self.language))
            for widget in self.findChildren(QWidget):
                if isinstance(widget, (QLabel, QPushButton, QCheckBox, QToolButton)):
                    current = widget.text()
                    if current:
                        widget.setText(translated_text(current, self.language))
                elif isinstance(widget, QGroupBox):
                    current = widget.title()
                    if current:
                        widget.setTitle(translated_text(current, self.language))
                if isinstance(widget, (QLineEdit, QPlainTextEdit)):
                    placeholder = widget.placeholderText()
                    if placeholder:
                        widget.setPlaceholderText(translated_text(placeholder, self.language))
                tooltip = widget.toolTip()
                if tooltip:
                    widget.setToolTip(translated_text(tooltip, self.language))
                if isinstance(widget, QComboBox) and widget.property("translate_items"):
                    for index in range(widget.count()):
                        widget.setItemText(index, translated_text(widget.itemText(index), self.language))
                if isinstance(widget, QTableWidget):
                    header = widget.horizontalHeader()
                    for column in range(widget.columnCount()):
                        item = widget.horizontalHeaderItem(column)
                        if item:
                            item.setText(translated_text(item.text(), self.language))
            for tab_widget in self.findChildren(QTabWidget):
                for index in range(tab_widget.count()):
                    tab_widget.setTabText(index, translated_text(tab_widget.tabText(index), self.language))
            if hasattr(self, "settings_page"):
                self.settings_page.language_label.setText(translated_text("界面语言", self.language))
                self.settings_page.save_button.setText(translated_text("保存语言", self.language))
                self.settings_page.language.setItemText(0, "中文" if self.language == "zh" else "Chinese")
                self.settings_page.language.setItemText(1, "English")
            if hasattr(self, "agent_page"):
                self.agent_page.show_execution_trace(
                    self.agent_page.active_trace,
                    self.agent_page.active_run_id,
                )
                self.agent_page.update_run_summary()
            # Text changes can alter the minimum size of forms and buttons.
            # Refresh every host so a language switch cannot leave the
            # previous geometry in place until the next manual resize.
            for host in getattr(self, "route_hosts", {}).values():
                host._schedule_sync()
        finally:
            self._applying_language = False

    def closeEvent(self, event):
        active_workers = []
        for widget in self.findChildren(QWidget):
            worker = getattr(widget, "worker", None)
            if isinstance(worker, QThread) and worker.isRunning():
                active_workers.append(worker)
            for extra_worker in getattr(widget, "workers", {}).values():
                if isinstance(extra_worker, QThread) and extra_worker.isRunning() and extra_worker not in active_workers:
                    active_workers.append(extra_worker)
        if active_workers:
            for worker in active_workers:
                request_cancel = getattr(worker, "request_cancel", None)
                if callable(request_cancel):
                    request_cancel()
            # A close request must not leave a hidden, database-locking
            # process behind.  Keep the window alive while workers observe the
            # cancellation flag, then close it automatically on the first
            # event-loop turn after the last worker exits.
            self._close_after_workers = True
            self.setEnabled(False)
            self.statusBar().showMessage("正在安全停止后台任务，任务结束后软件将自动退出。", 12000)
            if not hasattr(self, "_close_poll_timer"):
                self._close_poll_timer = QTimer(self)
                self._close_poll_timer.setInterval(200)
                self._close_poll_timer.timeout.connect(self._finish_close_after_workers)
            if not hasattr(self, "_close_force_timer"):
                self._close_force_timer = QTimer(self)
                self._close_force_timer.setSingleShot(True)
                self._close_force_timer.timeout.connect(self._force_close_after_workers)
            if not self._close_poll_timer.isActive():
                self._close_poll_timer.start()
            self._close_force_timer.start(10000)
            event.ignore()
            return
        if getattr(self, "_close_after_workers", False):
            self._close_after_workers = False
        # Never overwrite a valid saved layout with an offscreen/test-sized
        # placeholder; that would make the next real launch open at 50x50.
        if self.width() >= 800 and self.height() >= 500:
            self.settings.setValue("window/geometry", self.saveGeometry())
        super().closeEvent(event)

    def _finish_close_after_workers(self):
        """Close once cancellation has released all worker-held resources."""
        for widget in self.findChildren(QWidget):
            worker = getattr(widget, "worker", None)
            if isinstance(worker, QThread) and worker.isRunning():
                return
            if any(
                isinstance(extra_worker, QThread) and extra_worker.isRunning()
                for extra_worker in getattr(widget, "workers", {}).values()
            ):
                return
        if hasattr(self, "_close_poll_timer"):
            self._close_poll_timer.stop()
        if hasattr(self, "_close_force_timer"):
            self._close_force_timer.stop()
        self.setEnabled(True)
        self.close()

    def _force_close_after_workers(self):
        """Release a window stuck behind an unresponsive network worker."""
        active = []
        for widget in self.findChildren(QWidget):
            worker = getattr(widget, "worker", None)
            if isinstance(worker, QThread) and worker.isRunning():
                active.append(worker)
            for extra_worker in getattr(widget, "workers", {}).values():
                if isinstance(extra_worker, QThread) and extra_worker.isRunning() and extra_worker not in active:
                    active.append(extra_worker)
        for worker in active:
            # Cooperative cancellation was already requested.  A provider
            # that ignores its socket timeout must not keep the GUI and SQLite
            # process alive indefinitely; the OS releases its handles when
            # this process exits.
            worker.terminate()
            worker.wait(1000)
        if hasattr(self, "_close_poll_timer"):
            self._close_poll_timer.stop()
        self._close_after_workers = False
        self.setEnabled(True)
        self.close()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Window state changes can arrive before QScrollArea has recalculated
        # its viewport.  A deferred pass applies the final dimensions after
        # scroll bars and splitters have settled.
        self._schedule_all_host_reflows()

    def _schedule_all_host_reflows(self):
        """Reflow every route after a resize, DPI, or window-state change."""
        for host in getattr(self, "route_hosts", {}).values():
            host._schedule_sync()

    def changeEvent(self, event):
        super().changeEvent(event)
        screen_change = getattr(QEvent, "ScreenChangeInternal", None)
        if event.type() == QEvent.WindowStateChange or (
            screen_change is not None and event.type() == screen_change
        ):
            # Window-state changes can occur before the final client geometry
            # reaches QStackedWidget.  Schedule the same deferred reflow used
            # for ordinary resize events after Qt applies the new state. A
            # screen change also means the device pixel ratio may have changed,
            # so hidden pages must be refreshed before they are opened.
            QTimer.singleShot(0, self._schedule_all_host_reflows)

    def open_tab(self, index):
        """Compatibility wrapper for legacy shortcut callers."""
        legacy_routes = {
            0: "dashboard", 1: "import", 2: "data", 3: "agent", 4: "pair",
            5: "paper", 6: "score", 7: "conflicts", 8: "publication",
            9: "tasks", 10: "settings",
        }
        self.open_route(legacy_routes.get(index, "dashboard"))

    def open_agent_task(self, prompt):
        index = self.agent_page.task.findData("general_agent")
        if index >= 0:
            self.agent_page.task.setCurrentIndex(index)
        self.agent_page.scope.setPlainText(prompt)
        self.open_route("agent")
        self.agent_page.scope.setFocus()

    def open_data_result(self, result, run_id=""):
        """Open a local Agent result snapshot in the data browser."""
        if not isinstance(result, dict):
            self.statusBar().showMessage("结果格式无效，无法打开数据浏览")
            return
        rows = result.get("records") if isinstance(result.get("records"), list) else []
        if not rows and isinstance(result.get("local_records"), list):
            rows = result.get("local_records")
        route = result.get("route") if isinstance(result.get("route"), dict) else {}
        query = str(
            result.get("local_query")
            or route.get("query")
            or result.get("query")
            or ""
        )
        counts = Counter(
            DataPage._display_source_value(row)
            for row in rows if isinstance(row, dict)
        )
        source_summary = "、".join(
            f"{name} {count:,} 条" for name, count in counts.most_common(6) if name
        )
        self.data_page.load_agent_results(
            rows,
            query=query,
            run_id=str(run_id or result.get("run_id") or ""),
            total_count=result.get("local_record_count", len(rows)),
            result_path=str(result.get("result_json_path") or ""),
            source_summary=source_summary,
        )
        self.open_route("data")
        self.statusBar().showMessage("已打开 Agent 查询结果，可在数据检索页筛选和审核")

    def open_pending_review(self):
        """Open the shared pending queue with all batches and pending rows selected."""
        self.open_route("import")
        self.import_page.show_all_pending()

    def open_pair_query(self, pair_key):
        self.pair_page.query.setText(pair_key)
        self.open_route("pair")
        self.pair_page.search()


def _bring_existing_workbench_to_front():
    """Activate an already-running workbench window instead of showing a dead-end warning."""
    if sys.platform != "win32":
        return False
    try:
        user32 = ctypes.windll.user32
        title = "肿瘤抗原肽数据库智能工作台"
        found = []

        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

        def _on_window(hwnd, _lparam):
            if user32.IsWindowVisible(hwnd):
                buffer = ctypes.create_unicode_buffer(256)
                user32.GetWindowTextW(hwnd, buffer, 256)
                if title in buffer.value:
                    found.append(hwnd)
                    return False
            return True

        user32.EnumWindows(WNDENUMPROC(_on_window), 0)
        if not found:
            return False
        hwnd = found[0]
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        user32.ShowWindow(hwnd, 5)  # SW_SHOW
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def _show_startup_notice(app):
    """A frameless 'loading' card so a slow first launch never looks like a crash."""
    notice = QWidget(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
    notice.setWindowTitle("启动中")
    notice.setFixedSize(500, 160)
    notice.setStyleSheet(
        "QWidget { background: #f7faf8; border: 2px solid #1f4b39; }"
        "QLabel#startupTitle { color: #1f4b39; font-size: 14pt; font-weight: 700; }"
        "QLabel#startupBody { color: #51645a; font-size: 10pt; }"
    )
    layout = QVBoxLayout(notice)
    layout.setContentsMargins(24, 18, 24, 18)
    layout.setSpacing(10)
    title_label = QLabel("肿瘤抗原肽数据库智能工作台")
    title_label.setObjectName("startupTitle")
    title_label.setAlignment(Qt.AlignCenter)
    body_label = QLabel("正在加载数据库与模型，首次启动约需 10~20 秒，请稍候…")
    body_label.setObjectName("startupBody")
    body_label.setAlignment(Qt.AlignCenter)
    body_label.setWordWrap(True)
    progress = QProgressBar()
    progress.setRange(0, 0)  # busy indicator
    progress.setTextVisible(False)
    layout.addStretch(1)
    layout.addWidget(title_label)
    layout.addWidget(body_label)
    layout.addWidget(progress)
    layout.addStretch(1)
    notice.show()
    app.processEvents()
    return notice


def main():
    # Make the native process and Qt agree about the coordinate system before
    # any widgets are created. Without this, Windows can scale the sidebar and
    # content viewport differently after maximize/fullscreen, leaving the page
    # painted at its old width and clipping controls at the right edge.
    if sys.platform == "win32":
        try:
            # Per-monitor V2 is available on Windows 10 and later.  The
            # fallback keeps older Windows builds usable without changing the
            # normal startup path.
            set_context = getattr(ctypes.windll.user32, "SetProcessDpiAwarenessContext", None)
            if set_context is not None:
                set_context(ctypes.c_void_p(-4))
            else:
                ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except (AttributeError, OSError):
            pass

    # Enable Qt's device-independent layout metrics before QApplication is
    # constructed. This prevents fixed-height controls from being painted on
    # top of one another when Windows uses 125%/150% display scaling.
    if hasattr(Qt, "AA_EnableHighDpiScaling"):
        QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    if hasattr(Qt, "AA_UseHighDpiPixmaps"):
        QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    if hasattr(Qt, "HighDpiScaleFactorRoundingPolicy"):
        QApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
        )
    def handle_uncaught_exception(exc_type, exc_value, exc_traceback):
        if exc_type is KeyboardInterrupt:
            sys.__excepthook__(exc_type, exc_value, exc_traceback)
            return
        detail = "".join(traceback.format_exception(exc_type, exc_value, exc_traceback))
        path = _ui_error_log_path()
        try:
            with path.open("a", encoding="utf-8") as handle:
                handle.write(f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] 未处理异常\n{detail}")
        except OSError:
            pass
        QMessageBox.critical(
            QApplication.activeWindow(),
            "程序操作异常",
            f"发生未处理异常，软件将继续运行。\n\n详细日志：{path}",
        )

    sys.excepthook = handle_uncaught_exception
    app = QApplication(sys.argv)
    startup_notice = _show_startup_notice(app)
    # Use one lock shared by source runs and every packaged output folder.
    # Without this, launching a newer EXE while an older window is hidden can
    # leave two processes writing different copies of the SQLite database and
    # make the user believe the closed window is still holding a lock.
    lock_root = Path(os.getenv("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "TCR-pMHC-Workbench"
    lock_root.mkdir(parents=True, exist_ok=True)
    instance_lock = QLockFile(str(lock_root / "workbench.lock"))
    instance_lock.setStaleLockTime(15000)
    if not instance_lock.tryLock(250):
        startup_notice.close()
        if _bring_existing_workbench_to_front():
            # The existing window is now focused; silently quit the duplicate.
            return 0
        QMessageBox.warning(
            None,
            "软件已在运行",
            "检测到另一个工作台实例，但没能自动切换到它的窗口。\n\n"
            "请到任务栏找已打开的窗口；若确实没有，请在任务管理器结束残留的 "
            "python.exe 后重试。",
        )
        return 1
    app._tcr_pmhc_instance_lock = instance_lock
    app.setStyle("Fusion")
    app.setStyleSheet(
        """
        QWidget { font-family: 'Microsoft YaHei', 'Segoe UI'; font-size: 10pt; color: #1f2937; }
        QMainWindow { background: #ffffff; }
        QFrame#navigationSidebar { background: #f7f8f9; border-right: 1px solid #e8eaed; }
        QFrame#dataResultScopePanel { background: #edf7f1; border: 1px solid #c6dfcf; border-radius: 7px; }
        QLabel#navBrand { color: #1f4b39; font-size: 15pt; font-weight: 700; padding: 2px 8px 0; }
        QLabel#navBrandSubtitle { color: #718379; padding: 0 8px 4px; }

        /* ---- Three-column session shell ---- */
        QMenuBar#appMenuBar { background: #ffffff; border-bottom: 1px solid #dfe4eb; }
        QFrame#sideProject { background: #e2ede5; border-bottom: 1px solid #d3e1d8; }
        QToolButton#sideProjectBack { border: none; background: transparent; color: #5f7166; font-size: 14pt; }
        QLabel#sideProjectName { color: #1f4b39; font-size: 11pt; font-weight: 700; padding-left: 4px; }
        QPushButton#sideQuickNew, QPushButton#sideQuickItem { border: none; border-radius: 6px; padding: 8px 12px; text-align: left; background: transparent; color: #51645a; }
        QPushButton#sideQuickNew { background: #3c956a; color: #ffffff; font-weight: 700; }
        QPushButton#sideQuickNew:hover { background: #2f7d56; }
        QPushButton#sideQuickItem:hover { background: #dcebe1; color: #236b4d; }
        QPushButton#sideQuickItem[active="true"] { background: #ffffff; color: #236b4d; font-weight: 700; }
        QPushButton#sideViewTab { border: none; border-radius: 6px; padding: 7px 4px; color: #667085; background: transparent; }
        QPushButton#sideViewTab:checked { background: #ffffff; color: #236b4d; font-weight: 700; }
        QLineEdit#sideSessionSearch { border: 1px solid #d5e2d9; border-radius: 6px; padding: 7px 10px; background: #ffffff; margin-bottom: 6px; }
        QListWidget#sideSessionList { border: none; background: transparent; }
        QListWidget#sideSessionList::item { padding: 9px 10px; border-radius: 6px; color: #40504a; }
        QListWidget#sideSessionList::item:hover { background: #dcebe1; }
        QListWidget#sideSessionList::item:selected { background: #ffffff; color: #236b4d; border-left: 3px solid #3c956a; }
        QFrame#sideFoot { border-top: 1px solid #d3e1d8; background: #e2ede5; }
        QLabel#sideCounts { color: #5f7166; font-size: 9pt; }

        QStackedWidget#centerStack { background: #f3f7f4; }
        QLabel#welcomeLogo { color: #1f4b39; font-size: 30pt; font-weight: 700; letter-spacing: 2px; }
        QLabel#welcomeSublogo { color: #718379; font-size: 11pt; letter-spacing: 6px; }
        QLabel#welcomeHero { color: #172033; font-size: 18pt; font-weight: 700; }
        QFrame#welcomeTip { background: #fbfaf5; border: 1px solid #efe6cf; border-radius: 9px; }
        QLabel#welcomeBulb { color: #c99a2e; font-size: 15pt; }

        QFrame#contextDock { background: #ffffff; border-left: 1px solid #dfe4eb; }
        QWidget#contextPanel { background: #ffffff; }
        QFrame#contextHeader { background: #ffffff; border-bottom: 1px solid #eef2f5; }
        QLabel#contextHeaderTitle { color: #1f4b39; font-size: 11pt; font-weight: 700; }
        QLabel#contextHeaderSubtitle { color: #8a949e; font-size: 8pt; }
        QToolButton#contextCloseButton { border: none; border-radius: 5px; background: #f2f8f4; color: #51645a; padding: 2px 8px; font-size: 13pt; }
        QToolButton#contextCloseButton:hover { background: #dcebe1; color: #236b4d; }
        QToolButton#contextToggle { border: none; background: #eaf2ed; color: #236b4d; width: 18px; font-size: 12pt; }
        QToolButton#contextToggle:hover { background: #dcebe1; }
        QListWidget#contextFileList { border: 1px solid #d5e2d9; border-radius: 6px; background: #ffffff; }
        QListWidget#contextFileList::item { padding: 7px 8px; border-bottom: 1px solid #f0f3f1; }
        QListWidget#contextFileList::item:hover { background: #e8f4eb; }
        QListWidget#contextFileList::item:selected { background: #dceee3; color: #19372a; }
        QTabWidget#contextTabs::pane { border: none; background: #ffffff; }
        QTabWidget#contextTabs QTabBar::tab { min-width: 66px; min-height: 30px; padding: 7px 6px; text-align: center; font-size: 9pt; }
        QLabel#contextSection { color: #1f4b39; font-size: 11pt; font-weight: 700; padding: 4px 2px; }
        QGroupBox#contextCard { border: 1px solid #e0e7e2; border-radius: 7px; background: #fbfdfb; margin-top: 6px; }
        QGroupBox#contextCard::title { subcontrol-origin: margin; left: 10px; }
        QLabel#contextCardTitle { color: #344054; font-weight: 700; }
        QLabel#contextBadge { color: #236b4d; background: #e8f4eb; border-radius: 4px; padding: 1px 6px; font-size: 8pt; }
        QLabel#contextNote { color: #8a6d1f; background: #fbf6e6; border-left: 3px solid #e0b400; border-radius: 4px; padding: 7px 9px; }
        QLabel#primaryButton { color: #ffffff; }
        QToolButton#navGroup { color: #5f7166; font-weight: 700; border: none; border-radius: 5px; padding: 7px 8px; text-align: left; }
        QToolButton#navGroup:hover { background: #dcebe1; color: #236b4d; }
        QPushButton#navItem { background: transparent; color: #51645a; border: none; border-radius: 5px; padding: 8px 11px; min-height: 19px; text-align: left; }
        QPushButton#navItem:hover { background: #dcebe1; color: #236b4d; }
        QPushButton#navItem[active="true"] { background: #ffffff; color: #236b4d; border-left: 3px solid #3c956a; padding-left: 8px; font-weight: 700; }
        QTabWidget { background: #f7f8fa; }
        QTabWidget::pane { border: none; background: #ffffff; }
        QTabBar { qproperty-drawBase: 0; background: #eef2f5; }
        QTabBar::tab { min-width: 168px; min-height: 34px; background: #eef2f5; color: #667085; padding: 9px 16px; border: none; border-left: 3px solid transparent; text-align: left; }
        QTabBar::tab:hover { background: #e4efe8; color: #236b4d; }
        QTabBar::tab:selected { background: #ffffff; color: #236b4d; border-left: 3px solid #3c956a; font-weight: bold; }
        QLineEdit, QPlainTextEdit, QTextBrowser, QTableWidget, QListWidget, QComboBox, QSpinBox { border: 1px solid #d3e1d8; border-radius: 6px; padding: 5px 7px; background: #ffffff; selection-background-color: #dceee3; selection-color: #19372a; }
        QLineEdit:focus, QPlainTextEdit:focus, QTextBrowser:focus, QComboBox:focus, QSpinBox:focus { border: 1px solid #58a77e; }
        QPushButton { background: #267b58; color: white; border: none; border-radius: 6px; padding: 6px 13px; min-height: 27px; }
        QPushButton:hover { background: #1f684a; }
        QPushButton:pressed { background: #185039; }
        QPushButton:disabled { background: #b8c9bf; color: #f0f5f1; }
        QPushButton#stopTaskButton { background: #b42318; color: white; padding: 4px 10px; min-height: 24px; }
        QPushButton#stopTaskButton:hover { background: #912018; }
        QPushButton#stopTaskButton:pressed { background: #7a1712; }
        QPushButton#secondaryButton { background: #f2f8f4; color: #267b58; border: 1px solid #c9dfd0; text-align: left; }
        QPushButton#secondaryButton:hover { background: #e1f0e5; }
        QToolButton#filterToggle { color: #267b58; background: transparent; border: none; padding: 3px 1px; font-weight: 700; }
        QToolButton#filterToggle:hover { color: #1f684a; }
        QFrame#collapsibleSection { background: transparent; border: none; }
        QToolButton#sectionToggle { color: #267b58; background: #f2f8f4; border: 1px solid #cfe2d5; border-radius: 6px; padding: 7px 10px; text-align: left; font-weight: 700; }
        QToolButton#sectionToggle:hover { background: #e4f1e7; border-color: #acd3b9; }
        QWidget#collapsibleSectionBody { background: #ffffff; }
        QLabel#pageTitle { font-size: 16pt; font-weight: bold; color: #172033; padding: 5px 0 1px; }
        QLabel#muted { color: #667085; padding-bottom: 7px; }
        QLabel#taskLiveStatus { color: #236b4d; background: #edf7f0; border: 1px solid #c9dfd0; border-radius: 7px; padding: 8px 10px; }
        QLabel#chatSessionTitle { font-size: 12pt; font-weight: 700; color: #172033; padding: 3px 0; }
        QLabel#chatStatus { color: #66756b; padding-left: 8px; }
        QToolButton#runSummaryButton { color: #667085; padding: 4px 8px; border: 1px solid #dce7eb; border-radius: 6px; background: #f8fbfc; }
        QToolButton#runSummaryButton:hover { color: #236b4d; background: #e8f4eb; border-color: #b8d9c2; }
        QTextBrowser#chatTranscript { border: 1px solid #e0e7eb; border-radius: 8px; background: #fbfcfd; padding: 12px; }
        QFrame#planReviewPanel { border: 1px solid #b8d9c2; border-radius: 7px; background: #f3faf5; }
        QFrame#executionTracePanel { border: 1px solid #dbe8df; border-radius: 7px; background: #f8fbf9; }
        QFrame#agentPipelinePanel { border: 1px solid #dce7eb; border-radius: 7px; background: #ffffff; }
        QSplitter#conversationSplitter { border: 1px solid #e0e7eb; border-radius: 8px; background: #ffffff; }
        QLabel#traceCurrent { color: #236b4d; background: #e8f4eb; border: 1px solid #b8d9c2; border-radius: 7px; padding: 9px 11px; font-weight: 700; }
        QLabel#traceNext { color: #667085; padding: 2px 3px 5px; }
        QPlainTextEdit#chatComposer { border: 1px solid #b9cbd2; border-radius: 8px; background: #ffffff; padding: 9px 11px; }
        QLabel#workflowHint { color: #236b4d; background: #e8f4eb; border: 1px solid #b8d9c2; border-radius: 6px; padding: 9px 12px; }
        QGroupBox#metricCard { border: 1px solid #dfe4eb; border-radius: 7px; background: #ffffff; margin-top: 8px; padding: 12px; }
        QGroupBox#metricCard::title { subcontrol-origin: margin; left: 12px; padding: 0 4px; color: #667085; }
        QLabel#metricValue { font-size: 20pt; font-weight: bold; color: #267b58; padding: 8px 0 4px; }
        QLabel#sectionTitle { font-size: 11pt; font-weight: bold; color: #344054; padding: 4px 0; }
        QLabel#scoreSummary { font-size: 13pt; font-weight: bold; color: #267b58; padding: 4px 0 10px; }
        QGroupBox { border: 1px solid #dfe6eb; border-radius: 7px; background: #ffffff; margin-top: 7px; padding: 8px; }
        QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 4px; color: #344054; font-weight: bold; }
        QHeaderView::section { background: #e8f0ea; color: #344054; padding: 6px 7px; border: none; border-bottom: 1px solid #d1dfd5; font-weight: bold; }
        QTableWidget { alternate-background-color: #f8fafb; gridline-color: #edf1f3; }
        QTableWidget::item { padding: 4px 6px; }
        QTableWidget::item:selected { background: #d9eef2; color: #17384a; }
        QTableWidget QTableCornerButton::section { background: #e8f0ea; border: none; }
        QSplitter::handle { background: #dfe7eb; }
        QScrollBar:vertical { width: 10px; background: #eef2f5; margin: 2px; }
        QScrollBar:horizontal { height: 10px; background: #eef2f5; margin: 2px; }
        QScrollBar::handle:vertical, QScrollBar::handle:horizontal { background: #c5d2d9; border-radius: 5px; min-height: 28px; min-width: 28px; }
        QScrollBar::handle:vertical:hover, QScrollBar::handle:horizontal:hover { background: #9fb5bf; }
        QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page { background: transparent; border: none; }
        QStatusBar { background: #ffffff; color: #526071; border-top: 1px solid #dfe4eb; }
        QProgressBar { border: 1px solid #cbd5df; border-radius: 5px; background: #eef2f5; text-align: center; }
        QProgressBar::chunk { background: #4da978; border-radius: 4px; }

        /* ---- Mainstream chat surface (overrides earlier engineering look) ---- */
        QStackedWidget#centerStack { background: #ffffff; }
        QFrame#navigationSidebar { background: #f7f8fa; border-right: 1px solid #e8eaed; }
        QFrame#sideProject { background: #f7f8fa; border-bottom: 1px solid #eef0f2; }
        QLabel#sideProjectName { color: #1f2937; }
        QPushButton#sideQuickNew { background: #2f6f4f; color: #ffffff; border-radius: 8px; padding: 9px 12px; }
        QPushButton#sideQuickNew:hover { background: #265c42; }
        QPushButton#sideQuickItem:hover { background: #eceef0; color: #1f2937; }
        QPushButton#sideQuickItem[active="true"] { background: #e9f1ec; color: #1f2937; font-weight: 700; }
        QPushButton#sideViewTab:checked { color: #1f2937; border-bottom: 2px solid #2f6f4f; }
        QListWidget#sideSessionList::item { padding: 9px 11px; color: #374151; }
        QListWidget#sideSessionList::item:hover { background: #eef0f2; }
        QListWidget#sideSessionList::item:selected { background: #e9f1ec; color: #1f2937; border-left: none; border-radius: 6px; }
        QFrame#sideFoot { border-top: 1px solid #e8eaed; background: #f7f8fa; }
        QLabel#sideAvatar { background: #2f6f4f; color: #ffffff; border-radius: 15px; font-weight: 700; }
        QLabel#sideAccountName { color: #1f2937; font-weight: 600; }
        QLabel#sideAccountSub { color: #9aa3ad; font-size: 8pt; }

        QFrame#chatHeader { background: #ffffff; border-bottom: 1px solid #eef0f2; }
        QLabel#chatSessionTitle { font-size: 11pt; font-weight: 600; color: #1f2937; padding: 2px 4px; }
        QLabel#chatStatus { color: #9aa3ad; font-size: 9pt; padding-left: 6px; }
        QToolButton#modelPicker { border: 1px solid #e3e6ea; border-radius: 7px; padding: 5px 10px; color: #374151; background: #ffffff; font-size: 9pt; }
        QToolButton#modelPicker:hover { background: #f6f7f8; }
        QToolButton#modelPicker::menu-indicator { image: none; }
        QToolButton#overflowMenu { border: none; border-radius: 7px; padding: 3px 9px; color: #6b7280; background: transparent; font-size: 15pt; }
        QToolButton#overflowMenu:hover { background: #f0f1f3; }
        QToolButton#overflowMenu::menu-indicator { image: none; }
        QMenu { background: #ffffff; border: 1px solid #e3e6ea; border-radius: 8px; padding: 5px; }
        QMenu::item { padding: 7px 22px 7px 14px; border-radius: 5px; color: #374151; }
        QMenu::item:selected { background: #eef5f0; color: #1f2937; }
        QMenu::separator { height: 1px; background: #eef0f2; margin: 4px 6px; }

        QTextBrowser#chatTranscript { border: none; background: #ffffff; padding: 16px 26px; }
        QSplitter#conversationSplitter { border: none; background: #ffffff; }

        QFrame#composerCard { background: #ffffff; border: 1px solid #d9dde2; border-radius: 16px; }
        QFrame#composerCard:focus-within { border: 1px solid #9dbbaa; }
        QPlainTextEdit#chatComposer { border: none; background: transparent; padding: 2px 2px; font-size: 10.5pt; }
        QToolButton#composerAttach { border: none; border-radius: 7px; color: #6b7280; background: transparent; font-size: 13pt; min-width: 26px; min-height: 26px; }
        QToolButton#composerAttach:hover { background: #f0f1f3; color: #1f2937; }
        QLabel#composerAttachLabel { color: #6b7280; font-size: 9pt; }
        QLabel#composerHint { color: #b0b7bf; font-size: 8.5pt; padding-right: 6px; }
        QToolButton#composerSend { background: #2f6f4f; color: #ffffff; border: none; border-radius: 9px; font-size: 15pt; font-weight: 700; min-width: 34px; min-height: 32px; }
        QToolButton#composerSend:hover { background: #265c42; }
        QToolButton#composerSend:disabled { background: #d7ded9; color: #ffffff; }
        QToolButton#composerStop { background: #f3f4f6; color: #374151; border: 1px solid #d9dde2; border-radius: 9px; font-size: 11pt; min-width: 34px; min-height: 32px; }
        QToolButton#composerStop:hover { background: #e8eaed; }
        QLabel#composerDisclaimer { color: #b0b7bf; font-size: 8.5pt; padding: 6px 0 10px 0; }

        QLabel#welcomeHero { color: #1f2937; font-size: 17pt; }
        QLabel#welcomeLogo { color: #2f6f4f; }
        QToolButton#starterCard { border: 1px solid #e3e6ea; border-radius: 10px; background: #ffffff; color: #374151; padding: 10px 14px; text-align: left; font-size: 10pt; }
        QToolButton#starterCard:hover { background: #f6faf7; border-color: #b9d3c4; color: #1f2937; }
        QLabel#welcomeTipText { color: #9aa3ad; font-size: 9pt; }

        /* ---- Data search: card surface matching the chat UI ---- */
        QFrame#dataHeaderCard, QFrame#dataSearchCard { background: #ffffff; border: 1px solid #e3e6ea; border-radius: 12px; }
        QFrame#dataFilterDrawer { background: #fafbfc; border: 1px solid #e3e6ea; border-radius: 12px; }
        QFrame#dataHeaderCard QLabel#pageTitle { color: #1f2937; font-size: 15pt; padding: 0; }
        QLabel#dataHelpText { color: #6b7280; font-size: 9.5pt; padding: 6px 2px 2px; }
        QToolButton#dataToolButton { border: 1px solid #e3e6ea; border-radius: 7px; padding: 4px 9px; color: #374151; background: #ffffff; font-size: 9pt; }
        QToolButton#dataToolButton:hover { background: #f6f7f8; }
        QToolButton#dataToolButton:checked { background: #e9f1ec; border-color: #b9d3c4; color: #1f2937; }
        QToolButton#dataToolButton::menu-indicator { image: none; }
        QFrame#dataSearchCard QComboBox, QFrame#dataSearchCard QLineEdit, QFrame#dataSearchCard QSpinBox,
        QFrame#dataFilterDrawer QComboBox, QFrame#dataFilterDrawer QLineEdit, QFrame#dataFilterDrawer QSpinBox { background: #ffffff; border: 1px solid #d9dde2; border-radius: 7px; padding: 5px 8px; }
        QLineEdit#dataQueryEdit { font-size: 10.5pt; }
        QToolButton#dataChip { background: #eef5f0; border: 1px solid #cfe2d6; border-radius: 12px; padding: 3px 8px; color: #236b4d; font-size: 9pt; }
        QToolButton#dataChip:hover { background: #dcebe1; }
        QLabel#dataStateLabel { font-size: 9.5pt; }
        QLabel#dataScopeLabel { color: #236b4d; font-weight: 600; }
        QFrame#dataResultScopePanel { background: #f0f7f2; border: 1px solid #cfe2d6; border-radius: 9px; }
        QTableWidget#dataTable { background: #ffffff; border: 1px solid #e3e6ea; border-radius: 9px; gridline-color: #eef0f2; font-size: 9.5pt; alternate-background-color: #fafbfc; }
        QTableWidget#dataTable::item { padding: 4px 6px; }
        QTableWidget#dataTable::item:selected { background: #e9f1ec; color: #1f2937; }
        QTableWidget#dataTable QHeaderView::section { background: #f7f8fa; color: #4b5563; border: none; border-bottom: 1px solid #e8eaed; padding: 6px 8px; font-weight: 600; }
        QTextBrowser#dataDetail { background: #fafbfc; border: 1px solid #e3e6ea; border-radius: 9px; padding: 10px 12px; }
        QFrame#dataFilterDrawer QGroupBox { border: 1px solid #e3e6ea; border-radius: 8px; margin-top: 10px; padding-top: 8px; }
        QFrame#dataFilterDrawer QGroupBox::title { color: #4b5563; padding: 0 5px; }
        """
    )
    window = MainWindow()
    startup_notice.close()
    window.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()

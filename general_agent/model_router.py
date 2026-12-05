"""Task-aware model routing and token cost estimation.

Routing never changes the provider or endpoint: it only picks which model ID
is sent on each turn.  A failed request can fall back to the next model in the
chain.  Usage is taken from the provider response when available; otherwise a
clearly-marked local estimate is recorded.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .workspace import DATA_ROOT

AUTO_MARKERS = {"自动路由", "auto", "auto_route", "auto-router"}
REASONING_HINTS = (
    "分析", "推理", "比较", "对比", "评估", "设计", "规划", "为什么", "如何", "原因",
    "总结", "综述", "论文", "统计", "代码", "脚本", "调试", "复核", "诊断", "判断",
    "analyze", "compare", "evaluate", "design", "why", "reason", "review", "debug",
)
FAST_HINTS = (
    "查找", "搜索", "列出", "查询", "翻译", "多少", "是什么", "有几个", "打开", "读数",
    "search", "list", "find", "translate", "count", "show", "read",
)
PRICE_PATH = DATA_ROOT / ".agent_memory" / "model_prices.json"

# Approximate CNY per 1M tokens.  These are estimates only and can be
# overridden in model_prices.json; unknown models report zero with a note.
DEFAULT_PRICES: dict[str, dict[str, float]] = {
    "deepseek-chat": {"input": 1.0, "output": 2.0},
    "deepseek-reasoner": {"input": 2.5, "output": 5.0},
    "deepseek-coder": {"input": 1.0, "output": 2.0},
}
FALLBACK_ERROR_HINTS = (
    "timeout", "timed out", "overload", "rate_limit", "429", "502", "503", "504",
    "temporarily unavailable", "bad gateway", "连接超时", "服务繁忙", "暂时不可用",
    "model not found", "does not exist", "未知模型", "模型不存在",
)
NON_FALLBACK_ERROR_HINTS = (
    "invalid api key", "authentication", "unauthorized", "401", "forbidden", "403",
    "密钥无效", "鉴权失败", "余额不足", "quota exceeded",
)


def is_auto_model(value: Any) -> bool:
    return str(value or "").strip().lower() in AUTO_MARKERS


def load_prices() -> dict[str, dict[str, float]]:
    prices = {key: dict(value) for key, value in DEFAULT_PRICES.items()}
    if PRICE_PATH.exists():
        try:
            custom = json.loads(PRICE_PATH.read_text(encoding="utf-8"))
            if isinstance(custom, dict):
                for key, value in custom.items():
                    if isinstance(value, dict):
                        prices[str(key)] = {
                            "input": float(value.get("input", 0) or 0),
                            "output": float(value.get("output", 0) or 0),
                        }
        except (OSError, ValueError, TypeError):
            pass
    return prices


def save_prices(value: dict[str, Any]) -> dict[str, dict[str, float]]:
    cleaned: dict[str, dict[str, float]] = {}
    for key, item in (value or {}).items():
        if isinstance(item, dict):
            cleaned[str(key)] = {
                "input": max(0.0, float(item.get("input", 0) or 0)),
                "output": max(0.0, float(item.get("output", 0) or 0)),
            }
    PRICE_PATH.parent.mkdir(parents=True, exist_ok=True)
    PRICE_PATH.write_text(
        json.dumps(cleaned, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    return cleaned


def classify_task(instruction: str, context: dict[str, Any] | None = None) -> str:
    text = str(instruction or "").lower()
    ctx = context or {}
    if ctx.get("attachments") or ctx.get("document_mode") or ctx.get("data_profile"):
        return "reasoning"
    reason_score = sum(1 for hint in REASONING_HINTS if hint in text)
    fast_score = sum(1 for hint in FAST_HINTS if hint in text)
    if len(text) > 400 or reason_score > fast_score:
        return "reasoning"
    return "fast"


def route_request(config: dict[str, Any], instruction: str,
                  context: dict[str, Any] | None = None) -> dict[str, Any]:
    """Choose a model and build a bounded fallback chain."""
    cfg = dict(config or {})
    manual_model = str(cfg.get("model") or "").strip()
    mode = str(cfg.get("routing_mode") or "").strip().lower()
    if not mode:
        mode = "auto" if is_auto_model(manual_model) else "manual"
    models = cfg.get("routing_models") if isinstance(cfg.get("routing_models"), dict) else {}
    if mode != "auto":
        return {
            "mode": "manual", "route": "manual", "model": manual_model,
            "chain": [manual_model] if manual_model else [], "complexity": "manual",
        }
    complexity = classify_task(instruction, context)
    primary = str(models.get(complexity) or "").strip() or manual_model
    if is_auto_model(primary):
        primary = ""
    fallback = str(models.get("fallback") or "").strip()
    if is_auto_model(fallback) or fallback == primary:
        fallback = ""
    if not primary:
        other = "fast" if complexity == "reasoning" else "reasoning"
        primary = str(models.get(other) or "").strip()
    chain = [item for item in (primary, fallback) if item and item not in AUTO_MARKERS]
    return {
        "mode": "auto",
        "route": complexity,
        "model": chain[0] if chain else "",
        "chain": list(dict.fromkeys(chain)),
        "complexity": complexity,
    }


def should_fallback(exc: BaseException) -> bool:
    text = str(exc or "").lower()
    if any(hint in text for hint in NON_FALLBACK_ERROR_HINTS):
        return False
    return any(hint in text for hint in FALLBACK_ERROR_HINTS)


def _turn_value(value: Any, key: str, default: Any = None) -> Any:
    if isinstance(value, dict):
        return value.get(key, default)
    return getattr(value, key, default)


def extract_usage(raw: Any) -> dict[str, Any]:
    """Normalize Chat Completions and Responses usage objects."""
    usage = _turn_value(raw, "usage")
    if usage is None and isinstance(raw, dict):
        response = raw.get("response")
        usage = _turn_value(response, "usage")
    if usage is None:
        return {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "cached_tokens": 0}
    input_tokens = _turn_value(usage, "input_tokens")
    if input_tokens is None:
        input_tokens = _turn_value(usage, "prompt_tokens")
    output_tokens = _turn_value(usage, "output_tokens")
    if output_tokens is None:
        output_tokens = _turn_value(usage, "completion_tokens")
    total = _turn_value(usage, "total_tokens")
    if total is None:
        total = (int(input_tokens or 0) + int(output_tokens or 0)) or 0
    # Responses API uses input_tokens_details; Chat Completions uses
    # prompt_tokens_details.  Accept both so cached-token reporting does not
    # silently drop to zero depending on the negotiated protocol.
    details = _turn_value(usage, "input_tokens_details")
    if details is None:
        details = _turn_value(usage, "prompt_tokens_details")
    cached = _turn_value(details, "cached_tokens", 0) if details is not None else 0
    try:
        return {
            "input_tokens": max(0, int(input_tokens or 0)),
            "output_tokens": max(0, int(output_tokens or 0)),
            "total_tokens": max(0, int(total or 0)),
            "cached_tokens": max(0, int(cached or 0)),
        }
    except (TypeError, ValueError):
        return {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "cached_tokens": 0}


def estimate_tokens_from_text(text: str) -> int:
    """Very rough CJK-aware estimate used only when the provider omits usage."""
    body = str(text or "")
    cjk = len(re.findall(r"[\u3400-\u9fff]", body))
    other = len(body) - cjk
    return max(1, int(cjk + other / 3))


def estimate_cost(usage: dict[str, Any], model: str) -> dict[str, Any]:
    prices = load_prices().get(str(model or "").strip())
    if not prices:
        return {
            "estimated_cost": 0.0, "currency": "CNY", "priced": False,
            "note": "未配置该模型的估算单价",
        }
    cost = (
        float(usage.get("input_tokens", 0) or 0) / 1_000_000 * float(prices.get("input", 0))
        + float(usage.get("output_tokens", 0) or 0) / 1_000_000 * float(prices.get("output", 0))
    )
    return {
        "estimated_cost": round(cost, 6), "currency": "CNY", "priced": True,
        "note": "单价为可配置的估算值，非账单",
    }

"""阶段 2 实测：模型路由（分发 / 回退 / 用量）端到端验证。

1) 纯逻辑：route_request / should_fallback / extract_usage / estimate_cost
2) 本地 OpenAI-compatible mock：验证主模型失败后自动切换到 fallback
3) 真实凭据：从 CCSwitch 当前 Codex profile 读取配置（绝不打印密钥），
   发一次最小连接测试请求，确认现有渠道可用。

运行：
    python scripts/verify_model_routing.py
"""

from __future__ import annotations

import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("TCR_PMHC_ROOT", str(ROOT))
os.environ.setdefault("TCR_PMHC_DATA_ROOT", str(ROOT))
os.environ.setdefault("OPENAI_REQUEST_TIMEOUT_SECONDS", "30")
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "gui"))

from general_agent import model_router  # noqa: E402
from agent_backend import (  # noqa: E402
    OpenAIProvider, load_ccswitch_profile, test_provider_connection,
)

CALLS: list[str] = []


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(length).decode("utf-8"))
        model = str(payload.get("model") or "")
        CALLS.append(model)
        if model == "mock-primary":
            code, body = 429, {"error": {"message": "simulated overload",
                                          "type": "server_error", "code": 429}}
        elif model == "mock-authfail":
            code, body = 401, {"error": {"message": "invalid api key", "type": "invalid_request_error"}}
        else:
            code, body = 200, {
                "id": "chatcmpl-mock", "object": "chat.completion", "created": 1,
                "model": model,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "MOCK_OK"},
                             "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15},
            }
        raw = json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *_args: Any) -> None:
        return


def check_logic() -> dict[str, Any]:
    cfg = {"routing_mode": "auto",
           "routing_models": {"fast": "mock-primary", "reasoning": "mock-reasoning",
                              "fallback": "mock-fallback"}}
    fast = model_router.route_request(cfg, "列出数据库中的所有肽")
    reasoning = model_router.route_request(cfg, "分析并对比两类证据，判断哪个更可靠")
    attached = model_router.route_request(cfg, "读一下", {"attachments": [{"name": "a.pdf"}]})
    manual = model_router.route_request({"model": "mock-manual", "routing_mode": "manual"}, "分析")
    dedup = model_router.route_request(
        {"routing_mode": "auto", "routing_models": {"fast": "m1", "reasoning": "m2", "fallback": "m2"}},
        "分析并比较",
    )
    usage = model_router.extract_usage({"usage": {
        "prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15,
        "prompt_tokens_details": {"cached_tokens": 4},
    }})
    cost = model_router.estimate_cost({"input_tokens": 1_000_000, "output_tokens": 1_000_000},
                                      "deepseek-chat")
    checks = {
        "fast_route": fast["route"] == "fast" and fast["model"] == "mock-primary",
        "reasoning_route": reasoning["route"] == "reasoning" and reasoning["model"] == "mock-reasoning",
        "attachment_forces_reasoning": attached["route"] == "reasoning",
        "manual_bypasses_routing": manual["mode"] == "manual" and manual["chain"] == ["mock-manual"],
        "fallback_dedup": dedup["chain"] == ["m2"],
        "fallback_on_429": model_router.should_fallback(RuntimeError("HTTP 429 overload")),
        "no_fallback_on_auth": not model_router.should_fallback(RuntimeError("invalid api key")),
        "no_fallback_on_quota": not model_router.should_fallback(RuntimeError("余额不足")),
        "usage_normalized": usage == {"input_tokens": 10, "output_tokens": 5,
                                      "total_tokens": 15, "cached_tokens": 4},
        "cost_estimate": cost["priced"] and abs(cost["estimated_cost"] - 3.0) < 1e-6,
    }
    return {"checks": checks, "routes": {
        "fast": fast, "reasoning": reasoning, "attached": attached,
        "manual": manual, "dedup": dedup,
    }, "usage": usage, "cost": cost}


def check_mock_provider() -> dict[str, Any]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base_url = f"http://127.0.0.1:{server.server_port}/v1"
        provider = OpenAIProvider(api_key="sk-verify-local", base_url=base_url,
                                  protocol="chat_completions", provider_id="openai")
        cfg = {"routing_mode": "auto",
               "routing_models": {"fast": "mock-primary", "reasoning": "mock-primary",
                                  "fallback": "mock-fallback"}}
        route = model_router.route_request(cfg, "列出所有肽")
        CALLS.clear()
        answer = ""
        fallback_event = ""
        for index, model_name in enumerate(route["chain"]):
            try:
                answer = provider.answer("请只回复 OK", model_name)
                break
            except Exception as exc:
                if index + 1 < len(route["chain"]) and model_router.should_fallback(exc):
                    fallback_event = f"{model_name}: {str(exc)[:160]}"
                    continue
                raise
        calls_after_fallback = list(CALLS)

        # Auth errors must NOT trigger a model switch.
        CALLS.clear()
        auth_rejected = False
        try:
            provider.answer("请只回复 OK", "mock-authfail")
        except Exception as exc:
            auth_rejected = not model_router.should_fallback(exc)
        auth_calls = list(CALLS)

        checks = {
            "route_chain": route["chain"] == ["mock-primary", "mock-fallback"],
            "fallback_delivered_answer": answer == "MOCK_OK",
            "primary_then_fallback_called": calls_after_fallback == ["mock-primary", "mock-fallback"],
            "fallback_event_emitted": bool(fallback_event),
            "auth_error_no_retry": auth_rejected and auth_calls == ["mock-authfail"],
        }
        return {"checks": checks, "fallback_event": fallback_event,
                "calls": calls_after_fallback, "auth_calls": auth_calls,
                "answer": answer, "base_url": base_url}
    finally:
        server.shutdown()


def check_real_provider() -> dict[str, Any]:
    profile = load_ccswitch_profile()
    summary = {
        "status": profile.get("status"), "source": profile.get("source"),
        "profile_id": profile.get("profile_id"), "provider": profile.get("provider"),
        "model": profile.get("model"), "base_url": profile.get("base_url"),
        "protocol": profile.get("protocol"), "api_key_set": bool(profile.get("api_key")),
    }
    if not profile.get("api_key"):
        summary.update({"checks": {"real_call": False}, "error": "当前 profile 未读到密钥"})
        return summary
    os.environ["OPENAI_API_KEY"] = str(profile["api_key"])
    try:
        response = test_provider_connection(
            str(profile.get("provider") or "openai"),
            model=str(profile.get("model") or "") or None,
            base_url=str(profile.get("base_url") or "") or None,
            protocol=str(profile.get("protocol") or "") or None,
        )
        summary.update({
            "checks": {"real_call": response.get("status") == "ok"},
            "resolved_base_url": response.get("resolved_base_url"),
            "resolved_protocol": response.get("resolved_protocol"),
            "response": response.get("response"),
        })
    except Exception as exc:
        summary.update({"checks": {"real_call": False},
                        "error": f"{type(exc).__name__}: {str(exc)[:400]}"})
    return summary


def main() -> int:
    logic = check_logic()
    mock = check_mock_provider()
    real = check_real_provider()
    all_checks = {**logic["checks"], **mock["checks"], **real["checks"]}
    print(json.dumps({
        "status": "PASS" if all(all_checks[k] for k in logic["checks"]) and
                  all(all_checks[k] for k in mock["checks"]) else "PARTIAL",
        "checks": all_checks,
        "logic": logic,
        "mock_provider": mock,
        "real_provider": real,
    }, ensure_ascii=False, indent=2, default=str))
    mock_ok = all(logic["checks"].values()) and all(mock["checks"].values())
    return 0 if mock_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

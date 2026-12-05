"""阶段 2 实测：MCP 网关端到端验证。

不接任何外部服务：脚本自己启动 stdio / HTTP(JSON) / HTTP(SSE) 三种 mock
MCP server，用 general_agent.mcp 的真实实现完成工具发现、工具调用和
Agent 工具注册链路。配置被重定向到临时目录，不污染 data/mcp_servers.json。

运行：
    python scripts/verify_mcp_gateway.py
    python scripts/verify_mcp_gateway.py --mock-stdio   # 内部使用
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "gui"))
os.environ.setdefault("TCR_PMHC_ROOT", str(ROOT))
os.environ.setdefault("TCR_PMHC_DATA_ROOT", str(ROOT))

SCRIPT = Path(__file__).resolve()


def rpc_result(message: dict[str, Any]) -> dict[str, Any] | None:
    """Minimal MCP JSON-RPC handler shared by all mock transports."""
    method = str(message.get("method") or "")
    if not message.get("id"):
        return None  # notifications, e.g. notifications/initialized
    params = message.get("params") if isinstance(message.get("params"), dict) else {}
    if method == "initialize":
        return {
            "protocolVersion": str(params.get("protocolVersion") or "2025-03-26"),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "verify-mock-mcp", "version": "1.0"},
        }
    if method == "tools/list":
        return {"tools": [
            {
                "name": "echo",
                "description": "Return the input text with a prefix.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"text": {"type": "string"}},
                    "required": ["text"],
                },
            },
            {
                "name": "add",
                "description": "Add two integers.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}},
                    "required": ["a", "b"],
                },
            },
        ]}
    if method == "tools/call":
        name = str(params.get("name") or "")
        args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        if name == "echo":
            text = str(args.get("text") or "")
            return {
                "content": [{"type": "text", "text": f"ECHO:{text}"}],
                "structuredContent": {"echo": text},
            }
        if name == "add":
            try:
                total = int(args.get("a", 0)) + int(args.get("b", 0))
            except (TypeError, ValueError) as exc:
                return {"isError": True, "content": [{"type": "text", "text": str(exc)}]}
            return {
                "content": [{"type": "text", "text": str(total)}],
                "structuredContent": {"sum": total},
            }
        return {"isError": True, "content": [{"type": "text", "text": f"unknown tool {name}"}]}
    return {"error": {"code": -32601, "message": f"Method not found: {method}"}}


def serve_stdio() -> None:
    for line in sys.stdin:
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if not isinstance(message, dict):
            continue
        response = rpc_result(message)
        if response is not None:
            payload = {"jsonrpc": "2.0", "id": message.get("id"), "result": response}
            if "error" in response:
                payload.pop("result")
                payload["error"] = response["error"]
            sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
            sys.stdout.flush()


class _HTTPHandler(BaseHTTPRequestHandler):
    sse = False

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        try:
            message = json.loads(self.rfile.read(length).decode("utf-8"))
        except ValueError:
            self.send_error(400, "invalid json")
            return
        result = rpc_result(message) or {}
        payload = {"jsonrpc": "2.0", "id": message.get("id"), "result": result}
        if "error" in result:
            payload.pop("result")
            payload["error"] = result["error"]
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        if self.sse:
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            body = b"data: " + body + b"\n\n"
        else:
            self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args: Any) -> None:
        return


def start_http(sse: bool) -> tuple[ThreadingHTTPServer, str]:
    handler = type(f"Handler{'SSE' if sse else 'JSON'}", (_HTTPHandler,), {"sse": sse})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}/mcp"


def main() -> int:
    from general_agent import mcp
    from agent_tools import ToolRegistry, register_mcp_tools

    results: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(prefix="mcp_verify_") as tmp:
        # Isolate configuration so the real data/mcp_servers.json is untouched.
        mcp.CONFIG_PATH = Path(tmp) / "mcp_servers.json"
        json_server, json_url = start_http(False)
        sse_server, sse_url = start_http(True)
        try:
            mcp.save_servers([
                {
                    "server_id": "mock_stdio", "name": "Mock stdio",
                    "transport": "stdio",
                    "command": f'"{sys.executable}" "{SCRIPT}" --mock-stdio',
                    "auto_approve": False,
                },
                {
                    "server_id": "mock_http", "name": "Mock HTTP JSON",
                    "transport": "http", "url": json_url, "auto_approve": True,
                },
                {
                    "server_id": "mock_sse", "name": "Mock HTTP SSE",
                    "transport": "http", "url": sse_url,
                },
            ])

            servers = mcp.load_servers(reload=True)
            results["configured_servers"] = [s.server_id for s in servers]

            descriptors = mcp.tool_descriptors()
            results["discovered_tools"] = [d["name"] for d in descriptors]
            results["requires_review"] = {
                d["name"]: d["requires_review"] for d in descriptors
            }

            results["test_stdio"] = mcp.test_server("mock_stdio")
            results["test_http"] = mcp.test_server("mock_http")
            results["test_sse"] = mcp.test_server("mock_sse")

            results["call_stdio_echo"] = mcp.call_tool("mock_stdio", "echo", {"text": "hello"})
            results["call_http_add"] = mcp.call_tool("mock_http", "add", {"a": 2, "b": 3})
            results["call_sse_echo"] = mcp.call_tool("mock_sse", "echo", {"text": "sse-ok"})

            registry = ToolRegistry()
            register_mcp_tools(registry)
            envelope = registry.execute("mcp__mock_stdio__echo", {"text": "agent-layer"})
            results["agent_registry_execute"] = {
                "tool": envelope["tool"],
                "requires_review": envelope["requires_review"],
                "data": envelope["data"],
            }
        finally:
            json_server.shutdown()
            sse_server.shutdown()

    expected = {
        "configured_servers": ["mock_stdio", "mock_http", "mock_sse"],
        "discovered_tools_count": 6,
        "stdio_echo": "ECHO:hello",
        "http_add": "5",
        "sse_echo": "ECHO:sse-ok",
        "agent_layer": "ECHO:agent-layer",
    }
    checks = {
        "three_servers_loaded": results["configured_servers"] == expected["configured_servers"],
        "six_tools_discovered": len(results["discovered_tools"]) == expected["discovered_tools_count"],
        "stdio_transport": results["test_stdio"]["tool_count"] == 2 and results["test_stdio"]["transport"] == "stdio",
        "http_json_transport": results["test_http"]["tool_count"] == 2 and results["test_http"]["transport"] == "http",
        "http_sse_transport": results["test_sse"]["tool_count"] == 2,
        "stdio_call": results["call_stdio_echo"]["content"] == expected["stdio_echo"],
        "http_call": results["call_http_add"]["content"] == expected["http_add"],
        "sse_call": results["call_sse_echo"]["content"] == expected["sse_echo"],
        "agent_registry": results["agent_registry_execute"]["data"]["content"] == expected["agent_layer"],
        "review_policy": results["requires_review"]["mcp__mock_stdio__echo"] is True
        and results["requires_review"]["mcp__mock_http__echo"] is False,
    }
    print(json.dumps({
        "status": "PASS" if all(checks.values()) else "FAIL",
        "checks": checks,
        "expected": expected,
        "details": results,
    }, ensure_ascii=False, indent=2, default=str))
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    if "--mock-stdio" in sys.argv:
        serve_stdio()
    else:
        raise SystemExit(main())

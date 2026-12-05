"""Lightweight MCP gateway for the general Agent.

The gateway speaks JSON-RPC 2.0 over HTTP (including SSE responses) or over
line-delimited stdio.  It deliberately avoids a hard dependency on the official
``mcp`` package so the shipped desktop build keeps working offline.

Servers are configured in ``data/mcp_servers.json``.  Every discovered tool is
exposed to the Agent as ``mcp__<server>__<tool>`` and goes through the same
permission/approval path as a built-in tool.
"""

from __future__ import annotations

import json
import os
import queue
import re
import shlex
import subprocess
import threading
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .workspace import APP_ROOT, ensure_workspace

CONFIG_PATH = APP_ROOT / "data" / "mcp_servers.json"
TOOL_PREFIX = "mcp__"
CACHE_TTL_SECONDS = 120
MAX_RESPONSE_CHARS = 200_000
PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")

_SERVERS: list["MCPServer"] | None = None
_TOOL_CACHE: dict[str, Any] = {"stamp": 0.0, "tools": []}
_LOCK = threading.RLock()


@dataclass
class MCPServer:
    server_id: str
    name: str = ""
    transport: str = "http"
    url: str = ""
    command: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    enabled: bool = True
    auto_approve: bool = False
    timeout: float = 20.0

    @classmethod
    def from_dict(cls, value: Any) -> "MCPServer | None":
        if not isinstance(value, dict):
            return None
        server_id = _safe_id(value.get("server_id") or value.get("id") or "")
        if not server_id:
            return None
        transport = str(value.get("transport") or "http").strip().lower()
        if transport not in {"http", "stdio"}:
            transport = "http"
        headers = value.get("headers") if isinstance(value.get("headers"), dict) else {}
        try:
            timeout = float(value.get("timeout") or 20)
        except (TypeError, ValueError):
            timeout = 20.0
        return cls(
            server_id=server_id,
            name=str(value.get("name") or server_id),
            transport=transport,
            url=str(value.get("url") or "").strip(),
            command=str(value.get("command") or "").strip(),
            headers={str(k): str(v) for k, v in headers.items()},
            enabled=bool(value.get("enabled", True)),
            auto_approve=bool(value.get("auto_approve", False)),
            timeout=max(3.0, min(timeout, 120.0)),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _safe_id(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "_", str(value or "").strip())[:80]


def invalidate_cache() -> None:
    global _TOOL_CACHE
    with _LOCK:
        _TOOL_CACHE = {"stamp": 0.0, "tools": []}


def load_servers(*, reload: bool = False) -> list[MCPServer]:
    global _SERVERS
    with _LOCK:
        if _SERVERS is not None and not reload:
            return list(_SERVERS)
        servers: list[MCPServer] = []
        if CONFIG_PATH.exists():
            try:
                payload = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
                raw_servers = payload.get("servers") if isinstance(payload, dict) else payload
                if isinstance(raw_servers, list):
                    seen: set[str] = set()
                    for raw in raw_servers:
                        server = MCPServer.from_dict(raw)
                        if server and server.server_id not in seen:
                            seen.add(server.server_id)
                            servers.append(server)
            except (OSError, ValueError):
                servers = []
        _SERVERS = servers
        invalidate_cache()
        return list(servers)


def save_servers(servers: list[dict[str, Any]] | list[MCPServer]) -> list[MCPServer]:
    global _SERVERS
    values: list[MCPServer] = []
    seen: set[str] = set()
    for raw in servers or []:
        server = raw if isinstance(raw, MCPServer) else MCPServer.from_dict(raw)
        if server and server.server_id not in seen:
            seen.add(server.server_id)
            values.append(server)
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(
        json.dumps({"servers": [item.to_dict() for item in values]}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    with _LOCK:
        _SERVERS = values
        invalidate_cache()
    return list(values)


def save_server(config: dict[str, Any]) -> list[MCPServer]:
    items = [item.to_dict() for item in load_servers()]
    target = _safe_id(config.get("server_id") or config.get("id") or "")
    items = [item for item in items if _safe_id(item.get("server_id") or item.get("id")) != target]
    items.append(dict(config))
    return save_servers(items)


def remove_server(server_id: str) -> list[MCPServer]:
    key = _safe_id(server_id)
    return save_servers([
        item.to_dict() for item in load_servers() if item.server_id != key
    ])


def _request_id() -> int:
    return int(time.time_ns() % 2_000_000_000)


def _sanitize(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    text = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", text)
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
    if len(text) > MAX_RESPONSE_CHARS:
        return text[:MAX_RESPONSE_CHARS] + "\n...[响应已截断]"
    return text


def _read_event_stream(body: str, expected_id: int) -> dict[str, Any]:
    for line in body.splitlines():
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if not payload or payload == "[DONE]":
            continue
        try:
            message = json.loads(payload)
        except ValueError:
            continue
        if isinstance(message, dict) and message.get("id") == expected_id:
            return message
    raise RuntimeError("MCP 服务端未返回与请求匹配的 SSE 响应")


def _http_request(server: MCPServer, method: str, params: dict[str, Any]) -> dict[str, Any]:
    request_id = _request_id()
    payload = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    headers.update(server.headers)
    url = server.url
    if not re.match(r"^https?://", url, re.IGNORECASE):
        raise ValueError(f"MCP 服务器 {server.server_id} 的 URL 无效：{url}")
    request = urllib.request.Request(
        url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers, method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=server.timeout) as response:
            body = response.read().decode("utf-8", "replace")
            content_type = str(response.headers.get("Content-Type") or "")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:1000]
        raise RuntimeError(f"MCP HTTP {exc.code}: {_sanitize(detail)}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"MCP 连接失败：{exc.reason}") from exc
    message = (
        _read_event_stream(body, request_id)
        if "text/event-stream" in content_type.lower()
        else json.loads(body or "{}")
    )
    if not isinstance(message, dict):
        raise RuntimeError("MCP 响应格式无效")
    if message.get("error"):
        raise RuntimeError(_sanitize(message["error"]))
    result = message.get("result")
    if not isinstance(result, dict):
        raise RuntimeError("MCP 响应缺少 result 对象")
    return result


def _stdio_request(server: MCPServer, method: str, params: dict[str, Any]) -> dict[str, Any]:
    try:
        # POSIX mode treats backslashes as escapes and corrupts Windows paths
        # (C:\...\python.exe -> C:...python.exe), which also breaks the
        # executable allow-list below.  Keep backslashes verbatim on Windows
        # and strip the literal quotes that posix=False preserves.
        argv = shlex.split(server.command, posix=(os.name != "nt"))
    except ValueError as exc:
        raise ValueError(f"MCP stdio 命令解析失败：{exc}") from exc
    if os.name == "nt":
        argv = [item[1:-1] if len(item) >= 2 and item[0] == item[-1] == '"' else item
                for item in argv]
    allowed = {"python": 1, "python.exe": 1, "py": 1, "py.exe": 1,
               "node": 1, "node.exe": 1, "npx": 1, "npx.cmd": 1,
               "uvx": 1, "uvx.exe": 1}
    if not argv or Path(argv[0]).name.lower() not in allowed:
        raise PermissionError("MCP stdio 命令必须使用 python/py/node/npx/uvx 启动")
    env = dict(os.environ)
    env.update({str(k): str(v) for k, v in server.headers.items() if str(k).isidentifier()})
    request_id = _request_id()
    payload = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
    process = subprocess.Popen(
        argv, cwd=str(ensure_workspace()), env=env,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
    )
    responses: queue.Queue[dict[str, Any]] = queue.Queue()

    def reader() -> None:
        try:
            assert process.stdout is not None
            for line in process.stdout:
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if isinstance(message, dict) and message.get("id") == request_id:
                    responses.put(message)
                    return
        except Exception:
            pass
        finally:
            responses.put({})

    threading.Thread(target=reader, daemon=True).start()
    try:
        assert process.stdin is not None
        process.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        process.stdin.flush()
        try:
            message = responses.get(timeout=server.timeout)
        except queue.Empty as exc:
            raise RuntimeError("MCP stdio 请求超时") from exc
        if not message:
            raise RuntimeError("MCP stdio 进程未返回有效响应")
        if message.get("error"):
            raise RuntimeError(_sanitize(message["error"]))
        result = message.get("result")
        if not isinstance(result, dict):
            raise RuntimeError("MCP stdio 响应缺少 result 对象")
        return result
    finally:
        try:
            if process.stdin and not process.stdin.closed:
                process.stdin.close()
        except Exception:
            pass
        try:
            process.terminate()
            process.wait(timeout=2)
        except Exception:
            try:
                process.kill()
            except Exception:
                pass


def _rpc(server: MCPServer, method: str, params: dict[str, Any]) -> dict[str, Any]:
    if server.transport == "stdio":
        return _stdio_request(server, method, params)
    return _http_request(server, method, params)


def _initialize(server: MCPServer) -> None:
    errors: list[str] = []
    for version in PROTOCOL_VERSIONS:
        try:
            _rpc(server, "initialize", {
                "protocolVersion": version,
                "capabilities": {},
                "clientInfo": {"name": "TCR-pMHC Workbench", "version": "1.0"},
            })
            return
        except Exception as exc:
            errors.append(str(exc))
            if "protocol" not in str(exc).lower():
                break
    raise RuntimeError("MCP 初始化失败：" + "；".join(errors[:2]))


def list_server_tools(server: MCPServer) -> list[dict[str, Any]]:
    _initialize(server)
    result = _rpc(server, "tools/list", {})
    tools = result.get("tools") if isinstance(result.get("tools"), list) else []
    cleaned: list[dict[str, Any]] = []
    for tool in tools:
        if not isinstance(tool, dict) or not str(tool.get("name") or "").strip():
            continue
        schema = tool.get("inputSchema") if isinstance(tool.get("inputSchema"), dict) else {
            "type": "object", "properties": {},
        }
        schema.setdefault("type", "object")
        cleaned.append({
            "name": str(tool["name"]),
            "description": str(tool.get("description") or f"MCP 工具：{tool['name']}")[:1000],
            "inputSchema": schema,
        })
    return cleaned


def tool_descriptors() -> list[dict[str, Any]]:
    """Return cacheable MCP tool descriptors for registry/schema injection."""
    now = time.time()
    with _LOCK:
        if _TOOL_CACHE["tools"] and now - float(_TOOL_CACHE["stamp"]) < CACHE_TTL_SECONDS:
            return list(_TOOL_CACHE["tools"])
    descriptors: list[dict[str, Any]] = []
    for server in load_servers():
        if not server.enabled:
            continue
        try:
            tools = list_server_tools(server)
        except Exception:
            continue
        for tool in tools:
            descriptors.append({
                "name": f"{TOOL_PREFIX}{server.server_id}__{_safe_id(tool['name'])}",
                "description": f"[{server.name}] {tool['description']}",
                "parameters": tool["inputSchema"],
                "server_id": server.server_id,
                "remote_name": tool["name"],
                "requires_review": not server.auto_approve,
            })
    with _LOCK:
        _TOOL_CACHE.update({"stamp": time.time(), "tools": descriptors})
    return list(descriptors)


def call_tool(server_id: str, tool_name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    key = _safe_id(server_id)
    server = next((item for item in load_servers() if item.server_id == key), None)
    if server is None:
        raise KeyError(f"未找到 MCP 服务器：{server_id}")
    if not server.enabled:
        raise PermissionError(f"MCP 服务器 {server_id} 已停用")
    _initialize(server)
    result = _rpc(server, "tools/call", {
        "name": str(tool_name),
        "arguments": arguments or {},
    })
    is_error = bool(result.get("isError"))
    parts: list[str] = []
    content = result.get("content") if isinstance(result.get("content"), list) else []
    for item in content:
        if isinstance(item, dict) and str(item.get("type") or "") == "text":
            parts.append(str(item.get("text") or ""))
        elif isinstance(item, str):
            parts.append(item)
    text = _sanitize("\n".join(part for part in parts if part))
    if not text and result.get("structuredContent") is not None:
        text = _sanitize(result["structuredContent"])
    if is_error:
        raise RuntimeError(f"MCP 工具返回错误：{text[:2000]}")
    return {
        "server": server.name,
        "server_id": server.server_id,
        "tool": tool_name,
        "content": text,
        "structuredContent": result.get("structuredContent"),
    }


def test_server(server_id: str) -> dict[str, Any]:
    key = _safe_id(server_id)
    server = next((item for item in load_servers() if item.server_id == key), None)
    if server is None:
        raise KeyError(f"未找到 MCP 服务器：{server_id}")
    started = time.monotonic()
    tools = list_server_tools(server)
    invalidate_cache()
    return {
        "server_id": server.server_id,
        "name": server.name,
        "transport": server.transport,
        "tool_count": len(tools),
        "tools": [item["name"] for item in tools],
        "elapsed_seconds": round(max(0.0, time.monotonic() - started), 2),
    }

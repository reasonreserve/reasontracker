"""Streamable HTTP JSON-RPC 2.0 front for the Arujälgija MCP gate.

Notifications (no `id`, including `notifications/initialized`) return HTTP 202
and an empty body. A `tools/call` without a standing policy does not touch the
target MCP server: the caller gets a pending warning and an approval URL.
"""

from __future__ import annotations

import json
from typing import Any

from reasontracker.mcp_gate import GateEngine
from reasontracker.usage import ApiError

_PROTOCOL_VERSION = "2025-06-18"
_NUMERIC_KEYS = {
    "availableBalance",
    "unsettledAvailableBalance",
    "monthlyIncome",
    "maxLimit",
    "interestRate",
}

__all__ = ["handle_mcp_rpc"]


def handle_mcp_rpc(
    engine: GateEngine,
    payload: Any,
    headers: dict[str, str],
    server_id: str | None = None,
    base_url: str = "http://127.0.0.1:8073",
) -> tuple[int, dict[str, Any] | None]:
    if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0" or not isinstance(payload.get("method"), str):
        return _invalid_request()
    if "id" not in payload:
        return 202, None
    method = payload["method"]
    if method == "initialize":
        return 200, _result(payload, _initialize_result())
    if method == "ping" or method.startswith("notifications/"):
        return 200, _result(payload, {})
    if method == "tools/list":
        try:
            tools = _tools(engine, _clean_server_id(server_id))
        except ApiError as err:
            return 200, _failure(payload.get("id"), -32000, err.message)
        return 200, _result(payload, {"tools": tools})
    if method == "tools/call":
        return _tools_call(engine, payload, headers, _clean_server_id(server_id), base_url)
    return 200, _failure(payload.get("id"), -32601, "Method not found")


def _tools_call(
    engine: GateEngine,
    payload: dict[str, Any],
    headers: dict[str, str],
    server_id: str | None,
    base_url: str,
) -> tuple[int, dict[str, Any]]:
    params = payload.get("params")
    if not isinstance(params, dict):
        return 200, _failure(payload.get("id"), -32602, "Invalid params")
    name = params.get("name")
    if not isinstance(name, str) or not name.strip():
        return 200, _failure(payload.get("id"), -32602, "Invalid params")
    arguments = params.get("arguments", {})
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        return 200, _failure(payload.get("id"), -32602, "Invalid params")
    body: dict[str, Any] = {
        "subject": _header(headers, "X-ReasonTracker-Subject", "EE60001019906") or "EE60001019906",
        "toolName": name.strip(),
        "arguments": arguments,
        "agent": {"name": _header(headers, "X-ReasonTracker-Agent", "Claude (Anthropic)") or "Claude (Anthropic)"},
    }
    if server_id:
        body["serverId"] = server_id
    request_id = _header(headers, "X-ReasonTracker-Request-Id")
    if request_id:
        body["requestId"] = request_id
    reason = _header(headers, "X-ReasonTracker-Reason")
    if reason:
        body["reasonText"] = reason
    wait_ms = _wait_ms(headers)
    try:
        gate = engine.prepare_call(body, apply_standing_policy=True)
        if gate.get("status") == "PENDING" and wait_ms > 0:
            gate = engine.wait_for_gate(gate["gateId"], wait_ms)
    except ApiError as err:
        return 200, _failure(payload.get("id"), -32000, err.message)
    return 200, _result(payload, _call_result(gate, base_url))


def _call_result(gate: dict[str, Any], base_url: str) -> dict[str, Any]:
    status = gate.get("status")
    if status in {"ALLOW_ONCE", "ALLOW_ALWAYS"}:
        filtered = (gate.get("execution") or {}).get("filteredPayload")
        reason = gate.get("reason") or {}
        mcp = reason.get("mcp") if isinstance(reason, dict) else {}
        over = bool((mcp or {}).get("overCollection"))
        return {
            "content": [{"type": "text", "text": json.dumps(filtered, ensure_ascii=False)}],
            "structuredContent": filtered,
            "isError": False,
            "_meta": {
                "gateId": gate.get("gateId"),
                "logId": gate.get("logId"),
                "status": status,
                "overCollection": over,
            },
        }
    if status == "DENY":
        return {
            "content": [{"type": "text", "text": "Kasutaja keelas andmete edastamise Arujälgijas."}],
            "isError": True,
            "_meta": {
                "gateId": gate.get("gateId"),
                "logId": gate.get("logId"),
                "status": "DENY",
            },
        }
    approval_url = f"{base_url.rstrip('/')}/?gate={gate.get('gateId')}"
    return {
        "content": [
            {
                "type": "text",
                "text": f"Arujälgija hoiatus: enne MCP päringut on vajalik kasutaja kinnitus ({approval_url}).",
            }
        ],
        "isError": True,
        "_meta": {
            "gateId": gate.get("gateId"),
            "status": "PENDING",
            "approvalUrl": approval_url,
            "outboundFields": gate.get("outboundFields") or [],
            "inboundFields": gate.get("inboundFields") or [],
            "summary": gate.get("summary") or {},
        },
    }


def _tools(engine: GateEngine, server_id: str | None) -> list[dict[str, Any]]:
    servers = list(engine.catalog().get("servers") or [])
    if server_id:
        servers = [server for server in servers if server.get("id") == server_id]
        if not servers:
            raise ApiError(404, f"MCP serverit ei leitud: {server_id}")
    qualify = server_id is None
    listed: list[dict[str, Any]] = []
    for server in servers:
        for tool in server.get("tools") or []:
            if isinstance(tool, dict) and tool.get("name"):
                listed.append(_tool_descriptor(server, tool, qualify=qualify))
    return listed


def _tool_descriptor(server: dict[str, Any], tool: dict[str, Any], *, qualify: bool) -> dict[str, Any]:
    tool_name = str(tool["name"])
    name = f"{server['id']}__{tool_name}" if qualify else tool_name
    title = str(tool.get("title") or tool_name)
    description = f"{server.get('name') or server.get('id')} — {title}"
    scope = tool.get("scope")
    if isinstance(scope, str) and scope.strip():
        description += f" ({scope.strip()})"
    warning = tool.get("limitation") or tool.get("middlewareNote") or ""
    if isinstance(warning, str) and warning.strip():
        description += f". {warning.strip()}"
    outbound = tool.get("outboundSchema") if isinstance(tool.get("outboundSchema"), list) else []
    properties: dict[str, Any] = {}
    required: list[str] = []
    for field in outbound:
        if not isinstance(field, dict) or not isinstance(field.get("key"), str):
            continue
        key = field["key"]
        prop: dict[str, Any] = {
            "type": "number" if key in _NUMERIC_KEYS else "string",
            "description": str(field.get("description") or field.get("label") or ""),
        }
        if field.get("label"):
            prop["title"] = str(field["label"])
        properties[key] = prop
        if field.get("necessity") == "required":
            required.append(key)
    return {
        "name": name,
        "description": description,
        "inputSchema": {"type": "object", "properties": properties, "required": required},
    }


def _initialize_result() -> dict[str, Any]:
    return {
        "protocolVersion": _PROTOCOL_VERSION,
        "capabilities": {"tools": {"listChanged": False}},
        "serverInfo": {"name": "arujalgija-mcp-gate", "version": "0.2.0"},
    }


def _clean_server_id(server_id: str | None) -> str | None:
    if server_id is None:
        return None
    text = str(server_id).strip()
    return text or None


def _header(headers: Any, name: str, default: str | None = None) -> str | None:
    if not headers:
        return _clean_header(default)
    target = name.lower()
    items = headers.items() if hasattr(headers, "items") else []
    for key, value in items:
        if str(key).lower() != target or value is None:
            continue
        text = str(value).strip()
        return text or _clean_header(default)
    if hasattr(headers, "get"):
        for variant in (name, name.lower(), name.upper()):
            value = headers.get(variant)
            if value:
                text = str(value).strip()
                if text:
                    return text
    return _clean_header(default)


def _clean_header(value: str | None) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _wait_ms(headers: Any) -> int:
    raw = _header(headers, "X-ReasonTracker-Wait-Ms", "0") or "0"
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 0


def _result(payload: dict[str, Any], result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": payload.get("id"), "result": result}


def _failure(rpc_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": code, "message": message}}


def _invalid_request() -> tuple[int, dict[str, Any]]:
    return 400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}

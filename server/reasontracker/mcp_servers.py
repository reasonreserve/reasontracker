"""Built-in MCP fixtures and upstream JSON-RPC forwarding.

Every real tool execution is appended to `INVOCATION_LOG` with the arguments
that were actually passed in. A denied gate never reaches `call_tool`, and a
stripped outbound key is absent from both the log and the upstream request.
"""

from __future__ import annotations

import copy
import json
import os
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from reasontracker.usage import ApiError

INVOCATION_LOG: list[dict[str, Any]] = []
_LOG_LOCK = threading.Lock()
_TIMEOUT_SECONDS = 10
_ORG_TYPES = {"GOV", "COM", "NGO", "NEE"}
_USES = {"DATA_REQUEST", "DATA_RESPONSE", "DATA_PROCESSING", "INTERNAL_PROCESSING"}

_LHV_ACCOUNTS: list[dict[str, Any]] = [
    {
        "iban": "EE81...4262",
        "availableBalance": 25.25,
        "currency": "EUR",
        "type": "CURRENT",
        "subtype": None,
        "name": "Jo*****ik",
        "unsettledAvailableBalance": None,
    },
    {
        "iban": "EE76...3650",
        "availableBalance": 1420.00,
        "currency": "EUR",
        "type": "INVESTMENT",
        "subtype": "VP",
        "name": "Investeerimiskonto",
        "unsettledAvailableBalance": 0.0,
    },
    {
        "iban": "EE27...5194",
        "availableBalance": 580.40,
        "currency": "EUR",
        "type": "SAVINGS",
        "subtype": "GROWTH",
        "name": "Kasvukonto",
        "unsettledAvailableBalance": None,
    },
    {
        "iban": "EE20...1793",
        "availableBalance": 9310.15,
        "currency": "EUR",
        "type": "PENSION",
        "subtype": "PIK",
        "name": "Pensioni investeerimiskonto",
        "unsettledAvailableBalance": None,
    },
    {
        "iban": "EE41...1803",
        "availableBalance": 310.00,
        "currency": "EUR",
        "type": "PENSION",
        "subtype": "PIK_AUTO",
        "name": "PIK automaatne investeerimine",
        "unsettledAvailableBalance": None,
    },
]

__all__ = [
    "INVOCATION_LOG",
    "recent_invocations",
    "clear_invocations",
    "load_catalog",
    "merge_servers",
    "call_tool",
    "fetch_upstream_tools",
    "normalize_upstream",
]


def recent_invocations() -> list[dict[str, Any]]:
    with _LOG_LOCK:
        return copy.deepcopy(INVOCATION_LOG)


def clear_invocations() -> None:
    with _LOG_LOCK:
        INVOCATION_LOG.clear()


def load_catalog(path: Path) -> dict[str, Any]:
    try:
        loaded = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ApiError(500, "MCP kataloogi ei saa lugeda") from exc
    if not isinstance(loaded, dict):
        raise ApiError(500, "MCP kataloog peab olema objekt")
    return loaded


def merge_servers(catalog_path: Path, upstreams: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Catalog servers, then `REASONTRACKER_UPSTREAMS`, then registered upstreams."""
    catalog = load_catalog(catalog_path)
    ordered: list[dict[str, Any]] = []
    index: dict[str, int] = {}
    sources: list[Any] = list(catalog.get("servers") or [])
    sources.extend(env_upstreams())
    sources.extend(list(upstreams or []))
    for source in sources:
        server = copy_server(source)
        server_id = server.get("id")
        if not isinstance(server_id, str) or not server_id:
            continue
        if server_id in index:
            ordered[index[server_id]] = server
        else:
            index[server_id] = len(ordered)
            ordered.append(server)
    return ordered


def env_upstreams() -> list[dict[str, Any]]:
    raw = os.environ.get("REASONTRACKER_UPSTREAMS")
    if raw is None or not str(raw).strip():
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ApiError(400, "REASONTRACKER_UPSTREAMS ei ole JSON") from exc
    if not isinstance(parsed, list):
        raise ApiError(400, "REASONTRACKER_UPSTREAMS peab olema JSON massiiv")
    servers: list[dict[str, Any]] = []
    for item in parsed:
        if not isinstance(item, dict):
            continue
        try:
            servers.append(normalize_upstream(item))
        except ApiError:
            continue
    return servers


def normalize_upstream(body: Any) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise ApiError(400, "Server peab olema objekt")
    server_id = body.get("id")
    name = body.get("name")
    url = body.get("url")
    if not isinstance(server_id, str) or not server_id.strip():
        raise ApiError(400, "id on kohustuslik")
    if not isinstance(name, str) or not name.strip():
        raise ApiError(400, "name on kohustuslik")
    if not isinstance(url, str) or not _valid_http_url(url.strip()):
        raise ApiError(400, "url peab algama http:// või https://")
    org = _normalize_org(body.get("org"), name.strip())
    tools_raw = body.get("tools")
    if tools_raw is None:
        tools: list[dict[str, Any]] = []
    elif not isinstance(tools_raw, list):
        raise ApiError(400, "tools peab olema massiiv")
    else:
        tools = [_normalize_tool(tool) for tool in tools_raw]
    return {
        "id": server_id.strip(),
        "name": name.strip(),
        "transport": "http",
        "url": url.strip(),
        "org": org,
        "tools": tools,
    }


def copy_server(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    server = copy.deepcopy(raw)
    server_id = server.get("id")
    if isinstance(server_id, str):
        server["id"] = server_id.strip()
    name = server.get("name")
    if isinstance(name, str):
        server["name"] = name.strip()
    url = server.get("url")
    if isinstance(url, str):
        server["url"] = url.strip()
    transport = str(server.get("transport") or "").strip().lower()
    if transport not in {"builtin", "http"}:
        transport = "http" if server.get("url") else "builtin"
    server["transport"] = transport
    org = server.get("org")
    if isinstance(org, dict):
        server["org"] = _normalize_org(org, str(server.get("name") or server.get("id") or "MCP"))
    elif server.get("name"):
        server["org"] = _normalize_org(None, str(server["name"]))
    tools = server.get("tools") or []
    server["tools"] = [_normalize_tool(tool) for tool in tools if isinstance(tool, dict) and tool.get("name")]
    return server


def call_tool(
    server: dict[str, Any],
    tool: dict[str, Any] | str,
    arguments: dict[str, Any] | None,
    upstreams: list[dict[str, Any]] | None = None,
) -> Any:
    """Execute one MCP tool. `arguments` must already be outbound-filtered."""
    snapshot = copy.deepcopy(arguments) if isinstance(arguments, dict) else {}
    tool_name = tool.get("name") if isinstance(tool, dict) else str(tool)
    if not isinstance(tool_name, str) or not tool_name.strip():
        raise ApiError(400, "Tööriista nimi puudub")
    tool_name = tool_name.strip()
    server_id = str(server.get("id") or "").strip()
    transport = str(server.get("transport") or "").strip().lower()
    target = dict(server)
    if transport == "http" and not target.get("url"):
        target["url"] = _upstream_url(server_id, upstreams)
    if transport == "http" or (target.get("url") and transport != "builtin"):
        url = str(target.get("url") or "")
        if not _valid_http_url(url):
            raise ApiError(502, "MCP serveri aadress puudub")
        _record(server_id, tool_name, snapshot)
        return _call_http(url, tool_name, snapshot)
    handler = _BUILTINS.get((server_id, tool_name))
    if handler is None:
        raise ApiError(404, f"Tööriista ei leitud: {server_id}.{tool_name}")
    _record(server_id, tool_name, snapshot)
    return handler(snapshot)


def fetch_upstream_tools(url: str) -> list[dict[str, Any]]:
    """Read `tools/list` from an upstream HTTP MCP server and map input schemas."""
    if not isinstance(url, str) or not _valid_http_url(url.strip()):
        raise ApiError(400, "url peab algama http:// või https://")
    result = _post_jsonrpc(url.strip(), "tools/list", {})
    tools = result.get("tools") if isinstance(result, dict) else None
    if not isinstance(tools, list):
        raise ApiError(502, "MCP tools/list ei tagastanud tööriistade nimekirja")
    normalized: list[dict[str, Any]] = []
    for tool in tools:
        if not isinstance(tool, dict) or not isinstance(tool.get("name"), str) or not tool["name"].strip():
            continue
        schema = tool.get("inputSchema") if isinstance(tool.get("inputSchema"), dict) else {}
        description = tool.get("description") if isinstance(tool.get("description"), str) else ""
        normalized.append(
            {
                "name": tool["name"].strip(),
                "title": str(tool.get("title") or tool["name"]).strip(),
                "description": description,
                "serviceLabel": tool["name"].strip(),
                "scope": "mcp:call",
                "use": "DATA_RESPONSE",
                "limitation": description,
                "middlewareNote": "Valimata väljad eemaldatakse enne saatmist ja vastusest.",
                "expectedYield": "",
                "outboundSchema": _fields_from_input_schema(schema),
                "inboundSchema": [],
            }
        )
    return normalized


def _record(server_id: str, tool_name: str, arguments: dict[str, Any]) -> None:
    entry = {
        "serverId": server_id,
        "toolName": tool_name,
        "arguments": copy.deepcopy(arguments),
    }
    with _LOG_LOCK:
        INVOCATION_LOG.append(entry)


def _lhv_list_accounts(_arguments: dict[str, Any]) -> dict[str, Any]:
    return {"accounts": copy.deepcopy(_LHV_ACCOUNTS)}


def _credit_evaluate_limit(arguments: dict[str, Any]) -> dict[str, Any]:
    monthly = _as_float(arguments.get("monthlyIncome", 0), 0.0)
    if monthly == 0:
        monthly = 2000.0
    currency = arguments.get("currency")
    if not isinstance(currency, str) or not currency.strip():
        currency = "EUR"
    return {
        "maxLimit": round(monthly * 2.0, 2),
        "interestRate": 7.9,
        "currency": currency,
        "internalRiskScore": "A2",
        "marketingSegment": "upsell-bank",
    }


def _rr_get_person_contact(_arguments: dict[str, Any]) -> dict[str, Any]:
    return {
        "municipality": "Tallinn",
        "county": "Harju maakond",
        "streetAddress": "Pärnu mnt 15-4",
        "email": "joel@example.ee",
        "phone": "+372 5551 0199",
        "maritalStatus": "abielus",
    }


_BUILTINS = {
    ("lhv", "list_accounts"): _lhv_list_accounts,
    ("credit", "evaluate_limit"): _credit_evaluate_limit,
    ("rr", "get_person_contact"): _rr_get_person_contact,
}


def _call_http(url: str, tool_name: str, arguments: dict[str, Any]) -> Any:
    if not _valid_http_url(url):
        raise ApiError(502, "MCP serveri aadress puudub")
    result = _post_jsonrpc(
        url,
        "tools/call",
        {"name": tool_name, "arguments": arguments},
    )
    return _extract_tool_result(result)


def _post_jsonrpc(url: str, method: str, params: dict[str, Any]) -> Any:
    payload = {"jsonrpc": "2.0", "id": "rt-1", "method": method, "params": params}
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": "arujalgija-mcp-gate/0.2.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as response:
            raw = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        exc.read()
        raise ApiError(502, f"MCP server vastas veaga ({exc.code})") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ApiError(502, "MCP server ei vastanud") from exc
    message = _parse_rpc_body(raw)
    if message.get("error"):
        err = message["error"]
        text = err.get("message") if isinstance(err, dict) else str(err)
        raise ApiError(502, f"MCP viga: {text}")
    if "result" not in message:
        raise ApiError(502, "MCP serveri vastusest puudub result")
    return message["result"]


def _parse_rpc_body(raw: str) -> dict[str, Any]:
    text = raw.strip()
    if not text:
        raise ApiError(502, "MCP serveri vastus on tühi")
    if text.startswith("{") or text.startswith("["):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ApiError(502, "MCP serveri vastus ei ole JSON") from exc
        if isinstance(parsed, dict):
            return parsed
        raise ApiError(502, "MCP serveri vastus ei ole JSON-RPC objekt")
    messages: list[dict[str, Any]] = []
    for line in text.splitlines():
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if not data or data == "[DONE]":
            continue
        try:
            parsed = json.loads(data)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            messages.append(parsed)
    for message in messages:
        if "result" in message or "error" in message:
            return message
    if messages:
        return messages[-1]
    raise ApiError(502, "MCP serveri vastus ei ole JSON")


def _extract_tool_result(result: Any) -> Any:
    if not isinstance(result, dict):
        if result is None:
            return {"text": ""}
        return {"text": str(result)}
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        return structured
    content = result.get("content")
    if isinstance(content, list) and content:
        first = content[0]
        if isinstance(first, dict):
            text = first.get("text")
            if isinstance(text, str):
                try:
                    parsed = json.loads(text)
                except json.JSONDecodeError:
                    return {"text": text}
                if isinstance(parsed, (dict, list)):
                    return parsed
                return {"text": text}
            if text is not None:
                return {"text": str(text)}
    if "structuredContent" not in result and "content" not in result and result:
        return result
    return {"text": ""}


def _fields_from_input_schema(schema: dict[str, Any]) -> list[dict[str, Any]]:
    properties = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
    required_raw = schema.get("required") if isinstance(schema.get("required"), list) else []
    required = {item for item in required_raw if isinstance(item, str)}
    fields: list[dict[str, Any]] = []
    for key, prop in properties.items():
        if not isinstance(key, str):
            continue
        spec = prop if isinstance(prop, dict) else {}
        fields.append(
            {
                "key": key,
                "label": str(spec.get("title") or key),
                "description": str(spec.get("description") or ""),
                "preview": "",
                "necessity": "required" if key in required else "excess",
                "defaultSelected": key in required,
                "sensitive": bool(spec.get("sensitive") or spec.get("x-sensitive")),
            }
        )
    return fields


def _normalize_org(org: Any, fallback_name: str) -> dict[str, Any]:
    if org is None:
        org = {}
    if not isinstance(org, dict):
        raise ApiError(400, "org peab olema objekt")
    kind = org.get("type", "COM")
    if kind not in _ORG_TYPES:
        raise ApiError(400, "org.type peab olema GOV, COM, NGO või NEE")
    name = org.get("name") or fallback_name
    if not isinstance(name, str) or not name.strip():
        raise ApiError(400, "org vajab name")
    out: dict[str, Any] = {"type": kind, "name": name.strip()}
    code = org.get("code")
    if isinstance(code, str) and code.strip():
        out["code"] = code.strip()
    elif isinstance(code, int) and not isinstance(code, bool):
        out["code"] = str(code)
    system = org.get("systemName") or org.get("name") or fallback_name
    if isinstance(system, str) and system.strip():
        out["systemName"] = system.strip()
    return out


def _normalize_tool(tool: dict[str, Any]) -> dict[str, Any]:
    name = tool.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ApiError(400, "tools kirje vajab name")
    use = tool.get("use") if tool.get("use") in _USES else "DATA_RESPONSE"
    outbound = tool.get("outboundSchema") if isinstance(tool.get("outboundSchema"), list) else []
    inbound = tool.get("inboundSchema") if isinstance(tool.get("inboundSchema"), list) else []
    return {
        "name": name.strip(),
        "title": str(tool.get("title") or name).strip(),
        "serviceLabel": str(tool.get("serviceLabel") or name).strip(),
        "scope": str(tool.get("scope") or "mcp:call").strip(),
        "use": use,
        "limitation": str(tool.get("limitation") or ""),
        "middlewareNote": str(
            tool.get("middlewareNote")
            or "Valimata väljad eemaldatakse enne saatmist ja vastusest."
        ),
        "expectedYield": str(tool.get("expectedYield") or ""),
        "description": str(tool.get("description") or ""),
        "outboundSchema": [copy.deepcopy(item) for item in outbound if isinstance(item, dict)],
        "inboundSchema": [copy.deepcopy(item) for item in inbound if isinstance(item, dict)],
    }


def _upstream_url(server_id: str, upstreams: list[dict[str, Any]] | None) -> str:
    for item in upstreams or []:
        if isinstance(item, dict) and item.get("id") == server_id and isinstance(item.get("url"), str):
            return item["url"]
    return ""


def _valid_http_url(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def _as_float(value: Any, default: float) -> float:
    if value is None or isinstance(value, bool):
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default

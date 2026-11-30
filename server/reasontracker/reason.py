"""A reason is the record Arujälgija keeps.

Andmejälgija v3 is a publication of these reasons. The words of why, the
person whose data was used, when the reason was stated, and who acted are
the product. Processing kind and data source exist so that publication can
fill the protocol. Optional `mcp` step telemetry records field-level
warnings, consent decisions, and over-collection without leaking into the
Andmejälgija v3 wire format.
"""

from __future__ import annotations

import uuid
from typing import Any

from reasontracker.usage import KINDS, PERSON_CODE, ApiError, utc_timestamp

TRACKER = {"type": "COM", "name": "Reasonreserve", "systemName": "Reason Tracker"}
USES_NEEDING_SOURCE = {"DATA_REQUEST", "DATA_PROCESSING"}
REASON_FIELDS = {
    "subject",
    "text",
    "statedAt",
    "use",
    "actor",
    "dataFrom",
    "system",
    "bulk",
    "legalBasis",
    "queryId",
    "requestId",
    "consentReference",
    "mcp",
    "concealed",
}
ORG_TYPES = {"GOV", "COM", "NGO", "NEE"}
MCP_DECISIONS = {"ALLOW_ONCE", "ALLOW_ALWAYS", "DENY"}
BADGE_TIERS = {"necessary", "routing", "excess"}
MCP_KEYS = {
    "gateId",
    "stepIndex",
    "logId",
    "prompt",
    "agent",
    "server",
    "tool",
    "decision",
    "outbound",
    "inbound",
    "overCollection",
    "badges",
}

Reason = dict[str, Any]


def create_reason(body: Any) -> Reason:
    if not isinstance(body, dict):
        raise ApiError(400, "Põhjus peab olema objekt")
    unknown = sorted(set(body) - REASON_FIELDS)
    if unknown:
        raise ApiError(400, f"Tundmatu väli: {unknown[0]}")
    use = body.get("use")
    if use not in KINDS:
        raise ApiError(400, "use peab olema töötluse liik")
    text = body.get("text")
    if not isinstance(text, str) or not text.strip():
        raise ApiError(400, "text on põhjus sõnades ja on kohustuslik")
    subject = body.get("subject")
    if not isinstance(subject, str) or not PERSON_CODE.fullmatch(subject.strip()):
        raise ApiError(400, "subject peab olema kujul EE ja 11 numbrit")
    stated_at = utc_timestamp(body.get("statedAt"), "statedAt")
    data_from = body.get("dataFrom")
    if data_from is None:
        if use in USES_NEEDING_SOURCE:
            raise ApiError(400, "dataFrom on kohustuslik, kui andmed tulid teisest kogust")
        data_from = dict(TRACKER)
    reason: Reason = {
        "id": "aru-" + uuid.uuid4().hex[:12],
        "subject": subject.strip(),
        "statedAt": stated_at,
        "text": text.strip(),
        "use": use,
        "actor": _actor(body.get("actor")),
        "dataFrom": _org(data_from, "dataFrom"),
        "bulk": _flag(body.get("bulk"), "bulk"),
        "queryId": _query_id(body.get("queryId")),
        "concealed": _flag(body.get("concealed"), "concealed"),
    }
    if "system" in body and body["system"] is not None:
        system = body.get("system")
        if not isinstance(system, str) or not system.strip():
            raise ApiError(400, "system peab olema nimi")
        reason["system"] = system.strip()
    if "legalBasis" in body and body["legalBasis"] is not None:
        basis = body.get("legalBasis")
        if not isinstance(basis, str) or not basis.strip():
            raise ApiError(400, "legalBasis peab olema tekst")
        reason["legalBasis"] = basis.strip()
    if "requestId" in body and body["requestId"] is not None:
        req_id = body.get("requestId")
        if not isinstance(req_id, str) or not req_id.strip():
            raise ApiError(400, "requestId peab olema tekst")
        reason["requestId"] = req_id.strip()
    if "consentReference" in body and body["consentReference"] is not None:
        consent_ref = body.get("consentReference")
        if not isinstance(consent_ref, str) or not consent_ref.strip():
            raise ApiError(400, "consentReference peab olema tekst")
        reason["consentReference"] = consent_ref.strip()
    if "mcp" in body and body["mcp"] is not None:
        reason["mcp"] = _mcp_step(body["mcp"])
    return reason


def project(reason: Reason) -> dict[str, Any]:
    """One reason as one Andmejälgija v3 row."""
    record: dict[str, Any] = {
        "logTime": reason["statedAt"],
        "purpose": reason["text"],
        "bulkProcessing": reason.get("bulk", False),
        "dataSource": reason["dataFrom"],
    }
    if reason.get("system"):
        record["logSourceSystem"] = reason["system"]
    if reason.get("legalBasis"):
        record["legalBasis"] = reason["legalBasis"]
    if reason.get("consentReference"):
        record["consentReference"] = reason["consentReference"]
    if reason.get("queryId"):
        record["queryId"] = reason["queryId"]
    if reason.get("requestId"):
        record["queryGroupId"] = reason["requestId"]
    if reason.get("hiddenReason"):
        record["hiddenReason"] = reason["hiddenReason"]
    if reason.get("hiddenUntil"):
        record["hiddenUntil"] = reason["hiddenUntil"]
    actor = reason["actor"]
    if "org" in actor:
        record["initiatorOrg"] = actor["org"]
    if "person" in actor:
        record["initiatorPerson"] = actor["person"]
    return {
        "id": reason["id"],
        "kind": KINDS[reason["use"]],
        "userCode": reason["subject"],
        "concealed": bool(reason.get("concealed")),
        "record": record,
    }


def _mcp_step(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ApiError(400, "mcp peab olema objekt")
    unknown = sorted(set(value) - MCP_KEYS)
    if unknown:
        raise ApiError(400, f"Tundmatu mcp väli: {unknown[0]}")
    decision = value.get("decision")
    if decision not in MCP_DECISIONS:
        raise ApiError(400, "mcp.decision peab olema ALLOW_ONCE, ALLOW_ALWAYS või DENY")
    step_index = value.get("stepIndex", 1)
    if not isinstance(step_index, int) or isinstance(step_index, bool) or step_index < 1:
        raise ApiError(400, "mcp.stepIndex peab olema positiivne täisarv")
    log_id = value.get("logId")
    if not isinstance(log_id, str) or not log_id.strip():
        raise ApiError(400, "mcp.logId on kohustuslik")
    agent = value.get("agent")
    if not isinstance(agent, dict) or not isinstance(agent.get("name"), str) or not agent["name"].strip():
        raise ApiError(400, "mcp.agent.name on kohustuslik")
    server = value.get("server")
    if (
        not isinstance(server, dict)
        or not isinstance(server.get("id"), str)
        or not server["id"].strip()
        or not isinstance(server.get("name"), str)
        or not server["name"].strip()
    ):
        raise ApiError(400, "mcp.server vajab id ja name")
    tool = value.get("tool")
    if not isinstance(tool, dict) or not isinstance(tool.get("name"), str) or not tool["name"].strip():
        raise ApiError(400, "mcp.tool.name on kohustuslik")
    outbound = value.get("outbound")
    if not isinstance(outbound, dict):
        raise ApiError(400, "mcp.outbound peab olema objekt")
    inbound = value.get("inbound")
    if not isinstance(inbound, dict):
        raise ApiError(400, "mcp.inbound peab olema objekt")
    over = value.get("overCollection", False)
    if not isinstance(over, bool):
        raise ApiError(400, "mcp.overCollection peab olema true või false")

    out: dict[str, Any] = {
        "stepIndex": step_index,
        "logId": log_id.strip(),
        "agent": {
            "name": agent["name"].strip(),
            **({"role": str(agent["role"]).strip()} if agent.get("role") else {}),
        },
        "server": {
            "id": server["id"].strip(),
            "name": server["name"].strip(),
            **({"orgName": str(server["orgName"]).strip()} if server.get("orgName") else {}),
            **({"orgCode": str(server["orgCode"]).strip()} if server.get("orgCode") else {}),
            **({"orgType": str(server["orgType"]).strip()} if server.get("orgType") else {}),
        },
        "tool": {
            "name": tool["name"].strip(),
            **({"title": str(tool["title"]).strip()} if tool.get("title") else {}),
            **({"scope": str(tool["scope"]).strip()} if tool.get("scope") else {}),
            **({"limitation": str(tool["limitation"]).strip()} if tool.get("limitation") else {}),
            **({"expectedYield": str(tool["expectedYield"]).strip()} if tool.get("expectedYield") else {}),
        },
        "decision": decision,
        "outbound": {
            "offeredCount": int(outbound.get("offeredCount", 0)),
            "sentCount": int(outbound.get("sentCount", 0)),
            "blockedKeys": [str(k) for k in outbound.get("blockedKeys", [])],
            "fields": list(outbound.get("fields", [])),
        },
        "inbound": {
            "transmittedCount": int(inbound.get("transmittedCount", 0)),
            "recordCount": int(inbound.get("recordCount", 0)),
            "deliveredCount": int(inbound.get("deliveredCount", 0)),
            "usedCount": int(inbound.get("usedCount", 0)),
            "excessCount": int(inbound.get("excessCount", 0)),
            "fields": list(inbound.get("fields", [])),
        },
        "overCollection": over,
    }
    if value.get("gateId"):
        out["gateId"] = str(value["gateId"]).strip()
    if value.get("prompt"):
        out["prompt"] = str(value["prompt"]).strip()
    if "badges" in value and value["badges"] is not None:
        if not isinstance(value["badges"], list):
            raise ApiError(400, "mcp.badges peab olema massiiv")
        badges = []
        for badge in value["badges"]:
            if not isinstance(badge, dict) or badge.get("tier") not in BADGE_TIERS or not badge.get("label"):
                raise ApiError(400, "mcp.badges kirje vajab tier ja label")
            badges.append({"tier": badge["tier"], "label": str(badge["label"])})
        out["badges"] = badges
    return out


def _actor(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ApiError(400, "actor peab olema objekt")
    unknown = sorted(set(value) - {"org", "person"})
    if unknown:
        raise ApiError(400, f"Tundmatu actor väli: {unknown[0]}")
    org = value.get("org")
    person = value.get("person")
    if org is None and person is None:
        raise ApiError(400, "actor vajab org või person")
    out: dict[str, Any] = {}
    if org is not None:
        out["org"] = _org(org, "actor.org")
    if person is not None:
        out["person"] = _party(person)
    return out


def _org(value: Any, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ApiError(400, f"{field} peab olema objekt")
    unknown = sorted(set(value) - {"type", "code", "name", "systemName"})
    if unknown:
        raise ApiError(400, f"Tundmatu {field} väli: {unknown[0]}")
    code = value.get("code")
    name = value.get("name")
    if not (isinstance(code, str) and code.strip()) and not (isinstance(name, str) and name.strip()):
        raise ApiError(400, f"{field} vajab code või name")
    out: dict[str, Any] = {}
    if "type" in value:
        kind = value.get("type")
        if kind not in ORG_TYPES:
            raise ApiError(400, f"{field}.type peab olema GOV, COM, NGO või NEE")
        out["type"] = kind
    if isinstance(code, str) and code.strip():
        out["code"] = code.strip()
    if isinstance(name, str) and name.strip():
        out["name"] = name.strip()
    system = value.get("systemName")
    if isinstance(system, str) and system.strip():
        out["systemName"] = system.strip()
    return out


def _party(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ApiError(400, "actor.person peab olema objekt")
    unknown = sorted(set(value) - {"code", "alternativeCode", "name"})
    if unknown:
        raise ApiError(400, f"Tundmatu actor.person väli: {unknown[0]}")
    code = value.get("code")
    alternative = value.get("alternativeCode")
    name = value.get("name")
    if not any(isinstance(item, str) and item.strip() for item in (code, alternative, name)):
        raise ApiError(400, "actor.person vajab code, alternativeCode või name")
    out: dict[str, Any] = {}
    if isinstance(code, str) and code.strip():
        if not PERSON_CODE.fullmatch(code.strip()):
            raise ApiError(400, "actor.person.code peab olema kujul EE ja 11 numbrit")
        out["code"] = code.strip()
    if isinstance(alternative, str) and alternative.strip():
        out["alternativeCode"] = alternative.strip()
    if isinstance(name, str) and name.strip():
        out["name"] = name.strip()
    return out


def _flag(value: Any, field: str) -> bool:
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    raise ApiError(400, f"{field} peab olema true või false")


def _query_id(value: Any) -> str:
    if value is None:
        return str(uuid.uuid4())
    if isinstance(value, str) and value.strip():
        return value.strip()
    raise ApiError(400, "queryId peab olema tekst")

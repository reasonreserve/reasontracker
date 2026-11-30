"""Bidirectional MCP warning gate.

`prepare_call` never touches a target server. `decide_gate` either refuses the
call or sends only the outbound keys the user kept, then drops inbound fields
the user did not ask to show the model. For LHV `list_accounts` the raw payload
is 5 accounts × 7 scalars = 35. Keeping balance and currency, and using type,
subtype, and name only to find the checking account, is 2 delivered + 3 routing
+ 30 excess.
"""

from __future__ import annotations

import copy
import json
import threading
import uuid
from datetime import datetime, timezone
from typing import Any

from reasontracker import mcp_servers
from reasontracker.reason import MCP_DECISIONS
from reasontracker.store import Store, utcnow
from reasontracker.usage import PERSON_CODE, ApiError

_USES = {"DATA_REQUEST", "DATA_RESPONSE", "DATA_PROCESSING", "INTERNAL_PROCESSING"}
_NECESSITY = {"required", "routing", "excess"}
_LHV_DELIVERABLE = (
    "availableBalance",
    "currency",
    "type",
    "name",
    "iban",
    "unsettledAvailableBalance",
)
_LHV_NOTE = "35 väärtust, 5 IBAN-it, 1 nimi"
_SENSITIVE_MARKERS = (
    "personalcode",
    "isikukood",
    "fullname",
    "firstname",
    "lastname",
    "iban",
    "address",
    "aadress",
    "email",
    "phone",
    "telefon",
    "session",
    "transcript",
    "password",
    "token",
    "secret",
    "otheraccounts",
)

__all__ = ["GateEngine"]


class GateEngine:
    def __init__(self, store: Store) -> None:
        self.store = store
        self._events: dict[str, threading.Event] = {}
        self._events_lock = threading.Lock()

    def catalog(self) -> dict[str, Any]:
        raw = mcp_servers.load_catalog(self.store.catalog_path)
        return {
            "defaultSubject": raw.get("defaultSubject") or "EE60001019906",
            "defaultAgent": raw.get("defaultAgent")
            or {"name": "Claude (Anthropic)", "role": "AI-assistent, teie algatusel"},
            "scenarios": list(raw.get("scenarios") or []),
            "servers": self._servers(),
            "policies": self.list_policies(),
        }

    def list_gates(self, subject: str | None = None, status: str | None = None) -> list[dict[str, Any]]:
        gates = []
        for gate in self.store.get_mcp_state().get("gates") or []:
            if subject and gate.get("subject") != subject:
                continue
            if status and gate.get("status") != status:
                continue
            gates.append(_public(gate))
        gates.reverse()
        return gates

    def get_gate(self, gate_id: str) -> dict[str, Any]:
        for gate in self.store.get_mcp_state().get("gates") or []:
            if gate.get("gateId") == gate_id:
                return _public(gate)
        raise ApiError(404, f"Väravat ei leitud: {gate_id}")

    def list_policies(self, subject: str | None = None) -> list[dict[str, Any]]:
        chosen = []
        for policy in self.store.get_mcp_state().get("policies") or []:
            if subject and policy.get("subject") != subject:
                continue
            chosen.append(policy)
        chosen.reverse()
        return chosen

    def delete_policy(self, policy_id: str) -> None:
        if not isinstance(policy_id, str) or not policy_id.strip():
            raise ApiError(400, "policyId on kohustuslik")
        target = policy_id.strip()

        def mutate(state: dict[str, Any]) -> None:
            policies = list(state.get("policies") or [])
            kept = [item for item in policies if item.get("policyId") != target]
            if len(kept) == len(policies):
                raise ApiError(404, f"Nõusolekut ei leitud: {target}")
            state["policies"] = kept
            return None

        self.store.update_mcp_state(mutate)

    def register_upstream(self, body: Any) -> dict[str, Any]:
        server = mcp_servers.normalize_upstream(body)

        def mutate(state: dict[str, Any]) -> dict[str, Any]:
            upstreams = state.setdefault("upstreams", [])
            for index, existing in enumerate(upstreams):
                if existing.get("id") == server["id"]:
                    upstreams[index] = server
                    return server
            upstreams.append(server)
            return server

        return self.store.update_mcp_state(mutate)

    def resolve_tool(self, server_id: str | None, tool_ref: str) -> tuple[dict[str, Any], dict[str, Any]]:
        if not isinstance(tool_ref, str) or not tool_ref.strip():
            raise ApiError(400, "toolName on kohustuslik")
        servers = self._servers()
        bound_server, tool_name = _split_ref(tool_ref.strip(), server_id)
        if bound_server:
            server = _find_server(servers, bound_server)
            if server is None:
                raise ApiError(404, f"MCP serverit ei leitud: {bound_server}")
            tool = _find_tool(server, tool_name) or _dynamic_tool(server, tool_name)
            if tool is None:
                raise ApiError(404, f"Tööriista ei leitud: {tool_name}")
            return server, tool
        matches = []
        for server in servers:
            tool = _find_tool(server, tool_name)
            if tool is not None:
                matches.append((server, tool))
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise ApiError(400, f"Tööriist pole ühene: {tool_name}")
        raise ApiError(404, f"Tööriista ei leitud: {tool_name}")

    def prepare_call(self, body: Any, *, apply_standing_policy: bool = False) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise ApiError(400, "Päring peab olema objekt")
        subject = _subject(body.get("subject"))
        server_id = _optional_text(body.get("serverId"), "serverId")
        tool_ref = body.get("toolName")
        if not isinstance(tool_ref, str) or not tool_ref.strip():
            raise ApiError(400, "toolName on kohustuslik")
        arguments = _json_arguments(body.get("arguments", {}))
        server, tool = self.resolve_tool(server_id, tool_ref.strip())
        agent = _agent_from(body.get("agent"), self._default_agent())
        reason_text = _reason_text(body.get("reasonText"), tool)
        prompt = _optional_text(body.get("prompt"), "prompt")
        request_id = _request_id(body.get("requestId"))
        step_index = self._step_index(body, subject, request_id)
        policy = self._matching_policy(subject, agent["name"], str(server.get("id")), str(tool.get("name")))
        policy_out = _policy_keys(policy, "selectedOutbound")
        policy_in = _policy_keys(policy, "selectedInbound")
        outbound_fields = _outbound_fields(tool, arguments, policy_out)
        inbound_fields = _inbound_fields(tool, policy_in)
        gate_id = "gate-" + uuid.uuid4().hex[:10]
        gate = {
            "gateId": gate_id,
            "status": "PENDING",
            "subject": subject,
            "requestId": request_id,
            "stepIndex": step_index,
            "prompt": prompt,
            "reasonText": reason_text,
            "agent": agent,
            "server": _view_server(server),
            "tool": _view_tool(tool),
            "outboundFields": outbound_fields,
            "inboundFields": inbound_fields,
            "summary": _summary(server, tool, outbound_fields, inbound_fields, policy),
            "rawArguments": arguments,
            "createdAt": _iso(utcnow()),
        }
        self._arm(gate_id)
        self._insert_gate(gate)
        if apply_standing_policy and policy is not None:
            return self.decide_gate(
                gate_id,
                {
                    "decision": "ALLOW_ALWAYS",
                    "selectedOutbound": list(policy.get("selectedOutbound") or []),
                    "selectedInbound": list(policy.get("selectedInbound") or []),
                    "reusePolicyId": policy.get("policyId"),
                },
            )
        return _public(gate)

    def decide_gate(self, gate_id: str, body: Any) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise ApiError(400, "Otsus peab olema objekt")
        decision = body.get("decision")
        if decision not in MCP_DECISIONS:
            raise ApiError(400, "decision peab olema ALLOW_ONCE, ALLOW_ALWAYS või DENY")
        reuse = _reuse_id(body)
        claimed = self._claim(gate_id)
        try:
            decided = self._decide_claimed(claimed, str(decision), body, reuse)
        except Exception:
            self._unclaim(gate_id)
            raise
        self._signal(gate_id)
        return decided

    def wait_for_gate(self, gate_id: str, timeout_ms: int) -> dict[str, Any]:
        current = self.get_gate(gate_id)
        if current.get("status") != "PENDING":
            return current
        if isinstance(timeout_ms, bool) or not isinstance(timeout_ms, int):
            raise ApiError(400, "timeout peab olema täisarv")
        seconds = max(0, min(timeout_ms, 30000)) / 1000.0
        with self._events_lock:
            event = self._events.get(gate_id)
        if event is not None and seconds > 0:
            event.wait(seconds)
        return self.get_gate(gate_id)

    def _decide_claimed(
        self,
        claimed: dict[str, Any],
        decision: str,
        body: dict[str, Any],
        reuse: str | None,
    ) -> dict[str, Any]:
        raw_args = claimed.get("rawArguments") if isinstance(claimed.get("rawArguments"), dict) else {}
        outbound_fields = copy.deepcopy(claimed.get("outboundFields") or [])
        inbound_fields = copy.deepcopy(claimed.get("inboundFields") or [])
        selected_out = _optional_selection(body, "selectedOutbound", outbound_fields)
        if selected_out is None:
            selected_out = []
        selected_in = _optional_selection(body, "selectedInbound", inbound_fields)
        _apply_selection(outbound_fields, selected_out)
        if selected_in is not None:
            _apply_selection(inbound_fields, selected_in)
        server, tool = self._resolve_live(claimed)
        if decision == "DENY":
            return self._finish_deny(claimed, server, tool, raw_args, outbound_fields, inbound_fields)
        return self._finish_allow(
            claimed,
            decision,
            server,
            tool,
            raw_args,
            outbound_fields,
            inbound_fields,
            selected_out,
            selected_in,
            reuse,
        )

    def _finish_deny(
        self,
        claimed: dict[str, Any],
        server: dict[str, Any],
        tool: dict[str, Any],
        raw_args: dict[str, Any],
        outbound_fields: list[dict[str, Any]],
        inbound_fields: list[dict[str, Any]],
    ) -> dict[str, Any]:
        now, decided_at = _stamp()
        log_id = self.store.next_log_id(now)
        blocked = [str(key) for key in raw_args]
        badges = [{"tier": "excess", "label": "Kasutaja keelas päringu"}]
        mcp_payload = _mcp_payload(
            claimed,
            server,
            tool,
            log_id,
            "DENY",
            outbound_fields,
            inbound_fields,
            offered=len(raw_args),
            sent=0,
            blocked=blocked,
            transmitted=0,
            records=0,
            delivered=0,
            used=0,
            excess=0,
            over=False,
            badges=badges,
        )
        saved = self.store.add_reason(
            _deny_reason(claimed, server, decided_at, log_id, mcp_payload)
        )
        execution = {
            "denied": True,
            "rawPreview": None,
            "filteredPayload": None,
            "annotatedLines": [],
            "counts": _counts(0, 0, 0, 0, 0, 0, 0, len(raw_args), 0, len(blocked), ""),
            "assistantAnswer": "Päring katkestati sinu valikul enne MCP serverisse saatmist.",
        }
        return self._store_decision(
            claimed,
            "DENY",
            decided_at,
            log_id,
            None,
            {},
            execution,
            saved,
            outbound_fields,
            inbound_fields,
        )

    def _finish_allow(
        self,
        claimed: dict[str, Any],
        decision: str,
        server: dict[str, Any],
        tool: dict[str, Any],
        raw_args: dict[str, Any],
        outbound_fields: list[dict[str, Any]],
        inbound_fields: list[dict[str, Any]],
        selected_out: list[str],
        selected_in: list[str] | None,
        reuse: str | None,
    ) -> dict[str, Any]:
        selected_out_set = set(selected_out)
        dispatched = {key: value for key, value in raw_args.items() if key in selected_out_set}
        blocked = [str(key) for key in raw_args if key not in selected_out_set]
        upstreams = list(self.store.get_mcp_state().get("upstreams") or [])
        raw_response = mcp_servers.call_tool(server, tool, dispatched, upstreams=upstreams)
        if selected_in is None:
            selected_in = _inferred_keys(raw_response)
        inbound_fields = _ensure_inbound_fields(inbound_fields, raw_response, selected_in)
        _apply_selection(inbound_fields, selected_in)
        filtered, stats, lines = _filter_response(
            server,
            tool,
            raw_response,
            set(selected_in),
            inbound_fields,
        )
        answer = _assistant_answer(
            str(server.get("id") or ""),
            str(tool.get("name") or ""),
            filtered,
            len(blocked),
        )
        over = bool(stats["transmitted"] > stats["delivered"] or blocked)
        badges = _badges(
            str(server.get("id") or ""),
            str(tool.get("name") or ""),
            outbound_fields,
            inbound_fields,
            dispatched,
            blocked,
            set(selected_in),
            raw_response,
        )
        consent = self._consent_reference(claimed, server, tool, decision, selected_out, selected_in, reuse)
        now, decided_at = _stamp()
        log_id = self.store.next_log_id(now)
        mcp_payload = _mcp_payload(
            claimed,
            server,
            tool,
            log_id,
            decision,
            outbound_fields,
            inbound_fields,
            offered=len(raw_args),
            sent=len(dispatched),
            blocked=blocked,
            transmitted=stats["transmitted"],
            records=stats["records"],
            delivered=stats["delivered"],
            used=stats["used"],
            excess=stats["excess"],
            over=over,
            badges=badges,
        )
        saved = self.store.add_reason(
            _allow_reason(claimed, server, tool, decided_at, log_id, consent, mcp_payload)
        )
        note = stats["summaryNote"]
        execution = {
            "denied": False,
            "rawPreview": raw_response,
            "filteredPayload": filtered,
            "annotatedLines": lines,
            "counts": _counts(
                stats["necessary"],
                stats["routing"],
                stats["excess"],
                stats["transmitted"],
                stats["delivered"],
                stats["used"],
                stats["records"],
                len(raw_args),
                len(dispatched),
                len(blocked),
                note,
            ),
            "assistantAnswer": answer,
        }
        return self._store_decision(
            claimed,
            decision,
            decided_at,
            log_id,
            consent,
            dispatched,
            execution,
            saved,
            outbound_fields,
            inbound_fields,
        )

    def _consent_reference(
        self,
        claimed: dict[str, Any],
        server: dict[str, Any],
        tool: dict[str, Any],
        decision: str,
        selected_out: list[str],
        selected_in: list[str],
        reuse: str | None,
    ) -> str:
        if decision != "ALLOW_ALWAYS":
            return f"once-{claimed['gateId']}"
        agent = claimed.get("agent") or {}
        key = (
            claimed.get("subject"),
            str(agent.get("name") or ""),
            str(server.get("id") or ""),
            str(tool.get("name") or ""),
        )
        now = _iso(utcnow())

        def mutate(state: dict[str, Any]) -> dict[str, Any]:
            policies = list(state.get("policies") or [])
            existing = next((item for item in policies if _policy_tuple(item) == key), None)
            if reuse:
                policy_id = reuse
            elif existing and existing.get("policyId"):
                policy_id = str(existing["policyId"])
            else:
                policy_id = "consent-" + uuid.uuid4().hex[:10]
            policy = {
                "policyId": policy_id,
                "subject": key[0],
                "agent": {"name": key[1], "role": str(agent.get("role") or "")},
                "server": {"id": key[2], "name": server.get("name")},
                "tool": {"name": key[3], "title": tool.get("title") or tool.get("name")},
                "selectedOutbound": list(selected_out),
                "selectedInbound": list(selected_in),
                "createdAt": (existing or {}).get("createdAt") or now,
                "updatedAt": now,
            }
            state["policies"] = [
                item
                for item in policies
                if _policy_tuple(item) != key and item.get("policyId") != policy_id
            ]
            state["policies"].append(policy)
            return policy

        saved = self.store.update_mcp_state(mutate)
        return str(saved["policyId"])

    def _store_decision(
        self,
        claimed: dict[str, Any],
        status: str,
        decided_at: str,
        log_id: str,
        consent: str | None,
        dispatched: dict[str, Any],
        execution: dict[str, Any],
        reason: dict[str, Any],
        outbound_fields: list[dict[str, Any]],
        inbound_fields: list[dict[str, Any]],
    ) -> dict[str, Any]:
        final = copy.deepcopy(claimed)
        final.pop("_claimed", None)
        final["status"] = status
        final["decidedAt"] = decided_at
        final["logId"] = log_id
        final["consentReference"] = consent
        final["dispatchedArguments"] = dispatched
        final["execution"] = execution
        final["reason"] = reason
        final["outboundFields"] = outbound_fields
        final["inboundFields"] = inbound_fields
        summary = dict(final.get("summary") or {})
        summary["selectedOutboundCount"] = sum(1 for field in outbound_fields if field.get("selected"))
        summary["totalOutboundCount"] = len(outbound_fields)
        summary["selectedInboundCount"] = sum(1 for field in inbound_fields if field.get("selected"))
        summary["totalInboundCount"] = len(inbound_fields)
        if status == "ALLOW_ALWAYS" and consent:
            summary["matchedPolicyId"] = consent
        final["summary"] = summary
        gate_id = str(claimed.get("gateId"))

        def mutate(state: dict[str, Any]) -> dict[str, Any]:
            gates = state.setdefault("gates", [])
            stored = copy.deepcopy(final)
            for index, gate in enumerate(gates):
                if gate.get("gateId") == gate_id:
                    gates[index] = stored
                    return stored
            gates.append(stored)
            return stored

        stored = self.store.update_mcp_state(mutate)
        return _public(stored)

    def _resolve_live(self, claimed: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        server_view = claimed.get("server") if isinstance(claimed.get("server"), dict) else {}
        tool_view = claimed.get("tool") if isinstance(claimed.get("tool"), dict) else {}
        server_id = str(server_view.get("id") or "")
        tool_name = str(tool_view.get("name") or "")
        try:
            return self.resolve_tool(server_id, tool_name)
        except ApiError:
            return server_view, tool_view

    def _servers(self) -> list[dict[str, Any]]:
        upstreams = list(self.store.get_mcp_state().get("upstreams") or [])
        return mcp_servers.merge_servers(self.store.catalog_path, upstreams)

    def _default_agent(self) -> dict[str, Any]:
        raw = mcp_servers.load_catalog(self.store.catalog_path)
        agent = raw.get("defaultAgent")
        if isinstance(agent, dict) and isinstance(agent.get("name"), str) and agent["name"].strip():
            return agent
        return {"name": "Claude (Anthropic)", "role": "AI-assistent, teie algatusel"}

    def _step_index(self, body: dict[str, Any], subject: str, request_id: str) -> int:
        if "stepIndex" in body and body["stepIndex"] is not None:
            step = body["stepIndex"]
            if isinstance(step, bool) or not isinstance(step, int) or step < 1:
                raise ApiError(400, "stepIndex peab olema positiivne täisarv")
            return step
        return self._highest_step(subject, request_id) + 1

    def _highest_step(self, subject: str, request_id: str) -> int:
        highest = 0
        for reason in self.store.list_reasons(subject):
            if reason.get("requestId") != request_id:
                continue
            highest = max(highest, _step_value((reason.get("mcp") or {}).get("stepIndex")))
        for gate in self.store.get_mcp_state().get("gates") or []:
            if gate.get("requestId") != request_id or gate.get("subject") != subject:
                continue
            highest = max(highest, _step_value(gate.get("stepIndex")))
        return highest

    def _matching_policy(
        self,
        subject: str,
        agent_name: str,
        server_id: str,
        tool_name: str,
    ) -> dict[str, Any] | None:
        key = (subject, agent_name, server_id, tool_name)
        found = None
        for policy in self.store.get_mcp_state().get("policies") or []:
            if _policy_tuple(policy) == key:
                found = policy
        return found

    def _insert_gate(self, gate: dict[str, Any]) -> None:
        def mutate(state: dict[str, Any]) -> dict[str, Any]:
            state.setdefault("gates", []).append(copy.deepcopy(gate))
            return gate

        self.store.update_mcp_state(mutate)

    def _claim(self, gate_id: str) -> dict[str, Any]:
        def mutate(state: dict[str, Any]) -> dict[str, Any]:
            gate = _find_gate(state, gate_id)
            if gate is None:
                raise ApiError(404, f"Väravat ei leitud: {gate_id}")
            if gate.get("status") != "PENDING" or gate.get("_claimed"):
                raise ApiError(409, "Värav on juba otsustatud")
            gate["_claimed"] = True
            return gate

        return self.store.update_mcp_state(mutate)

    def _unclaim(self, gate_id: str) -> None:
        def mutate(state: dict[str, Any]) -> None:
            gate = _find_gate(state, gate_id)
            if gate is not None and gate.get("status") == "PENDING":
                gate.pop("_claimed", None)
            return None

        try:
            self.store.update_mcp_state(mutate)
        except ApiError:
            return

    def _arm(self, gate_id: str) -> None:
        with self._events_lock:
            self._events[gate_id] = threading.Event()

    def _signal(self, gate_id: str) -> None:
        with self._events_lock:
            event = self._events.get(gate_id)
        if event is not None:
            event.set()


def _filter_response(
    server: dict[str, Any],
    tool: dict[str, Any],
    raw: Any,
    selected: set[str],
    inbound_fields: list[dict[str, Any]],
) -> tuple[Any, dict[str, Any], list[dict[str, str]]]:
    if server.get("id") == "lhv" and tool.get("name") == "list_accounts" and isinstance(raw, dict):
        return _filter_lhv(raw, selected)
    return _filter_general(raw, selected, inbound_fields)


def _filter_lhv(raw: dict[str, Any], selected: set[str]) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, str]]]:
    accounts = raw.get("accounts") if isinstance(raw.get("accounts"), list) else []
    accounts = [item for item in accounts if isinstance(item, dict)]
    transmitted = _count_values(raw)
    narrowed = "otherAccounts" not in selected
    deliver_keys = {key for key in _LHV_DELIVERABLE if key in selected}
    kept = [item for item in accounts if item.get("type") == "CURRENT"] if narrowed else list(accounts)
    filtered_accounts = []
    for account in kept:
        item = {key: account[key] for key in _LHV_DELIVERABLE if key in deliver_keys and key in account}
        if item:
            filtered_accounts.append(item)
    filtered = {"accounts": filtered_accounts}
    delivered = _count_values(filtered)
    if narrowed:
        routing = sum(1 for key in ("type", "subtype", "name") if key not in deliver_keys)
    else:
        routing = sum(1 for key in ("type", "name") if key not in deliver_keys)
    excess = max(0, transmitted - delivered - routing)
    lines = _lhv_lines(accounts, deliver_keys, narrowed)
    stats = {
        "necessary": delivered,
        "routing": routing,
        "excess": excess,
        "transmitted": transmitted,
        "delivered": delivered,
        "used": delivered,
        "records": len(accounts),
        "summaryNote": _LHV_NOTE,
    }
    return filtered, stats, lines


def _filter_general(
    raw: Any,
    selected: set[str],
    inbound_fields: list[dict[str, Any]],
) -> tuple[Any, dict[str, Any], list[dict[str, str]]]:
    filtered = _filter_tree(raw, selected)
    transmitted = _count_values(raw)
    delivered = _count_values(filtered)
    returned = set(_response_keys(raw))
    routing = 0
    for field in inbound_fields:
        key = field.get("key")
        if key in selected or field.get("necessity") != "routing":
            continue
        if not returned or key in returned:
            routing += 1
    excess = max(0, transmitted - delivered - routing)
    necessity = {str(field.get("key")): str(field.get("necessity") or "") for field in inbound_fields}
    stats = {
        "necessary": delivered,
        "routing": routing,
        "excess": excess,
        "transmitted": transmitted,
        "delivered": delivered,
        "used": delivered,
        "records": _record_count(raw),
        "summaryNote": f"{transmitted} väärtust",
    }
    return filtered, stats, _general_lines(raw, selected, necessity)


def _filter_tree(raw: Any, selected: set[str]) -> Any:
    if isinstance(raw, dict):
        return {key: value for key, value in raw.items() if key in selected}
    if isinstance(raw, list):
        filtered = []
        for item in raw:
            if isinstance(item, dict):
                filtered.append({key: value for key, value in item.items() if key in selected})
            else:
                filtered.append(item)
        return filtered
    return raw


def _lhv_lines(accounts: list[dict[str, Any]], deliver_keys: set[str], narrowed: bool) -> list[dict[str, str]]:
    lines = [{"text": "{", "tier": "neutral"}, {"text": '  "accounts": [', "tier": "neutral"}]
    last = len(accounts) - 1
    for index, account in enumerate(accounts):
        comma = "" if index == last else ","
        if narrowed and account.get("type") != "CURRENT":
            iban = _display_iban(account.get("iban"))
            name = str(account.get("name") or "")
            lines.append(
                {
                    "text": f'    {{ "iban": "{iban}", "name": "{name}", ... }}{comma}',
                    "tier": "excess",
                }
            )
            continue
        lines.append({"text": "    {", "tier": "neutral"})
        fields = [
            "iban",
            "availableBalance",
            "currency",
            "type",
            "subtype",
            "name",
            "unsettledAvailableBalance",
        ]
        for field_index, key in enumerate(fields):
            field_comma = "," if field_index < len(fields) - 1 else ""
            rendered = _display_scalar(key, account.get(key))
            lines.append(
                {
                    "text": f'      "{key}": {rendered}{field_comma}',
                    "tier": _lhv_tier(key, deliver_keys, narrowed),
                }
            )
        lines.append({"text": "    }" + comma, "tier": "neutral"})
    lines.append({"text": "  ]", "tier": "neutral"})
    lines.append({"text": "}", "tier": "neutral"})
    return lines


def _lhv_tier(key: str, deliver_keys: set[str], narrowed: bool) -> str:
    if key in deliver_keys:
        return "necessary"
    if key in {"type", "name"} or (narrowed and key == "subtype"):
        return "routing"
    return "excess"


def _general_lines(raw: Any, selected: set[str], necessity: dict[str, str]) -> list[dict[str, str]]:
    if not isinstance(raw, dict):
        return [{"text": json.dumps(raw, ensure_ascii=False), "tier": "necessary"}]
    lines = [{"text": "{", "tier": "neutral"}]
    items = list(raw.items())
    for index, (key, value) in enumerate(items):
        comma = "," if index < len(items) - 1 else ""
        if key in selected:
            tier = "necessary"
        elif necessity.get(str(key)) == "routing":
            tier = "routing"
        else:
            tier = "excess"
        rendered = json.dumps(value, ensure_ascii=False)
        lines.append({"text": f'  "{key}": {rendered}{comma}', "tier": tier})
    lines.append({"text": "}", "tier": "neutral"})
    return lines


def _badges(
    server_id: str,
    tool_name: str,
    outbound_fields: list[dict[str, Any]],
    inbound_fields: list[dict[str, Any]],
    dispatched: dict[str, Any],
    blocked: list[str],
    selected_in: set[str],
    raw: Any,
) -> list[dict[str, str]]:
    badges = _outbound_badges(outbound_fields, set(dispatched), set(blocked))
    if server_id == "lhv" and tool_name == "list_accounts" and isinstance(raw, dict):
        badges.extend(_lhv_badges(raw.get("accounts") or [], selected_in))
        return badges
    for field in inbound_fields:
        key = str(field.get("key") or "")
        label = str(field.get("label") or key)
        if not label:
            continue
        if key in selected_in:
            badges.append({"tier": "necessary", "label": label})
        elif field.get("necessity") == "routing":
            badges.append({"tier": "routing", "label": label})
        else:
            badges.append({"tier": "excess", "label": f"Eemaldatud vastusest: {label}"})
    return badges


def _outbound_badges(
    fields: list[dict[str, Any]],
    sent: set[str],
    blocked: set[str],
) -> list[dict[str, str]]:
    badges = []
    for field in fields:
        key = str(field.get("key") or "")
        label = str(field.get("label") or key)
        if not label:
            continue
        if key in sent:
            badges.append({"tier": "necessary", "label": label})
        elif key in blocked:
            badges.append({"tier": "excess", "label": f"Blokeeritud enne saatmist: {label}"})
    return badges


def _lhv_badges(accounts: Any, selected: set[str]) -> list[dict[str, str]]:
    rows = [item for item in accounts if isinstance(item, dict)] if isinstance(accounts, list) else []
    current = next((item for item in rows if item.get("type") == "CURRENT"), rows[0] if rows else {})
    badges: list[dict[str, str]] = []
    if "availableBalance" in selected and "availableBalance" in current:
        badges.append({"tier": "necessary", "label": f"Saldo {_format_amount(current['availableBalance'])}"})
    if "currency" in selected and current.get("currency"):
        badges.append({"tier": "necessary", "label": f"Valuuta {current['currency']}"})
    extras = (
        ("type", "Konto tüüp"),
        ("name", "Konto nimi"),
        ("iban", "Kontonumber (IBAN)"),
        ("unsettledAvailableBalance", "Arveldamata jääk"),
        ("otherAccounts", "Teised kontod"),
        ("roleData", "Rolli andmed"),
    )
    for key, label in extras:
        if key in selected:
            badges.append({"tier": "necessary", "label": label})
    if "type" not in selected:
        badges.append({"tier": "routing", "label": "Konto tüüp"})
    if "name" not in selected:
        badges.append({"tier": "routing", "label": "Konto nimi (= sinu nimi)"})
    if "iban" not in selected:
        badges.append({"tier": "excess", "label": "Arvelduskonto IBAN"})
    if "otherAccounts" not in selected:
        badges.append({"tier": "excess", "label": "4 muud kontot ja IBAN-i"})
    if "unsettledAvailableBalance" not in selected:
        badges.append({"tier": "excess", "label": "Muud saldoväljad"})
    return badges


def _assistant_answer(server_id: str, tool_name: str, filtered: Any, blocked: int) -> str:
    if server_id == "lhv" and tool_name == "list_accounts":
        return _lhv_answer(filtered, blocked)
    if tool_name == "evaluate_limit":
        text = _credit_answer(filtered, blocked)
        if text:
            return text
    if tool_name == "get_person_contact":
        text = _rr_answer(filtered, blocked)
        if text:
            return text
    return _generic_answer(filtered, blocked)


def _lhv_answer(filtered: Any, blocked: int) -> str:
    accounts = filtered.get("accounts") if isinstance(filtered, dict) else None
    first = accounts[0] if isinstance(accounts, list) and accounts and isinstance(accounts[0], dict) else {}
    if "availableBalance" in first and "currency" in first:
        text = f"Sinu arvelduskontol on {_format_amount(first['availableBalance'])} {first['currency']}."
    elif "availableBalance" in first:
        text = f"Sinu arvelduskontol on {_format_amount(first['availableBalance'])}."
    elif first:
        text = "Sinu valitud väljad edastati: " + ", ".join(first.keys()) + "."
    else:
        text = "Päring õnnestus, kuid valitud välju vastuses ei ole."
    return text + _blocked_note(blocked)


def _credit_answer(filtered: Any, blocked: int) -> str:
    if not isinstance(filtered, dict) or "maxLimit" not in filtered:
        return ""
    money = _format_money(filtered["maxLimit"])
    currency = filtered.get("currency") or "EUR"
    if "interestRate" in filtered:
        text = (
            "Partneri eelhindamise järgi on maksimaalne limiit "
            f"{money} {currency} (intress {_format_rate(filtered['interestRate'])}%)."
        )
    else:
        text = f"Partneri eelhindamise järgi on maksimaalne limiit {money} {currency}."
    return text + _blocked_note(blocked)


def _rr_answer(filtered: Any, blocked: int) -> str:
    if not isinstance(filtered, dict) or "municipality" not in filtered:
        return ""
    if "county" in filtered:
        text = (
            "Rahvastikuregistri järgi on sinu elukoha omavalitsus "
            f"{filtered['municipality']} ({filtered['county']})."
        )
    else:
        text = f"Rahvastikuregistri järgi on sinu elukoha omavalitsus {filtered['municipality']}."
    return text + _blocked_note(blocked)


def _generic_answer(filtered: Any, blocked: int) -> str:
    if isinstance(filtered, dict) and filtered:
        bits = [f"{key}: {_preview(value)}" for key, value in list(filtered.items())[:6]]
        text = "Edastatud väljad: " + ", ".join(bits) + "."
    elif isinstance(filtered, list) and filtered:
        text = f"Edastati {len(filtered)} kirjet."
    else:
        text = "Päring õnnestus, kuid valitud välju vastuses ei ole."
    return text + _blocked_note(blocked)


def _blocked_note(count: int) -> str:
    if count <= 0:
        return ""
    if count == 1:
        return " Enne saatmist blokeeriti 1 väli."
    return f" Enne saatmist blokeeriti {count} välja."


def _mcp_payload(
    claimed: dict[str, Any],
    server: dict[str, Any],
    tool: dict[str, Any],
    log_id: str,
    decision: str,
    outbound_fields: list[dict[str, Any]],
    inbound_fields: list[dict[str, Any]],
    *,
    offered: int,
    sent: int,
    blocked: list[str],
    transmitted: int,
    records: int,
    delivered: int,
    used: int,
    excess: int,
    over: bool,
    badges: list[dict[str, str]],
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "gateId": claimed.get("gateId"),
        "stepIndex": int(claimed.get("stepIndex") or 1),
        "logId": log_id,
        "agent": _mcp_agent(claimed.get("agent") or {}),
        "server": _mcp_server(server),
        "tool": _mcp_tool(tool),
        "decision": decision,
        "outbound": {
            "offeredCount": offered,
            "sentCount": sent,
            "blockedKeys": list(blocked),
            "fields": copy.deepcopy(outbound_fields),
        },
        "inbound": {
            "transmittedCount": transmitted,
            "recordCount": records,
            "deliveredCount": delivered,
            "usedCount": used,
            "excessCount": excess,
            "fields": copy.deepcopy(inbound_fields),
        },
        "overCollection": over,
        "badges": copy.deepcopy(badges),
    }
    prompt = claimed.get("prompt")
    if isinstance(prompt, str) and prompt.strip():
        payload["prompt"] = prompt.strip()
    return payload


def _deny_reason(
    claimed: dict[str, Any],
    server: dict[str, Any],
    decided_at: str,
    log_id: str,
    mcp_payload: dict[str, Any],
) -> dict[str, Any]:
    agent = claimed.get("agent") or {}
    role = agent.get("role") or "AI-assistent"
    return {
        "subject": claimed.get("subject"),
        "statedAt": decided_at,
        "text": f"{claimed.get('reasonText')} (keelatud)",
        "use": "INTERNAL_PROCESSING",
        "actor": {
            "person": {
                "code": claimed.get("subject"),
                "name": f"{agent.get('name')} ({role})",
            }
        },
        "dataFrom": _org_for_reason(server.get("org") or {}),
        "system": server.get("name"),
        "queryId": log_id,
        "requestId": claimed.get("requestId"),
        "mcp": mcp_payload,
    }


def _allow_reason(
    claimed: dict[str, Any],
    server: dict[str, Any],
    tool: dict[str, Any],
    decided_at: str,
    log_id: str,
    consent: str,
    mcp_payload: dict[str, Any],
) -> dict[str, Any]:
    agent = claimed.get("agent") or {}
    role = agent.get("role") or "AI-assistent, teie algatusel"
    use = tool.get("use") if tool.get("use") in _USES else "DATA_RESPONSE"
    scope = tool.get("scope") if isinstance(tool.get("scope"), str) and tool.get("scope").strip() else "mcp:call"
    return {
        "subject": claimed.get("subject"),
        "statedAt": decided_at,
        "text": claimed.get("reasonText"),
        "use": use,
        "actor": {"org": {"type": "NEE", "name": agent.get("name"), "systemName": role}},
        "dataFrom": _org_for_reason(server.get("org") or {}),
        "system": server.get("name"),
        "legalBasis": f"teie nõusolek, {scope}",
        "consentReference": consent,
        "queryId": log_id,
        "requestId": claimed.get("requestId"),
        "mcp": mcp_payload,
    }


def _outbound_fields(
    tool: dict[str, Any],
    arguments: dict[str, Any],
    policy_keys: set[str] | None,
) -> list[dict[str, Any]]:
    fields: list[dict[str, Any]] = []
    seen: set[str] = set()
    for spec in tool.get("outboundSchema") or []:
        if not isinstance(spec, dict) or not spec.get("key"):
            continue
        key = str(spec["key"])
        if key not in arguments and spec.get("necessity") != "required":
            continue
        preview = _preview(arguments[key]) if key in arguments else str(spec.get("preview") or "")
        fields.append(_field_from_spec(spec, preview=preview, policy_keys=policy_keys))
        seen.add(key)
    for key, value in arguments.items():
        if key in seen:
            continue
        fields.append(
            _field_from_spec(
                {
                    "key": key,
                    "label": key,
                    "description": "Skeemis kirjeldamata väli.",
                    "necessity": "excess",
                    "defaultSelected": False,
                    "sensitive": _looks_sensitive(key),
                },
                preview=_preview(value),
                policy_keys=policy_keys,
            )
        )
    return fields


def _inbound_fields(tool: dict[str, Any], policy_keys: set[str] | None) -> list[dict[str, Any]]:
    fields = []
    for spec in tool.get("inboundSchema") or []:
        if not isinstance(spec, dict) or not spec.get("key"):
            continue
        fields.append(
            _field_from_spec(spec, preview=str(spec.get("preview") or ""), policy_keys=policy_keys)
        )
    return fields


def _ensure_inbound_fields(
    fields: list[dict[str, Any]],
    raw: Any,
    selected: list[str],
) -> list[dict[str, Any]]:
    if fields:
        return fields
    chosen = set(selected)
    built = []
    for key in _response_keys(raw):
        value = _sample_value(raw, key)
        built.append(
            _field_from_spec(
                {
                    "key": key,
                    "label": key,
                    "description": "",
                    "necessity": "required" if key in chosen else "excess",
                    "defaultSelected": key in chosen,
                    "sensitive": _looks_sensitive(key),
                },
                preview=_preview(value),
                policy_keys=chosen,
            )
        )
    return built


def _field_from_spec(spec: dict[str, Any], *, preview: str, policy_keys: set[str] | None) -> dict[str, Any]:
    key = str(spec.get("key") or "")
    necessity = spec.get("necessity") if spec.get("necessity") in _NECESSITY else "excess"
    if "defaultSelected" in spec:
        default_selected = bool(spec.get("defaultSelected"))
    else:
        default_selected = necessity == "required"
    selected = default_selected if policy_keys is None else key in policy_keys
    return {
        "key": key,
        "label": str(spec.get("label") or key),
        "description": str(spec.get("description") or ""),
        "preview": preview,
        "valuePreview": preview,
        "necessity": necessity,
        "defaultSelected": default_selected,
        "sensitive": bool(spec.get("sensitive")),
        "selected": selected,
    }


def _summary(
    server: dict[str, Any],
    tool: dict[str, Any],
    outbound_fields: list[dict[str, Any]],
    inbound_fields: list[dict[str, Any]],
    policy: dict[str, Any] | None,
) -> dict[str, Any]:
    if server.get("id") == "lhv" and tool.get("name") == "list_accounts":
        expected = 35
    else:
        expected = len(tool.get("inboundSchema") or [])
    return {
        "selectedOutboundCount": sum(1 for field in outbound_fields if field.get("selected")),
        "totalOutboundCount": len(outbound_fields),
        "selectedInboundCount": sum(1 for field in inbound_fields if field.get("selected")),
        "totalInboundCount": len(inbound_fields),
        "expectedTransmittedCount": expected,
        "matchedPolicyId": None if policy is None else policy.get("policyId"),
    }


def _optional_selection(body: dict[str, Any], key: str, fields: list[dict[str, Any]]) -> list[str] | None:
    if key in body and body[key] is not None:
        return _string_list(body[key], key)
    if fields:
        return [str(field["key"]) for field in fields if field.get("selected") and field.get("key")]
    return None


def _apply_selection(fields: list[dict[str, Any]], selected: list[str]) -> None:
    chosen = set(selected)
    for field in fields:
        field["selected"] = field.get("key") in chosen


def _inferred_keys(raw: Any) -> list[str]:
    keys = _response_keys(raw)
    plain = [key for key in keys if not _looks_sensitive(key)]
    return plain or keys


def _response_keys(raw: Any) -> list[str]:
    if isinstance(raw, dict):
        return [str(key) for key in raw]
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                return [str(key) for key in item]
    return []


def _sample_value(raw: Any, key: str) -> Any:
    if isinstance(raw, dict):
        return raw.get(key)
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict) and key in item:
                return item[key]
    return None


def _counts(
    necessary: int,
    routing: int,
    excess: int,
    transmitted: int,
    delivered: int,
    used: int,
    records: int,
    offered: int,
    sent: int,
    blocked: int,
    note: str,
) -> dict[str, Any]:
    return {
        "necessary": int(necessary),
        "routing": int(routing),
        "excess": int(excess),
        "transmitted": int(transmitted),
        "delivered": int(delivered),
        "used": int(used),
        "records": int(records),
        "outboundOffered": int(offered),
        "outboundSent": int(sent),
        "outboundBlocked": int(blocked),
        "summaryNote": note,
    }


def _view_server(server: dict[str, Any]) -> dict[str, Any]:
    view = {
        "id": server.get("id"),
        "name": server.get("name"),
        "transport": server.get("transport") or "builtin",
        "org": copy.deepcopy(server.get("org") or {}),
    }
    if server.get("url"):
        view["url"] = server["url"]
    return view


def _view_tool(tool: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": tool.get("name"),
        "title": tool.get("title") or tool.get("name"),
        "serviceLabel": tool.get("serviceLabel") or tool.get("name"),
        "scope": tool.get("scope") or "",
        "use": tool.get("use") if tool.get("use") in _USES else "DATA_RESPONSE",
        "limitation": tool.get("limitation") or "",
        "middlewareNote": tool.get("middlewareNote") or "",
        "expectedYield": tool.get("expectedYield") or "",
    }


def _mcp_agent(agent: dict[str, Any]) -> dict[str, Any]:
    out = {"name": str(agent.get("name") or "").strip()}
    role = agent.get("role")
    if isinstance(role, str) and role.strip():
        out["role"] = role.strip()
    return out


def _mcp_server(server: dict[str, Any]) -> dict[str, Any]:
    org = server.get("org") if isinstance(server.get("org"), dict) else {}
    out = {
        "id": str(server.get("id") or "").strip(),
        "name": str(server.get("name") or "").strip(),
    }
    if org.get("name"):
        out["orgName"] = str(org["name"]).strip()
    if org.get("code"):
        out["orgCode"] = str(org["code"]).strip()
    if org.get("type"):
        out["orgType"] = str(org["type"]).strip()
    return out


def _mcp_tool(tool: dict[str, Any]) -> dict[str, Any]:
    out = {"name": str(tool.get("name") or "").strip()}
    for key in ("title", "scope", "limitation", "expectedYield"):
        value = tool.get(key)
        if isinstance(value, str) and value.strip():
            out[key] = value.strip()
    return out


def _org_for_reason(org: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if org.get("type") in {"GOV", "COM", "NGO", "NEE"}:
        out["type"] = org["type"]
    if org.get("code"):
        out["code"] = str(org["code"]).strip()
    if org.get("name"):
        out["name"] = str(org["name"]).strip()
    if org.get("systemName"):
        out["systemName"] = str(org["systemName"]).strip()
    return out


def _policy_tuple(policy: dict[str, Any]) -> tuple[Any, str, str, str]:
    agent = policy.get("agent") if isinstance(policy.get("agent"), dict) else {}
    server = policy.get("server") if isinstance(policy.get("server"), dict) else {}
    tool = policy.get("tool") if isinstance(policy.get("tool"), dict) else {}
    return (
        policy.get("subject"),
        str(agent.get("name") or ""),
        str(server.get("id") or ""),
        str(tool.get("name") or ""),
    )


def _policy_keys(policy: dict[str, Any] | None, key: str) -> set[str] | None:
    if policy is None:
        return None
    values = policy.get(key) or []
    return {str(item) for item in values if isinstance(item, str)}


def _split_ref(tool_ref: str, server_id: str | None) -> tuple[str | None, str]:
    if "__" in tool_ref:
        prefix, _, name = tool_ref.partition("__")
        if prefix and name:
            return prefix, name
    if "." in tool_ref:
        prefix, _, name = tool_ref.partition(".")
        if prefix and name and (server_id is None or server_id == prefix):
            return prefix, name
    return _blank_to_none(server_id), tool_ref


def _dynamic_tool(server: dict[str, Any], tool_name: str) -> dict[str, Any] | None:
    if server.get("transport") == "builtin" or not (server.get("transport") == "http" or server.get("url")):
        return None
    return {
        "name": tool_name,
        "title": tool_name,
        "serviceLabel": tool_name,
        "scope": "mcp:call",
        "use": "DATA_RESPONSE",
        "limitation": "Ülesvoolu tööriista skeem pole eelnevalt kirjeldatud.",
        "middlewareNote": (
            "Arujälgija eemaldab valimata väljaminevad väljad enne saatmist "
            "ja valimata vastuseväljad enne mudelile edastamist."
        ),
        "expectedYield": "",
        "outboundSchema": [],
        "inboundSchema": [],
        "dynamic": True,
    }


def _find_server(servers: list[dict[str, Any]], server_id: str) -> dict[str, Any] | None:
    for server in servers:
        if server.get("id") == server_id:
            return server
    return None


def _find_tool(server: dict[str, Any], tool_name: str) -> dict[str, Any] | None:
    for tool in server.get("tools") or []:
        if isinstance(tool, dict) and tool.get("name") == tool_name:
            return tool
    return None


def _find_gate(state: dict[str, Any], gate_id: str) -> dict[str, Any] | None:
    for gate in state.get("gates") or []:
        if isinstance(gate, dict) and gate.get("gateId") == gate_id:
            return gate
    return None


def _public(gate: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(gate)
    for key in list(out):
        if key == "rawArguments" or str(key).startswith("_"):
            del out[key]
    return out


def _subject(value: Any) -> str:
    if value is None or value == "":
        value = "EE60001019906"
    if not isinstance(value, str) or not PERSON_CODE.fullmatch(value.strip()):
        raise ApiError(400, "subject peab olema kujul EE ja 11 numbrit")
    return value.strip()


def _agent_from(raw: Any, default_agent: dict[str, Any]) -> dict[str, str]:
    default_name = str(default_agent.get("name") or "Claude (Anthropic)").strip()
    default_role = str(default_agent.get("role") or "AI-assistent, teie algatusel").strip()
    if raw is None:
        return {"name": default_name, "role": default_role}
    if isinstance(raw, str) and raw.strip():
        return {"name": raw.strip(), "role": default_role}
    if isinstance(raw, dict):
        name = raw.get("name")
        if isinstance(name, str) and name.strip():
            role = raw.get("role")
            if not isinstance(role, str) or not role.strip():
                role = default_role
            return {"name": name.strip(), "role": str(role).strip()}
    raise ApiError(400, "agent.name on kohustuslik")


def _reason_text(value: Any, tool: dict[str, Any]) -> str:
    if value is None or (isinstance(value, str) and not value.strip()):
        return str(tool.get("title") or tool.get("name") or "MCP päring")
    if not isinstance(value, str):
        raise ApiError(400, "reasonText peab olema tekst")
    return value.strip()


def _request_id(value: Any) -> str:
    if value is None or value == "":
        return "req-" + uuid.uuid4().hex[:10]
    if not isinstance(value, str) or not value.strip():
        raise ApiError(400, "requestId peab olema tekst")
    return value.strip()


def _optional_text(value: Any, field: str) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not value.strip():
        raise ApiError(400, f"{field} peab olema tekst")
    return value.strip()


def _reuse_id(body: dict[str, Any]) -> str | None:
    if "reusePolicyId" not in body or body["reusePolicyId"] is None:
        return None
    reuse = body["reusePolicyId"]
    if not isinstance(reuse, str) or not reuse.strip():
        raise ApiError(400, "reusePolicyId peab olema tekst")
    return reuse.strip()


def _string_list(value: Any, field: str) -> list[str]:
    if not isinstance(value, list):
        raise ApiError(400, f"{field} peab olema tekstide massiiv")
    chosen: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ApiError(400, f"{field} peab olema tekstide massiiv")
        text = item.strip()
        if text not in chosen:
            chosen.append(text)
    return chosen


def _json_arguments(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ApiError(400, "arguments peab olema objekt")
    if any(not isinstance(key, str) for key in value):
        raise ApiError(400, "arguments võtmed peavad olema tekst")
    try:
        parsed = json.loads(json.dumps(value, ensure_ascii=False))
    except (TypeError, ValueError) as exc:
        raise ApiError(400, "arguments peab olema JSON") from exc
    if not isinstance(parsed, dict):
        raise ApiError(400, "arguments peab olema objekt")
    return parsed


def _step_value(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value if value > 0 else 0


def _blank_to_none(value: str | None) -> str | None:
    if value is None:
        return None
    text = value.strip()
    return text or None


def _looks_sensitive(key: str) -> bool:
    token = key.lower().replace("_", "").replace("-", "")
    return any(marker in token for marker in _SENSITIVE_MARKERS)


def _count_values(value: Any) -> int:
    if isinstance(value, dict):
        return sum(_count_values(item) for item in value.values())
    if isinstance(value, list):
        return sum(_count_values(item) for item in value)
    return 1


def _record_count(value: Any) -> int:
    if isinstance(value, list):
        return len(value)
    if isinstance(value, dict):
        return 1
    return 0 if value is None else 1


def _display_iban(value: Any) -> str:
    return str(value).replace("...", "…")


def _display_scalar(key: str, value: Any) -> str:
    if key == "iban" and isinstance(value, str):
        return json.dumps(_display_iban(value), ensure_ascii=False)
    return json.dumps(value, ensure_ascii=False)


def _preview(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return _format_amount(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        text = value.strip()
        if len(text) > 180:
            return text[:177] + "…"
        return text
    try:
        raw = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    except TypeError:
        raw = str(value)
    if len(raw) > 180:
        return raw[:177] + "…"
    return raw


def _format_amount(value: Any) -> str:
    number = float(value)
    if number.is_integer():
        return str(int(number))
    return f"{number:.2f}".rstrip("0").rstrip(".").replace(".", ",")


def _format_money(value: Any) -> str:
    number = float(value)
    sign = "-" if number < 0 else ""
    text = f"{abs(number):,.2f}"
    return sign + text.replace(",", " ").replace(".", ",")


def _format_rate(value: Any) -> str:
    text = f"{float(value):.2f}".rstrip("0").rstrip(".")
    if text in {"", "-"}:
        text = "0"
    return text.replace(".", ",")


def _stamp() -> tuple[datetime, str]:
    now = utcnow()
    return now, _iso(now)


def _iso(now: datetime) -> str:
    return now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

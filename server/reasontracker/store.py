"""The book of reasons and MCP gate state.

Reasons live in a JSON file copied from the seed on first start.
Delete the file to load the seed again. Andmejälgija publication reads
a projection of the same book. MCP gate state (pending/decided gates,
standing ALLOW_ALWAYS policies, and registered upstreams) lives in a
companion `mcp_state.json` file in the same data directory.
"""

from __future__ import annotations

import copy
import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from reasontracker.reason import Reason, create_reason, project
from reasontracker.usage import MAX_DISCLOSE, ApiError, find_usage, utc_timestamp


def _empty_mcp_state() -> dict[str, Any]:
    return {"seq": 40, "gates": [], "policies": [], "upstreams": []}


class Store:
    def __init__(
        self,
        path: Path,
        seed: Path,
        state_path: Path | None = None,
        catalog_path: Path | None = None,
    ) -> None:
        self.path = path
        self.seed = seed
        self.state_path = state_path or path.with_name("mcp_state.json")
        self.catalog_path = catalog_path or seed.with_name("mcp_catalog.json")
        self._lock = threading.RLock()
        self.reasons: list[Reason] = []
        self.mcp_state: dict[str, Any] = _empty_mcp_state()
        self.error: str | None = None
        self.load()

    def load(self) -> None:
        with self._lock:
            try:
                if not self.path.exists():
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    self.path.write_text(self.seed.read_text(encoding="utf-8"), encoding="utf-8")
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if not isinstance(loaded, list):
                    raise ValueError("reasons file must be a JSON array")
                self.reasons = loaded
                if self.state_path.exists():
                    raw_state = json.loads(self.state_path.read_text(encoding="utf-8"))
                    if not isinstance(raw_state, dict):
                        raise ValueError("mcp_state file must be a JSON object")
                    merged = _empty_mcp_state()
                    merged.update(raw_state)
                    self.mcp_state = merged
                else:
                    self.mcp_state = _empty_mcp_state()
                self.error = None
            except (OSError, json.JSONDecodeError, ValueError) as exc:
                self.reasons = []
                self.mcp_state = _empty_mcp_state()
                self.error = str(exc)

    def healthy(self) -> bool:
        return self.error is None

    def list_reasons(self, subject: str | None) -> list[Reason]:
        with self._lock:
            if self.error:
                raise ApiError(500, "Põhjuste faili ei saa lugeda")
            if not subject:
                raise ApiError(400, "Parameeter subject on kohustuslik")
            chosen = [copy.deepcopy(row) for row in self.reasons if row.get("subject") == subject]
        chosen.sort(key=lambda row: (row["statedAt"], row["id"]), reverse=True)
        return chosen

    def add_reason(self, body: Any) -> Reason:
        reason = create_reason(body)
        with self._lock:
            if self.error:
                raise ApiError(500, "Põhjuste faili ei saa lugeda")
            self.reasons.append(reason)
            self._save()
        return copy.deepcopy(reason)

    def next_log_id(self, now: datetime | None = None) -> str:
        stamp = (now or utcnow()).astimezone(timezone.utc)
        with self._lock:
            seq = int(self.mcp_state.get("seq", 40)) + 1
            self.mcp_state["seq"] = seq
            self._save_mcp_state()
        return f"aj-{stamp:%Y-%m-%d-%H%M}-{seq:04d}"

    def get_mcp_state(self) -> dict[str, Any]:
        with self._lock:
            if self.error:
                raise ApiError(500, "Põhjuste faili ei saa lugeda")
            return copy.deepcopy(self.mcp_state)

    def update_mcp_state(self, mutator: Any) -> Any:
        with self._lock:
            if self.error:
                raise ApiError(500, "Põhjuste faili ei saa lugeda")
            result = mutator(self.mcp_state)
            self._save_mcp_state()
            return copy.deepcopy(result)

    def list_requests(self, subject: str | None = None) -> list[dict[str, Any]]:
        """Group multi-step MCP accesses by requestId (`queryGroupId`)."""
        with self._lock:
            if self.error:
                raise ApiError(500, "Põhjuste faili ei saa lugeda")
            reasons = [
                copy.deepcopy(r)
                for r in self.reasons
                if r.get("mcp") and (not subject or r.get("subject") == subject)
            ]
            pending_gates = [
                copy.deepcopy(g)
                for g in self.mcp_state.get("gates", [])
                if g.get("status") == "PENDING" and (not subject or g.get("subject") == subject)
            ]

        groups: dict[str, dict[str, Any]] = {}
        for row in reasons:
            mcp = row["mcp"]
            req_id = row.get("requestId") or row["id"]
            group = groups.setdefault(
                req_id,
                {
                    "requestId": req_id,
                    "subject": row["subject"],
                    "prompt": mcp.get("prompt"),
                    "startedAt": row["statedAt"],
                    "updatedAt": row["statedAt"],
                    "agent": mcp.get("agent"),
                    "overCollection": False,
                    "steps": [],
                    "pendingGates": [],
                },
            )
            if row["statedAt"] < group["startedAt"]:
                group["startedAt"] = row["statedAt"]
            if row["statedAt"] > group["updatedAt"]:
                group["updatedAt"] = row["statedAt"]
            if not group.get("prompt") and mcp.get("prompt"):
                group["prompt"] = mcp["prompt"]
            if mcp.get("overCollection"):
                group["overCollection"] = True
            group["steps"].append(
                {
                    "reasonId": row["id"],
                    "statedAt": row["statedAt"],
                    "text": row["text"],
                    "use": row["use"],
                    "legalBasis": row.get("legalBasis"),
                    "consentReference": row.get("consentReference"),
                    "queryId": row.get("queryId"),
                    **mcp,
                }
            )

        for gate in pending_gates:
            req_id = gate.get("requestId") or gate["gateId"]
            created = gate.get("createdAt", "")
            group = groups.setdefault(
                req_id,
                {
                    "requestId": req_id,
                    "subject": gate.get("subject"),
                    "prompt": gate.get("prompt"),
                    "startedAt": created,
                    "updatedAt": created,
                    "agent": gate.get("agent"),
                    "overCollection": False,
                    "steps": [],
                    "pendingGates": [],
                },
            )
            if created and (not group["updatedAt"] or created > group["updatedAt"]):
                group["updatedAt"] = created
            group["pendingGates"].append(gate)

        result = list(groups.values())
        for group in result:
            group["steps"].sort(key=lambda s: (s.get("stepIndex", 1), s.get("statedAt", "")))
            group["stepCount"] = len(group["steps"])
        result.sort(key=lambda g: (g.get("updatedAt", ""), g["requestId"]), reverse=True)
        return result

    def find(self, query: dict[str, list[str]], user_id: str | None, now: datetime) -> dict[str, Any]:
        with self._lock:
            if self.error:
                raise ApiError(500, "Põhjuste faili ei saa lugeda")
            snapshot = [project(row) for row in self.reasons]
        return find_usage(snapshot, query, user_id, now)

    def disclose(self, body: Any, now: datetime) -> None:
        prepared = []
        for item in _disclose_items(body):
            until = utc_timestamp(item["hiddenUntil"], "hiddenUntil")
            concealed = datetime.fromisoformat(until.replace("Z", "+00:00")) > now
            prepared.append({**item, "hiddenUntil": until, "concealed": concealed})
        with self._lock:
            if self.error:
                raise ApiError(500, "Põhjuste faili ei saa lugeda")
            by_query: dict[str, list[Reason]] = {}
            for reason in self.reasons:
                query_id = reason.get("queryId")
                if query_id:
                    by_query.setdefault(query_id, []).append(reason)
            missing = [item["queryId"] for item in prepared if item["queryId"] not in by_query]
            if missing:
                raise ApiError(404, f"Kirjet ei leitud: {missing[0]}")
            for item in prepared:
                for reason in by_query[item["queryId"]]:
                    reason["hiddenReason"] = item["hiddenReason"]
                    reason["hiddenUntil"] = item["hiddenUntil"]
                    reason["concealed"] = item["concealed"]
            self._save()

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(self.reasons, ensure_ascii=False, indent=2) + "\n"
        self.path.write_text(text, encoding="utf-8")

    def _save_mcp_state(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(self.mcp_state, ensure_ascii=False, indent=2) + "\n"
        self.state_path.write_text(text, encoding="utf-8")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _disclose_items(body: Any) -> list[dict[str, str]]:
    if not isinstance(body, list) or not body:
        raise ApiError(400, "Päringu keha peab olema mittetühi massiiv")
    if len(body) > MAX_DISCLOSE:
        raise ApiError(400, f"Korraga saab avalikustada kuni {MAX_DISCLOSE} kirjet")
    items: list[dict[str, str]] = []
    for item in body:
        if not isinstance(item, dict):
            raise ApiError(400, "Avalikustamise kirje peab olema objekt")
        query_id = item.get("queryId")
        reason = item.get("hiddenReason")
        until = item.get("hiddenUntil")
        if not isinstance(query_id, str) or not query_id:
            raise ApiError(400, "queryId on kohustuslik")
        if not isinstance(reason, str) or not reason:
            raise ApiError(400, "hiddenReason on kohustuslik")
        if not isinstance(until, str) or not until:
            raise ApiError(400, "hiddenUntil on kohustuslik")
        items.append({"queryId": query_id, "hiddenReason": reason, "hiddenUntil": until})
    return items

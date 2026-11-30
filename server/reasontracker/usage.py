"""Andmejälgija v3 request rules.

The shapes follow doc/spetsifikatsioonid/dumonitor-openapi-v3.yaml.
A record is visible when it is not concealed and its hiddenUntil is absent
or already past. Mass-processing rows stay out unless the caller asks for them.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any

PERSON_CODE = re.compile(r"^EE[0-9]{11}$")

KINDS = {
    "DATA_REQUEST": "dataRequests",
    "DATA_RESPONSE": "dataResponses",
    "DATA_PROCESSING": "dataProcessings",
    "INTERNAL_PROCESSING": "internalProcessings",
}
KIND_NAMES = tuple(KINDS.values())
DEFAULT_LIMIT = 1000
MAX_LIMIT = 10000
MAX_DISCLOSE = 10000

Record = dict[str, Any]


class ApiError(Exception):
    def __init__(self, status: int, message: str, code: str | None = None) -> None:
        self.status = status
        self.message = message
        self.code = code

    def body(self) -> dict[str, str]:
        out = {"message": self.message}
        if self.code:
            out["code"] = self.code
        return out


def find_usage(
    records: list[Record],
    query: dict[str, list[str]],
    user_id: str | None,
    now: datetime,
) -> dict[str, Any]:
    if not user_id or not str(user_id).strip():
        raise ApiError(400, "Päis X-Road-UserId on kohustuslik")
    _person(user_id, "X-Road-UserId")
    user_code = _one(query, "userCode")
    if user_code is None:
        raise ApiError(400, "Parameeter userCode on kohustuslik")
    _person(user_code, "userCode")

    kinds = _kinds(query.get("processingType"))
    include_bulk = _bool(query, "includeBulkProcessing", default=False)
    systems = query.get("logSourceSystems")
    period_start = _time(query, "periodStart")
    period_end = _time(query, "periodEnd")
    limit = _limit(query)
    fingerprint = _fingerprint(
        {
            "userCode": user_code,
            "processingType": sorted(kinds),
            "includeBulkProcessing": include_bulk,
            "logSourceSystems": sorted(systems) if systems else None,
            "periodStart": _iso(period_start),
            "periodEnd": _iso(period_end),
        }
    )
    offset = _cursor(query.get("cursor", [None])[0] if query.get("cursor") else None, fingerprint)

    matched: list[Record] = []
    for row in records:
        if row.get("userCode") != user_code:
            continue
        if row.get("kind") not in kinds:
            continue
        record = row.get("record") or {}
        if not include_bulk and record.get("bulkProcessing") is True:
            continue
        if systems is not None and record.get("logSourceSystem") not in systems:
            continue
        when = _parse_time(record.get("logTime"), "logTime")
        if period_start is not None and when < period_start:
            continue
        if period_end is not None and when > period_end:
            continue
        if not _visible(row, now):
            continue
        matched.append(row)

    matched.sort(key=lambda row: (row["record"]["logTime"], row["id"]), reverse=True)
    page = matched[offset : offset + limit]
    body: dict[str, Any] = {name: [] for name in KIND_NAMES}
    for row in page:
        body[row["kind"]].append(row["record"])
    next_offset = offset + len(page)
    if next_offset < len(matched):
        body["nextCursor"] = _encode_cursor(next_offset, fingerprint)
    return body


def apply_disclose(records: list[Record], body: Any, now: datetime) -> None:
    items = _disclose_items(body)
    by_query = {}
    for row in records:
        query_id = (row.get("record") or {}).get("queryId")
        if query_id:
            by_query.setdefault(query_id, []).append(row)
    missing = [item["queryId"] for item in items if item["queryId"] not in by_query]
    if missing:
        raise ApiError(404, f"Kirjet ei leitud: {missing[0]}")
    for item in items:
        for row in by_query[item["queryId"]]:
            record = row["record"]
            record["hiddenReason"] = item["hiddenReason"]
            record["hiddenUntil"] = item["hiddenUntil"]
            until = _parse_time(item["hiddenUntil"], "hiddenUntil")
            row["concealed"] = until > now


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
        _parse_time(until, "hiddenUntil")
        items.append({"queryId": query_id, "hiddenReason": reason, "hiddenUntil": until})
    return items


def _visible(row: Record, now: datetime) -> bool:
    until = (row.get("record") or {}).get("hiddenUntil")
    if until:
        return _parse_time(until, "hiddenUntil") <= now
    return not row.get("concealed")


def _person(value: str, field: str) -> None:
    if not PERSON_CODE.fullmatch(value.strip()):
        raise ApiError(400, f"{field} peab olema kujul EE ja 11 numbrit")


def _one(query: dict[str, list[str]], name: str) -> str | None:
    values = query.get(name)
    if not values:
        return None
    if len(values) != 1 or not values[0]:
        raise ApiError(400, f"Parameeter {name} peab esinema ühe korra")
    return values[0]


def _kinds(values: list[str] | None) -> set[str]:
    if not values:
        return set(KIND_NAMES)
    chosen: set[str] = set()
    for value in values:
        kind = KINDS.get(value)
        if kind is None:
            raise ApiError(400, f"Tundmatu processingType: {value}")
        chosen.add(kind)
    return chosen


def _bool(query: dict[str, list[str]], name: str, default: bool) -> bool:
    raw = _one(query, name)
    if raw is None:
        return default
    if raw == "true":
        return True
    if raw == "false":
        return False
    raise ApiError(400, f"Parameeter {name} peab olema true või false")


def _time(query: dict[str, list[str]], name: str) -> datetime | None:
    raw = _one(query, name)
    if raw is None:
        return None
    return _parse_time(raw, name)


def _parse_time(value: Any, field: str) -> datetime:
    if not isinstance(value, str):
        raise ApiError(400, f"{field} peab olema kuupäev ja kellaaeg")
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ApiError(400, f"{field} ei ole ISO 8601 aeg") from exc
    if parsed.tzinfo is None:
        raise ApiError(400, f"{field} peab sisaldama ajavööndit")
    return parsed.astimezone(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_timestamp(value: Any, field: str) -> str:
    """Normalise an ISO-8601 timestamp to UTC with a Z suffix."""
    return _iso(_parse_time(value, field)) or ""


def _limit(query: dict[str, list[str]]) -> int:
    raw = _one(query, "limit")
    if raw is None:
        return DEFAULT_LIMIT
    try:
        limit = int(raw)
    except ValueError as exc:
        raise ApiError(400, "Parameeter limit peab olema täisarv") from exc
    if limit < 1 or limit > MAX_LIMIT:
        raise ApiError(400, f"Parameeter limit peab olema vahemikus 1 kuni {MAX_LIMIT}")
    return limit


def _fingerprint(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()[:16]


def _encode_cursor(offset: int, fingerprint: str) -> str:
    raw = json.dumps({"o": offset, "f": fingerprint}, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _cursor(value: str | None, fingerprint: str) -> int:
    if value is None:
        return 0
    pad = "=" * (-len(value) % 4)
    try:
        data = json.loads(base64.urlsafe_b64decode(value + pad))
        offset = data["o"]
        mark = data["f"]
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ApiError(400, "Kursor on vigane", "INVALID_CURSOR") from exc
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise ApiError(400, "Kursor on vigane", "INVALID_CURSOR")
    if mark != fingerprint:
        raise ApiError(400, "Kursor ei vasta päringu filtritele", "INVALID_CURSOR")
    return offset

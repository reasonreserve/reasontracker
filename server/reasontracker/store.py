"""The book of reasons.

Reasons live in a JSON file copied from the seed on first start.
Delete the file to load the seed again. Andmejälgija publication reads
a projection of the same book.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from reasontracker.reason import Reason, create_reason, project
from reasontracker.usage import MAX_DISCLOSE, ApiError, find_usage, utc_timestamp


class Store:
    def __init__(self, path: Path, seed: Path) -> None:
        self.path = path
        self.seed = seed
        self._lock = threading.Lock()
        self.reasons: list[Reason] = []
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
                self.error = None
            except (OSError, json.JSONDecodeError, ValueError) as exc:
                self.reasons = []
                self.error = str(exc)

    def healthy(self) -> bool:
        return self.error is None

    def list_reasons(self, subject: str | None) -> list[Reason]:
        with self._lock:
            if self.error:
                raise ApiError(500, "Põhjuste faili ei saa lugeda")
            if not subject:
                raise ApiError(400, "Parameeter subject on kohustuslik")
            chosen = [dict(row) for row in self.reasons if row.get("subject") == subject]
        chosen.sort(key=lambda row: (row["statedAt"], row["id"]), reverse=True)
        return chosen

    def add_reason(self, body: Any) -> Reason:
        reason = create_reason(body)
        with self._lock:
            if self.error:
                raise ApiError(500, "Põhjuste faili ei saa lugeda")
            self.reasons.append(reason)
            self._save()
        return reason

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
        text = json.dumps(self.reasons, ensure_ascii=False, indent=2) + "\n"
        self.path.write_text(text, encoding="utf-8")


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

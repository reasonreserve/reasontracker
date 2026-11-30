"""Usage log for the local v3 service.

Records live in a JSON file copied from the seed on first start.
`disclose` writes that file. Delete the file to return to the seed.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from reasontracker.usage import ApiError, apply_disclose, find_usage

Record = dict[str, Any]


class Store:
    def __init__(self, path: Path, seed: Path) -> None:
        self.path = path
        self.seed = seed
        self._lock = threading.Lock()
        self.records: list[Record] = []
        self.error: str | None = None
        self.load()

    def load(self) -> None:
        with self._lock:
            try:
                if not self.path.exists():
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    self.path.write_text(self.seed.read_text(encoding="utf-8"), encoding="utf-8")
                self.records = json.loads(self.path.read_text(encoding="utf-8"))
                if not isinstance(self.records, list):
                    raise ValueError("usage file must be a JSON array")
                self.error = None
            except (OSError, json.JSONDecodeError, ValueError) as exc:
                self.records = []
                self.error = str(exc)

    def healthy(self) -> bool:
        return self.error is None

    def find(self, query: dict[str, list[str]], user_id: str | None, now: datetime) -> dict[str, Any]:
        with self._lock:
            if self.error:
                raise ApiError(500, "Kasutusteabe faili ei saa lugeda")
            snapshot = json.loads(json.dumps(self.records))
        return find_usage(snapshot, query, user_id, now)

    def disclose(self, body: Any, now: datetime) -> None:
        with self._lock:
            if self.error:
                raise ApiError(500, "Kasutusteabe faili ei saa lugeda")
            apply_disclose(self.records, body, now)
            text = json.dumps(self.records, ensure_ascii=False, indent=2) + "\n"
            self.path.write_text(text, encoding="utf-8")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)

"""Rules for GET /v3/findUsage, POST /v3/disclose, and visibility."""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone
from pathlib import Path

from reasontracker.reason import project
from reasontracker.usage import ApiError, apply_disclose, find_usage

SEED = Path(__file__).resolve().parents[1] / "seed" / "reasons.json"
NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
USER = "EE60001019906"


def records() -> list:
    return [project(row) for row in json.loads(SEED.read_text(encoding="utf-8"))]


def ask(**query: str | list[str]) -> dict:
    parsed = {key: value if isinstance(value, list) else [value] for key, value in query.items()}
    return find_usage(records(), parsed, USER, NOW)


class FindUsageTest(unittest.TestCase):
    def test_seed_returns_one_of_each_ordinary_kind(self) -> None:
        body = ask(userCode=USER)
        self.assertEqual([row["purpose"] for row in body["dataResponses"]], ["Isiku ees- ja perenime päring"])
        self.assertEqual(len(body["dataRequests"]), 1)
        self.assertEqual(len(body["dataProcessings"]), 1)
        self.assertEqual(len(body["internalProcessings"]), 1)
        self.assertNotIn("nextCursor", body)

    def test_bulk_and_concealed_stay_out_until_asked_or_disclosed(self) -> None:
        ordinary = ask(userCode=USER)
        purposes = [row["purpose"] for row in ordinary["dataResponses"]]
        self.assertNotIn("Perioodiline masspäring", purposes)
        self.assertNotIn("Peidetud päring", purposes)

        with_bulk = ask(userCode=USER, includeBulkProcessing="true")
        purposes = [row["purpose"] for row in with_bulk["dataResponses"]]
        self.assertEqual(purposes[0], "Perioodiline masspäring")

    def test_processing_type_and_system_filters(self) -> None:
        body = ask(userCode=USER, processingType=["DATA_REQUEST"])
        self.assertEqual(body["dataResponses"], [])
        self.assertEqual(len(body["dataRequests"]), 1)
        empty = ask(userCode=USER, logSourceSystems=["Digilugu"])
        self.assertEqual(empty["dataRequests"], [])
        self.assertEqual(empty["dataResponses"], [])

    def test_period_and_pages(self) -> None:
        window = ask(userCode=USER, periodStart="2026-11-20T10:00:00Z", periodEnd="2026-11-28T10:00:00Z")
        self.assertEqual(len(window["dataResponses"]), 1)
        self.assertEqual(len(window["dataRequests"]), 1)
        self.assertEqual(window["internalProcessings"], [])

        first = ask(userCode=USER, limit="2")
        self.assertIn("nextCursor", first)
        second = ask(userCode=USER, limit="2", cursor=first["nextCursor"])
        self.assertNotIn("nextCursor", second)
        self.assertEqual(len(second["dataProcessings"]) + len(second["internalProcessings"]), 2)

    def test_cursor_must_match_the_filter(self) -> None:
        first = ask(userCode=USER, limit="1")
        with self.assertRaises(ApiError) as caught:
            ask(userCode=USER, limit="1", cursor=first["nextCursor"], processingType=["DATA_REQUEST"])
        self.assertEqual(caught.exception.code, "INVALID_CURSOR")

    def test_missing_header_and_bad_code(self) -> None:
        with self.assertRaises(ApiError) as missing:
            find_usage(records(), {"userCode": [USER]}, None, NOW)
        self.assertEqual(missing.exception.status, 400)
        with self.assertRaises(ApiError):
            ask(userCode="60001019906")

    def test_disclose_makes_a_concealed_row_visible(self) -> None:
        rows = records()
        apply_disclose(
            rows,
            [
                {
                    "queryId": "22222222-2222-4222-8222-222222222222",
                    "hiddenReason": "Jälitustegevuse seadus § 15",
                    "hiddenUntil": "2026-11-30T00:00:00Z",
                }
            ],
            NOW,
        )
        body = find_usage(rows, {"userCode": [USER]}, USER, NOW)
        purposes = [row["purpose"] for row in body["dataResponses"]]
        self.assertIn("Peidetud päring", purposes)
        shown = next(row for row in body["dataResponses"] if row["purpose"] == "Peidetud päring")
        self.assertEqual(shown["hiddenReason"], "Jälitustegevuse seadus § 15")

    def test_disclose_unknown_query_is_404(self) -> None:
        with self.assertRaises(ApiError) as caught:
            apply_disclose(
                records(),
                [{"queryId": "missing", "hiddenReason": "põhjus", "hiddenUntil": "2026-11-30T00:00:00Z"}],
                NOW,
            )
        self.assertEqual(caught.exception.status, 404)

    def test_future_hidden_until_stays_hidden(self) -> None:
        rows = records()
        apply_disclose(
            rows,
            [
                {
                    "queryId": "22222222-2222-4222-8222-222222222222",
                    "hiddenReason": "veel varjatud",
                    "hiddenUntil": "2030-01-01T00:00:00Z",
                }
            ],
            NOW,
        )
        body = find_usage(rows, {"userCode": [USER]}, USER, NOW)
        purposes = [row["purpose"] for row in body["dataResponses"]]
        self.assertNotIn("Peidetud päring", purposes)


if __name__ == "__main__":
    unittest.main()

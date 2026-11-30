"""A reason is not an Andmejälgija log row."""

from __future__ import annotations

import unittest

from reasontracker.reason import TRACKER, create_reason
from reasontracker.usage import ApiError

USER = "EE60001019906"


class ReasonTest(unittest.TestCase):
    def test_protocol_field_names_are_rejected(self) -> None:
        with self.assertRaises(ApiError) as caught:
            create_reason(
                {
                    "subject": USER,
                    "purpose": "see ei ole toote väli",
                    "text": "Toimiku vaatamine",
                    "statedAt": "2026-11-30T12:00:00Z",
                    "use": "INTERNAL_PROCESSING",
                    "actor": {"person": {"name": "Kohalik arendaja"}},
                }
            )
        self.assertEqual(caught.exception.status, 400)
        self.assertIn("purpose", caught.exception.message)

    def test_a_response_reason_names_this_tracker_when_the_source_is_omitted(self) -> None:
        reason = create_reason(
            {
                "subject": USER,
                "text": "Nime päring",
                "statedAt": "2026-11-30T12:00:00Z",
                "use": "DATA_RESPONSE",
                "actor": {"org": {"type": "GOV", "name": "TEHIK"}},
            }
        )
        self.assertEqual(reason["dataFrom"], TRACKER)
        self.assertTrue(reason["id"].startswith("aru-"))
        self.assertNotIn("purpose", reason)

    def test_a_request_reason_must_name_the_other_register(self) -> None:
        with self.assertRaises(ApiError) as caught:
            create_reason(
                {
                    "subject": USER,
                    "text": "Küsimine",
                    "statedAt": "2026-11-30T12:00:00Z",
                    "use": "DATA_REQUEST",
                    "actor": {"org": {"name": "Reasonreserve"}},
                }
            )
        self.assertIn("dataFrom", caught.exception.message)


if __name__ == "__main__":
    unittest.main()

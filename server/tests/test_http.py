"""The three v3 routes over HTTP."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from reasontracker.http import Handler
from reasontracker.store import Store

SEED = Path(__file__).resolve().parents[1] / "seed" / "usage.json"
USER = "EE60001019906"


class HttpTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        path = Path(self._tmp.name) / "usage.json"
        self.store = Store(path, SEED)
        Handler.store = self.store
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.thread.join(timeout=3)
        self.httpd.server_close()
        self._tmp.cleanup()

    def test_heartbeat_find_and_disclose(self) -> None:
        self.assertEqual(json.loads(_get(self.base + "/v3/heartbeat"))["status"], "OK")
        found = json.loads(
            _get(
                self.base + f"/v3/findUsage?userCode={USER}",
                {"X-Road-UserId": USER},
            )
        )
        self.assertEqual(len(found["dataResponses"]), 1)
        _post(
            self.base + "/v3/disclose",
            [
                {
                    "queryId": "22222222-2222-4222-8222-222222222222",
                    "hiddenReason": "Jälitustegevuse seadus § 15",
                    "hiddenUntil": "2020-01-01T00:00:00Z",
                }
            ],
        )
        again = json.loads(
            _get(
                self.base + f"/v3/findUsage?userCode={USER}",
                {"X-Road-UserId": USER},
            )
        )
        purposes = [row["purpose"] for row in again["dataResponses"]]
        self.assertIn("Peidetud päring", purposes)


def _get(url: str, headers: dict[str, str] | None = None) -> str:
    request = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(request, timeout=5) as response:
        return response.read().decode()


def _post(url: str, body: object) -> None:
    raw = json.dumps(body).encode()
    request = urllib.request.Request(
        url,
        data=raw,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        response.read()


if __name__ == "__main__":
    unittest.main()

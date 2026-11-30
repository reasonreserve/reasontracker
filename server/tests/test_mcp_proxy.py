"""JSON-RPC MCP proxy over HTTP, including the live approval hold."""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from reasontracker.http import Handler
from reasontracker.mcp_gate import GateEngine
from reasontracker.mcp_servers import clear_invocations, recent_invocations
from reasontracker.store import Store

SEED = Path(__file__).resolve().parents[1] / "seed" / "reasons.json"
USER = "EE60001019906"
AGENT = {"name": "Claude (Anthropic)", "role": "AI-assistent, teie algatusel"}
PII_KEYS = ("personalCode", "fullName", "iban", "homeAddress", "otherAccounts")
AGGREGATE_TOOLS = {"lhv__list_accounts", "credit__evaluate_limit", "rr__get_person_contact"}


def _credit_arguments() -> dict:
    return {
        "availableBalance": 25.25,
        "currency": "EUR",
        "monthlyIncome": 2400,
        "personalCode": USER,
        "fullName": "Jo*****ik",
        "iban": "EE817700771000004262",
        "homeAddress": "Pärnu mnt 15, Tallinn",
        "otherAccounts": "4 investeerimis- ja pensionikontot",
    }


def _open(
    url: str,
    *,
    method: str = "GET",
    body: object | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 8,
) -> tuple[int, str, bytes]:
    data = None if body is None else json.dumps(body).encode()
    hdrs = dict(headers or {})
    if data is not None:
        hdrs.setdefault("Content-Type", "application/json")
    request = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.status, response.headers.get("Content-Type", ""), response.read()


def _json(raw: bytes) -> dict:
    body = json.loads(raw.decode())
    if not isinstance(body, dict):
        raise AssertionError(body)
    return body


class McpProxyTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self._tmp.name) / "reasons.json", SEED)
        self.engine = GateEngine(self.store)
        Handler.store = self.store
        Handler.engine = self.engine
        clear_invocations()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.thread.join(timeout=3)
        self.httpd.server_close()
        clear_invocations()
        self._tmp.cleanup()

    def test_initialize_notification_and_tools_list(self) -> None:
        status, _ctype, raw = _open(
            self.base + "/mcp",
            method="POST",
            body={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "reasontracker-test", "version": "0"},
                },
            },
        )
        self.assertEqual(status, 200)
        opened = _json(raw)
        self.assertEqual(opened["jsonrpc"], "2.0")
        self.assertEqual(opened["id"], 1)
        self.assertNotIn("error", opened)
        self.assertEqual(opened["result"]["protocolVersion"], "2025-06-18")
        self.assertIn("tools", opened["result"]["capabilities"])
        self.assertIs(opened["result"]["capabilities"]["tools"]["listChanged"], False)
        self.assertEqual(opened["result"]["serverInfo"]["name"], "arujalgija-mcp-gate")

        status, _ctype, raw = _open(
            self.base + "/mcp",
            method="POST",
            body={"jsonrpc": "2.0", "method": "notifications/initialized"},
        )
        self.assertEqual(status, 202)
        self.assertEqual(raw, b"")

        status, _ctype, raw = _open(
            self.base + "/mcp",
            method="POST",
            body={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        )
        self.assertEqual(status, 200)
        listed = _json(raw)
        self.assertEqual(listed["id"], 2)
        names = {tool["name"] for tool in listed["result"]["tools"]}
        self.assertTrue(AGGREGATE_TOOLS <= names)
        for tool in listed["result"]["tools"]:
            self.assertEqual(tool["inputSchema"]["type"], "object")

        status, _ctype, raw = _open(
            self.base + "/mcp/lhv",
            method="POST",
            body={"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}},
        )
        self.assertEqual(status, 200)
        scoped = _json(raw)
        self.assertEqual(scoped["id"], 3)
        scoped_names = {tool["name"] for tool in scoped["result"]["tools"]}
        self.assertIn("list_accounts", scoped_names)
        self.assertNotIn("lhv__list_accounts", scoped_names)
        self.assertNotIn("evaluate_limit", scoped_names)
        self.assertNotIn("credit__evaluate_limit", scoped_names)
        self.assertEqual(recent_invocations(), [])

        status, _ctype, raw = _open(self.base + f"/api/gates?subject={USER}")
        self.assertEqual(status, 200)
        self.assertEqual(_json(raw)["gates"], [])

    def test_tools_call_without_a_policy_returns_pending_and_calls_nothing(self) -> None:
        status, _ctype, raw = _open(
            self.base + "/mcp",
            method="POST",
            body={
                "jsonrpc": "2.0",
                "id": "hold-0",
                "method": "tools/call",
                "params": {"name": "lhv__list_accounts", "arguments": {}},
            },
            headers={
                "X-ReasonTracker-Subject": USER,
                "X-ReasonTracker-Agent": AGENT["name"],
                "X-ReasonTracker-Request-Id": "req-pending-lhv",
                "X-ReasonTracker-Reason": "Arvelduskonto saldo päring",
                "X-ReasonTracker-Wait-Ms": "0",
            },
        )
        self.assertEqual(status, 200)
        body = _json(raw)
        self.assertEqual(body["id"], "hold-0")
        self.assertNotIn("error", body)
        result = body["result"]
        self.assertIs(result["isError"], True)
        self.assertEqual(result["_meta"]["status"], "PENDING")
        gate_id = result["_meta"]["gateId"]
        self.assertTrue(gate_id)
        self.assertIn(gate_id, result["_meta"]["approvalUrl"])
        self.assertIn("gate=", result["_meta"]["approvalUrl"])
        self.assertEqual(recent_invocations(), [])

        status, _ctype, raw = _open(self.base + "/api/gates/" + gate_id)
        self.assertEqual(status, 200)
        gate = _json(raw)
        self.assertEqual(gate["gateId"], gate_id)
        self.assertEqual(gate["status"], "PENDING")
        self.assertEqual(gate["requestId"], "req-pending-lhv")
        self.assertEqual(recent_invocations(), [])

    def test_waiting_tools_call_returns_the_filtered_credit_offer(self) -> None:
        box: dict[str, object] = {}

        def run() -> None:
            try:
                box["hit"] = _open(
                    self.base + "/mcp",
                    method="POST",
                    body={
                        "jsonrpc": "2.0",
                        "id": "live-1",
                        "method": "tools/call",
                        "params": {
                            "name": "credit__evaluate_limit",
                            "arguments": _credit_arguments(),
                        },
                    },
                    headers={
                        "X-ReasonTracker-Subject": USER,
                        "X-ReasonTracker-Agent": AGENT["name"],
                        "X-ReasonTracker-Request-Id": "req-live-credit",
                        "X-ReasonTracker-Reason": "Krediidilimiidi eelhindamine välises MCP teenuses",
                        "X-ReasonTracker-Wait-Ms": "5000",
                    },
                    timeout=12,
                )
            except Exception as exc:  # noqa: BLE001 — surface the worker failure in the assertion
                box["error"] = exc

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        try:
            gate = self._wait_for_request("req-live-credit")
            self.assertEqual(gate["status"], "PENDING")
            self.assertEqual(recent_invocations(), [])
            status, _ctype, raw = _open(
                self.base + "/api/gates/" + gate["gateId"] + "/decide",
                method="POST",
                body={
                    "decision": "ALLOW_ONCE",
                    "selectedOutbound": ["availableBalance", "currency", "monthlyIncome"],
                    "selectedInbound": ["maxLimit", "interestRate", "currency"],
                },
            )
            self.assertEqual(status, 200)
            decided = _json(raw)
            self.assertEqual(decided["gateId"], gate["gateId"])
            self.assertEqual(decided["status"], "ALLOW_ONCE")
        finally:
            worker.join(timeout=8)

        self.assertNotIn("error", box)
        self.assertIn("hit", box)
        status, _ctype, raw = box["hit"]  # type: ignore[misc]
        self.assertEqual(status, 200)
        body = _json(raw)
        self.assertEqual(body["id"], "live-1")
        self.assertNotIn("error", body)
        result = body["result"]
        self.assertIs(result["isError"], False)
        self.assertEqual(result["_meta"]["status"], "ALLOW_ONCE")
        self.assertEqual(result["_meta"]["gateId"], gate["gateId"])
        self.assertTrue(result["_meta"]["logId"].startswith("aj-"))
        self.assertIs(result["_meta"]["overCollection"], True)
        payload = result["structuredContent"]
        self.assertEqual(set(payload), {"maxLimit", "interestRate", "currency"})
        self.assertEqual(payload["currency"], "EUR")
        self.assertEqual(float(payload["maxLimit"]), 4800.0)
        self.assertEqual(float(payload["interestRate"]), 7.9)
        self.assertNotIn("internalRiskScore", payload)
        self.assertNotIn("marketingSegment", payload)
        calls = [row for row in recent_invocations() if row.get("toolName") == "evaluate_limit"]
        self.assertEqual(len(calls), 1)
        self.assertEqual(set(calls[0]["arguments"]), {"availableBalance", "currency", "monthlyIncome"})
        self.assertEqual(calls[0]["serverId"], "credit")
        for key in PII_KEYS:
            self.assertNotIn(key, calls[0]["arguments"])

    def test_home_static_catalog_and_request_ledger(self) -> None:
        status, ctype, raw = _open(self.base + "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", ctype.lower())
        self.assertIn("Arujälgija", raw.decode())

        for path in ("/static/app.js", "/static/styles.css"):
            status, _ctype, raw = _open(self.base + path)
            self.assertEqual(status, 200, path)
            self.assertTrue(raw, path)

        status, ctype, raw = _open(self.base + "/api/mcp/catalog")
        self.assertEqual(status, 200)
        self.assertIn("application/json", ctype.lower())
        catalog = _json(raw)
        self.assertEqual(catalog["defaultSubject"], USER)
        self.assertEqual(catalog["defaultAgent"]["name"], AGENT["name"])
        self.assertIn("lhv-balance", {item["id"] for item in catalog["scenarios"]})
        self.assertIn("credit-offer-chain", {item["id"] for item in catalog["scenarios"]})
        self.assertIn("servers", catalog)
        self.assertIn("policies", catalog)

        status, ctype, raw = _open(self.base + f"/api/requests?subject={USER}")
        self.assertEqual(status, 200)
        self.assertIn("application/json", ctype.lower())
        ledger = _json(raw)
        self.assertIsInstance(ledger["requests"], list)

    def test_gate_routes_create_decide_and_revoke_a_policy(self) -> None:
        status, ctype, raw = _open(
            self.base + "/api/gates/prepare",
            method="POST",
            body={
                "subject": USER,
                "serverId": "lhv",
                "toolName": "list_accounts",
                "arguments": {},
                "reasonText": "Arvelduskonto saldo päring",
                "prompt": "Kui palju raha mu arvelduskontol on?",
                "requestId": "req-http-lhv",
                "stepIndex": 1,
                "agent": dict(AGENT),
            },
        )
        self.assertEqual(status, 201)
        self.assertIn("application/json", ctype.lower())
        gate = _json(raw)
        self.assertEqual(gate["status"], "PENDING")
        self.assertTrue(gate["gateId"])
        self.assertEqual(gate["requestId"], "req-http-lhv")
        self.assertEqual(gate["stepIndex"], 1)
        self.assertEqual(recent_invocations(), [])

        status, _ctype, raw = _open(self.base + f"/api/gates?status=PENDING&subject={USER}")
        self.assertEqual(status, 200)
        listed = _json(raw)["gates"]
        self.assertIn(gate["gateId"], [item["gateId"] for item in listed])

        status, _ctype, raw = _open(self.base + "/api/gates/" + gate["gateId"])
        self.assertEqual(status, 200)
        self.assertEqual(_json(raw)["gateId"], gate["gateId"])
        self.assertEqual(_json(raw)["status"], "PENDING")

        status, _ctype, raw = _open(
            self.base + "/api/gates/" + gate["gateId"] + "/decide",
            method="POST",
            body={
                "decision": "ALLOW_ALWAYS",
                "selectedOutbound": [],
                "selectedInbound": ["availableBalance", "currency"],
            },
        )
        self.assertEqual(status, 200)
        decided = _json(raw)
        self.assertEqual(decided["status"], "ALLOW_ALWAYS")
        self.assertTrue(decided["logId"].startswith("aj-"))
        self.assertTrue(decided["consentReference"])
        self.assertEqual(decided["dispatchedArguments"], {})
        self.assertEqual(
            decided["execution"]["filteredPayload"],
            {"accounts": [{"availableBalance": 25.25, "currency": "EUR"}]},
        )
        self.assertEqual(decided["execution"]["counts"]["transmitted"], 35)
        self.assertEqual(decided["execution"]["counts"]["delivered"], 2)
        self.assertEqual(len(recent_invocations()), 1)
        self.assertEqual(recent_invocations()[0]["arguments"], {})

        status, _ctype, raw = _open(self.base + f"/api/policies?subject={USER}")
        self.assertEqual(status, 200)
        policies = _json(raw)["policies"]
        self.assertEqual([item["policyId"] for item in policies], [decided["consentReference"]])

        status, _ctype, raw = _open(self.base + f"/api/requests?subject={USER}")
        self.assertEqual(status, 200)
        group = next(item for item in _json(raw)["requests"] if item["requestId"] == "req-http-lhv")
        self.assertEqual([step["stepIndex"] for step in group["steps"]], [1])
        self.assertEqual(group["steps"][0]["tool"]["name"], "list_accounts")

        status, _ctype, raw = _open(
            self.base + "/api/policies/" + decided["consentReference"],
            method="DELETE",
        )
        self.assertEqual(status, 200)
        self.assertIsInstance(_json(raw), dict)

        status, _ctype, raw = _open(self.base + f"/api/policies?subject={USER}")
        self.assertEqual(status, 200)
        self.assertEqual(_json(raw)["policies"], [])

    def _wait_for_request(self, request_id: str) -> dict:
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            status, _ctype, raw = _open(self.base + f"/api/gates?status=PENDING&subject={USER}")
            self.assertEqual(status, 200)
            gates = _json(raw)["gates"]
            matched = [gate for gate in gates if gate.get("requestId") == request_id]
            if matched:
                return matched[0]
            time.sleep(0.05)
        self.fail(f"pending gate {request_id} did not appear")


if __name__ == "__main__":
    unittest.main()

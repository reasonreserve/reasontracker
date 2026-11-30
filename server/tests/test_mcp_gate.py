"""MCP warning gate: field masks, denial, request chains, standing policy."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from reasontracker.mcp_gate import GateEngine
from reasontracker.mcp_servers import clear_invocations, recent_invocations
from reasontracker.store import Store, utcnow
from reasontracker.usage import ApiError

SEED = Path(__file__).resolve().parents[1] / "seed" / "reasons.json"
USER = "EE60001019906"
AGENT = {"name": "Claude (Anthropic)", "role": "AI-assistent, teie algatusel"}
PII_KEYS = ("personalCode", "fullName", "iban", "homeAddress", "otherAccounts")
USAGE_KEYS = {
    "logTime",
    "purpose",
    "bulkProcessing",
    "dataSource",
    "logSourceSystem",
    "legalBasis",
    "consentReference",
    "queryId",
    "queryGroupId",
    "hiddenReason",
    "hiddenUntil",
    "initiatorOrg",
    "initiatorPerson",
}
CREDIT_PROMPT = "Kontrolli, millist krediidilimiiti partner mulle arvelduskonto jäägi põhjal pakub."
CREDIT_REASON = "Krediidilimiidi eelhindamine välises MCP teenuses"
LHV_CHAIN_REASON = "Arvelduskonto jäägi lugemine laenupakkumise jaoks"


def _credit_arguments(
    balance: float = 25.25,
    currency: str = "EUR",
    income: int = 2400,
) -> dict:
    return {
        "availableBalance": balance,
        "currency": currency,
        "monthlyIncome": income,
        "personalCode": USER,
        "fullName": "Jo*****ik",
        "iban": "EE817700771000004262",
        "homeAddress": "Pärnu mnt 15, Tallinn",
        "otherAccounts": "4 investeerimis- ja pensionikontot",
    }


def credit_body(**overrides: object) -> dict:
    body: dict = {
        "subject": USER,
        "serverId": "credit",
        "toolName": "evaluate_limit",
        "arguments": _credit_arguments(),
        "reasonText": CREDIT_REASON,
        "prompt": CREDIT_PROMPT,
        "agent": dict(AGENT),
    }
    body.update(overrides)
    return body


def _usage_rows(body: dict) -> list[dict]:
    rows: list[dict] = []
    for key in ("dataRequests", "dataResponses", "dataProcessings", "internalProcessings"):
        rows.extend(body.get(key) or [])
    return rows


def _selected(fields: list[dict]) -> list[str]:
    return [field["key"] for field in fields if field.get("selected")]


class _UpstreamHandler(BaseHTTPRequestHandler):
    received: list[dict] = []

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or "0")
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode())
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
            return
        if not isinstance(payload, dict):
            payload = {"_raw": payload}
        type(self).received.append(payload)
        method = payload.get("method")
        if method == "tools/list":
            result: dict = {
                "tools": [
                    {
                        "name": "score_client",
                        "description": "Skoor",
                        "inputSchema": {"type": "object"},
                    }
                ]
            }
        elif method == "tools/call":
            full = {
                "approvedLimit": 1500,
                "currency": "EUR",
                "internalNote": "ainult registrile",
            }
            result = {
                "content": [{"type": "text", "text": json.dumps(full, ensure_ascii=False)}],
                "structuredContent": full,
                "isError": False,
            }
        else:
            result = {}
        self._send({"jsonrpc": "2.0", "id": payload.get("id"), "result": result})

    def _send(self, body: dict) -> None:
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, fmt: str, *args: object) -> None:
        return


class McpGateTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self._tmp.name) / "reasons.json", SEED)
        self.engine = GateEngine(self.store)
        clear_invocations()

    def tearDown(self) -> None:
        clear_invocations()
        self._tmp.cleanup()

    def test_lhv_list_accounts_keeps_two_of_thirty_five_values(self) -> None:
        gate = self.engine.prepare_call(
            {
                "subject": USER,
                "serverId": "lhv",
                "toolName": "list_accounts",
                "arguments": {},
                "reasonText": "Arvelduskonto saldo päring",
                "prompt": "Kui palju raha mu arvelduskontol on?",
                "agent": dict(AGENT),
            }
        )
        self.assertEqual(recent_invocations(), [])
        self.assertEqual(gate["status"], "PENDING")
        self.assertTrue(gate["gateId"])
        self.assertTrue(gate["requestId"])
        self.assertEqual(gate["stepIndex"], 1)
        self.assertEqual(_selected(gate["inboundFields"]), ["availableBalance", "currency"])
        self.assertEqual(len(gate["inboundFields"]), 8)
        self.assertEqual(gate["summary"]["selectedInboundCount"], 2)
        self.assertEqual(gate["summary"]["totalInboundCount"], 8)
        self.assertEqual(gate["summary"]["selectedOutboundCount"], 0)
        self.assertEqual(gate["summary"]["totalOutboundCount"], 0)
        self.assertEqual(gate["summary"]["expectedTransmittedCount"], 35)
        self.assertIsNone(gate["summary"]["matchedPolicyId"])
        self.assertEqual(self.engine.get_gate(gate["gateId"])["status"], "PENDING")
        pending = self.engine.list_gates(subject=USER, status="PENDING")
        self.assertIn(gate["gateId"], [row["gateId"] for row in pending])

        decided = self.engine.decide_gate(
            gate["gateId"],
            {"decision": "ALLOW_ONCE", "selectedInbound": ["availableBalance", "currency"]},
        )
        counts = decided["execution"]["counts"]
        self.assertEqual(
            decided["execution"]["filteredPayload"],
            {"accounts": [{"availableBalance": 25.25, "currency": "EUR"}]},
        )
        self.assertEqual(counts["transmitted"], 35)
        self.assertEqual(counts["delivered"], 2)
        self.assertEqual(counts["necessary"], 2)
        self.assertEqual(counts["routing"], 3)
        self.assertEqual(counts["excess"], 30)
        self.assertEqual(decided["status"], "ALLOW_ONCE")
        self.assertTrue(decided["logId"].startswith("aj-"))
        self.assertTrue(str(decided["consentReference"]).startswith("once-"))
        self.assertEqual(decided["dispatchedArguments"], {})
        self.assertIs(decided["reason"]["mcp"]["overCollection"], True)
        self.assertEqual(decided["reason"]["mcp"]["inbound"]["transmittedCount"], 35)
        self.assertEqual(decided["reason"]["mcp"]["inbound"]["deliveredCount"], 2)
        self.assertEqual(decided["reason"]["mcp"]["inbound"]["excessCount"], 30)
        self.assertEqual(decided["reason"]["queryId"], decided["logId"])
        self.assertTrue(decided["execution"]["annotatedLines"])
        self.assertIn(decided["execution"]["annotatedLines"][0]["tier"], {"neutral", "necessary", "routing", "excess"})
        self.assertTrue(decided["execution"]["assistantAnswer"].strip())
        self.assertEqual(len(recent_invocations()), 1)
        self.assertEqual(recent_invocations()[0]["serverId"], "lhv")
        self.assertEqual(recent_invocations()[0]["toolName"], "list_accounts")
        self.assertEqual(recent_invocations()[0]["arguments"], {})
        stored = [row for row in self.store.list_reasons(USER) if row.get("queryId") == decided["logId"]]
        self.assertEqual(len(stored), 1)
        self.assertIs(stored[0]["mcp"]["overCollection"], True)
        self.assertNotIn(gate["gateId"], [row["gateId"] for row in self.engine.list_gates(subject=USER, status="PENDING")])
        self.assertIn(gate["gateId"], [row["gateId"] for row in self.engine.list_gates(subject=USER, status="ALLOW_ONCE")])

        with self.assertRaises(ApiError) as caught:
            self.engine.decide_gate(gate["gateId"], {"decision": "DENY"})
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(len(recent_invocations()), 1)

    def test_credit_evaluate_limit_strips_outbound_pii_before_send(self) -> None:
        gate = self.engine.prepare_call(credit_body())
        self.assertEqual(recent_invocations(), [])
        offered = [field["key"] for field in gate["outboundFields"]]
        self.assertEqual(set(offered), set(_credit_arguments()))
        self.assertEqual(len(offered), 8)
        self.assertEqual(_selected(gate["outboundFields"]), ["availableBalance", "currency", "monthlyIncome"])
        for key in PII_KEYS:
            self.assertIn(key, offered)

        approved_out = ["availableBalance", "currency", "monthlyIncome"]
        approved_in = ["maxLimit", "interestRate", "currency"]
        decided = self.engine.decide_gate(
            gate["gateId"],
            {
                "decision": "ALLOW_ONCE",
                "selectedOutbound": approved_out,
                "selectedInbound": approved_in,
            },
        )
        sent = decided["dispatchedArguments"]
        self.assertEqual(set(sent), set(approved_out))
        self.assertEqual(sent["currency"], "EUR")
        self.assertEqual(float(sent["availableBalance"]), 25.25)
        self.assertEqual(float(sent["monthlyIncome"]), 2400.0)
        for key in PII_KEYS:
            self.assertNotIn(key, sent)
        self.assertEqual(len(recent_invocations()), 1)
        call = recent_invocations()[-1]
        self.assertEqual(call["serverId"], "credit")
        self.assertEqual(call["toolName"], "evaluate_limit")
        self.assertEqual(call["arguments"], sent)
        for invocation in recent_invocations():
            for key in PII_KEYS:
                self.assertNotIn(key, invocation["arguments"])

        payload = decided["execution"]["filteredPayload"]
        self.assertEqual(set(payload), {"maxLimit", "interestRate", "currency"})
        self.assertEqual(payload["currency"], "EUR")
        self.assertEqual(float(payload["maxLimit"]), 4800.0)
        self.assertEqual(float(payload["interestRate"]), 7.9)
        self.assertNotIn("internalRiskScore", payload)
        self.assertNotIn("marketingSegment", payload)
        self.assertIs(decided["reason"]["mcp"]["overCollection"], True)
        self.assertEqual(set(decided["reason"]["mcp"]["outbound"]["blockedKeys"]), set(PII_KEYS))
        self.assertTrue(decided["logId"].startswith("aj-"))
        self.assertTrue(decided["execution"]["assistantAnswer"].strip())

    def test_deny_writes_an_audit_step_and_calls_nothing(self) -> None:
        gate = self.engine.prepare_call(credit_body(requestId="req-denied"))
        self.assertEqual(recent_invocations(), [])
        decided = self.engine.decide_gate(gate["gateId"], {"decision": "DENY"})
        self.assertEqual(recent_invocations(), [])
        self.assertEqual(decided["status"], "DENY")
        self.assertEqual(decided["dispatchedArguments"], {})
        self.assertIs(decided["execution"]["denied"], True)
        self.assertTrue(decided["logId"].startswith("aj-"))
        self.assertEqual(decided["reason"]["use"], "INTERNAL_PROCESSING")
        self.assertEqual(decided["reason"]["mcp"]["decision"], "DENY")
        self.assertEqual(decided["reason"]["text"], f"{CREDIT_REASON} (keelatud)")

        matched = [
            row
            for row in self.store.list_reasons(USER)
            if isinstance(row.get("mcp"), dict) and row["mcp"].get("decision") == "DENY"
        ]
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0]["use"], "INTERNAL_PROCESSING")
        self.assertEqual(matched[0]["mcp"]["decision"], "DENY")
        self.assertEqual(matched[0]["text"], f"{CREDIT_REASON} (keelatud)")
        self.assertTrue(matched[0]["queryId"].startswith("aj-"))
        self.assertEqual(matched[0]["requestId"], "req-denied")

        published = self.store.find({"userCode": [USER]}, USER, utcnow())
        self.assertEqual(
            [row["purpose"] for row in published["dataResponses"]],
            ["Isiku ees- ja perenime päring"],
        )
        self.assertEqual(
            [row["purpose"] for row in published["dataRequests"]],
            ["Isikuandmete küsimine teisest andmekogust"],
        )
        self.assertIn(
            f"{CREDIT_REASON} (keelatud)",
            [row["purpose"] for row in published["internalProcessings"]],
        )
        for row in _usage_rows(published):
            self.assertNotIn("mcp", row)
            self.assertNotIn("stepIndex", row)
            self.assertLessEqual(set(row), USAGE_KEYS)

    def test_shared_request_id_groups_steps_and_stays_on_openapi(self) -> None:
        request_id = "req-credit-chain"
        first = self.engine.prepare_call(
            {
                "subject": USER,
                "serverId": "lhv",
                "toolName": "list_accounts",
                "arguments": {},
                "reasonText": LHV_CHAIN_REASON,
                "prompt": CREDIT_PROMPT,
                "requestId": request_id,
                "agent": dict(AGENT),
            }
        )
        self.assertEqual(first["requestId"], request_id)
        self.assertEqual(first["stepIndex"], 1)
        self.engine.decide_gate(
            first["gateId"],
            {"decision": "ALLOW_ONCE", "selectedInbound": ["availableBalance", "currency"]},
        )

        second = self.engine.prepare_call(
            credit_body(requestId=request_id),
        )
        self.assertEqual(second["requestId"], request_id)
        self.assertEqual(second["stepIndex"], 2)
        self.engine.decide_gate(
            second["gateId"],
            {
                "decision": "ALLOW_ONCE",
                "selectedOutbound": ["availableBalance", "currency", "monthlyIncome"],
                "selectedInbound": ["maxLimit", "interestRate", "currency"],
            },
        )

        matches = [item for item in self.store.list_requests(USER) if item["requestId"] == request_id]
        self.assertEqual(len(matches), 1)
        group = matches[0]
        self.assertEqual(group["prompt"], CREDIT_PROMPT)
        self.assertEqual(group["stepCount"], 2)
        self.assertEqual([step["stepIndex"] for step in group["steps"]], [1, 2])
        self.assertEqual([step["tool"]["name"] for step in group["steps"]], ["list_accounts", "evaluate_limit"])
        self.assertEqual([step["use"] for step in group["steps"]], ["DATA_RESPONSE", "DATA_REQUEST"])
        self.assertEqual([step["decision"] for step in group["steps"]], ["ALLOW_ONCE", "ALLOW_ONCE"])
        for step in group["steps"]:
            self.assertTrue(step["queryId"].startswith("aj-"))
            self.assertTrue(step["consentReference"])

        published = self.store.find({"userCode": [USER]}, USER, utcnow())
        self.assertEqual(
            [row["purpose"] for row in published["dataResponses"]],
            [LHV_CHAIN_REASON, "Isiku ees- ja perenime päring"],
        )
        self.assertEqual(
            [row["purpose"] for row in published["dataRequests"]],
            [CREDIT_REASON, "Isikuandmete küsimine teisest andmekogust"],
        )
        chain = [row for row in _usage_rows(published) if row.get("queryGroupId") == request_id]
        self.assertEqual(len(chain), 2)
        by_purpose = {row["purpose"]: row for row in chain}
        self.assertEqual(by_purpose[LHV_CHAIN_REASON]["dataSource"]["name"], "LHV Pank AS")
        self.assertEqual(by_purpose[CREDIT_REASON]["dataSource"]["name"], "Krediidipartner OÜ")
        self.assertIn("accounts:read", by_purpose[LHV_CHAIN_REASON]["legalBasis"])
        self.assertIn("credit:quote", by_purpose[CREDIT_REASON]["legalBasis"])
        for row in chain:
            self.assertEqual(row["queryGroupId"], request_id)
            self.assertTrue(row["consentReference"].startswith("once-"))
            self.assertTrue(row["queryId"].startswith("aj-"))
            self.assertNotIn("mcp", row)
            self.assertNotIn("stepIndex", row)
            self.assertNotIn("requestId", row)
            self.assertLessEqual(set(row), USAGE_KEYS)
        for row in _usage_rows(published):
            self.assertNotIn("mcp", row)
            self.assertNotIn("stepIndex", row)

    def test_allow_always_runs_with_the_saved_mask_until_deleted(self) -> None:
        saved_out = ["availableBalance", "currency"]
        saved_in = ["maxLimit"]
        first = self.engine.prepare_call(credit_body())
        self.assertEqual(first["status"], "PENDING")
        decided = self.engine.decide_gate(
            first["gateId"],
            {
                "decision": "ALLOW_ALWAYS",
                "selectedOutbound": saved_out,
                "selectedInbound": saved_in,
            },
        )
        self.assertEqual(decided["status"], "ALLOW_ALWAYS")
        self.assertEqual(set(decided["dispatchedArguments"]), set(saved_out))
        for key in (*PII_KEYS, "monthlyIncome"):
            self.assertNotIn(key, decided["dispatchedArguments"])
        policies = self.engine.list_policies(subject=USER)
        self.assertEqual(len(policies), 1)
        policy = policies[0]
        self.assertTrue(policy["policyId"])
        self.assertEqual(decided["consentReference"], policy["policyId"])
        self.assertEqual(set(policy["selectedOutbound"]), set(saved_out))
        self.assertEqual(set(policy["selectedInbound"]), set(saved_in))

        clear_invocations()
        auto = self.engine.prepare_call(
            credit_body(arguments=_credit_arguments(99.5, "USD", 1000)),
            apply_standing_policy=True,
        )
        self.assertEqual(auto["status"], "ALLOW_ALWAYS")
        self.assertEqual(auto["summary"]["matchedPolicyId"], policy["policyId"])
        self.assertEqual(auto["dispatchedArguments"], {"availableBalance": 99.5, "currency": "USD"})
        self.assertEqual(auto["consentReference"], policy["policyId"])
        self.assertEqual(set(auto["execution"]["filteredPayload"]), {"maxLimit"})
        self.assertEqual(float(auto["execution"]["filteredPayload"]["maxLimit"]), 4000.0)
        self.assertNotIn("interestRate", auto["execution"]["filteredPayload"])
        self.assertNotIn("internalRiskScore", auto["execution"]["filteredPayload"])
        self.assertNotIn("marketingSegment", auto["execution"]["filteredPayload"])
        self.assertEqual(len(recent_invocations()), 1)
        self.assertEqual(
            recent_invocations()[-1]["arguments"],
            {"availableBalance": 99.5, "currency": "USD"},
        )
        for key in (*PII_KEYS, "monthlyIncome"):
            self.assertNotIn(key, recent_invocations()[-1]["arguments"])
        self.assertEqual(len(self.engine.list_policies(subject=USER)), 1)

        self.engine.delete_policy(policy["policyId"])
        self.assertEqual(self.engine.list_policies(subject=USER), [])
        held = self.engine.prepare_call(
            credit_body(arguments=_credit_arguments(10, "EUR", 1000)),
            apply_standing_policy=True,
        )
        self.assertEqual(held["status"], "PENDING")
        self.assertIsNone(held["summary"]["matchedPolicyId"])
        self.assertEqual(len(recent_invocations()), 1)

    def test_upstream_http_mcp_forwards_only_approved_fields(self) -> None:
        _UpstreamHandler.received = []
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), _UpstreamHandler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            port = httpd.server_address[1]
            url = f"http://127.0.0.1:{port}/mcp"
            registered = self.engine.register_upstream(
                {
                    "id": "partner",
                    "name": "Partner HTTP MCP",
                    "url": url,
                    "org": {
                        "type": "COM",
                        "code": "16220911",
                        "name": "Krediidipartner OÜ",
                        "systemName": "Partner HTTP MCP",
                    },
                    "tools": [
                        {
                            "name": "score_client",
                            "title": "Kliendi skoor",
                            "serviceLabel": "score_client (skoor)",
                            "scope": "score:read",
                            "use": "DATA_REQUEST",
                            "limitation": "Testpiirang: ära saada isikukoodi ega aadressi.",
                            "middlewareNote": "Arujälgija eemaldab valimata väljad enne saatmist.",
                            "expectedYield": "3 välja",
                            "outboundSchema": [
                                {
                                    "key": "availableBalance",
                                    "label": "Kontojääk",
                                    "description": "Skoori jaoks piisab jäägist.",
                                    "preview": "25,25",
                                    "necessity": "required",
                                    "defaultSelected": True,
                                    "sensitive": False,
                                },
                                {
                                    "key": "personalCode",
                                    "label": "Isikukood",
                                    "description": "Skooriks ei ole vaja.",
                                    "preview": USER,
                                    "necessity": "excess",
                                    "defaultSelected": False,
                                    "sensitive": True,
                                },
                                {
                                    "key": "homeAddress",
                                    "label": "Aadress",
                                    "description": "Skooriks ei ole vaja.",
                                    "preview": "Pärnu mnt 15",
                                    "necessity": "excess",
                                    "defaultSelected": False,
                                    "sensitive": True,
                                },
                            ],
                            "inboundSchema": [
                                {
                                    "key": "approvedLimit",
                                    "label": "Limiit",
                                    "description": "Pakutud limiit.",
                                    "preview": "1500",
                                    "necessity": "required",
                                    "defaultSelected": True,
                                    "sensitive": False,
                                },
                                {
                                    "key": "currency",
                                    "label": "Valuuta",
                                    "description": "Limiidi valuuta.",
                                    "preview": "EUR",
                                    "necessity": "required",
                                    "defaultSelected": True,
                                    "sensitive": False,
                                },
                                {
                                    "key": "internalNote",
                                    "label": "Sisemärkus",
                                    "description": "Jääb registrisse.",
                                    "preview": "ainult registrile",
                                    "necessity": "excess",
                                    "defaultSelected": False,
                                    "sensitive": True,
                                },
                            ],
                        }
                    ],
                }
            )
            self.assertEqual(registered["id"], "partner")
            self.assertEqual(registered["url"], url)
            self.assertFalse(any(item.get("method") == "tools/call" for item in _UpstreamHandler.received))

            gate = self.engine.prepare_call(
                {
                    "subject": USER,
                    "serverId": "partner",
                    "toolName": "score_client",
                    "arguments": {
                        "availableBalance": 25.25,
                        "personalCode": USER,
                        "homeAddress": "Pärnu mnt 15, Tallinn",
                        "sessionTranscript": "salajane vestlus",
                    },
                    "reasonText": "Välise MCP skoor",
                    "prompt": "Mis limiiti väline skoor pakub?",
                    "agent": dict(AGENT),
                }
            )
            self.assertEqual(gate["status"], "PENDING")
            self.assertFalse(any(item.get("method") == "tools/call" for item in _UpstreamHandler.received))

            decided = self.engine.decide_gate(
                gate["gateId"],
                {
                    "decision": "ALLOW_ONCE",
                    "selectedOutbound": ["availableBalance"],
                    "selectedInbound": ["approvedLimit", "currency"],
                },
            )
            calls = [item for item in _UpstreamHandler.received if item.get("method") == "tools/call"]
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]["params"]["name"], "score_client")
            self.assertEqual(calls[0]["params"]["arguments"], {"availableBalance": 25.25})
            wire = json.dumps(calls[0], ensure_ascii=False)
            for secret in ("personalCode", USER, "homeAddress", "Pärnu", "sessionTranscript", "salajane vestlus"):
                self.assertNotIn(secret, wire)
            self.assertEqual(
                decided["execution"]["filteredPayload"],
                {"approvedLimit": 1500, "currency": "EUR"},
            )
            delivered = json.dumps(decided["execution"]["filteredPayload"], ensure_ascii=False)
            self.assertNotIn("internalNote", delivered)
            self.assertNotIn("ainult registrile", delivered)
            self.assertEqual(decided["dispatchedArguments"], {"availableBalance": 25.25})
        finally:
            httpd.shutdown()
            thread.join(timeout=3)
            httpd.server_close()


if __name__ == "__main__":
    unittest.main()

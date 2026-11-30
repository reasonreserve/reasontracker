"""HTTP surface.

`/` and `/static/*` serve the 5-step Arujälgija UI and ledger.
`/api/*` exposes the MCP warning gate, step traces, and standing policies.
`/mcp` and `/mcp/<server_id>` expose the live MCP JSON-RPC 2.0 proxy.
`/reasons` is the Arujälgija book; `/v3/*` publishes it in the Andmejälgija shape.
"""

from __future__ import annotations

import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from reasontracker.store import Store, utcnow
from reasontracker.usage import ApiError

STATIC_DIR = Path(__file__).resolve().parent / "static"
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
}
GATE_ITEM_RE = re.compile(r"^/api/gates/([A-Za-z0-9._-]+)$")
GATE_DECIDE_RE = re.compile(r"^/api/gates/([A-Za-z0-9._-]+)/decide$")
POLICY_ITEM_RE = re.compile(r"^/api/policies/([A-Za-z0-9._-]+)$")
MCP_SCOPED_RE = re.compile(r"^/mcp/([A-Za-z0-9._-]+)$")


class Handler(BaseHTTPRequestHandler):
    store: Store
    engine: Any = None
    protocol_version = "HTTP/1.1"

    def _gate_engine(self) -> Any:
        from reasontracker.mcp_gate import GateEngine

        current = getattr(type(self), "engine", None)
        if current is None or getattr(current, "store", None) is not self.store:
            current = GateEngine(self.store)
            type(self).engine = current
        return current

    def _base_url(self) -> str:
        host_hdr = self.headers.get("Host")
        if host_hdr:
            return f"http://{host_hdr}"
        addr = self.server.server_address
        return f"http://{addr[0]}:{addr[1]}"

    def do_GET(self) -> None:  # noqa: N802
        path, query = _split(self.path)
        if path in {"/", "/index.html"}:
            self._serve_static("index.html")
            return
        if path.startswith("/static/"):
            self._serve_static(path.removeprefix("/static/"))
            return
        if path == "/v3/heartbeat":
            if self.store.healthy():
                self._send(200, {"status": "OK", "message": "API is ready"})
            else:
                self._send(
                    200,
                    {"status": "FAIL", "message": self.store.error or "Kasutusteabe faili ei saa lugeda"},
                )
            return
        if path == "/reasons":
            subject = query.get("subject", [None])[0]
            try:
                reasons = self.store.list_reasons(subject)
            except ApiError as err:
                self._send(err.status, err.body())
                return
            self._send(200, {"reasons": reasons})
            return
        if path == "/v3/findUsage":
            try:
                body = self.store.find(query, self.headers.get("X-Road-UserId"), utcnow())
            except ApiError as err:
                self._send(err.status, err.body())
                return
            self._send(200, body)
            return
        if path == "/api/mcp/catalog":
            try:
                self._send(200, self._gate_engine().catalog())
            except ApiError as err:
                self._send(err.status, err.body())
            return
        if path == "/api/gates":
            subject = query.get("subject", [None])[0]
            status = query.get("status", [None])[0]
            try:
                gates = self._gate_engine().list_gates(subject=subject, status=status)
            except ApiError as err:
                self._send(err.status, err.body())
                return
            self._send(200, {"gates": gates})
            return
        match_gate = GATE_ITEM_RE.fullmatch(path)
        if match_gate:
            try:
                gate = self._gate_engine().get_gate(match_gate.group(1))
            except ApiError as err:
                self._send(err.status, err.body())
                return
            self._send(200, gate)
            return
        if path == "/api/requests":
            subject = query.get("subject", [None])[0]
            try:
                requests = self.store.list_requests(subject=subject)
            except ApiError as err:
                self._send(err.status, err.body())
                return
            self._send(200, {"requests": requests})
            return
        if path == "/api/policies":
            subject = query.get("subject", [None])[0]
            try:
                policies = self._gate_engine().list_policies(subject=subject)
            except ApiError as err:
                self._send(err.status, err.body())
                return
            self._send(200, {"policies": policies})
            return
        self._send(404, {"message": "Tundmatu tee"})

    def do_POST(self) -> None:  # noqa: N802
        path, _query = _split(self.path)
        if path == "/reasons":
            try:
                reason = self.store.add_reason(_json_body(self))
            except ApiError as err:
                self._send(err.status, err.body())
                return
            self._send(201, reason)
            return
        if path == "/v3/disclose":
            try:
                payload = _json_body(self)
                self.store.disclose(payload, utcnow())
            except ApiError as err:
                self._send(err.status, err.body())
                return
            self._send(200, {})
            return
        if path == "/api/gates/prepare":
            try:
                body = _json_body(self)
                apply_policy = bool(isinstance(body, dict) and body.get("applyStandingPolicy", False))
                gate = self._gate_engine().prepare_call(body, apply_standing_policy=apply_policy)
            except ApiError as err:
                self._send(err.status, err.body())
                return
            self._send(201, gate)
            return
        match_decide = GATE_DECIDE_RE.fullmatch(path)
        if match_decide:
            try:
                decided = self._gate_engine().decide_gate(match_decide.group(1), _json_body(self))
            except ApiError as err:
                self._send(err.status, err.body())
                return
            self._send(200, decided)
            return
        if path == "/api/mcp/servers":
            try:
                registered = self._gate_engine().register_upstream(_json_body(self))
            except ApiError as err:
                self._send(err.status, err.body())
                return
            self._send(201, registered)
            return
        if path == "/mcp" or MCP_SCOPED_RE.fullmatch(path):
            from reasontracker.mcp_protocol import handle_mcp_rpc

            scoped = MCP_SCOPED_RE.fullmatch(path)
            server_id = scoped.group(1) if scoped else None
            try:
                rpc_payload = _json_body(self)
            except ApiError as err:
                self._send(
                    400,
                    {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": err.message}},
                )
                return
            headers = {key: val for key, val in self.headers.items()}
            status, response_body = handle_mcp_rpc(
                self._gate_engine(),
                rpc_payload,
                headers,
                server_id=server_id,
                base_url=self._base_url(),
            )
            if response_body is None:
                self.send_response(status)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self._send(status, response_body)
            return
        self._send(404, {"message": "Tundmatu tee"})

    def do_DELETE(self) -> None:  # noqa: N802
        path, _query = _split(self.path)
        match_policy = POLICY_ITEM_RE.fullmatch(path)
        if match_policy:
            policy_id = match_policy.group(1)
            try:
                self._gate_engine().delete_policy(policy_id)
            except ApiError as err:
                self._send(err.status, err.body())
                return
            self._send(200, {"deleted": policy_id})
            return
        self._send(404, {"message": "Tundmatu tee"})

    def log_message(self, fmt: str, *args: Any) -> None:
        print(f"{self.address_string()} {fmt % args}", flush=True)

    def _serve_static(self, rel_name: str) -> None:
        if not rel_name or "/" in rel_name or "\\" in rel_name or rel_name.startswith("."):
            self._send(404, {"message": "Faili ei leitud"})
            return
        target = (STATIC_DIR / rel_name).resolve()
        if target.parent != STATIC_DIR.resolve() or not target.is_file():
            self._send(404, {"message": "Faili ei leitud"})
            return
        raw = target.read_bytes()
        ctype = CONTENT_TYPES.get(target.suffix.lower(), "application/octet-stream")
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _send(self, status: int, body: dict[str, Any]) -> None:
        raw = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def serve(store: Store, host: str, port: int) -> ThreadingHTTPServer:
    from reasontracker.mcp_gate import GateEngine

    Handler.store = store
    Handler.engine = GateEngine(store)
    server = ThreadingHTTPServer((host, port), Handler)
    server.serve_forever()
    return server


def _split(path: str) -> tuple[str, dict[str, list[str]]]:
    parsed = urlparse(path)
    return parsed.path, parse_qs(parsed.query, keep_blank_values=False)


def _json_body(handler: BaseHTTPRequestHandler) -> Any:
    length = handler.headers.get("Content-Length")
    if length is None:
        raise ApiError(400, "Päringu keha puudub")
    try:
        size = int(length)
    except ValueError as exc:
        raise ApiError(400, "Päringu keha pikkus on vigane") from exc
    if size < 0 or size > 5_000_000:
        raise ApiError(400, "Päringu keha on liiga suur")
    raw = handler.rfile.read(size)
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ApiError(400, "Päringu keha ei ole JSON") from exc

"""HTTP surface.

/reasons is the Arujälgija book. /v3/* publishes that book in the
Andmejälgija shape.
"""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from reasontracker.store import Store, utcnow
from reasontracker.usage import ApiError


class Handler(BaseHTTPRequestHandler):
    store: Store
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:  # noqa: N802
        path, query = _split(self.path)
        if path == "/v3/heartbeat":
            if self.store.healthy():
                self._send(200, {"status": "OK", "message": "API is ready"})
            else:
                self._send(200, {"status": "FAIL", "message": self.store.error or "Kasutusteabe faili ei saa lugeda"})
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
        if path != "/v3/disclose":
            self._send(404, {"message": "Tundmatu tee"})
            return
        try:
            payload = _json_body(self)
            self.store.disclose(payload, utcnow())
        except ApiError as err:
            self._send(err.status, err.body())
            return
        self._send(200, {})

    def log_message(self, fmt: str, *args: Any) -> None:
        print(f"{self.address_string()} {fmt % args}", flush=True)

    def _send(self, status: int, body: dict[str, Any]) -> None:
        raw = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def serve(store: Store, host: str, port: int) -> ThreadingHTTPServer:
    Handler.store = store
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

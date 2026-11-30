# Arujälgija

Reason Tracker. Arujälgija warns the user before an AI agent sends personal data points to an MCP server or receives excess fields back, lets the user approve or strip fields in both directions, and records every data-access step carried out for a request.

- `GET /` — 5-step interactive MCP warning gate + eesti.ee-styled Arujälgija ledger UI (`1. Päring Claude'is` → `2. Luba ja väljad` → `3. MCP päring` → `4. Vastus` → `5. Arujälgijas`).
- `POST /mcp` and `POST /mcp/<server_id>` — live Streamable HTTP MCP JSON-RPC 2.0 proxy (`initialize`, `tools/list`, `tools/call`) with synchronous approval hold (`X-ReasonTracker-Wait-Ms`) and standing `Luba alati` consent policies.
- `GET /api/mcp/catalog`, `POST /api/gates/prepare`, `POST /api/gates/<id>/decide`, `GET /api/requests`, `GET /api/policies` — gate, multi-step request trace (`requestId` → `queryGroupId`), and standing consent endpoints.
- `GET /reasons` and `POST /reasons` — the Arujälgija reason book (protocol fields like `purpose` stay rejected on `POST /reasons`).
- `GET /v3/findUsage`, `POST /v3/disclose`, and `GET /v3/heartbeat` — strict Andmejälgija v3 publication (`doc/spetsifikatsioonid/dumonitor-openapi-v3.yaml`).

## Run

From this directory:

```sh
uv sync
uv run reasontracker
```

Open `http://127.0.0.1:8073` in a browser. Data lives under `data/reasons.json` and `data/mcp_state.json`, seeded from `seed/reasons.json` and `seed/mcp_catalog.json`. Delete `data/` to reset.

```sh
curl -s http://127.0.0.1:8073/v3/heartbeat
curl -s 'http://127.0.0.1:8073/reasons?subject=EE60001019906'
curl -s -H 'X-Road-UserId: EE60001019906' \
  'http://127.0.0.1:8073/v3/findUsage?userCode=EE60001019906'

# Live MCP JSON-RPC proxy (returns PENDING gate until approved in UI or policy)
curl -s http://127.0.0.1:8073/mcp \
  -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"lhv__list_accounts","arguments":{}}}'
```

`REASONTRACKER_HOST`, `REASONTRACKER_PORT`, `REASONTRACKER_DATA`, `REASONTRACKER_SEED`, and `REASONTRACKER_UPSTREAMS` override defaults.

## Check

```sh
uv run python -m unittest discover -s tests -v
```

"""Start Arujälgija, the local Reason Tracker."""

from __future__ import annotations

import os
from pathlib import Path

from reasontracker.http import serve
from reasontracker.store import Store

SERVER_DIR = Path(__file__).resolve().parents[1]


def main() -> None:
    host = os.environ.get("REASONTRACKER_HOST", "127.0.0.1")
    port = int(os.environ.get("REASONTRACKER_PORT", "8073"))
    data = Path(os.environ.get("REASONTRACKER_DATA", SERVER_DIR / "data" / "reasons.json"))
    seed = Path(os.environ.get("REASONTRACKER_SEED", SERVER_DIR / "seed" / "reasons.json"))
    store = Store(data, seed)
    print(f"Arujälgija on {host}:{port}", flush=True)
    print(f"põhjused: {data}", flush=True)
    if store.error:
        print(f"andmefail: {store.error}", flush=True)
    serve(store, host, port)


if __name__ == "__main__":
    main()

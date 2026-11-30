# Local Andmejälgija

v3 service for this checkout. It speaks the contract in `doc/spetsifikatsioonid/dumonitor-openapi-v3.yaml`: `GET /v3/findUsage`, `POST /v3/disclose`, and `GET /v3/heartbeat`.

The 2016 Java modules (filter, storage, query) stay in git history at `b92f370^:archive/`. This machine has no JDK, and upstream removed that tree from `master` on 18 September 2025.

## Run

From this directory:

```sh
uv sync
uv run reasontracker
```

The process listens on `127.0.0.1:8073`. The log file is `data/usage.json`, created from `seed/usage.json` on first start. Delete `data/usage.json` to load the seed again.

```sh
curl -s http://127.0.0.1:8073/v3/heartbeat
curl -s -H 'X-Road-UserId: EE60001019906' \
  'http://127.0.0.1:8073/v3/findUsage?userCode=EE60001019906'
```

The seed person is RIA's test id `60001019906` with the v3 prefix `EE`. A code without that prefix is rejected. Mass-processing rows stay out unless `includeBulkProcessing=true`. One seed row stays hidden until `POST /v3/disclose` sets `hiddenUntil` in the past.

`REASONTRACKER_HOST`, `REASONTRACKER_PORT`, `REASONTRACKER_DATA`, and `REASONTRACKER_SEED` override the defaults.

## Check

```sh
uv run python -m unittest discover -s tests -v
```

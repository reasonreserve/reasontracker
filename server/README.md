# Arujälgija

Reason Tracker. The record is a reason: whose data, why in words, when the reason was stated, and who acted.

`GET /reasons` and `POST /reasons` are that book. `GET /v3/findUsage`, `POST /v3/disclose`, and `GET /v3/heartbeat` publish the same book in the Andmejälgija v3 shape from `doc/spetsifikatsioonid/dumonitor-openapi-v3.yaml`. A protocol field such as `purpose` is not accepted on `POST /reasons`.

## Run

From this directory:

```sh
uv sync
uv run reasontracker
```

The process listens on `127.0.0.1:8073`. The book is `data/reasons.json`, created from `seed/reasons.json` on first start. Delete `data/reasons.json` to load the seed again.

```sh
curl -s 'http://127.0.0.1:8073/reasons?subject=EE60001019906'
curl -s -H 'X-Road-UserId: EE60001019906' \
  'http://127.0.0.1:8073/v3/findUsage?userCode=EE60001019906'
```

The seed person is RIA's test id `60001019906` with the v3 prefix `EE`. The book lists a concealed reason. The publication leaves it out until `POST /v3/disclose` sets `hiddenUntil` in the past. Mass-processing reasons stay out of the publication unless `includeBulkProcessing=true`.

`REASONTRACKER_HOST`, `REASONTRACKER_PORT`, `REASONTRACKER_DATA`, and `REASONTRACKER_SEED` override the defaults.

## Check

```sh
uv run python -m unittest discover -s tests -v
```

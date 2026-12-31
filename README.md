# GridLens

Investigates how data-center electricity consumption relates to PJM electricity
demand, generation mix and environmental impact.

**Status:** EIA ingestion client only, tested against mocked responses.
It has **not** yet been run against the live API.

## Setup

Requires Python 3.10+ and [uv](https://docs.astral.sh/uv/).

    uv sync
    cp .env.example .env      # add your free key from https://www.eia.gov/opendata/
    uv run pytest
    uv run --env-file .env python scripts/ingest_data.py

## Data source

U.S. Energy Information Administration, API v2, Form EIA-930.

| Item | Value |
|---|---|
| Route | `/v2/electricity/rto/region-data/data/` |
| Filters | `respondent=PJM`; `type` = `D` (demand), `NG` (net generation), `TI` (interchange) |
| Paging | `offset` / `length`, at most 5,000 rows per JSON request |
| Units | `megawatthours` per hour, numerically equal to average MW |
| Timestamps | `frequency=hourly` is UTC and marks the end of the hour |

Verification: paging limits, response shape, hour-ending convention and
interchange sign come from EIA documentation. The route, type codes and UTC
meaning of `hourly` were checked only against third-party client libraries and
must be confirmed by a live run.

## Limitations

- Balancing-authority history in the API starts 2019-01-01.
- EIA values are preliminary and can be revised.
- Raw responses are kept per retrieval; merging revisions is not implemented yet.
- No duplicate detection, local-time conversion or storage yet.

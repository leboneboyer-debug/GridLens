"""Fetch a small PJM sample: uv run --env-file .env python scripts/ingest_data.py"""

import argparse
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from gridlens.ingestion import EIAClient, EIAError, parse_rows, save_raw

ROOT = Path(__file__).resolve().parents[1]


def utc_date(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=utc_date, default=utc_date("2024-07-01"), help="UTC date")
    parser.add_argument("--days", type=int, default=2)
    args = parser.parse_args()
    if args.days < 1:
        parser.error("--days must be at least 1")

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    key = os.environ.get("EIA_API_KEY", "")
    if not key:
        print("EIA_API_KEY is not set. Copy .env.example to .env and add your key.", file=sys.stderr)
        return 2

    end = args.start + timedelta(days=args.days) - timedelta(hours=1)
    try:
        with EIAClient(key) as client:
            result = client.fetch_region_data(args.start, end)
    except EIAError as exc:
        print(exc, file=sys.stderr)
        return 1

    path = save_raw(result, ROOT / "data" / "raw")
    records, rejected = parse_rows(result.rows)
    print(f"rows={len(result.rows)} valid={len(records)} rejected={len(rejected)}")
    print(f"missing values={sum(r.value is None for r in records)}")
    for r in records[:6]:
        print(r.period_utc.isoformat(), r.respondent, r.series_type, r.value, r.units)
    print(f"raw response saved to {path.relative_to(ROOT)}")
    return 0 if records and not rejected else 1


if __name__ == "__main__":
    sys.exit(main())

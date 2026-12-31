"""Minimal EIA API v2 client for PJM hourly grid data.

The API key travels in the query string, so this module never puts a request
URL in a log or error message, and redacts the key from saved responses.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from gridlens.config import constants as c

log = logging.getLogger(__name__)
# httpx logs full URLs (including api_key) at INFO.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

RETRY_STATUSES = {429, 500, 502, 503, 504}


class EIAError(RuntimeError):
    """Request failed or the response was not in the expected shape."""


class GridRecord(BaseModel):
    """One hourly observation. `period_utc` marks the END of the hour."""

    model_config = ConfigDict(populate_by_name=True, frozen=True)

    period_utc: datetime = Field(alias="period")
    respondent: str
    series_type: str = Field(alias="type")
    value: float | None = Field(allow_inf_nan=False)
    units: str = Field(alias="value-units")

    @field_validator("period_utc", mode="before")
    @classmethod
    def _parse_period(cls, v: Any) -> datetime:
        # frequency=hourly periods look like 2024-07-01T05 and are UTC
        return datetime.strptime(str(v), "%Y-%m-%dT%H").replace(tzinfo=timezone.utc)

    @field_validator("units")
    @classmethod
    def _check_units(cls, v: str) -> str:
        if v.lower() != "megawatthours":
            raise ValueError(f"unexpected units: {v!r}")
        return v


@dataclass(frozen=True)
class FetchResult:
    rows: list[dict[str, Any]]
    pages: list[dict[str, Any]]
    retrieved_at: datetime


def parse_rows(rows: Sequence[dict[str, Any]]) -> tuple[list[GridRecord], list[tuple[dict, str]]]:
    """Split rows into valid records and (row, reason) rejects. Nothing is dropped silently."""
    valid: list[GridRecord] = []
    rejected: list[tuple[dict, str]] = []
    for row in rows:
        try:
            valid.append(GridRecord.model_validate(row))
        except ValidationError as exc:
            reason = "; ".join(f"{e['loc']}: {e['msg']}" for e in exc.errors())
            log.warning("Rejected row (%s): %s", reason, row)
            rejected.append((row, reason))
    return valid, rejected


class EIAClient:
    def __init__(
        self,
        api_key: str,
        *,
        timeout: float = 30.0,
        max_retries: int = 3,
        page_size: int = c.EIA_MAX_PAGE_SIZE,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not api_key:
            raise ValueError("EIA API key is required")
        if not 1 <= page_size <= c.EIA_MAX_PAGE_SIZE:
            raise ValueError(f"page_size must be 1..{c.EIA_MAX_PAGE_SIZE}")
        if max_retries < 0:
            raise ValueError("max_retries cannot be negative")
        self._api_key = api_key
        self._max_retries = max_retries
        self._page_size = page_size
        self._sleep = sleep
        self._http = httpx.Client(base_url=c.EIA_BASE_URL, timeout=timeout, transport=transport)

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "EIAClient":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def fetch_region_data(
        self,
        start: datetime,
        end: datetime,
        types: Sequence[str] = c.SERIES_TYPES,
        respondent: str = c.PJM,
    ) -> FetchResult:
        """Fetch hourly rows between start and end (inclusive, timezone-aware)."""
        if start.tzinfo is None or end.tzinfo is None:
            raise ValueError("start and end must be timezone-aware")
        if start > end:
            raise ValueError("start must not be after end")
        if not types:
            raise ValueError("at least one series type is required")

        params: list[tuple[str, str]] = [
            ("frequency", "hourly"),
            ("data[0]", "value"),
            ("facets[respondent][]", respondent),
            *[("facets[type][]", t) for t in types],
            ("start", start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H")),
            ("end", end.astimezone(timezone.utc).strftime("%Y-%m-%dT%H")),
            # Two sort keys give a stable order across pages
            ("sort[0][column]", "period"),
            ("sort[0][direction]", "asc"),
            ("sort[1][column]", "type"),
            ("sort[1][direction]", "asc"),
            ("length", str(self._page_size)),
        ]

        rows: list[dict[str, Any]] = []
        pages: list[dict[str, Any]] = []
        retrieved_at = datetime.now(timezone.utc)
        while True:
            body = self._get(params + [("offset", str(len(rows)))])
            try:
                response = body["response"]
                batch = list(response["data"])
                total = int(response["total"])
            except (KeyError, TypeError, ValueError) as exc:
                raise EIAError("Unexpected response structure from EIA") from exc
            pages.append(self._redact(body))
            rows.extend(batch)
            if len(rows) >= total:
                return FetchResult(rows, pages, retrieved_at)
            if not batch:
                raise EIAError(f"Pagination stopped at {len(rows)} of {total} rows")

    def _get(self, params: list[tuple[str, str]]) -> dict[str, Any]:
        query = params + [("api_key", self._api_key)]
        for attempt in range(self._max_retries + 1):
            try:
                resp = self._http.get(c.REGION_DATA_ROUTE, params=query)
            except httpx.TransportError as exc:
                problem = type(exc).__name__
            else:
                if resp.status_code == 200:
                    try:
                        return resp.json()
                    except ValueError:
                        raise EIAError("EIA returned a non-JSON response") from None
                problem = f"HTTP {resp.status_code}"
                if resp.status_code not in RETRY_STATUSES:
                    raise EIAError(f"EIA request failed: {problem}")
            if attempt < self._max_retries:
                delay = 2.0**attempt
                log.warning("EIA request failed (%s); retrying in %.0fs", problem, delay)
                self._sleep(delay)
        raise EIAError(f"EIA request failed after {self._max_retries + 1} attempts: {problem}")

    def _redact(self, obj: Any) -> Any:
        if isinstance(obj, dict):
            return {k: "REDACTED" if k.lower() == "api_key" else self._redact(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [self._redact(v) for v in obj]
        if isinstance(obj, str):
            return obj.replace(self._api_key, "REDACTED")
        return obj


def save_raw(result: FetchResult, directory: Path) -> Path:
    """Write the untouched (key-redacted) pages with retrieval metadata."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"eia_region_data_{result.retrieved_at:%Y%m%dT%H%M%S%fZ}.json"
    payload = {
        "source": "U.S. Energy Information Administration, API v2",
        "route": c.REGION_DATA_ROUTE,
        "retrieved_at": result.retrieved_at.isoformat(),
        "row_count": len(result.rows),
        "pages": result.pages,
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path

"""Unit tests with synthetic responses. No network access."""

import json
import logging
from datetime import datetime, timezone

import httpx
import pytest

from gridlens.ingestion import EIAClient, EIAError, parse_rows, save_raw

KEY = "SECRET123"
START = datetime(2024, 7, 1, 0, tzinfo=timezone.utc)
END = datetime(2024, 7, 1, 2, tzinfo=timezone.utc)


def row(hour=0, value="100", **over):
    base = {"period": f"2024-07-01T{hour:02d}", "respondent": "PJM", "type": "D",
            "value": value, "value-units": "megawatthours"}
    return base | over


def body(rows, total):
    return {"response": {"total": str(total), "data": rows},
            "request": {"params": {"api_key": KEY}}}


def client(handler, **kw):
    kw.setdefault("sleep", lambda _: None)
    return EIAClient(KEY, transport=httpx.MockTransport(handler), **kw)


def test_paginates_and_sends_expected_query():
    seen = []

    def handler(request):
        q = request.url.params
        seen.append(q)
        offset = int(q["offset"])
        return httpx.Response(200, json=body([row(h) for h in range(3)][offset:offset + 2], 3))

    result = client(handler, page_size=2).fetch_region_data(START, END)
    assert [q["offset"] for q in seen] == ["0", "2"]
    assert len(result.rows) == 3
    assert seen[0]["facets[respondent][]"] == "PJM"
    assert seen[0].get_list("facets[type][]") == ["D", "NG", "TI"]
    assert seen[0]["start"] == "2024-07-01T00"


def test_retries_transient_errors_then_succeeds():
    calls, delays = [], []

    def handler(request):
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ConnectTimeout("timeout")
        if len(calls) == 2:
            return httpx.Response(503)
        return httpx.Response(200, json=body([row()], 1))

    result = client(handler, sleep=delays.append).fetch_region_data(START, END)
    assert len(result.rows) == 1 and delays == [1.0, 2.0]


@pytest.mark.parametrize("status,calls_expected", [(403, 1), (429, 3)])
def test_http_errors(status, calls_expected, caplog):
    caplog.set_level(logging.DEBUG, logger="gridlens")
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(status)

    with pytest.raises(EIAError) as err:
        client(handler, max_retries=2).fetch_region_data(START, END)
    assert len(calls) == calls_expected
    assert KEY not in str(err.value) and KEY not in caplog.text


@pytest.mark.parametrize("payload", [{}, {"response": {"data": []}}, []])
def test_bad_structure(payload):
    with pytest.raises(EIAError):
        client(lambda r: httpx.Response(200, json=payload)).fetch_region_data(START, END)


def test_non_json_and_short_pagination():
    with pytest.raises(EIAError):
        client(lambda r: httpx.Response(200, text="<html>")).fetch_region_data(START, END)
    with pytest.raises(EIAError, match="Pagination"):
        client(lambda r: httpx.Response(200, json=body([], 5))).fetch_region_data(START, END)


@pytest.mark.parametrize("start,end", [(END, START), (datetime(2024, 7, 1), END)])
def test_rejects_invalid_range(start, end):
    with pytest.raises(ValueError):
        client(lambda r: httpx.Response(500)).fetch_region_data(start, end)


def test_parse_valid_missing_and_negative_values():
    records, rejected = parse_rows([row(), row(1, None), row(2, "-50", type="TI")])
    assert not rejected
    assert [r.value for r in records] == [100.0, None, -50.0]
    assert records[0].period_utc == START


@pytest.mark.parametrize("bad", [
    row(value="abc"), row(value="NaN"), row(period="2024-07-01"),
    row(**{"value-units": "kilowatts"}), {"respondent": "PJM"},
])
def test_invalid_rows_are_reported(bad):
    records, rejected = parse_rows([bad, row()])
    assert len(records) == 1
    assert rejected[0][0] == bad and rejected[0][1]


def test_saved_raw_has_metadata_and_no_key(tmp_path):
    result = client(lambda r: httpx.Response(200, json=body([row()], 1))).fetch_region_data(START, END)
    path = save_raw(result, tmp_path)
    text = path.read_text()
    assert KEY not in text
    assert json.loads(text)["row_count"] == 1

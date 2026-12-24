from datetime import UTC, date, datetime, timedelta

import pytest

from aipulse import history_rollup, notify, publish
from aipulse.errors import SourceFetchError
from aipulse.fetchers import vercel_gateway
from aipulse.pipeline import run_gateway_rollup

D1, D2 = date(2026, 12, 1), date(2026, 12, 2)
YESTERDAY = datetime.now(UTC).date() - timedelta(days=1)


def raw(day, name, share, metrics=vercel_gateway.METRICS):
    return [{"date": day, "name": name, "metric": m, "share_percent": share} for m in metrics]


def row(day, name, tokens=1.0):
    return {"date": day, "name": name, "tokens": tokens, "spend": None, "requests": None}


class Response:
    status_code = 200

    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    latest = tmp_path / "data" / "latest"
    monkeypatch.setattr(publish, "LATEST_DIR", latest)
    monkeypatch.setattr(publish, "MANIFEST_PATH", tmp_path / "data" / "manifest.json")
    monkeypatch.setattr(history_rollup, "LATEST_DIR", latest)
    monkeypatch.setattr(notify, "notify", lambda *a, **k: None)
    monkeypatch.setattr(vercel_gateway.time, "sleep", lambda s: None)


@pytest.fixture
def api(monkeypatch):
    calls = []

    def get(url, params, timeout):
        calls.append((params["dataset"], params["from"], params["to"]))
        rows = raw(params["from"], "A", 60) + raw(params["from"], "Other", 40)
        return Response({"license": "CC-BY-4.0", "rows": rows})

    monkeypatch.setattr(vercel_gateway.requests, "get", get)
    return calls


def test_models_are_requested_one_day_at_a_time(api):
    rows = vercel_gateway.fetch_models(D1, D2)
    assert api == [("models", "2026-12-01", "2026-12-01"), ("models", "2026-12-02", "2026-12-02")]
    assert rows[0] == {"date": "2026-12-01", "name": "A", "tokens": 0.6, "spend": 0.6, "requests": 0.6}


def test_labs_use_a_range(api):
    vercel_gateway.fetch_labs(D1, D2)
    assert api == [("labs", "2026-12-01", "2026-12-02")]


def test_unlisted_metric_is_null_not_zero():
    data = raw("2026-12-01", "A", 100, ["tokens", "requests"]) + raw("2026-12-01", "B", 100, ["spend"])
    [a, b] = vercel_gateway._pivot(data, D1, D1)
    assert (a["spend"], b["tokens"]) == (None, None)


def test_incomplete_day_is_rejected():
    with pytest.raises(SourceFetchError, match="add up to 60.00%"):
        vercel_gateway._pivot(raw("2026-12-01", "A", 60), D1, D1)


def test_licence_change_stops_the_import(monkeypatch):
    payload = {"license": "proprietary", "rows": []}
    monkeypatch.setattr(vercel_gateway.requests, "get", lambda *a, **k: Response(payload))
    with pytest.raises(SourceFetchError, match="licence"):
        vercel_gateway.fetch_labs(D1, D1)


def test_merge_replaces_whole_days():
    old = [row("2026-12-01", "Kept"), row("2026-12-02", "Dropped")]
    merged = history_rollup.merge_gateway_rows(old, [row("2026-12-02", "New")])
    assert [r["name"] for r in merged] == ["Kept", "New"]


def test_rollup_covers_the_gap_and_never_today():
    seen = []

    def fetch(start, end):
        seen.append((start, end))
        return [row(end.isoformat(), "zai")]

    old = YESTERDAY - timedelta(days=30)
    history_rollup.save_rollup("gateway_labs", [row(old.isoformat(), "zai")])
    assert run_gateway_rollup("gateway_labs", fetch, "2026-12-03")["status"] == "ok"
    assert run_gateway_rollup("gateway_labs", fetch, "2026-12-03")["status"] == "ok"
    assert seen == [(old + timedelta(days=1), YESTERDAY), (YESTERDAY - timedelta(days=6), YESTERDAY)]


def test_failed_fetch_keeps_existing_history():
    history_rollup.save_rollup("gateway_labs", [row("2026-12-01", "zai")])

    def fetch(start, end):
        raise SourceFetchError("boom")

    assert run_gateway_rollup("gateway_labs", fetch, "2026-12-03")["status"] == "degraded"
    assert len(history_rollup.load_rollup("gateway_labs")["rows"]) == 1

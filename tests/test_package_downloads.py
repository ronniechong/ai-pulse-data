from datetime import date

import pytest

from aipulse import history_rollup, notify, publish
from aipulse.errors import SourceFetchError
from aipulse.fetchers import package_downloads
from aipulse.pipeline import run_package_downloads_rollup


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    monkeypatch.setattr(publish, "DATA_DIR", data_dir)
    monkeypatch.setattr(publish, "LATEST_DIR", data_dir / "latest")
    monkeypatch.setattr(publish, "MANIFEST_PATH", data_dir / "manifest.json")
    monkeypatch.setattr(history_rollup, "LATEST_DIR", data_dir / "latest")
    monkeypatch.setattr(notify, "notify", lambda *a, **k: None)
    monkeypatch.setattr(package_downloads.time, "sleep", lambda s: None)


def _npm(start, end):
    return [{"date": "2026-12-01", "ecosystem": "npm", "package": "ai", "downloads": 5}]


def _pypi(start, end):
    return [{"date": "2026-12-01", "ecosystem": "pypi", "package": "mcp", "downloads": 7}]


def _fail(start, end):
    raise SourceFetchError("boom")


def test_merge_newer_fetch_wins_and_keys_by_ecosystem():
    old = [{"date": "2026-12-01", "ecosystem": "npm", "package": "openai", "downloads": 1, "source": "pipeline"}]
    new = [
        {"date": "2026-12-01", "ecosystem": "npm", "package": "openai", "downloads": 2},
        {"date": "2026-12-01", "ecosystem": "pypi", "package": "openai", "downloads": 3},
    ]
    merged = history_rollup.merge_package_download_rows(old, new, source="pipeline")
    assert [(r["ecosystem"], r["downloads"]) for r in merged] == [("npm", 2), ("pypi", 3)]


def test_rollup_ok_writes_rows_and_package_metadata(monkeypatch):
    monkeypatch.setattr(package_downloads, "fetch_npm", _npm)
    monkeypatch.setattr(package_downloads, "fetch_pypi", _pypi)
    status = run_package_downloads_rollup("2026-12-02")
    assert status["status"] == "ok"
    rollup = history_rollup.load_rollup("package_downloads")
    assert len(rollup["rows"]) == 2
    assert {"ecosystem": "pypi", "package": "mcp", "label": "MCP", "category": "protocol"} in rollup["packages"]


def test_one_ecosystem_failing_keeps_the_other(monkeypatch):
    monkeypatch.setattr(package_downloads, "fetch_npm", _fail)
    monkeypatch.setattr(package_downloads, "fetch_pypi", _pypi)
    status = run_package_downloads_rollup("2026-12-02")
    assert status["status"] == "degraded"
    assert "npm" in status["error"]
    assert [r["ecosystem"] for r in history_rollup.load_rollup("package_downloads")["rows"]] == ["pypi"]


def test_seeds_from_floor_when_empty_then_uses_window(monkeypatch):
    starts = []
    monkeypatch.setattr(package_downloads, "fetch_npm", lambda s, e: starts.append(s) or _npm(s, e))
    monkeypatch.setattr(package_downloads, "fetch_pypi", _pypi)
    run_package_downloads_rollup("2026-12-02")
    run_package_downloads_rollup("2026-12-03")
    assert starts[0] == date(2025, 1, 1)
    assert starts[1] > date(2025, 1, 1)


def test_fetch_npm_chunks_long_ranges_and_encodes_scope(monkeypatch):
    urls = []

    def fake_get(url, **kw):
        urls.append(url)
        return {"downloads": [{"day": "2025-01-01", "downloads": 1}]}

    monkeypatch.setattr(package_downloads, "_get_json", fake_get)
    monkeypatch.setattr(package_downloads, "PACKAGE_DOWNLOADS", {("npm", "@anthropic-ai/sdk"): ("A", "provider-sdk")})
    package_downloads.fetch_npm(date(2025, 1, 1), date(2026, 12, 1))
    assert len(urls) == 2
    assert urls[0].endswith("/@anthropic-ai%2Fsdk")


def test_fetch_npm_rejects_error_payload(monkeypatch):
    monkeypatch.setattr(package_downloads, "_get_json", lambda url, **kw: {"error": "not found"})
    with pytest.raises(SourceFetchError):
        package_downloads.fetch_npm(date(2026, 12, 1), date(2026, 12, 1))


def test_fetch_pypi_filters_mirrors_and_window(monkeypatch):
    monkeypatch.setattr(package_downloads.time, "sleep", lambda s: None)
    monkeypatch.setattr(package_downloads, "PACKAGE_DOWNLOADS", {("pypi", "mcp"): ("MCP", "protocol")})
    monkeypatch.setattr(package_downloads, "_get_json", lambda url, **kw: {"data": [
        {"category": "with_mirrors", "date": "2026-12-01", "downloads": 9},
        {"category": "without_mirrors", "date": "2026-12-01", "downloads": 4},
        {"category": "without_mirrors", "date": "2026-11-01", "downloads": 4},
    ]})
    rows = package_downloads.fetch_pypi(date(2026, 11, 15), date(2026, 12, 1))
    assert rows == [{"date": "2026-12-01", "ecosystem": "pypi", "package": "mcp", "downloads": 4}]


def test_fetch_npm_drops_trailing_unpublished_zero_days(monkeypatch):
    monkeypatch.setattr(package_downloads, "PACKAGE_DOWNLOADS", {("npm", "ai"): ("AI", "framework")})
    monkeypatch.setattr(package_downloads, "_get_json", lambda url, **kw: {"downloads": [
        {"day": "2026-12-01", "downloads": 0},
        {"day": "2026-12-02", "downloads": 3},
        {"day": "2026-12-03", "downloads": 0},
    ]})
    rows = package_downloads.fetch_npm(date(2026, 12, 1), date(2026, 12, 3))
    assert [r["date"] for r in rows] == ["2026-12-01", "2026-12-02"]


def test_get_json_retries_on_429(monkeypatch):
    class R:
        def __init__(self, code):
            self.status_code = code

        def raise_for_status(self):
            pass

        def json(self):
            return {"ok": True}

    calls = iter([R(429), R(200)])
    monkeypatch.setattr(package_downloads.requests, "get", lambda *a, **k: next(calls))
    assert package_downloads._get_json("http://x") == {"ok": True}

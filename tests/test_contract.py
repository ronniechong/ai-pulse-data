import json

import pytest

from aipulse import publish
from aipulse.contract import _cell, _weighted_price, compute_contract, download_points, pack, ranking_points
from aipulse.listing_history import update_listing_history, values_on
from aipulse.metrics import METRICS, SOURCES, compute_registry
from aipulse.pipeline import run_contract, run_listing_history

NOW = "2026-01-02T00:00:00+00:00"


def listing(id_, price=1.0, score=None, slug=None):
    return {
        "id": id_, "canonical_slug": slug or id_, "name": f"Lab: {id_}", "free": id_.endswith(":free"),
        "is_open_weight": True, "created": "2025-12-01", "context_length": 1000,
        "price_prompt_per_m": price, "price_completion_per_m": price,
        "benchmarks": {"intelligence_index": score} if score else None,
    }


def ranked(day, model, share, rank=1):
    return {"date": day, "model": model, "rank": rank, "token_share": share}


def identity(model, pid, is_open):
    return {"model": model, "provider_id": pid, "is_open_weight": is_open, "open_weight_basis": "catalog"}


def snapshot(*models):
    return {"models": list(models)}


def test_pack_keeps_gaps_as_null_and_offsets():
    packed = pack({"a": {"2026-01-01": 1, "2026-01-03": 3}, "b": {"2026-01-02": 0}, "empty": {"2026-01-01": None}})
    assert (packed["start"], packed["end"]) == ("2026-01-01", "2026-01-03")
    assert packed["series"] == {"a": {"from": 0, "values": [1, None, 3]}, "b": {"from": 1, "values": [0]}}


def test_cell_compares_exact_days_and_never_fills_gaps():
    days = {f"2026-01-{d:02d}": d for d in range(1, 11) if d != 3}
    cell = _cell(pack({"a": days, "stopped": {"2026-01-01": 5}}), "a")
    assert (cell["value"], cell["as_of"], cell["prev_1d"], cell["prev_7d"]) == (10, "2026-01-10", 9, None)
    assert cell["avg_7d"] == 7
    assert cell["avg_7d_prev"] is None
    assert _cell(pack({"a": days, "stopped": {"2026-01-01": 5}}), "stopped") is None


def test_ranking_points_classify_and_merge_providers():
    day = "2026-01-01"
    rows = [ranked(day, "meta/a", 0.4), ranked(day, "meta-llama/b", 0.2, 2), ranked(day, "x/c", 0.3, 3),
            ranked(day, "other", 0.1, 4)]
    who = {
        "meta/a": identity("meta/a", "meta", True),
        "meta-llama/b": identity("meta-llama/b", "meta", False),
        "x/c": identity("x/c", "x", None),
    }
    points = ranking_points(rows, [], who)
    assert points["provider.token_share"] == {"meta": {day: 0.6}, "x": {day: 0.3}}
    got = {k: points[f"market.{k}"]["all"][day] for k in
           ("open_weight_share", "closed_share", "unclassified_share", "unranked_share", "concentration")}
    assert got == {"open_weight_share": 0.4, "closed_share": 0.2, "unclassified_share": 0.3,
                   "unranked_share": 0.1, "concentration": 0.45}
    assert "other" not in points["model.token_share"]


def test_two_sdks_count_only_when_both_reported():
    def row(day, package, n):
        return {"date": day, "ecosystem": "pypi", "package": package, "downloads": n}

    rows = [
        row("2026-01-01", "google-generativeai", 5),  # before the newer SDK existed
        row("2026-01-02", "google-generativeai", 5), row("2026-01-02", "google-genai", 7),
        row("2026-01-03", "google-genai", 7),  # the older one is late
        row("2026-01-02", "ollama", 99),
    ]
    assert download_points(rows)["provider.pypi_downloads"] == {"google": {"2026-01-01": 5, "2026-01-02": 12}}


def test_weighted_price_needs_coverage():
    assert _weighted_price([(0.6, 1.0), (0.3, 4.0), (0.1, None)]) == 2.0
    assert _weighted_price([(0.5, 1.0), (0.5, None)]) is None
    assert _weighted_price([]) is None


def test_listing_history_stores_changes_only():
    history = update_listing_history(None, [
        ("2026-01-01", snapshot(listing("a/x", 1.0), listing("a/y", 2.0))),
        ("2026-01-02", snapshot(listing("a/x", 1.0), listing("a/y", 2.0))),
        ("2026-01-03", snapshot(listing("a/x", 0.5, score=40))),
    ])
    assert history["series"]["a/x"] == [["2026-01-01", 1.0, 1.0, None, None, None],
                                        ["2026-01-03", 0.5, 0.5, 40, None, None]]
    assert history["series"]["a/y"][-1] == ["2026-01-03", None, None, None, None, None]
    assert values_on(history, "a/x", "2026-01-02")["price_input"] == 1.0
    assert values_on(history, "a/x", "2025-12-31") is None
    assert values_on(history, "a/y", "2026-01-03") is None


def test_listing_history_rerun_replaces_the_day():
    first = update_listing_history(None, [("2026-01-01", snapshot(listing("a/x", 1.0))),
                                          ("2026-01-02", snapshot(listing("a/x", 9.0), listing("a/new")))])
    again = update_listing_history(first, [("2026-01-02", snapshot(listing("a/x", 2.0)))])
    assert again["series"] == {"a/x": [["2026-01-01", 1.0, 1.0, None, None, None],
                                       ["2026-01-02", 2.0, 2.0, None, None, None]]}
    assert (again["start"], again["end"]) == ("2026-01-01", "2026-01-02")


def test_listing_history_uses_the_standard_listing():
    models = [listing("a/x:batch", 0.5, slug="a/x-1"), listing("a/x", 1.0, slug="a/x-1"),
              listing("~a/latest", 3.0, slug="a/alias")]
    history = update_listing_history(None, [("2026-01-01", snapshot(*models))])
    assert {k: v[0][1] for k, v in history["series"].items()} == {"a/x-1": 1.0}


def contract(**overrides):
    catalog = [listing("a/x", 2.0, score=50)]
    inputs = {
        "rankings": [ranked("2026-01-01", "a/x", 0.8), ranked("2026-01-01", "a/x:free", 0.2, 2)],
        "totals": [{"date": "2026-01-01", "total_tokens": 100}],
        "model_identity": {"models": [identity("a/x", "a", True), identity("a/x:free", "a", True)]},
        "providers": {"providers": [{"id": "a", "name": "A"}, {"id": "idle", "name": "Idle"}]},
        "catalog": catalog,
        "listings": update_listing_history(None, [("2026-01-01", snapshot(*catalog))]),
        "gateway_labs": [], "gateway_models": [], "downloads": [], "region_trend": None, "poll": None,
        "adoption": None, "usage": None, "sdk_geo": None, "generated_at": NOW,
    }
    return compute_contract(**(inputs | overrides))


def test_contract_works_with_only_core_inputs():
    series, current = contract()
    assert "provider.gateway_token_share" not in series
    [provider] = current["providers"]
    values = {k: v["value"] for k, v in provider["metrics"].items()}
    assert values == {"token_share": 1.0, "ranked_models": 2, "avg_list_price": 1.6, "best_intelligence": 50,
                      "open_weight_share": 1.0}
    assert [(m["id"], m["price_blended"]) for m in current["models"]] == [("a/x", 2.0), ("a/x:free", 0)]
    assert current["market"]["avg_list_price"]["value"] == 1.6


def test_contract_poll_and_countries():
    def wave(month, share):
        answers = {"services": [{"provider_id": "a", "share": share}]}
        return {"wave": month, "personal": answers, "work": {"services": []}}

    sdk_geo = {"generated_at": NOW, "packages": {
        "openai": {"countries": [{"country_code": "AU", "downloads": 5}, {"country_code": "EU", "downloads": 9}]},
        "ollama": {"countries": [{"country_code": "AU", "downloads": 100}]},
    }}
    _, current = contract(poll={"waves": [wave("2025-11", 0.1), wave("2025-12", 0.2)]}, sdk_geo=sdk_geo)
    assert current["providers"][0]["metrics"]["poll_personal"] == {
        "value": 0.2, "as_of": "2025-12", "prev_wave": 0.1}
    assert current["countries"] == [
        {"id": "AUS", "region": None, "metrics": {"pypi_downloads_30d": {"value": 5, "as_of": "2026-01-02"}}}]


def test_registry_is_consistent():
    ids = [m["id"] for m in METRICS]
    assert len(set(ids)) == len(ids)
    assert {m["source"] for m in METRICS} <= set(SOURCES)
    paths = {m["id"]: m["path"] for m in compute_registry(NOW)["metrics"]}
    assert paths["provider.token_share"] == "data/series/provider.token_share.json"
    assert paths["model.price_input"] == "data/series/model.listing.json"


def test_every_published_metric_is_registered():
    series, current = contract()
    registered = {m["id"] for m in METRICS}
    assert set(series) <= registered
    assert {f"provider.{k}" for p in current["providers"] for k in p["metrics"]} <= registered


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setattr(publish, "DATA_DIR", data)
    monkeypatch.setattr(publish, "LATEST_DIR", data / "latest")
    monkeypatch.setattr(publish, "MANIFEST_PATH", data / "manifest.json")
    return data


def test_series_file_round_trips(isolated):
    payload = {"start": "2026-01-01", "end": "2026-01-01", "series": {"b": {"from": 0, "values": [1]}, "a": {}}}
    publish.write_series("x", payload)
    assert publish.load_series("x") == payload
    assert publish.load_series("missing") is None


def test_listing_history_seeds_and_catches_up(isolated):
    for day, price in (("2026-01-01", 1.0), ("2026-01-03", 2.0)):
        (isolated / day).mkdir(parents=True)
        (isolated / day / "models.json").write_text(json.dumps(snapshot(listing("a/x", price))))
        assert run_listing_history(day)["status"] == "ok"
    assert [r[:2] for r in publish.load_series("model.listing")["series"]["a/x"]] == [
        ["2026-01-01", 1.0], ["2026-01-03", 2.0]]


def test_contract_failure_degrades_without_writing(isolated):
    assert run_contract("2026-01-01")["status"] == "degraded"
    assert not (isolated / "series").exists()

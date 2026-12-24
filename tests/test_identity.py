import pytest

from aipulse import history_rollup, pipeline, publish
from aipulse.config import PACKAGE_DOWNLOADS, PACKAGE_PROVIDERS, VERCEL_LAB_ALIASES
from aipulse.facts import compute_facts
from aipulse.identity import (
    build_catalog_index,
    compute_model_identity,
    compute_providers,
    describe_gateway_models,
    lookup_model,
)
from aipulse.providers import GATEWAY_ONLY_PROVIDERS, PREFIX_ALIASES, PROVIDER_MAP, provider_id, resolve_provider

NOW = "2026-01-01T00:00:00+00:00"


def listing(id_, slug=None, is_open=False, free=False):
    return {"id": id_, "canonical_slug": slug or id_, "is_open_weight": is_open, "free": free}


def identify(slugs, catalog, previous=None):
    return {m["model"]: m for m in compute_model_identity(slugs, catalog, previous, NOW)["models"]}


def test_registry_is_consistent():
    assert len(set(PROVIDER_MAP.values())) == len(PROVIDER_MAP)
    assert not any("/" in name for name in PROVIDER_MAP.values())
    assert set(PREFIX_ALIASES.values()) <= set(PROVIDER_MAP)
    assert not set(PREFIX_ALIASES) & set(PROVIDER_MAP)
    assert not set(GATEWAY_ONLY_PROVIDERS) & (set(PROVIDER_MAP) | set(PREFIX_ALIASES))
    assert set(VERCEL_LAB_ALIASES.values()) <= set(PROVIDER_MAP)
    assert set(PACKAGE_PROVIDERS.values()) <= set(PROVIDER_MAP)
    assert set(PACKAGE_PROVIDERS) <= set(PACKAGE_DOWNLOADS)


def test_renamed_prefix_resolves_to_one_provider():
    assert provider_id("meta-llama/llama-3") == provider_id("meta/muse") == "meta"
    assert resolve_provider("meta-llama/llama-3") == resolve_provider("meta/muse") == "Meta"
    assert provider_id("~anthropic/claude-haiku-latest") == "anthropic"
    assert resolve_provider("other") == "other"
    assert resolve_provider("brand-new/model") == "brand-new"


def test_provider_share_delta_spans_a_rename():
    def day(model):
        return {"models": [{"rank": 1, "model": model, "token_share": 0.4}]}

    facts = compute_facts([("2026-01-01", day("meta-llama/a")), ("2026-01-02", day("meta/b"))])
    [share] = facts["rankings"]["provider_share"]
    assert share["provider"] == "Meta"
    assert share["delta_1d"] == 0


def test_standard_listing_wins_over_variants():
    catalog = [
        listing("a/x:free", "a/x-20260101", free=True),
        listing("a/x:batch", "a/x-20260101"),
        listing("a/x", "a/x-20260101"),
    ]
    index = build_catalog_index(catalog)
    assert lookup_model(index, "a/x-20260101")["id"] == "a/x"
    assert lookup_model(index, "a/x-20260101:free")["id"] == "a/x"
    assert lookup_model(index, "a/gone") is None


def test_open_weight_uses_catalog_then_family_then_provider():
    catalog = [
        listing("google/gemini-3"),
        listing("google/gemma-4", is_open=True),
        listing("meta/muse-1", is_open=True),
    ]
    got = identify(
        ["google/gemma-4", "google/gemini-1", "google/palm-2", "meta-llama/llama-3", "other"], catalog
    )
    assert "other" not in got
    result = {k: (v["is_open_weight"], v["open_weight_basis"]) for k, v in got.items()}
    assert result == {
        "google/gemma-4": (True, "catalog"),
        "google/gemini-1": (False, "rule"),
        "google/palm-2": (None, None),
        "meta-llama/llama-3": (True, "rule"),
    }


def test_known_class_survives_delisting():
    first = compute_model_identity(["a/x-1"], [listing("a/x-1", is_open=True)], None, NOW)
    # Listing gone, and the only remaining model would now imply "closed".
    got = identify(["a/x-1"], [listing("a/x-2")], first)["a/x-1"]
    assert (got["is_open_weight"], got["open_weight_basis"], got["catalog_id"]) == (True, "catalog", None)


def test_rule_class_is_kept_when_rule_disappears():
    first = compute_model_identity(["a/x-1"], [listing("a/x-2", is_open=True)], None, NOW)
    got = identify(["a/x-1"], [listing("b/y")], first)["a/x-1"]
    assert (got["is_open_weight"], got["open_weight_basis"]) == (True, "rule")


def test_providers_crosswalk():
    data = compute_providers(["brand-new/m", "other"], [listing("openai/gpt")], NOW)
    providers = {p["id"]: p for p in data["providers"]}
    assert providers["meta"]["openrouter_prefixes"] == ["meta", "meta-llama"]
    assert {"ecosystem": "npm", "package": "@anthropic-ai/sdk"} in providers["anthropic"]["packages"]
    assert providers["brand-new"]["mapped"] is False
    assert "other" not in providers


def test_providers_crosswalk_includes_gateway_labs():
    data = compute_providers([], [], NOW, ["alibaba", "callstack", "brand-new-lab"])
    providers = {p["id"]: p for p in data["providers"]}
    assert providers["qwen"]["vercel_labs"] == ["alibaba"]
    assert (providers["callstack"]["name"], providers["callstack"]["openrouter_prefixes"]) == ("Callstack", [])
    assert providers["callstack"]["mapped"] is True
    assert providers["brand-new-lab"]["mapped"] is False


def test_gateway_models_match_catalog_then_name_rule():
    catalog = [
        listing("openai/gpt-6:batch") | {"name": "OpenAI: GPT-6"},
        listing("openai/gpt-6") | {"name": "OpenAI: GPT-6"},
    ]
    got = {m["name"]: m for m in describe_gateway_models(["GPT 6", "Claude Old 1", "Mystery", "Other"], catalog)}
    assert got["GPT 6"] == {"name": "GPT 6", "provider_id": "openai", "catalog_id": "openai/gpt-6"}
    assert (got["Claude Old 1"]["provider_id"], got["Claude Old 1"]["catalog_id"]) == ("anthropic", None)
    assert got["Mystery"]["provider_id"] is None
    assert "Other" not in got


@pytest.fixture
def written(monkeypatch):
    out = {}
    monkeypatch.setattr(publish, "write_latest", lambda key, data: out.update({key: data}))
    monkeypatch.setattr(publish, "load_manifest", lambda: {"sources": {"providers": {"last_success": "2025-12-31"}}})
    rollups = {"rankings": [{"model": "a/x"}], "gateway_labs": [{"name": "zai"}]}
    monkeypatch.setattr(history_rollup, "load_rollup", lambda key: {"rows": rollups[key]})
    return out


def test_run_identity_publishes_both(monkeypatch, written):
    monkeypatch.setattr(
        publish, "load_previous", lambda key: {"models": [listing("a/x")]} if key == "models" else None
    )
    statuses = pipeline.run_identity("2026-01-01")
    assert {k: v["status"] for k, v in statuses.items()} == {"providers": "ok", "model_identity": "ok"}
    assert set(written) == {"providers", "model_identity"}
    providers = {p["id"]: p for p in written["providers"]["providers"]}
    assert providers["z-ai"]["vercel_labs"] == ["zai"]


def test_run_identity_degrades_without_catalog(monkeypatch, written):
    monkeypatch.setattr(publish, "load_previous", lambda key: None)
    statuses = pipeline.run_identity("2026-01-01")
    assert statuses["providers"]["status"] == "degraded"
    assert statuses["providers"]["last_success"] == "2025-12-31"
    assert written == {}

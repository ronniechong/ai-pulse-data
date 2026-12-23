from aipulse import quality
from aipulse.schemas import OpenRouterModelRow
from aipulse.transform import _per_million, transform_models


def _row(**kw):
    base = {
        "id": "anthropic/claude-x",
        "canonical_slug": "anthropic/claude-x-20261201",
        "name": "Anthropic: Claude X",
        "created": 1764547200,
        "context_length": 200000,
        "is_open_weight": False,
        "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["text"]},
        "pricing": {"prompt": "0.000003", "completion": "0.000015"},
        "supported_parameters": ["tools", "reasoning"],
        "benchmarks": {"artificial_analysis": {"intelligence_index": 60, "coding_index": 55, "legal_index": 1}},
    }
    base.update(kw)
    return OpenRouterModelRow.model_validate(base)


def test_per_million_converts_and_nulls_router_prices():
    assert _per_million("0.000003") == 3.0
    assert _per_million("-1") is None
    assert _per_million(None) is None
    assert _per_million("n/a") is None


def test_transform_models_normalizes_fields():
    m = transform_models([_row()])["models"][0]
    assert m["provider"] == "anthropic"
    assert m["created"] == "2025-12-01"
    assert (m["price_prompt_per_m"], m["price_completion_per_m"]) == (3.0, 15.0)
    assert m["reasoning"] and m["tools"] and not m["free"]
    assert m["benchmarks"] == {"intelligence_index": 60, "coding_index": 55, "agentic_index": None}


def test_transform_models_without_benchmarks_and_router_prefix():
    m = transform_models([_row(id="~openrouter/auto", pricing={"prompt": "-1"}, benchmarks=None)])["models"][0]
    assert m["provider"] == "openrouter"
    assert m["benchmarks"] is None
    assert m["price_prompt_per_m"] is None


def test_quality_models_bounds_and_drop():
    normalized = transform_models([_row(id=f"p/m{i}") for i in range(300)])
    assert quality.evaluate("models", normalized, None) == []
    shrunk = transform_models([_row(id=f"p/m{i}") for i in range(10)])
    assert quality.evaluate("models", shrunk, normalized)


def test_transform_models_all_null_benchmarks_become_none():
    m = transform_models([_row(benchmarks={"artificial_analysis": {"legal_index": 3}})])["models"][0]
    assert m["benchmarks"] is None

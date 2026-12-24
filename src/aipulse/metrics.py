"""Registry of every metric a client can plot, published as metrics.json.

Clients read labels, units, sources and caveats from here instead of keeping
their own copies. An id is "<entity>.<name>". `kind` says how to load it:

- series:  daily values in data/series/<id>.json
- changes: a field of data/series/model.listing.json (see listing_history.py)
- current: only a present value, in current.json

A missing value is always null and means "not reported" (for ranked models,
"outside the top 50"). It never means zero.
"""

SOURCES = {
    "openrouter": {
        "name": "OpenRouter",
        "url": "https://openrouter.ai/rankings",
        "credit": "Source: OpenRouter (openrouter.ai/rankings)",
    },
    "openrouter_models": {
        "name": "OpenRouter model catalog",
        "url": "https://openrouter.ai/models",
        "credit": "Source: OpenRouter (openrouter.ai/models)",
    },
    "artificial_analysis": {
        "name": "Artificial Analysis via OpenRouter",
        "url": "https://artificialanalysis.ai",
        "credit": "Benchmarks: Artificial Analysis, via OpenRouter",
    },
    "vercel": {
        "name": "Vercel AI Gateway",
        "url": "https://vercel.com/ai-gateway/leaderboards",
        "credit": "Vercel AI Gateway Leaderboard Data, CC BY 4.0",
    },
    "epoch": {
        "name": "Epoch AI and Ipsos",
        "url": "https://epoch.ai/data/polling",
        "credit": "Epoch AI, 'Polling on AI usage', in collaboration with Ipsos, CC BY",
    },
    "npm": {"name": "npm", "url": "https://www.npmjs.com", "credit": "npm download counts"},
    "pypistats": {"name": "PyPI Stats", "url": "https://pypistats.org", "credit": "PyPI Stats (pypistats.org)"},
    "clickpy": {
        "name": "ClickPy",
        "url": "https://clickpy.clickhouse.com",
        "credit": "ClickPy / PyPI downloads (clickpy.clickhouse.com)",
    },
    "economic_index": {
        "name": "Anthropic Economic Index",
        "url": "https://huggingface.co/datasets/Anthropic/EconomicIndex",
        "credit": "Anthropic Economic Index, CC BY",
    },
}

_OPENROUTER = "OpenRouter traffic only, and only its daily top 50 models."
_VERCEL = "Developers using Vercel AI Gateway only. Text models."
_TOP10 = "Only each day's top 10 models are listed; a gap means outside the top 10."
_DOWNLOADS = "Counts include automated installs, and only four providers have a tracked SDK."
_POLL = "US only. Several answers allowed. DeepSeek was not an answer option."
_CLAUDE = "Claude use only, not AI use in general."
_PRICE = "List price in USD per 1M tokens. Tracked since 2026-12-23."
_AVG_PRICE = (
    "List price in USD per 1M tokens (3:1 input to output), weighted by OpenRouter tokens. Not what was "
    "actually paid. Empty when under 80% of ranked tokens can be priced."
)


def _m(id_: str, label: str, unit: str, source: str, caveat: str, kind: str = "series", **extra) -> dict:
    return {
        "id": id_,
        "entity": id_.split(".", 1)[0],
        "label": label,
        "unit": unit,
        "kind": kind,
        "source": source,
        "caveat": caveat,
        **extra,
    }


# Units: share (0-1), count, tokens, usd_per_m, rank (1 is best), index.
METRICS = [
    _m("market.total_tokens", "Tokens per day", "tokens", "openrouter", "OpenRouter traffic only."),
    _m("market.open_weight_share", "Open-weight share", "share", "openrouter",
       "Share of all OpenRouter tokens. Models outside the top 50 are not classified."),
    _m("market.closed_share", "Closed share", "share", "openrouter",
       "Share of all OpenRouter tokens. Models outside the top 50 are not classified."),
    _m("market.unclassified_share", "Unclassified share", "share", "openrouter",
       "Ranked models whose open or closed status is unknown."),
    _m("market.unranked_share", "Outside the top 50", "share", "openrouter", "OpenRouter's combined 'other' row."),
    _m("market.concentration", "Concentration (HHI)", "index", "openrouter",
       "Sum of squared provider shares, 0 to 1. Higher means fewer providers dominate."),
    _m("market.avg_list_price", "Average list price", "usd_per_m", "openrouter_models", _AVG_PRICE),
    _m("provider.token_share", "Token share", "share", "openrouter", _OPENROUTER),
    _m("provider.gateway_token_share", "Token share (Vercel)", "share", "vercel", _VERCEL),
    _m("provider.gateway_spend_share", "Spend share (Vercel)", "share", "vercel",
       f"{_VERCEL} Estimated by Vercel from list prices."),
    _m("provider.gateway_request_share", "Request share (Vercel)", "share", "vercel", _VERCEL),
    _m("provider.npm_downloads", "npm SDK downloads", "count", "npm", _DOWNLOADS),
    _m("provider.pypi_downloads", "PyPI SDK downloads", "count", "pypistats", _DOWNLOADS),
    _m("provider.poll_personal", "US adults, personal use", "share", "epoch",
       f"Used in the past 7 days. {_POLL}", kind="current"),
    _m("provider.poll_work", "US workers, at work", "share", "epoch",
       f"Used in the past 7 days. {_POLL}", kind="current"),
    _m("provider.avg_list_price", "Average list price", "usd_per_m", "openrouter_models", _AVG_PRICE, kind="current"),
    _m("provider.best_intelligence", "Best quality score", "index", "artificial_analysis",
       "Highest intelligence index among the provider's models ranked today.", kind="current"),
    _m("provider.open_weight_share", "Open-weight share of its tokens", "share", "openrouter",
       "Of the provider's ranked tokens with a known open or closed status.", kind="current"),
    _m("provider.ranked_models", "Models in the top 50", "count", "openrouter", _OPENROUTER, kind="current"),
    _m("model.token_share", "Token share", "share", "openrouter", f"{_OPENROUTER} A gap means outside the top 50."),
    _m("model.rank", "Rank", "rank", "openrouter", f"{_OPENROUTER} A gap means outside the top 50."),
    _m("model.price_input", "Input price", "usd_per_m", "openrouter_models", _PRICE, kind="changes", field="price_input"),
    _m("model.price_output", "Output price", "usd_per_m", "openrouter_models", _PRICE,
       kind="changes", field="price_output"),
    _m("model.intelligence", "Quality score", "index", "artificial_analysis",
       "Intelligence index. Many models have none. Tracked since 2026-12-23.", kind="changes", field="intelligence"),
    _m("model.coding", "Coding score", "index", "artificial_analysis",
       "Coding index. Many models have none. Tracked since 2026-12-23.", kind="changes", field="coding"),
    _m("model.agentic", "Agentic score", "index", "artificial_analysis",
       "Agentic index. Many models have none. Tracked since 2026-12-23.", kind="changes", field="agentic"),
    _m("model.context_length", "Context window", "tokens", "openrouter_models", "As listed today.", kind="current"),
    _m("gateway_model.token_share", "Token share (Vercel)", "share", "vercel", f"{_VERCEL} {_TOP10}"),
    _m("gateway_model.spend_share", "Spend share (Vercel)", "share", "vercel",
       f"{_VERCEL} {_TOP10} Estimated by Vercel from list prices."),
    _m("region.pypi_downloads", "PyPI SDK downloads", "count", "clickpy",
       "Four provider SDKs (Google's older one only). Data centres inflate some regions. No Oceania."),
    _m("country.pypi_downloads_30d", "PyPI SDK downloads, 30 days", "count", "clickpy",
       "Four provider SDKs (Google's older one only). Data centres inflate some countries, such as the US and "
       "Singapore.", kind="current"),
    _m("country.claude_usage_share", "Share of Claude use", "share", "economic_index", _CLAUDE, kind="current"),
    _m("country.claude_usage_index", "Claude use per person", "index", "economic_index",
       f"1 means use in line with working-age population. {_CLAUDE}", kind="current"),
    _m("country.claude_work", "Claude use for work", "share", "economic_index", _CLAUDE, kind="current"),
    _m("country.claude_personal", "Claude use, personal", "share", "economic_index", _CLAUDE, kind="current"),
    _m("country.claude_coursework", "Claude use for study", "share", "economic_index", _CLAUDE, kind="current"),
    _m("country.claude_automation", "Tasks fully handed over", "share", "economic_index",
       f"Conversations classed as automation. {_CLAUDE}", kind="current"),
]


def compute_registry(generated_at: str) -> dict:
    metrics = []
    for m in METRICS:
        path = {
            "series": f"data/series/{m['id']}.json",
            "changes": "data/series/model.listing.json",
            "current": "data/latest/current.json",
        }[m["kind"]]
        metrics.append({**m, "path": path})
    return {"generated_at": generated_at, "sources": SOURCES, "metrics": metrics}

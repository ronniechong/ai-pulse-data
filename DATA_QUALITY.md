# Data quality

Every gate below runs per source, per pipeline run. **Any failure — schema or
quality — triggers the same response**: the source is skipped, its
`data/latest/<file>.json` is left exactly as the last successful run wrote it
(git history is the "last good" store, nothing is copied forward), its
`manifest.json` entry flips to `"status": "degraded"` with `last_success`
still pointing at the last date it published, and an ntfy alert fires. Other
sources are unaffected — see `src/aipulse/pipeline.py::run_source`.

There is no silent partial-publish path: a source either passes every gate
below and gets a fresh dated snapshot, or nothing about it changes this run.

## Gates

### 1. Schema validation
Every raw row from every source is parsed through a pydantic model
(`src/aipulse/schemas.py`) before anything else happens. Unexpected types,
missing required fields, or an empty/malformed response fail this
immediately. Catches: upstream API breaking changes, outages that return an
HTML error page instead of JSON, auth failures.

### 2. Row-count bounds
Each source has a plausible absolute row-count range
(`config.QUALITY_ROW_BOUNDS`), e.g. rankings should have ~50 rows (top-50 +
`other`), HF trending exactly the requested limit. Catches: an API silently
truncating or paginating differently than expected, a query returning an
empty-but-valid response.

### 3. Row-count vs previous run
A source's row count must not drop more than 50% versus its own last
published run (`quality.check_row_count_vs_previous`). Catches: partial
upstream outages that still return HTTP 200 with a valid-but-incomplete
payload — the kind of failure schema validation alone can't see.

### 4. Null / sanity checks
Per-row spot checks that required string fields aren't empty and numeric
fields (tokens, downloads) aren't negative (`quality.check_nulls`). Catches:
malformed individual rows that pass schema typing but are semantically
garbage (e.g. an empty model name).

### 5. Top-1 token-share plausibility band
Only applies to `rankings`. The leading model's share of total top-50 token
volume (excluding the `other` row) must fall within
`[TOP1_TOKEN_SHARE_MIN, TOP1_TOKEN_SHARE_MAX]` = `[2%, 60%]`
(`quality.check_top1_token_share`). Catches: aggregation bugs where one row
absorbs (or loses) most of the volume — a real data event would still show
significant token spread across the top 50.

## Provider and model identity — no row-count gate

`providers.json` and `model-identity.json` are derived from the rankings
history and the model catalog, so no fetch gate applies. Both are computed
before either is written; any failure leaves the last good pair in place
(`pipeline.py::run_identity`). A provider prefix missing from
`providers.py::PROVIDER_MAP` is still published, with `"mapped": false`.

`open_weight_basis` records how each model's open/closed class was reached:
`catalog` (stated by its listing), `rule` (every current model in its family,
else its provider, agrees) or `null` (unresolved, never guessed). A class is
kept after its model leaves the catalog.

## Vercel AI Gateway — shares must add up

`gateway-labs-history.json` and `gateway-models-history.json` hold each day's
share of tokens, spend and requests (text models only). Each file degrades on
its own (`pipeline.py::run_gateway_rollup`). A fetch is rejected if any day's
shares for a metric do not add up to 100% (within 0.5 points), or if the
licence in the payload is no longer CC BY 4.0. Today is never stored, because
the API serves it while it is still filling up.

Models are fetched one day at a time: for longer ranges the API picks one set
of models for the whole range, which misstates single days. The file therefore
holds each day's top 10 per metric plus `Other`; `null` means outside that top
10, not zero.

Known upstream inconsistency: on some days up to 2026-01-24, Vercel's model
shares for a provider add up to more than its lab share (by up to 16 points of
spend). Both files store what Vercel published; do not combine or compare them
before 2026-01-25.

## Client files — derived, all or nothing

`current.json`, `metrics.json` and `data/series/` are recomputed from the
rollups on every run (`contract.py`, `metrics.py`). They are computed in full
before the first write, so they always agree; on failure the last good set
stays. `metrics.json` is the list of every metric with its unit, source and
caveat, and says which file to load.

- `null` means "not reported" and is never replaced with zero.
- Changes are not precomputed. `current.json` gives the earlier values, so a
  change in a share is always read as percentage points.
- When a provider has two SDKs, a day is left out until both have reported.
- An average list price is left out when under 80% of the tokens are priced.
- `data/series/model.listing.json` stores price and benchmark changes only. It
  is built from the dated `models.json` snapshots and resumes from the last day
  it holds, so keep any snapshot that it has not read yet.

## Commentary — figures and units

Fixed rules pick and rank the day's stories (`stories.py`) and write out every
figure. The LLM only words them, from a brief without raw fractions
(`commentary.py::build_brief`). Its answer is rejected, retried once with the
reason, then replaced by the rule-written text if it contains:

- a model, percentage, points figure, price or version that is not in the facts
- a change in a share written as a percentage instead of points

A price change becomes a story only once the new price has held for three daily
snapshots. It is skipped if the model was already near that price in the week
before, or if no old price was seen on three of those days. OpenRouter's listed
price often flickers for a day or two, so real changes appear two days late.

The tone compares the day's turnover (share that changed hands) with the 90
days before it, so it keeps its meaning as the market gets busier.

## AI-transparency panel — no row-count gate

`ai-transparency.json` is derived, not fetched (same category as
`geo-regions.json`/`sdk-geo-trend.json`): it queries Langfuse's public API
for the trailing 30 days of `ai-pulse-commentary` traces, reads local
`commentary.json` history + `spend-ledger.json`, and re-runs the local eval
suite (`eval_runner.run_all_fixtures`). No row-count or schema gate applies —
it fails open as a single unit for the Langfuse-dependent piece: a broken/
unreachable Langfuse call raises before anything is computed, so the whole
file is left exactly as the last good run wrote it (see
`pipeline.py::run_ai_transparency`), never a partial rewrite. The eval-suite
and spend-ledger figures have no external dependency to fail open against —
if either raised, that would be a genuine code bug surfacing in the daily
run, not a degraded source.

## Model catalog (`models.json`)

Daily snapshot of OpenRouter's public `/api/v1/models` catalog through the
standard gates: row-count bounds (200–2000), the 50% drop-vs-previous check,
and a null/sanity check (every row has an `id`; no negative price survives
normalization). Prices are converted to USD per 1M tokens; router/meta
models that report `-1` (price depends on the routed model) are stored as
`null`, not as a price. Benchmarks are kept only when at least one of
`MODEL_BENCHMARK_KEYS` is non-null. The dated `data/YYYY-MM-DD/models.json`
copies are the price history.

Joining to `rankings.json`: `canonical_slug` equals the rankings `model`
permaslug. Rankings rows with a `:free` suffix match once it is stripped;
retired models that still rank on trailing traffic may have no catalog
entry at all.

## Package downloads — per-ecosystem fail-open

`package-downloads-history.json` (daily npm + PyPI totals for the
`PACKAGE_DOWNLOADS` set in `config.py`) has no row-count gate. npm and PyPI
are fetched independently: an ecosystem that errors or returns no rows marks
the step degraded, while the other ecosystem's rows are still merged. A
payload missing its expected list (`downloads` / `data`) is rejected as an
error, never stored. npm reports days it hasn't published yet as `0`, so
trailing zero days are dropped and picked up by the next run's 30-day
window. Leading zeros (a package that didn't exist yet) are kept as npm
reports them.

## Attribution requirements

- **OpenRouter** (`rankings.json`, `apps.json`): must be cited as
  `Source: OpenRouter (openrouter.ai/rankings), as of {as_of}` wherever this
  data is displayed or republished (enforced in the dashboard's `/about`
  page).
- **Anthropic Economic Index** (`geo-adoption.json`, `occupations.json`,
  `usage-profile.json`): CC-BY licensed, sourced
  from `huggingface.co/datasets/Anthropic/EconomicIndex`. Attribution string
  stored on the payload itself (`source` field).
- **Hugging Face Hub** (`hf-trending.json`) and **ClickPy/PyPI**
  (`sdk-geo.json`): no formal citation requirement found, but both are noted
  with a `source` field on their payloads for transparency.
- **OpenRouter models** (`models.json`): cite as OpenRouter; the
  `benchmarks` indices originate from Artificial Analysis
  (artificialanalysis.ai) and must be credited to them where shown.
- **npm** (`api.npmjs.org`) and **pypistats.org**
  (`package-downloads-history.json`): no formal citation requirement found.

## Known metric caveats

- Token counts are each provider's own tokenizer — not directly comparable
  across rows within `rankings.json`.
- OpenRouter is one (large) routing platform, not the whole market —
  selection bias toward API-first developers.
- HF `downloads` is a rolling window count, not inference usage; open-weight
  pulls only.
- PyPI SDK install counts (`sdk-geo.json`) can be inflated by CI/CD
  reinstalls — not a clean proxy for active usage.
- Package downloads are installs, not usage, and are inflated by CI/CD the
  same way. npm and PyPI counts aren't comparable (different clients and
  caching). PyPI history only starts ~180 days back (pypistats' limit); npm
  goes back to 2025-01-01.
- `geo-adoption.json` uses ISO 3166-1 **alpha-3** country codes (e.g. `USA`);
  `sdk-geo.json` uses ISO 3166-1 **alpha-2** (e.g. `US`) because that's what
  each upstream source returns natively. Any cross-referencing between the
  two at dashboard time needs a code-set conversion.

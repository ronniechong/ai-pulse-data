import sys
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta

from aipulse import ai_transparency, commentary_archive, history_rollup, notify, publish, quality
from aipulse.commentary import generate_commentary
from aipulse.config import (
    PACKAGE_DOWNLOADS,
    PACKAGE_DOWNLOADS_WINDOW_DAYS,
    RANKINGS_HISTORY_FLOOR,
    ROLLUP_FILENAMES,
    SDK_GEO_HISTORY_WINDOW_DAYS,
    SDK_PACKAGES,
    VERCEL_HISTORY_FLOOR,
    VERCEL_WINDOW_DAYS,
)
from aipulse.contract import compute_contract
from aipulse.errors import SourceFetchError
from aipulse.facts import compute_facts
from aipulse.fetchers import clickpy, huggingface, openrouter, package_downloads, vercel_gateway
from aipulse.geo_regions import compute_geo_regions
from aipulse.identity import (
    build_catalog_index,
    compute_model_identity,
    compute_providers,
    describe_gateway_models,
    lookup_model,
)
from aipulse.listing_history import update_listing_history
from aipulse.metrics import compute_registry
from aipulse.providers import provider_id
from aipulse.sdk_geo_trend import compute_sdk_geo_trend
from aipulse.stories import Context, find_stories
from aipulse.transform import (
    transform_apps,
    transform_hf_trending,
    transform_models,
    transform_rankings,
    transform_sdk_geo,
)

SOURCES: list[tuple[str, Callable, Callable]] = [
    ("rankings", openrouter.fetch_rankings_daily, transform_rankings),
    ("apps", openrouter.fetch_app_rankings_with_tags, transform_apps),
    ("hf_trending", huggingface.fetch_trending_models, transform_hf_trending),
    ("models", openrouter.fetch_models, transform_models),
    ("sdk_geo", clickpy.fetch_country_downloads, transform_sdk_geo),
]


def run_source(source_key: str, fetch_fn: Callable, transform_fn: Callable, today_str: str) -> dict:
    path = f"data/latest/{publish.SOURCE_FILENAMES[source_key]}"
    try:
        raw = fetch_fn()
        normalized = transform_fn(raw)
        previous = publish.load_previous(source_key)
        violations = quality.evaluate(source_key, normalized, previous)
        if violations:
            raise SourceFetchError("; ".join(violations))
        publish.write_source(source_key, normalized, today_str)
        print(f"[{source_key}] published ok")
        return {"status": "ok", "last_success": today_str, "path": path}
    except SourceFetchError as e:
        prior_entry = publish.load_manifest().get("sources", {}).get(source_key, {})
        last_success = prior_entry.get("last_success")
        print(f"[{source_key}] DEGRADED: {e}", file=sys.stderr)
        notify.notify(
            title=f"AI Pulse: {source_key} degraded",
            message=str(e),
            priority="high",
            tags="warning",
        )
        return {"status": "degraded", "last_success": last_success, "path": path, "error": str(e)}


def run_rankings_history_rollup(today_str: str) -> dict:
    """Extends rankings-history.json with a fresh window fetch (the same
    ~30-day trailing window OpenRouter returns by default). Runs independently
    of the single-day rankings.json publish — a failure here degrades only
    this step; facts/commentary degrade gracefully in turn (see
    run_facts_and_commentary), never the whole pipeline.

    Also extends rankings-totals-history.json from the same window_rows — no
    extra fetch, just a different aggregation of data already in hand (see
    history_rollup.merge_daily_totals_rows)."""
    path = f"data/latest/{ROLLUP_FILENAMES['rankings']}"
    try:
        window_rows = openrouter.fetch_rankings_window()
        if not window_rows:
            raise SourceFetchError("OpenRouter rankings-daily window returned no data")
        existing = history_rollup.load_rollup("rankings")["rows"]
        merged = history_rollup.merge_rankings_rows(existing, window_rows, source="pipeline")
        history_rollup.save_rollup("rankings", merged)

        existing_totals = history_rollup.load_rollup("rankings_daily_totals")["rows"]
        merged_totals = history_rollup.merge_daily_totals_rows(existing_totals, window_rows, source="pipeline")
        history_rollup.save_rollup("rankings_daily_totals", merged_totals)

        print("[rankings_history] published ok")
        return {"status": "ok", "last_success": today_str, "path": path}
    except SourceFetchError as e:
        prior_entry = publish.load_manifest().get("sources", {}).get("rankings_history", {})
        last_success = prior_entry.get("last_success")
        print(f"[rankings_history] DEGRADED: {e}", file=sys.stderr)
        notify.notify(
            title="AI Pulse: rankings_history degraded",
            message=str(e),
            priority="high",
            tags="warning",
        )
        return {"status": "degraded", "last_success": last_success, "path": path, "error": str(e)}


def run_sdk_geo_history_rollup(today_str: str) -> dict:
    """Extends sdk-geo-history.json with a fresh trailing-window fetch from
    ClickPy, ending yesterday (ClickPy's "today" is never a complete day
    either, same reasoning as OpenRouter's rankings-daily). Runs
    independently of the single-day sdk_geo.json publish — a failure here
    degrades only this step and sdk_geo_trend in turn, never the whole
    pipeline."""
    path = "data/history/sdk-geo/"
    try:
        end = date.today() - timedelta(days=1)
        start = end - timedelta(days=SDK_GEO_HISTORY_WINDOW_DAYS - 1)
        by_package = clickpy.fetch_country_downloads_by_day(start.isoformat(), end.isoformat())
        if not any(by_package.values()):
            raise SourceFetchError("ClickPy per-day window returned no data for any package")

        new_rows = [
            {
                "date": r["date"],
                "package": package,
                "provider": SDK_PACKAGES[package],
                "country_code": r["country_code"],
                "downloads": int(r["downloads"]),
            }
            for package, raw_rows in by_package.items()
            for r in raw_rows
        ]
        existing = history_rollup.load_rollup("sdk_geo")["rows"]
        merged = history_rollup.merge_sdk_geo_rows(existing, new_rows, source="pipeline")
        history_rollup.save_rollup("sdk_geo", merged)
        print("[sdk_geo_history] published ok")
        return {"status": "ok", "last_success": today_str, "path": path}
    except SourceFetchError as e:
        prior_entry = publish.load_manifest().get("sources", {}).get("sdk_geo_history", {})
        last_success = prior_entry.get("last_success")
        print(f"[sdk_geo_history] DEGRADED: {e}", file=sys.stderr)
        notify.notify(
            title="AI Pulse: sdk_geo_history degraded",
            message=str(e),
            priority="high",
            tags="warning",
        )
        return {"status": "degraded", "last_success": last_success, "path": path, "error": str(e)}


def run_package_downloads_rollup(today_str: str) -> dict:
    """Extends package-downloads-history.json with daily npm + PyPI totals
    for PACKAGE_DOWNLOADS. Seeds itself: with no history yet, npm is fetched
    from RANKINGS_HISTORY_FLOOR (pypistats only ever serves ~180 days).
    Each ecosystem is independent; whichever succeeds is merged, and the
    step is degraded if either fails."""
    path = f"data/latest/{ROLLUP_FILENAMES['package_downloads']}"
    existing = history_rollup.load_rollup("package_downloads")["rows"]
    end = date.today() - timedelta(days=1)
    if existing:
        start = end - timedelta(days=PACKAGE_DOWNLOADS_WINDOW_DAYS - 1)
    else:
        start = date.fromisoformat(RANKINGS_HISTORY_FLOOR)

    new_rows: list[dict] = []
    errors: list[str] = []
    for ecosystem, fetch in (("npm", package_downloads.fetch_npm), ("pypi", package_downloads.fetch_pypi)):
        try:
            rows = fetch(start, end)
            if not rows:
                raise SourceFetchError(f"{ecosystem}: no rows returned")
            new_rows.extend(rows)
        except SourceFetchError as e:
            errors.append(f"{ecosystem}: {e}")

    if new_rows:
        merged = history_rollup.merge_package_download_rows(existing, new_rows, source="pipeline")
        packages = [
            {"ecosystem": eco, "package": pkg, "label": label, "category": category}
            for (eco, pkg), (label, category) in PACKAGE_DOWNLOADS.items()
        ]
        history_rollup.save_rollup("package_downloads", merged, extra={"packages": packages})

    if not errors:
        print("[package_downloads] published ok")
        return {"status": "ok", "last_success": today_str, "path": path}

    error = "; ".join(errors)
    prior_entry = publish.load_manifest().get("sources", {}).get("package_downloads", {})
    print(f"[package_downloads] DEGRADED: {error}", file=sys.stderr)
    notify.notify(title="AI Pulse: package_downloads degraded", message=error, priority="high", tags="warning")
    return {"status": "degraded", "last_success": prior_entry.get("last_success"), "path": path, "error": error}


def run_gateway_rollup(source_key: str, fetch: Callable, today_str: str) -> dict:
    """Extends one Vercel AI Gateway history file. Seeds itself from
    VERCEL_HISTORY_FLOOR, and reaches back past the usual window if earlier
    runs were missed. Ends yesterday (UTC): the API also serves today, but
    that day is still filling up."""
    path = f"data/latest/{ROLLUP_FILENAMES[source_key]}"
    try:
        existing = history_rollup.load_rollup(source_key)["rows"]
        end = datetime.now(UTC).date() - timedelta(days=1)
        if existing:
            last = date.fromisoformat(max(r["date"] for r in existing))
            start = min(end - timedelta(days=VERCEL_WINDOW_DAYS - 1), last + timedelta(days=1))
        else:
            start = date.fromisoformat(VERCEL_HISTORY_FLOOR)
        new_rows = fetch(start, end)
        if not new_rows:
            raise SourceFetchError(f"Vercel returned no rows for {start}..{end}")
        merged = history_rollup.merge_gateway_rows(existing, new_rows)
        extra = {"source": "Vercel AI Gateway Leaderboard Data (vercel.com/ai-gateway/leaderboards, CC BY 4.0)"}
        if source_key == "gateway_models":
            catalog = (publish.load_previous("models") or {}).get("models", [])
            extra["models"] = describe_gateway_models((r["name"] for r in merged), catalog)
        history_rollup.save_rollup(source_key, merged, extra=extra)
        print(f"[{source_key}] published ok")
        return {"status": "ok", "last_success": today_str, "path": path}
    except SourceFetchError as e:
        prior_entry = publish.load_manifest().get("sources", {}).get(source_key, {})
        print(f"[{source_key}] DEGRADED: {e}", file=sys.stderr)
        notify.notify(title=f"AI Pulse: {source_key} degraded", message=str(e), priority="high", tags="warning")
        return {"status": "degraded", "last_success": prior_entry.get("last_success"), "path": path, "error": str(e)}


def run_sdk_geo_trend(today_str: str) -> dict:
    """Derives sdk-geo-trend.json (small per-region/per-package daily
    summary) from whatever is currently in the sdk-geo-history rollup — pure
    computation, never blocks the rest of the pipeline (same philosophy as
    run_geo_regions). Runs even if today's rollup fetch degraded, using
    whatever history already exists."""
    path = f"data/latest/{publish.SOURCE_FILENAMES['sdk_geo_trend']}"
    try:
        rows = history_rollup.load_rollup("sdk_geo")["rows"]
        trend = compute_sdk_geo_trend(rows, datetime.now(UTC).isoformat())
        publish.write_source("sdk_geo_trend", trend, today_str)
        print("[sdk_geo_trend] published ok")
        return {"status": "ok", "last_success": today_str, "path": path}
    except Exception as e:  # noqa: BLE001 - derived data, must never take down the pipeline
        prior_entry = publish.load_manifest().get("sources", {}).get("sdk_geo_trend", {})
        last_success = prior_entry.get("last_success")
        print(f"[sdk_geo_trend] DEGRADED: {e}", file=sys.stderr)
        return {"status": "degraded", "last_success": last_success, "path": path, "error": str(e)}


def run_geo_regions(today_str: str) -> dict:
    """Derives geo-regions.json from whatever geo-adoption.json + sdk-geo.json
    are currently in data/latest — pure computation, no fetch, never blocks
    the rest of the pipeline (see geo_regions.py)."""
    path = f"data/latest/{publish.SOURCE_FILENAMES['geo_regions']}"
    try:
        geo_adoption = publish.load_previous("geo_adoption")
        sdk_geo = publish.load_previous("sdk_geo")
        normalized = compute_geo_regions(
            geo_adoption, sdk_geo, datetime.now(UTC).isoformat()
        )
        publish.write_source("geo_regions", normalized, today_str)
        print("[geo_regions] published ok")
        return {"status": "ok", "last_success": today_str, "path": path}
    except Exception as e:  # noqa: BLE001 - derived data, must never take down the pipeline
        prior_entry = publish.load_manifest().get("sources", {}).get("geo_regions", {})
        last_success = prior_entry.get("last_success")
        print(f"[geo_regions] DEGRADED: {e}", file=sys.stderr)
        return {"status": "degraded", "last_success": last_success, "path": path, "error": str(e)}


def run_identity(today_str: str) -> dict[str, dict]:
    """Derives providers.json and model-identity.json from the rankings
    history and the model catalog already on disk. Pure computation: a
    failure keeps the last good files and never blocks the pipeline."""
    keys = ("providers", "model_identity")
    paths = {k: f"data/latest/{publish.SOURCE_FILENAMES[k]}" for k in keys}
    try:
        rows = history_rollup.load_rollup("rankings")["rows"]
        catalog = (publish.load_previous("models") or {}).get("models", [])
        if not rows or not catalog:
            raise ValueError("rankings history or model catalog is missing")
        generated_at = datetime.now(UTC).isoformat()
        slugs = {r["model"] for r in rows}
        # Compute both before writing either, so the two files never disagree.
        identity = compute_model_identity(slugs, catalog, publish.load_previous("model_identity"), generated_at)
        labs = {r["name"] for r in history_rollup.load_rollup("gateway_labs")["rows"]}
        providers = compute_providers(slugs, catalog, generated_at, labs)
        publish.write_latest("model_identity", identity)
        publish.write_latest("providers", providers)
        print("[identity] published ok")
        return {k: {"status": "ok", "last_success": today_str, "path": paths[k]} for k in keys}
    except Exception as e:  # noqa: BLE001 - derived data, must never take down the pipeline
        prior = publish.load_manifest().get("sources", {})
        print(f"[identity] DEGRADED: {e}", file=sys.stderr)
        return {
            k: {
                "status": "degraded",
                "last_success": prior.get(k, {}).get("last_success"),
                "path": paths[k],
                "error": str(e),
            }
            for k in keys
        }


def _run_derived(source_key: str, path: str, build: Callable[[], None], today_str: str) -> dict:
    """Runs a step that only reshapes data already on disk. A failure is a
    bug here or an input that changed shape; the last good files stay."""
    try:
        build()
        print(f"[{source_key}] published ok")
        return {"status": "ok", "last_success": today_str, "path": path}
    except Exception as e:  # noqa: BLE001 - derived data, must never take down the pipeline
        prior_entry = publish.load_manifest().get("sources", {}).get(source_key, {})
        print(f"[{source_key}] DEGRADED: {e!r}", file=sys.stderr)
        return {"status": "degraded", "last_success": prior_entry.get("last_success"), "path": path, "error": repr(e)}


def run_listing_history(today_str: str) -> dict:
    def build() -> None:
        previous = publish.load_series("model.listing")
        snapshots = publish.dated_snapshots("models", since=(previous or {}).get("end") or "")
        if not previous and not snapshots:
            raise ValueError("no model catalog snapshots to build from")
        publish.write_series("model.listing", update_listing_history(previous, snapshots))

    return _run_derived("model_listing_history", "data/series/model.listing.json", build, today_str)


def run_contract(today_str: str) -> dict:
    """Publishes data/series/, current.json and metrics.json. Everything is
    computed before the first write, so the files always agree."""

    def build() -> None:
        def rows(key: str) -> list[dict]:
            return history_rollup.load_rollup(key)["rows"]

        generated_at = datetime.now(UTC).isoformat()
        series, current = compute_contract(
            rankings=rows("rankings"),
            totals=rows("rankings_daily_totals"),
            model_identity=publish.load_previous("model_identity"),
            providers=publish.load_previous("providers"),
            catalog=publish.load_previous("models")["models"],
            listings=publish.load_series("model.listing"),
            gateway_labs=rows("gateway_labs"),
            gateway_models=rows("gateway_models"),
            downloads=rows("package_downloads"),
            region_trend=publish.load_previous("sdk_geo_trend"),
            poll=publish.load_previous("ai_usage_poll"),
            adoption=publish.load_previous("geo_adoption"),
            usage=publish.load_previous("usage_profile"),
            sdk_geo=publish.load_previous("sdk_geo"),
            generated_at=generated_at,
        )
        for metric, packed in series.items():
            publish.write_series(metric, packed)
        publish.write_latest("current", current)
        publish.write_latest("metrics", compute_registry(generated_at))

    return _run_derived("current", f"data/latest/{publish.SOURCE_FILENAMES['current']}", build, today_str)


_STORY_SERIES = (
    "model.token_share",
    "model.rank",
    "provider.token_share",
    "market.total_tokens",
    "provider.gateway_token_share",
    "provider.gateway_spend_share",
)


def load_story_context() -> Context:
    series = {m: s for m in _STORY_SERIES if (s := publish.load_series(m))}
    index = build_catalog_index(publish.load_previous("models")["models"])
    names = {
        slug: listing["name"].split(": ", 1)[-1]
        for slug in series["model.token_share"]["series"]
        if (listing := lookup_model(index, slug))
    }
    provider_names = {p["id"]: p["name"] for p in publish.load_previous("providers")["providers"]}
    return Context(series, names, provider_id, provider_names, publish.load_series("model.listing"))


def add_stories(facts: dict, context: Context) -> dict:
    """Facts plus the day's stories and readable names for the models in it."""
    if context.series["model.token_share"]["end"] < facts["date"]:
        raise ValueError(f"series end before {facts['date']}")
    rankings = facts["rankings"]
    slugs = {r["model"] for key in ("movers", "new_entrants", "dropouts") for r in rankings[key]}
    return {
        **facts,
        "stories": find_stories(context, facts["date"]),
        "model_names": {slug: context.model(slug) for slug in sorted(slugs)},
    }


def run_facts_and_commentary(today_str: str, rankings_status: dict, rollup_status: dict) -> dict:
    """Deterministic facts diff + LLM (or template) narration. Never raises —
    any failure here degrades this step alone, never the whole pipeline.

    Gated on the rollup's latest date advancing past the last date facts were
    computed for — NOT on matching today_str. OpenRouter's rankings-daily can
    only report a day once it's fully over (and our cron fires before
    today_str's day ends), so the latest available data is always at least a
    day behind; requiring history[-1][0] == today_str would skip forever."""
    path = f"data/latest/{publish.SOURCE_FILENAMES['facts']}"
    prior_last_success = publish.load_manifest().get("sources", {}).get("facts", {}).get("last_success")

    if rankings_status["status"] != "ok":
        print("[facts] skipped: rankings not published today", file=sys.stderr)
        return {"status": "skipped", "last_success": prior_last_success, "path": path}
    if rollup_status["status"] != "ok":
        print("[facts] skipped: rankings_history rollup not updated today", file=sys.stderr)
        return {"status": "skipped", "last_success": prior_last_success, "path": path}

    try:
        history = history_rollup.rollup_to_history("rankings")
        if not history:
            print("[facts] skipped: rankings history rollup is empty", file=sys.stderr)
            return {"status": "skipped", "last_success": prior_last_success, "path": path}

        latest_date = history[-1][0]
        if latest_date == prior_last_success:
            print(f"[facts] skipped: no new rankings day since {prior_last_success}", file=sys.stderr)
            return {"status": "skipped", "last_success": prior_last_success, "path": path}

        facts = compute_facts(history)
        try:
            facts = add_stories(facts, load_story_context())
        except Exception as e:  # noqa: BLE001 - commentary still works from facts alone
            print(f"[facts] stories skipped: {e!r}", file=sys.stderr)
        publish.write_source("facts", facts, today_str)

        commentary = generate_commentary(facts)
        publish.write_source("commentary", commentary, today_str)

        print("[facts] published ok")
        return {"status": "ok", "last_success": latest_date, "path": path}
    except Exception as e:  # noqa: BLE001 - must never take down the pipeline
        print(f"[facts] DEGRADED: {e}", file=sys.stderr)
        notify.notify(
            title="AI Pulse: facts/commentary degraded",
            message=str(e),
            priority="high",
            tags="warning",
        )
        return {"status": "degraded", "last_success": prior_last_success, "path": path, "error": str(e)}


def run_commentary_archive(today_str: str) -> dict:
    """Rebuilds commentary-archive.json (the full-history index the archive
    page paginates over) from every dated folder's commentary.json. Pure
    local filesystem aggregation, no external dependency — a failure here
    is a real bug in this repo, not a degraded upstream source."""
    path = "data/latest/commentary-archive.json"
    try:
        entries = commentary_archive.build_archive_index()
        commentary_archive.save_archive_index(entries)
        print(f"[commentary_archive] published ok ({len(entries)} days)")
        return {"status": "ok", "last_success": today_str, "path": path}
    except Exception as e:  # noqa: BLE001 - must never take down the pipeline
        prior_entry = publish.load_manifest().get("sources", {}).get("commentary_archive", {})
        last_success = prior_entry.get("last_success")
        print(f"[commentary_archive] DEGRADED: {e}", file=sys.stderr)
        notify.notify(
            title="AI Pulse: commentary_archive degraded",
            message=str(e),
            priority="default",
            tags="warning",
        )
        return {"status": "degraded", "last_success": last_success, "path": path, "error": str(e)}


def run_ai_transparency(today_str: str) -> dict:
    """Publishes ai-transparency.json: LLM success-vs-fallback rate +
    avg latency from Langfuse, tone distribution from local commentary.json
    history, month-to-date spend from the ledger. Runs independently of
    every other step. Fails open on Langfuse being unreachable — the whole
    file is either freshly republished or left exactly as the last good run
    wrote it, same all-or-nothing contract as every other source."""
    path = f"data/latest/{publish.SOURCE_FILENAMES['ai_transparency']}"
    try:
        generated_at = datetime.now(UTC).isoformat()
        transparency = ai_transparency.compute_ai_transparency(generated_at)
        publish.write_source("ai_transparency", transparency, today_str)
        print("[ai_transparency] published ok")
        return {"status": "ok", "last_success": today_str, "path": path}
    except SourceFetchError as e:
        prior_entry = publish.load_manifest().get("sources", {}).get("ai_transparency", {})
        last_success = prior_entry.get("last_success")
        print(f"[ai_transparency] DEGRADED: {e}", file=sys.stderr)
        notify.notify(
            title="AI Pulse: ai_transparency degraded",
            message=str(e),
            priority="default",
            tags="warning",
        )
        return {"status": "degraded", "last_success": last_success, "path": path, "error": str(e)}


def main() -> None:
    today_str = date.today().isoformat()
    statuses = {
        source_key: run_source(source_key, fetch_fn, transform_fn, today_str)
        for source_key, fetch_fn, transform_fn in SOURCES
    }
    statuses["rankings_history"] = run_rankings_history_rollup(today_str)
    statuses["sdk_geo_history"] = run_sdk_geo_history_rollup(today_str)
    statuses["sdk_geo_trend"] = run_sdk_geo_trend(today_str)
    statuses["package_downloads"] = run_package_downloads_rollup(today_str)
    statuses["geo_regions"] = run_geo_regions(today_str)
    statuses["gateway_labs"] = run_gateway_rollup("gateway_labs", vercel_gateway.fetch_labs, today_str)
    statuses["gateway_models"] = run_gateway_rollup("gateway_models", vercel_gateway.fetch_models, today_str)
    statuses.update(run_identity(today_str))
    statuses["model_listing_history"] = run_listing_history(today_str)
    statuses["current"] = run_contract(today_str)
    statuses["facts"] = run_facts_and_commentary(today_str, statuses["rankings"], statuses["rankings_history"])
    statuses["commentary_archive"] = run_commentary_archive(today_str)
    statuses["ai_transparency"] = run_ai_transparency(today_str)
    publish.write_manifest(today_str, statuses)

    degraded = [k for k, v in statuses.items() if v["status"] == "degraded"]
    if degraded:
        notify.notify(
            title="AI Pulse: daily pipeline degraded",
            message=f"Degraded sources ({today_str}): {', '.join(degraded)}",
            priority="high",
            tags="warning",
        )
    else:
        notify.notify(
            title="AI Pulse: daily pipeline OK",
            message=f"All sources published for {today_str}",
            priority="default",
            tags="white_check_mark",
        )


if __name__ == "__main__":
    main()

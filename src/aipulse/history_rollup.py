"""Rolling history rollups (rankings-history.json, sdk-geo history).

Unlike the per-day data/YYYY-MM-DD/ snapshots, these are cumulative files
living only in data/latest/ (backfill seeds them once; the daily pipeline
extends rankings-history forward for free using the window
fetch_rankings_window already returns).

The sdk_geo rollup is the exception: it is stored as one compact file per
month under data/history/sdk-geo/YYYY-MM.json instead of one cumulative
file. A single file grows ~0.1MB/day and would hit GitHub's 100MB hard
limit; monthly partitions keep each file small and mean a daily run only
rewrites the months its trailing window touches. Rows are stored as
positional arrays (see SDK_GEO_COLUMNS) and `provider` is dropped (it is
derived from the package via SDK_PACKAGES). load_rollup/save_rollup still
expose the same expanded dict rows, so callers don't change.
"""

import json
from datetime import UTC, datetime

from aipulse.config import LATEST_DIR, ROLLUP_FILENAMES, SDK_PACKAGES
from aipulse.schemas import OpenRouterRankingRow

SDK_GEO_COLUMNS = ["day", "package", "country_code", "downloads", "source"]
# Pre-partitioning single-file location, read once for migration then removed.
LEGACY_SDK_GEO_FILENAME = "sdk-geo-history.json"


def _rollup_path(source_key: str):
    return LATEST_DIR / ROLLUP_FILENAMES[source_key]


def _sdk_geo_dir():
    # Derived from LATEST_DIR (not imported separately) so tests that
    # redirect LATEST_DIR also isolate the partitions.
    return LATEST_DIR.parent / "history" / "sdk-geo"


def _load_sdk_geo() -> dict:
    part_dir = _sdk_geo_dir()
    parts = sorted(part_dir.glob("*.json")) if part_dir.exists() else []
    if not parts:
        legacy = LATEST_DIR / LEGACY_SDK_GEO_FILENAME
        if legacy.exists():
            return json.loads(legacy.read_text())
        return {"generated_at": None, "rows": []}
    rows = []
    for part in parts:
        payload = json.loads(part.read_text())
        month = payload["month"]
        for day, package, country_code, downloads, source in payload["rows"]:
            rows.append(
                {
                    "date": f"{month}-{day}",
                    "package": package,
                    "provider": SDK_PACKAGES.get(package, package),
                    "country_code": country_code,
                    "downloads": downloads,
                    "source": source,
                }
            )
    return {"generated_at": None, "rows": rows}


def _save_sdk_geo(rows: list[dict]) -> None:
    part_dir = _sdk_geo_dir()
    part_dir.mkdir(parents=True, exist_ok=True)
    by_month: dict[str, list[list]] = {}
    for r in rows:
        month, day = r["date"][:7], r["date"][8:]
        by_month.setdefault(month, []).append(
            [day, r["package"], r["country_code"], r["downloads"], r.get("source", "pipeline")]
        )
    for month, month_rows in sorted(by_month.items()):
        # No generated_at per partition: untouched months serialize to
        # identical bytes, so git sees no change for them.
        body = json.dumps({"month": month, "columns": SDK_GEO_COLUMNS}, separators=(",", ":"))[:-1]
        lines = ",\n".join(json.dumps(row, separators=(",", ":")) for row in month_rows)
        text = f'{body},"rows":[\n{lines}\n]}}\n'
        path = part_dir / f"{month}.json"
        if not path.exists() or path.read_text() != text:
            path.write_text(text)
    legacy = LATEST_DIR / LEGACY_SDK_GEO_FILENAME
    if legacy.exists():
        legacy.unlink()


def load_rollup(source_key: str) -> dict:
    if source_key == "sdk_geo":
        return _load_sdk_geo()
    path = _rollup_path(source_key)
    if not path.exists():
        return {"generated_at": None, "rows": []}
    return json.loads(path.read_text())


def save_rollup(source_key: str, rows: list[dict], extra: dict | None = None) -> None:
    """`extra` adds top-level keys (e.g. package metadata) beside the rows."""
    if source_key == "sdk_geo":
        _save_sdk_geo(rows)
        return
    LATEST_DIR.mkdir(parents=True, exist_ok=True)
    payload = {"generated_at": datetime.now(UTC).isoformat(), **(extra or {}), "rows": rows}
    _rollup_path(source_key).write_text(json.dumps(payload, indent=2, sort_keys=False) + "\n")


def _rank_and_share_by_date(rows: list[OpenRouterRankingRow]) -> list[dict]:
    """Group raw (date, model, total_tokens) rows by date, then rank + compute
    token_share within each date — same logic as transform.transform_rankings
    but applied per-day across a whole window instead of a single day."""
    by_date: dict[str, list[OpenRouterRankingRow]] = {}
    for row in rows:
        by_date.setdefault(row.date.isoformat(), []).append(row)

    out = []
    for date_str, day_rows in by_date.items():
        day_rows = sorted(day_rows, key=lambda r: r.total_tokens, reverse=True)
        total = sum(r.total_tokens for r in day_rows) or 1
        for i, r in enumerate(day_rows):
            out.append(
                {
                    "date": date_str,
                    "model": r.model_permaslug,
                    "rank": i + 1,
                    "token_share": round(r.total_tokens / total, 6),
                }
            )
    return out


def merge_rankings_rows(
    existing_rows: list[dict], new_window_rows: list[OpenRouterRankingRow], source: str
) -> list[dict]:
    """Merge a freshly-fetched window into the existing rollup rows. Newer
    fetches always win on (date, model) conflicts: this lets the rollup
    self-heal (a re-fetched date supersedes a stale one) and lets
    "pipeline"-sourced rows naturally overwrite "backfill" ones as the daily
    ~30-day window slides back over previously-backfilled dates."""
    merged: dict[tuple[str, str], dict] = {(r["date"], r["model"]): r for r in existing_rows}
    for row in _rank_and_share_by_date(new_window_rows):
        row["source"] = source
        merged[(row["date"], row["model"])] = row
    return sorted(merged.values(), key=lambda r: (r["date"], r["rank"]))


def merge_daily_totals_rows(existing_rows: list[dict], new_window_rows: list[OpenRouterRankingRow], source: str) -> list[dict]:
    """Sums total_tokens across every model (including 'other') for each
    date in the window — the same per-day denominator merge_rankings_rows
    already computes to derive token_share, just kept here instead of
    discarded. One row per day (not per model), so this stays tiny (~560
    rows) even as rankings-history.json (51 rows/day) grows into the tens
    of thousands. Newer fetches win on date conflicts, same self-healing
    pattern as the other rollups."""
    totals_by_date: dict[str, int] = {}
    for row in new_window_rows:
        date_str = row.date.isoformat()
        totals_by_date[date_str] = totals_by_date.get(date_str, 0) + row.total_tokens

    merged: dict[str, dict] = {r["date"]: r for r in existing_rows}
    for date_str, total in totals_by_date.items():
        merged[date_str] = {"date": date_str, "total_tokens": total, "source": source}
    return sorted(merged.values(), key=lambda r: r["date"])


def merge_sdk_geo_rows(existing_rows: list[dict], new_rows: list[dict], source: str) -> list[dict]:
    """Flat (date, package, country_code, downloads) rows, no rank/share
    computation needed. Newer fetches win on (date, package, country_code)
    conflicts, same self-healing behavior as merge_rankings_rows — lets the
    daily pipeline's trailing-window re-fetch correct late-arriving ClickPy
    data, and lets "pipeline"-sourced rows naturally supersede "backfill"
    ones as the window slides forward."""
    merged: dict[tuple[str, str, str], dict] = {
        (r["date"], r["package"], r["country_code"]): r for r in existing_rows
    }
    for row in new_rows:
        row = dict(row)
        row["source"] = source
        merged[(row["date"], row["package"], row["country_code"])] = row
    return sorted(merged.values(), key=lambda r: (r["date"], r["package"], -r["downloads"]))


def merge_package_download_rows(existing_rows: list[dict], new_rows: list[dict], source: str) -> list[dict]:
    """Daily totals keyed by (date, ecosystem, package). Newer fetches win,
    same self-healing pattern as the other rollups (npm and PyPI both revise
    recent days)."""
    merged: dict[tuple[str, str, str], dict] = {
        (r["date"], r["ecosystem"], r["package"]): r for r in existing_rows
    }
    for row in new_rows:
        row = {**row, "source": source}
        merged[(row["date"], row["ecosystem"], row["package"])] = row
    return sorted(merged.values(), key=lambda r: (r["date"], r["ecosystem"], r["package"]))


def merge_gateway_rows(existing_rows: list[dict], new_rows: list[dict]) -> list[dict]:
    """Replaces whole days instead of single rows: a day's listed models can
    change when Vercel revises it, and merging by name would leave the old
    ones behind and push the day's total past 100%."""
    fetched = {r["date"] for r in new_rows}
    rows = [r for r in existing_rows if r["date"] not in fetched] + new_rows
    return sorted(rows, key=lambda r: (r["date"], -(r["tokens"] or 0), r["name"]))


def rollup_to_history(source_key: str) -> list[tuple[str, dict]]:
    """Reshape the rollup into the (date_str, {"models": [...]}) format
    facts.compute_facts already expects."""
    rollup = load_rollup(source_key)
    by_date: dict[str, list[dict]] = {}
    for row in rollup["rows"]:
        by_date.setdefault(row["date"], []).append(
            {"rank": row["rank"], "model": row["model"], "token_share": row["token_share"]}
        )
    return [
        (date_str, {"models": sorted(models, key=lambda m: m["rank"])})
        for date_str, models in sorted(by_date.items())
    ]

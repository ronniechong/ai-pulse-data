"""Daily price and benchmark history per model release, stored as changes.

Prices and scores rarely move, so each release keeps only the days on which a
value changed: [date, *FIELDS]. A row holds until the next one. All-null values
mean the release left the catalog. Built from the dated models.json snapshots,
which makes it self-seeding and lets it catch up after missed runs.
"""

from aipulse.identity import build_catalog_index

FIELDS = ("price_input", "price_output", "intelligence", "coding", "agentic")
_DELISTED = [None] * len(FIELDS)


def _values(listing: dict) -> list:
    scores = listing["benchmarks"] or {}
    return [
        listing["price_prompt_per_m"],
        listing["price_completion_per_m"],
        scores.get("intelligence_index"),
        scores.get("coding_index"),
        scores.get("agentic_index"),
    ]


def update_listing_history(previous: dict | None, snapshots: list[tuple[str, dict]]) -> dict:
    """`snapshots` ascending by date. Days already covered are re-applied, so
    a second run on the same day replaces that day instead of adding to it."""
    series: dict[str, list[list]] = {k: list(v) for k, v in (previous or {}).get("series", {}).items()}
    if snapshots:
        first_new = snapshots[0][0]
        series = {k: kept for k, rows in series.items() if (kept := [r for r in rows if r[0] < first_new])}
    for day, snapshot in snapshots:
        catalog = snapshot["models"]
        index = build_catalog_index(catalog)
        # Router and "~latest" entries are pointers, not releases with a price.
        slugs = {m["canonical_slug"] for m in catalog if not m["id"].startswith(("~", "openrouter/"))}
        today = {slug: _values(index[slug]) for slug in slugs if slug}
        for slug in series.keys() | today.keys():
            values = today.get(slug, _DELISTED)
            rows = series.setdefault(slug, [])
            if not rows or rows[-1][1:] != values:
                rows.append([day, *values])
    dates = [d for d, _ in snapshots]
    start = (previous or {}).get("start") or (dates[0] if dates else None)
    end = dates[-1] if dates else (previous or {}).get("end")
    return {"start": start, "end": end, "fields": list(FIELDS), "series": series}


def values_on(history: dict, slug: str, day: str) -> dict | None:
    """The release's values on `day`, or None before tracking began or while
    the release was not listed."""
    rows = [r for r in history["series"].get(slug, []) if r[0] <= day]
    if not rows or rows[-1][1:] == _DELISTED:
        return None
    return dict(zip(FIELDS, rows[-1][1:], strict=True))

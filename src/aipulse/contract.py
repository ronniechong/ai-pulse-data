"""Compact, client-facing files derived from the full rollups.

data/series/<metric>.json holds one metric's daily values per entity:
{"start", "end", "series": {entity: {"from": offset, "values": [...]}}}, where
`from` counts days after `start`, null is "not reported", and values stop at
the entity's last reported day.

current.json holds each entity's present values. Every series metric carries
the earlier values to compare with instead of ready-made changes, so nothing
downstream has to guess whether a change is a percentage or a difference in
percentage points.

Everything here is recomputed from data already on disk; nothing is fetched.
"""

from collections import defaultdict
from collections.abc import Callable
from datetime import date, timedelta

from aipulse.config import PACKAGE_PROVIDERS
from aipulse.identity import build_catalog_index, lab_provider_id, lookup_model
from aipulse.listing_history import values_on
from aipulse.providers import OTHER_PROVIDER_KEY
from aipulse.regions import region_of, to_alpha3

Points = dict[str, dict[str, float | int | None]]  # entity -> date -> value

_MIN_PRICED_SHARE = 0.8
_MIN_DAYS_FOR_AVERAGE = 4
_FREE = {"price_input": 0, "price_output": 0}


def blended_price(price_input: float | None, price_output: float | None) -> float | None:
    """One price per 1M tokens at 3 input tokens to 1 output token."""
    if price_input is None or price_output is None:
        return None
    return round((3 * price_input + price_output) / 4, 6)


def _days_after(day: str, days: int) -> str:
    return (date.fromisoformat(day) + timedelta(days=days)).isoformat()


def pack(points: Points) -> dict:
    points = {k: {d: v for d, v in by_day.items() if v is not None} for k, by_day in points.items()}
    points = {k: v for k, v in points.items() if v}
    days = {d for by_day in points.values() for d in by_day}
    if not days:
        raise ValueError("series has no values")
    start, end = min(days), max(days)
    origin = date.fromisoformat(start).toordinal()
    series = {}
    for entity, by_day in points.items():
        offsets = {date.fromisoformat(d).toordinal() - origin: v for d, v in by_day.items()}
        first, last = min(offsets), max(offsets)
        series[entity] = {"from": first, "values": [offsets.get(i) for i in range(first, last + 1)]}
    return {"start": start, "end": end, "series": series}


def _identity_of(model_identity: dict) -> dict[str, dict]:
    return {m["model"]: m for m in model_identity["models"]}


def ranking_points(rows: list[dict], totals: list[dict], identity: dict[str, dict]) -> dict[str, Points]:
    share: Points = defaultdict(dict)
    rank: Points = defaultdict(dict)
    provider: Points = defaultdict(lambda: defaultdict(float))
    classes: Points = {k: defaultdict(float) for k in ("open", "closed", "unclassified", "unranked")}
    for r in rows:
        day, value = r["date"], r["token_share"]
        for by_day in classes.values():
            by_day[day] += 0.0  # a class with no tokens that day is a real zero
        if r["model"] == OTHER_PROVIDER_KEY:
            classes["unranked"][day] += value
            continue
        who = identity[r["model"]]
        share[r["model"]][day] = round(value, 5)
        rank[r["model"]][day] = r["rank"]
        provider[who["provider_id"]][day] += value
        key = {True: "open", False: "closed", None: "unclassified"}[who["is_open_weight"]]
        classes[key][day] += value

    concentration: dict[str, float] = defaultdict(float)
    for by_day in provider.values():
        for day, value in by_day.items():
            concentration[day] += value**2

    def rounded(by_day: dict) -> dict:
        return {d: round(v, 5) for d, v in by_day.items()}

    return {
        "model.token_share": share,
        "model.rank": rank,
        "provider.token_share": {k: rounded(v) for k, v in provider.items()},
        "market.open_weight_share": {"all": rounded(classes["open"])},
        "market.closed_share": {"all": rounded(classes["closed"])},
        "market.unclassified_share": {"all": rounded(classes["unclassified"])},
        "market.unranked_share": {"all": rounded(classes["unranked"])},
        "market.concentration": {"all": rounded(concentration)},
        "market.total_tokens": {"all": {t["date"]: t["total_tokens"] for t in totals}},
    }


def gateway_points(labs: list[dict], models: list[dict]) -> dict[str, Points]:
    out: dict[str, Points] = {}
    for metric, name in (("tokens", "token"), ("spend", "spend"), ("requests", "request")):
        by_provider: Points = defaultdict(lambda: defaultdict(float))
        for r in labs:
            if r[metric] is not None:
                by_provider[lab_provider_id(r["name"])][r["date"]] += r[metric]
        out[f"provider.gateway_{name}_share"] = {
            k: {d: round(v, 5) for d, v in by_day.items()} for k, by_day in by_provider.items()
        }
    for metric, name in (("tokens", "token"), ("spend", "spend")):
        by_model: Points = defaultdict(dict)
        for r in models:
            if r["name"] != "Other" and r[metric] is not None:
                by_model[r["name"]][r["date"]] = round(r[metric], 5)
        out[f"gateway_model.{name}_share"] = by_model
    return out


def download_points(rows: list[dict]) -> dict[str, Points]:
    """Provider SDK downloads per ecosystem. When a provider has two SDKs, a
    day counts only once both have reported, so a late one never shows up as
    a fall."""
    by_package: dict[tuple[str, str], dict[str, int]] = defaultdict(dict)
    for r in rows:
        if (r["ecosystem"], r["package"]) in PACKAGE_PROVIDERS:
            by_package[(r["ecosystem"], r["package"])][r["date"]] = r["downloads"]
    first_day = {key: min(by_day) for key, by_day in by_package.items()}
    out: dict[str, Points] = {}
    for ecosystem in ("npm", "pypi"):
        points: Points = {}
        owned: dict[str, list] = defaultdict(list)
        for key in by_package:
            if key[0] == ecosystem:
                owned[PACKAGE_PROVIDERS[key]].append(key)
        for pid, keys in owned.items():
            days = {d for key in keys for d in by_package[key]}
            points[pid] = {
                d: sum(by_package[key][d] for key in keys if first_day[key] <= d)
                for d in days
                if all(d in by_package[key] for key in keys if first_day[key] <= d)
            }
        out[f"provider.{ecosystem}_downloads"] = points
    return out


def region_points(trend: dict) -> dict[str, Points]:
    points: Points = defaultdict(lambda: defaultdict(int))
    for r in trend["series"]:
        if ("pypi", r["package"]) in PACKAGE_PROVIDERS:
            points[r["region"]][r["date"]] += r["downloads"]
    return {"region.pypi_downloads": points}


def _price_of(slug: str, prices: dict | None) -> float | None:
    if slug.endswith(":free"):
        prices = _FREE
    return blended_price(prices["price_input"], prices["price_output"]) if prices else None


def _weighted_price(priced: list[tuple[float, float | None]]) -> float | None:
    """`priced` is (token share, price). None when too little is priced."""
    total = sum(s for s, _ in priced)
    known = [(s, p) for s, p in priced if p is not None]
    covered = sum(s for s, _ in known)
    if not total or covered / total < _MIN_PRICED_SHARE:
        return None
    return round(sum(s * p for s, p in known) / covered, 4)


def price_points(rows: list[dict], listings: dict) -> dict[str, Points]:
    by_day: dict[str, list[tuple[float, float | None]]] = defaultdict(list)
    for r in rows:
        if r["model"] != OTHER_PROVIDER_KEY and r["date"] >= listings["start"]:
            values = values_on(listings, r["model"].removesuffix(":free"), r["date"])
            by_day[r["date"]].append((r["token_share"], _price_of(r["model"], values)))
    return {"market.avg_list_price": {"all": {d: _weighted_price(v) for d, v in by_day.items()}}}


def _reader(packed: dict) -> Callable[[str, str], float | int | None]:
    origin = date.fromisoformat(packed["start"]).toordinal()

    def value(entity: str, day: str) -> float | int | None:
        s = packed["series"].get(entity)
        i = date.fromisoformat(day).toordinal() - origin - (s["from"] if s else 0)
        return s["values"][i] if s and 0 <= i < len(s["values"]) else None

    return value


def _cell(packed: dict, entity: str) -> dict | None:
    """Present value and what to compare it with. None when the entity has no
    value on the metric's latest day."""
    read, end = _reader(packed), packed["end"]
    now = read(entity, end)
    if now is None:
        return None

    def average(last_day: str) -> float | None:
        values = [v for i in range(7) if (v := read(entity, _days_after(last_day, -i))) is not None]
        return round(sum(values) / len(values), 5) if len(values) >= _MIN_DAYS_FOR_AVERAGE else None

    return {
        "value": now,
        "as_of": end,
        "prev_1d": read(entity, _days_after(end, -1)),
        "prev_7d": read(entity, _days_after(end, -7)),
        "prev_30d": read(entity, _days_after(end, -30)),
        "avg_7d": average(end),
        "avg_7d_prev": average(_days_after(end, -7)),
    }


def _cells(series: dict[str, dict], entity_type: str, entity: str) -> dict:
    out = {}
    for metric, packed in series.items():
        if metric.startswith(f"{entity_type}."):
            cell = _cell(packed, entity)
            if cell:
                out[metric.split(".", 1)[1]] = cell
    return out


def _current_models(series: dict, identity: dict[str, dict], catalog: list[dict]) -> list[dict]:
    index = build_catalog_index(catalog)
    share = series["model.token_share"]
    models = []
    for slug in share["series"]:
        cells = _cells(series, "model", slug)
        if "token_share" not in cells:
            continue
        listing = lookup_model(index, slug)
        free = slug.endswith(":free")
        price_in = 0 if free else (listing or {}).get("price_prompt_per_m")
        price_out = 0 if free else (listing or {}).get("price_completion_per_m")
        scores = (listing or {}).get("benchmarks") or {}
        who = identity[slug]
        models.append(
            {
                "id": slug,
                "name": listing["name"].split(": ", 1)[-1] if listing else None,
                "provider_id": who["provider_id"],
                "is_open_weight": who["is_open_weight"],
                "open_weight_basis": who["open_weight_basis"],
                "created": (listing or {}).get("created"),
                "context_length": (listing or {}).get("context_length"),
                "price_input": price_in,
                "price_output": price_out,
                "price_blended": blended_price(price_in, price_out),
                "intelligence": scores.get("intelligence_index"),
                "coding": scores.get("coding_index"),
                "agentic": scores.get("agentic_index"),
                "metrics": cells,
            }
        )
    return sorted(models, key=lambda m: m["metrics"]["rank"]["value"])


def _poll_cells(poll: dict | None, pid: str) -> dict:
    out = {}
    waves = (poll or {}).get("waves", [])
    for use in ("personal", "work"):
        found = [
            (w["wave"], s["share"]) for w in waves for s in w[use]["services"] if s["provider_id"] == pid
        ]
        if found and found[-1][0] == waves[-1]["wave"]:
            out[f"poll_{use}"] = {
                "value": found[-1][1],
                "as_of": found[-1][0],
                "prev_wave": found[-2][1] if len(found) > 1 else None,
            }
    return out


def _provider_facts(models: list[dict], as_of: str) -> dict:
    """Provider values derived from its ranked models."""
    weighted = [(m["metrics"]["token_share"]["value"], m) for m in models]
    classed = [(s, m["is_open_weight"]) for s, m in weighted if m["is_open_weight"] is not None]
    known = sum(s for s, _ in classed)
    values = {
        "ranked_models": len(models) or None,
        "avg_list_price": _weighted_price([(s, m["price_blended"]) for s, m in weighted]),
        "best_intelligence": max((m["intelligence"] for m in models if m["intelligence"] is not None), default=None),
        "open_weight_share": round(sum(s for s, is_open in classed if is_open) / known, 4) if known else None,
    }
    return {k: {"value": v, "as_of": as_of} for k, v in values.items() if v is not None}


def _current_countries(adoption: dict | None, usage: dict | None, sdk_geo: dict | None) -> list[dict]:
    values: dict[str, dict] = defaultdict(dict)
    if adoption:
        as_of = adoption["period"]["end"]
        for c in adoption["countries"]:
            if (pct := c.get("usage_pct")) is not None:
                values[c["country_code"]]["claude_usage_share"] = {"value": round(pct / 100, 6), "as_of": as_of}
            if (idx := c.get("usage_per_capita_index")) is not None:
                values[c["country_code"]]["claude_usage_index"] = {"value": idx, "as_of": as_of}
    if usage:
        fields = {
            "claude_work": "use_case_work",
            "claude_personal": "use_case_personal",
            "claude_coursework": "use_case_coursework",
            "claude_automation": "collaboration_bucket_automation",
        }
        as_of = usage["countries"]["period"]["end"]
        for c in usage["countries"]["rows"]:
            for name, field in fields.items():
                if c.get(field) is not None:
                    values[c["country_code"]][name] = {"value": round(c[field] / 100, 4), "as_of": as_of}
    if sdk_geo:
        downloads: dict[str, int] = defaultdict(int)
        for package, data in sdk_geo["packages"].items():
            if ("pypi", package) in PACKAGE_PROVIDERS:
                for c in data["countries"]:
                    if code := to_alpha3(c["country_code"]):
                        downloads[code] += c["downloads"]
        for code, count in downloads.items():
            values[code]["pypi_downloads_30d"] = {"value": count, "as_of": sdk_geo["generated_at"][:10]}
    return [{"id": code, "region": region_of(code), "metrics": values[code]} for code in sorted(values)]


def compute_contract(
    *,
    rankings: list[dict],
    totals: list[dict],
    model_identity: dict,
    providers: dict,
    catalog: list[dict],
    listings: dict,
    gateway_labs: list[dict],
    gateway_models: list[dict],
    downloads: list[dict],
    region_trend: dict | None,
    poll: dict | None,
    adoption: dict | None,
    usage: dict | None,
    sdk_geo: dict | None,
    generated_at: str,
) -> tuple[dict[str, dict], dict]:
    """Returns ({metric id: packed series}, current.json payload)."""
    identity = _identity_of(model_identity)
    points = ranking_points(rankings, totals, identity) | price_points(rankings, listings)
    if gateway_labs and gateway_models:
        points |= gateway_points(gateway_labs, gateway_models)
    if downloads:
        points |= download_points(downloads)
    if region_trend:
        points |= region_points(region_trend)
    series = {
        metric: pack(p)
        for metric, p in points.items()
        if any(v is not None for by_day in p.values() for v in by_day.values())
    }

    models = _current_models(series, identity, catalog)
    ranked_as_of = series["model.token_share"]["end"]
    current_providers = []
    for p in providers["providers"]:
        own = [m for m in models if m["provider_id"] == p["id"]]
        cells = _cells(series, "provider", p["id"]) | _poll_cells(poll, p["id"]) | _provider_facts(own, ranked_as_of)
        if cells:
            current_providers.append({"id": p["id"], "name": p["name"], "metrics": cells})
    current = {
        "generated_at": generated_at,
        "market": _cells(series, "market", "all"),
        "providers": current_providers,
        "models": models,
        "regions": [
            {"id": r, "metrics": _cells(series, "region", r)}
            for r in series.get("region.pypi_downloads", {"series": {}})["series"]
        ],
        "countries": _current_countries(adoption, usage, sdk_geo),
    }
    return series, current

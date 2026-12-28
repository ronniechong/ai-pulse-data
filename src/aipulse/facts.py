"""Deterministic diff engine over rankings history -> facts.json.

No LLM here. Every number in commentary.py's prompt must trace back to a
field this module computed, so entity/number validation downstream has
something concrete to check against. This module implements the
definitions for new entrant/dropout, records, and provider share.
"""

from datetime import UTC, datetime

from aipulse.providers import OTHER_PROVIDER_KEY, resolve_provider

# Tolerance windows for locating a "7 days ago" / "30 days ago" comparison
# snapshot when a day was skipped (degraded source) — closest date within
# the window wins; outside the window the delta is null, not guessed.
_WINDOW_7D = (5, 9)
_WINDOW_30D = (26, 34)

# Minimum token-share improvement (percentage points, absolute) required for
# an all-time-high to count as a "record" rather than a trivial epsilon beat
# — without this, a model in a slow monotonic uptrend re-sets its own record
# every single day, making every day "big_day" and every headline the same.
_RECORD_MARGIN = 0.003

_ACTIVITY_WINDOW = 90
_ACTIVITY_MIN_DAYS = 30


def _index_by_model(snapshot: dict) -> dict[str, dict]:
    return {m["model"]: m for m in snapshot["models"]}


def _find_comparison(history: list[tuple[str, dict]], today_date: str, lo_days: int, hi_days: int):
    """Nearest snapshot whose date falls `lo_days`..`hi_days` before today_date."""
    today_d = datetime.fromisoformat(today_date).date()
    best = None
    best_diff = None
    for date_str, snapshot in history:
        d = datetime.fromisoformat(date_str).date()
        age = (today_d - d).days
        if lo_days <= age <= hi_days:
            diff = abs(age - (lo_days + hi_days) / 2)
            if best is None or diff < best_diff:
                best, best_diff = snapshot, diff
    return best


def _rank_and_share_delta(today_row: dict, compare_row: dict | None) -> tuple[int | None, float | None]:
    if compare_row is None:
        return None, None
    rank_delta = compare_row["rank"] - today_row["rank"]  # positive = moved up
    share_delta = round(today_row["token_share"] - compare_row["token_share"], 6)
    return rank_delta, share_delta


def _compute_movers(today: dict, yesterday: dict | None, d7: dict | None, d30: dict | None) -> list[dict]:
    yesterday_idx = _index_by_model(yesterday) if yesterday else {}
    d7_idx = _index_by_model(d7) if d7 else {}
    d30_idx = _index_by_model(d30) if d30 else {}

    movers = []
    for row in today["models"]:
        model = row["model"]
        if model == OTHER_PROVIDER_KEY:
            continue
        rank_delta_1d, share_delta_1d = _rank_and_share_delta(row, yesterday_idx.get(model))
        rank_delta_7d, share_delta_7d = _rank_and_share_delta(row, d7_idx.get(model))
        rank_delta_30d, share_delta_30d = _rank_and_share_delta(row, d30_idx.get(model))
        movers.append(
            {
                "model": model,
                "provider": resolve_provider(model),
                "rank_today": row["rank"],
                "token_share_today": row["token_share"],
                "rank_delta_1d": rank_delta_1d,
                "token_share_delta_1d": share_delta_1d,
                "rank_delta_7d": rank_delta_7d,
                "token_share_delta_7d": share_delta_7d,
                "rank_delta_30d": rank_delta_30d,
                "token_share_delta_30d": share_delta_30d,
            }
        )
    return movers


def _compute_entrants_and_dropouts(today: dict, yesterday: dict | None) -> tuple[list[dict], list[dict]]:
    if yesterday is None:
        return [], []
    today_models = {m["model"] for m in today["models"]}
    yesterday_models = {m["model"] for m in yesterday["models"]}
    yesterday_idx = _index_by_model(yesterday)
    today_idx = _index_by_model(today)

    entrants = [
        {
            "model": m,
            "provider": resolve_provider(m),
            "rank": today_idx[m]["rank"],
            "token_share": today_idx[m]["token_share"],
        }
        for m in today_models - yesterday_models
        if m != OTHER_PROVIDER_KEY
    ]
    dropouts = [
        {
            "model": m,
            "provider": resolve_provider(m),
            "last_rank": yesterday_idx[m]["rank"],
            "last_token_share": yesterday_idx[m]["token_share"],
        }
        for m in yesterday_models - today_models
        if m != OTHER_PROVIDER_KEY
    ]
    entrants.sort(key=lambda e: e["rank"])
    dropouts.sort(key=lambda d: d["last_rank"])
    return entrants, dropouts


def _record_streaks(history: list[tuple[str, dict]], margin: float) -> dict[str, int]:
    """For each model, the number of consecutive trailing days (ending at the
    last entry in `history`, ascending) it has beaten its own running
    all-time-high token_share by at least `margin`. A day that doesn't beat
    the margin resets that model's streak to 0 rather than ending it forever
    — a real all-time high always resumes counting from the new peak."""
    running_max: dict[str, float] = {}
    streak: dict[str, int] = {}
    for _date_str, snapshot in history:
        for row in snapshot["models"]:
            model = row["model"]
            if model == OTHER_PROVIDER_KEY:
                continue
            prior_max = running_max.get(model)
            if prior_max is not None and row["token_share"] > prior_max + margin:
                streak[model] = streak.get(model, 0) + 1
                running_max[model] = row["token_share"]
            else:
                streak[model] = 0
                running_max[model] = max(prior_max, row["token_share"]) if prior_max is not None else row["token_share"]
    return streak


def _compute_records(
    today: dict, prior_history: list[tuple[str, dict]], streaks: dict[str, int]
) -> list[dict]:
    """prior_history must exclude today. Empty prior_history => no records possible.
    `streaks` comes from `_record_streaks` over the full history including today."""
    if not prior_history:
        return []

    ever_rank1: set[str] = set()
    for _date_str, snapshot in prior_history:
        for row in snapshot["models"]:
            if row["model"] == OTHER_PROVIDER_KEY:
                continue
            if row["rank"] == 1:
                ever_rank1.add(row["model"])

    records = []
    for row in today["models"]:
        model = row["model"]
        if model == OTHER_PROVIDER_KEY:
            continue
        streak_days = streaks.get(model, 0)
        if streak_days > 0:
            records.append(
                {
                    "type": "all_time_token_share",
                    "model": model,
                    "provider": resolve_provider(model),
                    "value": row["token_share"],
                    "streak_days": streak_days,
                }
            )
        if row["rank"] == 1 and model not in ever_rank1:
            records.append(
                {
                    "type": "first_time_rank1",
                    "model": model,
                    "provider": resolve_provider(model),
                    "value": row["token_share"],
                }
            )
    return records


def _provider_shares(snapshot: dict | None) -> dict[str, float]:
    """Token share per provider, excluding the 'other' aggregate row (an
    unlisted-providers bucket, not one real actor) — used for both the
    provider-share leaderboard and the HHI concentration index."""
    if snapshot is None:
        return {}
    totals: dict[str, float] = {}
    for row in snapshot["models"]:
        if row["model"] == OTHER_PROVIDER_KEY:
            continue
        provider = resolve_provider(row["model"])
        totals[provider] = totals.get(provider, 0.0) + row["token_share"]
    return totals


def _compute_hhi(shares: dict[str, float]) -> float | None:
    """Herfindahl-Hirschman concentration index: sum of squared provider
    shares, 0-1 scale ('other' already excluded by _provider_shares). None
    when there's nothing to compute over (e.g. no comparison snapshot)."""
    if not shares:
        return None
    return round(sum(share**2 for share in shares.values()), 6)


def _compute_concentration(today_shares: dict[str, float], d30_shares: dict[str, float]) -> dict:
    hhi_today = _compute_hhi(today_shares)
    hhi_30d = _compute_hhi(d30_shares)
    hhi_delta_30d = round(hhi_today - hhi_30d, 6) if hhi_today is not None and hhi_30d is not None else None
    return {"hhi_today": hhi_today, "hhi_delta_30d": hhi_delta_30d}


def _compute_provider_share(
    today: dict, yesterday: dict | None, d7: dict | None, d30: dict | None
) -> list[dict]:
    today_shares = _provider_shares(today)
    yesterday_shares = _provider_shares(yesterday)
    d7_shares = _provider_shares(d7)
    d30_shares = _provider_shares(d30)

    def delta(provider: str, comparison: dict[str, float]) -> float | None:
        if provider not in comparison:
            return None
        return round(today_shares[provider] - comparison[provider], 6)

    return [
        {
            "provider": provider,
            "token_share_today": round(share, 6),
            "delta_1d": delta(provider, yesterday_shares),
            "delta_7d": delta(provider, d7_shares),
            "delta_30d": delta(provider, d30_shares),
        }
        for provider, share in sorted(today_shares.items(), key=lambda kv: -kv[1])
    ]


def _compute_provider_share_cumulative(today: dict, max_n: int = 5) -> list[dict]:
    """Combined token share of the top N providers by today's share, for
    N = 2..max_n. Precomputed here so commentary can quote "the top three hold
    X%" verbatim instead of summing shares itself (the LLM does that
    arithmetic unreliably). 'other' excluded, matching the leaderboard and
    HHI."""
    ranked = sorted(_provider_shares(today).items(), key=lambda kv: -kv[1])
    cumulative: list[dict] = []
    running = 0.0
    for i, (_, share) in enumerate(ranked, start=1):
        running += share
        if i < 2:
            continue
        cumulative.append(
            {
                "top_n": i,
                "providers": [p for p, _ in ranked[:i]],
                "token_share": round(running, 6),
            }
        )
        if i >= max_n:
            break
    return cumulative


def _percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    return ordered[int(fraction * (len(ordered) - 1))]


def _compute_activity(history: list[tuple[str, dict]]) -> dict | None:
    """How much usage changed hands since the day before (half the sum of all
    provider share changes), next to what the previous 90 days looked like.
    None when there is too little history to say what is normal."""
    recent = [(d, _provider_shares(snapshot)) for d, snapshot in history[-(_ACTIVITY_WINDOW + 2):]]
    turnover = []
    for (day_before, before), (day, now) in zip(recent, recent[1:], strict=False):
        if (datetime.fromisoformat(day) - datetime.fromisoformat(day_before)).days == 1:
            turnover.append((day, sum(abs(now.get(p, 0) - before.get(p, 0)) for p in now.keys() | before.keys()) / 2))
    if len(turnover) <= _ACTIVITY_MIN_DAYS or turnover[-1][0] != history[-1][0]:
        return None
    earlier = [t for _, t in turnover[:-1]]
    return {
        "turnover_1d": round(turnover[-1][1], 6),
        "typical": round(_percentile(earlier, 0.5), 6),
        "busy": round(_percentile(earlier, 0.9), 6),
    }


def compute_facts(history: list[tuple[str, dict]]) -> dict:
    """history: (date_str, normalized rankings dict) ascending by date, with the
    last entry being "today". Returns the facts.json payload."""
    if not history:
        raise ValueError("compute_facts requires at least today's snapshot")

    today_date, today = history[-1]
    prior_history = history[:-1]

    yesterday = _find_comparison(prior_history, today_date, 1, 1)
    d7 = _find_comparison(prior_history, today_date, *_WINDOW_7D)
    d30 = _find_comparison(prior_history, today_date, *_WINDOW_30D)

    entrants, dropouts = _compute_entrants_and_dropouts(today, yesterday)
    concentration = _compute_concentration(_provider_shares(today), _provider_shares(d30))
    streaks = _record_streaks(history, _RECORD_MARGIN)

    return {
        "date": today_date,
        "generated_at": datetime.now(UTC).isoformat(),
        "rankings": {
            "movers": _compute_movers(today, yesterday, d7, d30),
            "new_entrants": entrants,
            "dropouts": dropouts,
            "records": _compute_records(today, prior_history, streaks),
            "provider_share": _compute_provider_share(today, yesterday, d7, d30),
            "provider_share_cumulative": _compute_provider_share_cumulative(today),
            "concentration": concentration,
            "activity": _compute_activity(history),
        },
    }


def _fixed_threshold_tone(rankings: dict) -> str:
    """Used only when there is too little history for `activity`. A record
    counts toward `big_day` on its first day only: one still being extended is
    real but no longer surprising."""
    if any(r.get("streak_days", 1) <= 1 for r in rankings["records"]):
        return "big_day"
    if any(abs(p["delta_1d"] or 0) >= 0.03 for p in rankings["provider_share"]):
        return "big_day"
    if rankings["records"] or rankings["new_entrants"] or rankings["dropouts"]:
        return "notable"
    if any(abs(m["rank_delta_1d"] or 0) >= 10 for m in rankings["movers"]):
        return "notable"
    if any(abs(m["token_share_delta_1d"] or 0) >= 0.01 for m in rankings["movers"]):
        return "notable"
    return "quiet"


def compute_tone(facts: dict) -> str:
    """Compares the day with the 90 before it, so the label keeps its meaning
    when the market gets busier: `big_day` is busier than nine days in ten (or
    has a first-time #1), `notable` is busier than half of them."""
    rankings = facts["rankings"]
    activity = rankings.get("activity")
    if activity is None:
        return _fixed_threshold_tone(rankings)
    if activity["turnover_1d"] > activity["busy"] or any(r["type"] == "first_time_rank1" for r in rankings["records"]):
        return "big_day"
    return "notable" if activity["turnover_1d"] > activity["typical"] else "quiet"

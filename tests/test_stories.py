from aipulse.contract import pack
from aipulse.facts import _compute_activity, compute_tone
from aipulse.pipeline import add_stories
from aipulse.providers import provider_id
from aipulse.stories import Context, display_name, find_stories, usd

DAY, BEFORE, WEEK = "2026-12-20", "2026-12-19", "2026-12-13"
OLD, NEW = "lab/m-flash-20261001", "lab/m-flash-20261215"


def context(models, providers=None, volume=None, listings=None):
    """`models`: {slug: {day: (rank, share)}}. Provider shares are summed from them."""
    if providers is None:
        providers = {}
        for slug, days in models.items():
            for day, (_, share) in days.items():
                by_day = providers.setdefault(provider_id(slug), {})
                by_day[day] = by_day.get(day, 0) + share
    series = {
        "model.token_share": pack({m: {d: v[1] for d, v in days.items()} for m, days in models.items()}),
        "model.rank": pack({m: {d: v[0] for d, v in days.items()} for m, days in models.items()}),
        "provider.token_share": pack(providers),
        "market.total_tokens": pack({"all": volume or {DAY: 100, WEEK: 100}}),
    }
    return Context(series, {}, provider_id, {"lab": "Lab", "rival": "Rival"}, listings)


def steady(rank, share):
    return {d: (rank, share) for d in (WEEK, "2026-12-18", BEFORE, DAY)}


def test_quiet_day_has_one_steady_story():
    [story] = find_stories(context({"lab/a": steady(1, 0.5), "rival/b": steady(2, 0.3)}), DAY)
    assert story["type"] == "steady"
    assert story["headline"] == "Lab still leads with 50.0% of tokens"


def test_provider_move_names_the_replacement_without_claiming_a_cause():
    models = {
        OLD: {WEEK: (1, 0.3), BEFORE: (2, 0.1), DAY: (2, 0.1)},
        NEW: {BEFORE: (1, 0.4), DAY: (1, 0.4)},
        "rival/b": {WEEK: (2, 0.4), BEFORE: (3, 0.2), DAY: (3, 0.2)},
    }
    listings = {"series": {OLD: [["2026-12-01", 0.15, 0.15, None, None, None],
                                 ["2026-12-16", None, None, None, None, None]],
                           NEW: [["2026-12-16", 0.04, 0.04, None, None, None]]}}
    lead = find_stories(context(models, listings=listings), DAY)[0]
    assert lead["headline"] == "Lab climbs 20.0 points in a week to 50.0% of tokens"
    assert lead["text"] == "Lab went from 30.0% to 50.0% of tokens in a week. Rival lost the most (20.0 points)."
    assert lead["context"].endswith("The newer one lists at $0.04 per 1M tokens, against $0.15.")
    assert "because" not in lead["context"]


def test_falls_are_stories_too():
    models = {"lab/a": {WEEK: (1, 0.6), BEFORE: (1, 0.45), DAY: (1, 0.45)}, "rival/b": steady(2, 0.2)}
    lead = find_stories(context(models), DAY)[0]
    assert lead["headline"] == "Lab slips 15.0 points in a week to 45.0% of tokens"


def test_vanishing_unnamed_model_never_leads():
    models = {"lab/a": steady(1, 0.5), "stealth/x": {WEEK: (2, 0.3), BEFORE: (2, 0.3)}}
    assert all(s["provider_ids"][:1] != ["stealth"] for s in find_stories(context(models), DAY))


def test_provider_leaving_the_top_50_is_not_called_zero():
    models = {"lab/a": steady(1, 0.5), "rival/b": {WEEK: (2, 0.3)}}
    lead = find_stories(context(models), DAY)[0]
    assert lead["headline"] == "Rival slips 30.0 points in a week"
    assert " 0.0%" not in lead["text"]


def test_new_leader_and_repeat_scores_lower():
    models = {"lab/a": {WEEK: (1, 0.4), BEFORE: (1, 0.4), DAY: (2, 0.4), "2026-12-21": (2, 0.4)},
              "rival/b": {WEEK: (2, 0.39), BEFORE: (2, 0.39), DAY: (1, 0.41), "2026-12-21": (1, 0.41)}}
    ctx = context(models)
    lead = find_stories(ctx, DAY)[0]
    assert (lead["type"], lead["is_new"]) == ("new_top_provider", True)
    assert "new_top_provider" not in {s["type"] for s in find_stories(ctx, "2026-12-21")}


def test_volume_change_is_marked_as_relative():
    ctx = context({"lab/a": steady(1, 0.5)}, volume={WEEK: 50e12, DAY: 40e12})
    story = next(s for s in find_stories(ctx, DAY) if s["type"] == "volume")
    assert story["headline"] == "Total usage is 20% lower than a week ago"
    assert story["relative_changes"] == ["20%"]


def price_stories(*prices, end="2026-12-21"):
    """`prices`: the daily listed price, the last one being the morning after DAY."""
    first = 21 - len(prices) + 1
    rows = [[f"2026-12-{first + i:02d}", p, p, None, None, None] for i, p in enumerate(prices)]
    changes = [r for i, r in enumerate(rows) if i == 0 or r[1:] != rows[i - 1][1:]]
    listings = {"end": end, "series": {"lab/a": changes}}
    return [s for s in find_stories(context({"lab/a": steady(1, 0.5)}, listings=listings), DAY) if s["type"] == "price"]


def test_price_change_is_told_once_after_holding_three_days():
    [story] = price_stories(1, 1, 1, 1, 0.5, 0.5, 0.5)
    assert story["headline"] == "A is now listed at a lower price"
    assert story["text"].startswith("OpenRouter lists it at $0.50 per 1M tokens, against $1.00 before.")
    assert price_stories(1, 1, 1, 1, 1, 0.5, 0.5) == []
    assert price_stories(1, 1, 1, 0.5, 0.5, 0.5, 0.5) == []
    assert price_stories(1, 1, 1, 1, 0.95, 0.95, 0.95) == []


def test_price_flicker_is_not_a_change():
    assert price_stories(1, 1, 1, 1, 1, 2, 1, 1, 1) == []
    assert price_stories(1, 1, 1, 1, 0.5, 1, 0.5) == []
    # A short-lived price is not quoted as the old one.
    assert "against $1.00 before" in price_stories(1, 1, 1, 1, 3, 0.5, 0.5, 0.5)[0]["text"]
    assert price_stories(1, 0.5, 0.5, 0.5) == []


def test_price_change_needs_a_current_catalog_and_a_listing():
    assert price_stories(1, 1, 1, 1, 0.5, 0.5, 0.5, end="2026-12-20") == []
    assert price_stories(1, 1, 1, None, 0.5, 0.5, 0.5) == []
    assert price_stories(1, 1, 1, 1, None, None, None) == []


def test_names_and_prices_read_well():
    assert display_name("openai/gpt-5.6-sol-pro-20260709:free") == "GPT 5.6 Sol Pro"
    assert [usd(p) for p in (0, 0.04, 0.047, 1.5)] == ["free", "$0.04", "$0.047", "$1.50"]


def snapshots(shares):
    return [(f"2026-{1 + i // 28:02d}-{1 + i % 28:02d}", {"models": [
        {"model": "a/x", "rank": 1, "token_share": s}, {"model": "b/y", "rank": 2, "token_share": 1 - s}]})
        for i, s in enumerate(shares)]


def test_activity_needs_history_then_measures_turnover():
    assert _compute_activity(snapshots([0.5, 0.6])) is None
    # Dates skip the end of each month, so only consecutive days are compared.
    activity = _compute_activity(snapshots([0.5, 0.51] * 30 + [0.6]))
    assert activity["typical"] == 0.01
    assert round(activity["turnover_1d"], 6) == 0.09


def tone(turnover, records=()):
    activity = {"turnover_1d": turnover, "typical": 0.05, "busy": 0.1}
    return compute_tone({"rankings": {"activity": activity, "records": list(records)}})


def test_tone_is_relative_to_recent_days():
    assert [tone(t) for t in (0.04, 0.06, 0.11)] == ["quiet", "notable", "big_day"]
    assert tone(0.01, [{"type": "first_time_rank1"}]) == "big_day"
    assert tone(0.01, [{"type": "all_time_token_share"}]) == "quiet"


def test_add_stories_adds_names_for_models_in_the_facts():
    rankings = {"movers": [{"model": "lab/a"}], "new_entrants": [], "dropouts": [{"model": "lab/gone-20260101"}]}
    facts = add_stories({"date": DAY, "rankings": rankings}, context({"lab/a": steady(1, 0.5)}))
    assert facts["model_names"] == {"lab/a": "A", "lab/gone-20260101": "Gone"}
    assert facts["stories"][0]["type"] == "steady"

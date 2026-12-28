"""Fixed rules that find and rank the day's stories.

The rules decide what the story is and compute every figure in it; the LLM
only words the result. Each story carries finished sentences (used as they are
when the LLM is unavailable) and the evidence to chart beside it.

Comparisons use the same weekday a week earlier, because usage follows a
weekly rhythm. Changes in a share are always given in points. The one figure
given as a relative percentage is a change in total volume, and those are
listed in `relative_changes` so validation can tell the two apart.
"""

import re
from collections.abc import Callable
from datetime import date, timedelta

from aipulse.contract import blended_price
from aipulse.facts import _RECORD_MARGIN
from aipulse.listing_history import values_on

_PROVIDER_MOVE = 0.05  # half of all days have a weekly move of 9 points or more
_PRICE_CHANGE = 0.1
_PRICE_HELD_DAYS = 3  # listed prices often flicker for a day or two
# OpenRouter's label for unreleased models. One vanishing usually means it was
# published under its maker's name, so its fall is never the story.
_UNNAMED = "stealth"
_VOLUME_CHANGE = 0.15
_LAUNCH_DAYS = 14
_LAUNCH_SHARE = 0.01
_REPLACED_WITHIN_DAYS = 45
_NOTABLE_MODEL_SHARE = 0.02
_REPRICED_MODEL_SHARE = 0.005
_REPEAT_WEIGHT = 0.6  # a story already true yesterday ranks below a fresh one
_MAX_STORIES = 4
_SCOPE = "This is OpenRouter traffic, not all AI use."

_RELEASE_RE = re.compile(r"-(\d{4})(\d{2})(\d{2})(?::|$)")


def pct(share: float) -> str:
    return f"{share * 100:.1f}%"


def points(change: float) -> str:
    return f"{abs(change) * 100:.1f} points"


def usd(price: float) -> str:
    if price == 0:
        return "free"
    return f"${price:.2f}" if price >= 0.1 else f"${float(f'{price:.2g}')}"


def _shift(day: str, days: int) -> str:
    return (date.fromisoformat(day) + timedelta(days=days)).isoformat()


def release_date(slug: str) -> str | None:
    match = _RELEASE_RE.search(slug)
    if not match:
        return None
    try:
        return date(*map(int, match.groups())).isoformat()
    except ValueError:
        return None


def display_name(slug: str) -> str:
    """Readable name for a model that has left the catalog."""
    words = _release_line(slug).split("/", 1)[-1].split("-")
    return " ".join(w.upper() if w in ("gpt", "glm", "oss") else w[:1].upper() + w[1:] for w in words)


def _release_line(slug: str) -> str:
    """The part of a slug shared by successive releases of the same model."""
    return re.sub(r"-\d{8}.*$", "", slug)


class Context:
    """Read access to the packed series (see contract.py), by day."""

    def __init__(self, series: dict[str, dict], names: dict[str, str], provider_of: Callable[[str], str],
                 provider_names: dict[str, str], listings: dict | None = None):
        self.series = series
        self.names = names
        self.provider_of = provider_of
        self.provider_names = provider_names
        self.listings = listings or {"series": {}}

    def value(self, metric: str, entity: str, day: str) -> float | None:
        packed = self.series[metric]
        s = packed["series"].get(entity)
        if s is None:
            return None
        i = (date.fromisoformat(day) - date.fromisoformat(packed["start"])).days - s["from"]
        return s["values"][i] if 0 <= i < len(s["values"]) else None

    def on(self, metric: str, day: str) -> dict[str, float]:
        """Every entity with a value that day."""
        out = {e: self.value(metric, e, day) for e in self.series[metric]["series"]}
        return {e: v for e, v in out.items() if v is not None}

    def best_before(self, entity: str, day: str) -> float | None:
        s = self.series["model.token_share"]["series"][entity]
        start = date.fromisoformat(self.series["model.token_share"]["start"])
        n = (date.fromisoformat(day) - start).days - s["from"]
        return max((v for v in s["values"][:max(n, 0)] if v is not None), default=None)

    def model(self, slug: str) -> str:
        return self.names.get(slug) or display_name(slug)

    def provider(self, pid: str) -> str:
        return self.provider_names.get(pid, pid)

    def price(self, slug: str) -> float | None:
        """Latest known list price, including for a release since delisted."""
        for row in reversed(self.listings["series"].get(slug, [])):
            price = blended_price(row[1], row[2])
            if price is not None:
                return price
        return None


def _story(id_: str, score: float, headline: str, text: str, *, caveat: str = _SCOPE, context: str | None = None,
           metric: str, entities: list[str], start: str, end: str, providers: list[str],
           models: list[str] | None = None, relative_changes: list[str] | None = None) -> dict:
    return {
        "id": id_,
        "type": id_.split(":", 1)[0],
        "score": round(score, 3),
        "headline": headline,
        "text": text,
        "context": context,
        "caveat": caveat,
        "provider_ids": providers,
        "models": models or [],
        "evidence": {"metric": metric, "entities": entities, "from": start, "to": end},
        "relative_changes": relative_changes or [],
    }


def _replacement_context(ctx: Context, pid: str, day: str, before: str) -> tuple[str | None, list[str]]:
    """For a provider that gained: the new release behind it and the one it is
    replacing. States facts side by side and claims no cause."""
    now, then = ctx.on("model.token_share", day), ctx.on("model.token_share", before)
    change = {m: now.get(m, 0) - then.get(m, 0) for m in now.keys() | then.keys() if ctx.provider_of(m) == pid}
    if not change:
        return None, []
    new = max(change, key=lambda m: change[m])
    released = release_date(new)
    if change[new] <= 0 or not released or released < _shift(day, -_REPLACED_WITHIN_DAYS):
        return None, []
    older = [
        m for m in change
        if m != new and _release_line(m) == _release_line(new) and change[m] < 0 and (release_date(m) or "") < released
    ]
    text = f"Most of the gain is {ctx.model(new)}, which is now at {pct(now[new])}."
    if not older:
        return text, [new]
    old = min(older, key=lambda m: change[m])
    text += f" {ctx.model(old)} fell {points(change[old])} over the same time."
    new_price, old_price = ctx.price(new), ctx.price(old)
    if new_price is not None and old_price is not None and new_price != old_price:
        text += f" The newer one lists at {usd(new_price)} per 1M tokens, against {usd(old_price)}."
    return text, [new, old]


def _provider_moves(ctx: Context, day: str, days: int) -> list[dict]:
    before = _shift(day, -days)
    period = "week" if days == 7 else "day"
    now, then = ctx.on("provider.token_share", day), ctx.on("provider.token_share", before)
    if not then:
        return []
    change = {p: now.get(p, 0) - then.get(p, 0) for p in now.keys() | then.keys()}
    stories, told = [], set()
    for pid in sorted(change, key=lambda p: (-abs(change[p]), p)):
        move = change[pid]
        if abs(move) < _PROVIDER_MOVE:
            break
        if pid in told or pid == _UNNAMED:
            continue
        up, name = move > 0, ctx.provider(pid)
        other = min(change, key=lambda p: (change[p], p)) if up else max(change, key=lambda p: (change[p], p))
        told |= {pid, other}
        here, was = now.get(pid, 0), then.get(pid, 0)
        if was and here:
            text = f"{name} went from {pct(was)} to {pct(here)} of tokens in a {period}."
        elif here:
            text = f"{name} had no model in the top 50 a {period} earlier."
        else:
            text = f"{name} had {pct(was)} of tokens a {period} earlier and now has no model in the top 50."
        if (change[other] > 0) != up:
            text += f" {ctx.provider(other)} {'lost' if up else 'gained'} the most ({points(change[other])})."
        context, models = _replacement_context(ctx, pid if up else other, day, before)
        verb = "climbs" if up else "slips"
        stories.append(_story(
            f"provider_{period}:{pid}:{'up' if up else 'down'}", abs(move) / _PROVIDER_MOVE,
            f"{name} {verb} {points(move)} in a {period}" + (f" to {pct(here)} of tokens" if here else ""), text,
            context=context,
            metric="provider.token_share", entities=[pid, other], start=_shift(day, -29), end=day,
            providers=[pid, other], models=models,
        ))
    return stories


def _new_leader(ctx: Context, day: str) -> list[dict]:
    before = _shift(day, -1)
    stories = []
    ranks, ranks_before = ctx.on("model.rank", day), ctx.on("model.rank", before)
    top = min(ranks, key=lambda m: ranks[m], default=None)
    top_before = min(ranks_before, key=lambda m: ranks_before[m], default=None)
    if top and top_before and top != top_before:
        share = ctx.value("model.token_share", top, day)
        stories.append(_story(
            f"new_top_model:{top}", 3,
            f"{ctx.model(top)} takes first place from {ctx.model(top_before)}",
            f"{ctx.model(top)} is the most used model, with {pct(share)} of tokens. "
            f"{ctx.model(top_before)} led the day before.",
            metric="model.token_share", entities=[top, top_before], start=_shift(day, -29), end=day,
            providers=[ctx.provider_of(top)], models=[top, top_before],
        ))
    shares, shares_before = ctx.on("provider.token_share", day), ctx.on("provider.token_share", before)
    lead = max(shares, key=lambda p: shares[p], default=None)
    lead_before = max(shares_before, key=lambda p: shares_before[p], default=None)
    if lead and lead_before and lead != lead_before:
        stories.append(_story(
            f"new_top_provider:{lead}", 4,
            f"{ctx.provider(lead)} overtakes {ctx.provider(lead_before)} as the most used provider",
            f"{ctx.provider(lead)} has {pct(shares[lead])} of tokens and {ctx.provider(lead_before)} has "
            f"{pct(shares.get(lead_before, 0))}.",
            metric="provider.token_share", entities=[lead, lead_before], start=_shift(day, -29), end=day,
            providers=[lead, lead_before],
        ))
    return stories


def _launches(ctx: Context, day: str) -> list[dict]:
    stories = []
    for slug, share in ctx.on("model.token_share", day).items():
        released = release_date(slug)
        if share < _LAUNCH_SHARE or not released or not _shift(day, -_LAUNCH_DAYS) <= released <= day:
            continue
        pid, rank = ctx.provider_of(slug), ctx.value("model.rank", slug, day)
        age = (date.fromisoformat(day) - date.fromisoformat(released)).days
        when = "today" if age == 0 else f"{age} day{'s' if age > 1 else ''} ago"
        stories.append(_story(
            f"launch:{slug}", min(1 + share / 0.05, 2.5) * (1 - age / (2 * _LAUNCH_DAYS)),
            f"{ctx.model(slug)} is at #{rank}, {'on release day' if age == 0 else 'released ' + when}",
            f"{ctx.provider(pid)}'s new model has {pct(share)} of tokens.",
            metric="model.token_share", entities=[slug], start=max(released, _shift(day, -29)), end=day,
            providers=[pid], models=[slug],
        ))
    return stories


def _records(ctx: Context, day: str) -> list[dict]:
    stories = []
    for slug, share in ctx.on("model.token_share", day).items():
        best = ctx.best_before(slug, day)
        if share < _NOTABLE_MODEL_SHARE or best is None or share <= best + _RECORD_MARGIN:
            continue
        stories.append(_story(
            f"record:{slug}", min(share / 0.05, 1.5),
            f"{ctx.model(slug)} reaches its highest share yet, {pct(share)}",
            f"Its previous best was {pct(best)}.",
            metric="model.token_share", entities=[slug], start=_shift(day, -89), end=day,
            providers=[ctx.provider_of(slug)], models=[slug],
        ))
    return stories


def _volume(ctx: Context, day: str) -> list[dict]:
    now = ctx.value("market.total_tokens", "all", day)
    then = ctx.value("market.total_tokens", "all", _shift(day, -7))
    if not now or not then or abs(change := now / then - 1) < _VOLUME_CHANGE:
        return []
    size = f"{abs(change) * 100:.0f}%"
    word = "higher" if change > 0 else "lower"
    return [_story(
        f"volume:{word}", min(abs(change) / _VOLUME_CHANGE, 2),
        f"Total usage is {size} {word} than a week ago",
        f"OpenRouter handled {now / 1e12:.1f} trillion tokens, against {then / 1e12:.1f} trillion on the same day "
        f"last week.",
        metric="market.total_tokens", entities=["all"], start=_shift(day, -29), end=day, providers=[],
        relative_changes=[size],
    )]


def _settled_price_change(ctx: Context, slug: str, seen: str) -> tuple[float, float] | None:
    """(old, new) if a new price has just held for _PRICE_HELD_DAYS snapshots,
    `seen` being the latest. The listed price often flickers for a day or two,
    so a return to a price from the week before is not a change, and the old
    price must have been held as well."""

    def price(days_back: int) -> float | None:
        values = values_on(ctx.listings, slug, _shift(seen, -days_back))
        return blended_price(values["price_input"], values["price_output"]) if values else None

    def moved(old: float, new: float) -> bool:
        return abs(new - old) >= _PRICE_CHANGE * old if old else new != old

    new = price(0)
    held = [price(i) for i in range(_PRICE_HELD_DAYS)]
    before = [p for i in range(7) if (p := price(_PRICE_HELD_DAYS + i)) is not None]
    if new is None or any(p is None or moved(p, new) for p in held) or not before:
        return None
    old = max(before, key=before.count)
    if not old or before.count(old) < _PRICE_HELD_DAYS or not all(moved(p, new) for p in before):
        return None
    # The day before the new price began must be listed, or this is a relisting.
    return (old, new) if price(_PRICE_HELD_DAYS) is not None else None


def _price_changes(ctx: Context, day: str) -> list[dict]:
    """The most used model with a settled price change. OpenRouter's listed
    price can move without the maker announcing anything, so this never says who
    did it. The catalog is read the morning after the ranking day it goes with."""
    seen = _shift(day, 1)
    if seen > (ctx.listings.get("end") or ""):
        return []
    changed = [
        (share, slug, *change)
        for slug, share in ctx.on("model.token_share", day).items()
        if share >= _REPRICED_MODEL_SHARE and (change := _settled_price_change(ctx, slug, seen))
    ]
    if not changed:
        return []
    share, slug, old, new = max(changed)
    start = max(_shift(seen, -_PRICE_HELD_DAYS - 6), ctx.listings["series"][slug][0][0])
    return [_story(
        f"price:{slug}", 0.9 + min(share / 0.1, 0.6),
        f"{ctx.model(slug)} is now listed at a {'lower' if new < old else 'higher'} price",
        f"OpenRouter lists it at {usd(new)} per 1M tokens, against {usd(old)} before. It has {pct(share)} of tokens.",
        caveat="List price at 3 input tokens to 1 output token. Customers may pay less.",
        metric="model.price_input", entities=[slug], start=start, end=seen,
        providers=[ctx.provider_of(slug)], models=[slug],
    )]


def _money_split(ctx: Context, day: str) -> list[dict]:
    """Always true for long stretches, so it only ever fills a spare slot."""
    leaders = []
    for metric in ("provider.gateway_token_share", "provider.gateway_spend_share"):
        if metric not in ctx.series:
            return []
        days = [_shift(day, -i) for i in range(7)]
        mean = {
            e: sum(v) / 7
            for e in ctx.series[metric]["series"]
            if len(v := [x for d in days if (x := ctx.value(metric, e, d)) is not None]) == 7
        }
        if not mean:
            return []
        lead = max(mean, key=lambda e: mean[e])
        leaders.append((lead, mean))
    (most_used, tokens), (most_paid, spend) = leaders
    if most_used == most_paid or most_used not in spend or most_paid not in tokens:
        return []
    return [_story(
        f"money_split:{most_used}:{most_paid}", 0.4,
        f"{ctx.provider(most_used)} handles the most tokens, but {ctx.provider(most_paid)} takes the most money",
        f"On Vercel over the past week, {ctx.provider(most_used)} had {pct(tokens[most_used])} of tokens and "
        f"{pct(spend[most_used])} of spend. {ctx.provider(most_paid)} had {pct(tokens[most_paid])} of tokens and "
        f"{pct(spend[most_paid])} of spend.",
        caveat="Vercel AI Gateway only. Spend is estimated by Vercel from list prices.",
        metric="provider.gateway_spend_share", entities=[most_paid, most_used], start=_shift(day, -89), end=day,
        providers=[most_used, most_paid],
    )]


def _steady(ctx: Context, day: str) -> list[dict]:
    shares = ctx.on("provider.token_share", day)
    if not shares:
        return []
    lead = max(shares, key=lambda p: shares[p])
    return [_story(
        f"steady:{lead}", 0.5,
        f"{ctx.provider(lead)} still leads with {pct(shares[lead])} of tokens",
        f"No provider moved {_PROVIDER_MOVE * 100:.0f} points or more in the past week.",
        metric="provider.token_share", entities=[lead], start=_shift(day, -29), end=day, providers=[lead],
    )]


def _candidates(ctx: Context, day: str) -> list[dict]:
    moves = _provider_moves(ctx, day, 7)
    found = [*moves, *_provider_moves(ctx, day, 1), *_new_leader(ctx, day), *_launches(ctx, day), *_records(ctx, day), *_volume(ctx, day),
             *_price_changes(ctx, day), *_money_split(ctx, day)]
    return found if moves else [*found, *_steady(ctx, day)]


def find_stories(ctx: Context, day: str) -> list[dict]:
    """Up to _MAX_STORIES, best first; the first one is the lead."""
    yesterday = {s["id"] for s in _candidates(ctx, _shift(day, -1))}
    stories = _candidates(ctx, day)
    for s in stories:
        s["is_new"] = s["id"] not in yesterday
        if not s["is_new"]:
            s["score"] = round(s["score"] * _REPEAT_WEIGHT, 3)
    stories.sort(key=lambda s: (-s["score"], s["id"]))
    picked: list[dict] = []
    for s in stories:
        # One story per model and per leading provider, so four slots do not
        # all describe the same event.
        lead = s["provider_ids"][:1]
        if s["type"] != "money_split" and any(
            set(s["models"]) & set(p["models"]) or (lead and lead == p["provider_ids"][:1]) for p in picked
        ):
            continue
        picked.append(s)
        if len(picked) == _MAX_STORIES:
            break
    return picked

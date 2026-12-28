"""Facts-only LLM narration, with a deterministic template fallback that is
always schema-valid on its own. See prompts/{COMMENTARY_PROMPT_VERSION}.md for
the active prompt and the validation rationale below.
"""

import json
import math
import re
import sys
from datetime import UTC, datetime

import requests
from pydantic import ValidationError

from aipulse import notify, spend_ledger, tracing
from aipulse.config import (
    COMMENTARY_ENABLED,
    COMMENTARY_MAX_RETRIES,
    COMMENTARY_MODEL,
    COMMENTARY_PROMPT_VERSION,
    OPENROUTER_API_KEY,
    OPENROUTER_CHAT_URL,
    REPO_ROOT,
    SPEND_CAP_USD_PER_MONTH,
)
from aipulse.errors import CommentaryError
from aipulse.facts import compute_tone
from aipulse.schemas import CommentaryOutput
from aipulse.stories import display_name, pct, points

_TIMEOUT = 30
_PROMPT_PATH = REPO_ROOT / "prompts" / f"{COMMENTARY_PROMPT_VERSION}.md"

_MODEL_MENTION_RE = re.compile(r"[A-Za-z0-9][\w.\-]*/[\w.\-:]+")
_PERCENT_MENTION_RE = re.compile(r"(\d+(?:\.\d+)?)\s?%")
_POINTS_MENTION_RE = re.compile(r"(\d+(?:\.\d+)?)[\s-]?(?:percentage[\s-])?(?:points?|pts?|pp)\b", re.IGNORECASE)

# "slipped 3.7%" or "a 3.7% drop": a percentage used as the size of a change.
# "climbed to 56.1%" and "from 40% to 56%" give a level, and do not match.
_CHANGE_WORDS = (
    r"(?:up|down|higher|lower|gain(?:s|ed|ing)?|los(?:es|ing)|lost|fell|falls?|falling|drop(?:s|ped|ping)?|"
    r"slip(?:s|ped|ping)?|slid(?:es?|ing)?|rose|rises?|rising|climb(?:s|ed|ing)?|jump(?:s|ed|ing)?|shed(?:s|ding)?|"
    r"add(?:s|ed|ing)|grew|grows?|growing|surg(?:es?|ed|ing)|soar(?:s|ed|ing)?|sank|sinks?|tumbl(?:es?|ed|ing)|"
    r"swell(?:s|ed|ing)?|increas(?:es?|ed|ing)|decreas(?:es?|ed|ing)|declin(?:es?|ed|ing)|dip(?:s|ped|ping)?|"
    r"plung(?:es?|ed|ing)|gave back|gives back)"
)
_CHANGE_NOUNS = (
    r"(?:gain|loss|fall|drop|slip|slide|rise|climb|jump|increase|decrease|decline|dip|surge|hit|swing|tumble|plunge)s?"
)
_CHANGE_PERCENT_RE = re.compile(
    rf"\b{_CHANGE_WORDS}\s+(?:(?:by|a|an|another|about|around|roughly|nearly|almost|over|some|just)\s+)*"
    rf"(\d+(?:\.\d+)?)\s?%"
    rf"|(\d+(?:\.\d+)?)\s?%\s+(?:(?:token|share|daily|weekly|monthly|one-day|single-day)\s+)*{_CHANGE_NOUNS}\b"
    rf"|(?<![\w.])[+\-−](\d+(?:\.\d+)?)\s?%",
    re.IGNORECASE,
)
_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*")
_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*\n?(.*?)\n?```$", re.DOTALL)

# Trailing modifiers a faithful narration commonly drops because the LLM
# judges them incidental detail rather than part of the model's "name":
# a release-date suffix ('-20260709') or a variant tag (':free'). Generate
# every combination so the allowed-entity set anticipates this class of
# false positive instead of getting patched one incident at a time.
_DATE_SUFFIX_RE = re.compile(r"-\d{8}$")
_VARIANT_TAG_RE = re.compile(r":[\w.\-]+$")


def _slug_variants(slug: str) -> set[str]:
    no_tag = _VARIANT_TAG_RE.sub("", slug)
    return {slug, no_tag, _DATE_SUFFIX_RE.sub("", slug), _DATE_SUFFIX_RE.sub("", no_tag)}


def _strip_code_fence(content: str) -> str:
    """Some models wrap JSON in a ```json fence even with response_format
    json_object requested (observed live via OpenRouter's Bedrock-routed
    Claude Haiku) — strip it before parsing rather than failing outright."""
    match = _CODE_FENCE_RE.match(content.strip())
    return match.group(1) if match else content


def _fmt_pct(value: float) -> set[str]:
    # 2dp included because the LLM reliably outputs the same precision it sees
    # in facts (which carries ~6 significant digits) rather than pre-rounding
    # itself — observed live: faithful figures like 20.19% were rejected for
    # only existing in 1dp/0dp form.
    # Also include the truncated (floored) 1dp/0dp forms: the LLM sometimes
    # cuts a figure short instead of rounding it (observed live 2026-09-10:
    # "50.9%" for a 0.509524 share that rounds to 51.0%). ±0.05pp slack,
    # negligible against fabrication detection.
    scaled = value * 100
    return {
        f"{scaled:.0f}",
        f"{scaled:.1f}",
        f"{scaled:.2f}",
        f"{math.floor(scaled * 10) / 10:.1f}",
        f"{math.floor(scaled):.0f}",
    }


def _load_system_prompt() -> str:
    text = _PROMPT_PATH.read_text()
    start = text.index("## System instructions") + len("## System instructions")
    end = text.index("## User message template")
    return text[start:end].strip()


def _direction(change: float | None) -> str | None:
    if change is None:
        return None
    if abs(change) < 0.0005:
        return "unchanged"
    return f"{'up' if change > 0 else 'down'} {points(change)}"


def _ranks(change: int | None) -> str | None:
    if change is None:
        return None
    if change == 0:
        return "unchanged"
    return f"{'up' if change > 0 else 'down'} {abs(change)} place{'s' if abs(change) > 1 else ''}"


def build_brief(facts: dict) -> dict:
    """What the LLM sees: finished figures with their units, and readable
    names. Raw fractions invite unit mistakes (a -0.037 change in share
    written as "down 3.7%"), so none are passed on."""
    rankings = facts["rankings"]
    names = facts.get("model_names", {})

    def name(model: str) -> str:
        return names.get(model) or display_name(model)

    def listed(rows: list[dict], rank_key: str) -> dict:
        first = sorted(rows, key=lambda r: r[rank_key])[:5]
        return {
            "count": len(rows),
            "models": [{"name": name(r["model"]), "provider": r["provider"], "rank": r[rank_key]} for r in first],
        }

    movers = [m for m in rankings["movers"] if m["rank_delta_1d"]]
    return {
        "stories": [
            {k: s[k] for k in ("headline", "text", "context", "caveat") if s.get(k)} for s in facts.get("stories", [])
        ],
        "providers": [
            {
                "name": p["provider"],
                "share_of_tokens": pct(p["token_share_today"]),
                "since_yesterday": _direction(p["delta_1d"]),
                "over_7_days": _direction(p["delta_7d"]),
                "over_30_days": _direction(p["delta_30d"]),
            }
            for p in rankings["provider_share"][:6]
        ],
        "combined_shares": [
            {"providers": c["providers"], "share_of_tokens": pct(c["token_share"])}
            for c in rankings.get("provider_share_cumulative", [])
        ],
        "top_models": [
            {
                "rank": m["rank_today"],
                "name": name(m["model"]),
                "provider": m["provider"],
                "share_of_tokens": pct(m["token_share_today"]),
                "rank_since_yesterday": _ranks(m["rank_delta_1d"]),
            }
            for m in sorted(rankings["movers"], key=lambda m: m["rank_today"])[:8]
        ],
        "biggest_rank_moves_since_yesterday": [
            {"name": name(m["model"]), "provider": m["provider"], "now": m["rank_today"],
             "move": _ranks(m["rank_delta_1d"])}
            for m in sorted(movers, key=lambda m: (-abs(m["rank_delta_1d"]), m["rank_today"]))[:4]
        ],
        "new_in_top_50": listed(rankings["new_entrants"], "rank"),
        "left_top_50": listed(rankings["dropouts"], "last_rank"),
    }


def _render_user_message(facts: dict, tone: str, rejected: str | None = None) -> str:
    message = f"brief:\n{json.dumps(build_brief(facts), indent=1, ensure_ascii=False)}\n\ntone (must match exactly): {tone}"
    if rejected:
        message += f"\n\nYour previous answer was rejected. Fix this and answer again: {rejected}"
    return message


def _collect_allowed_entities(facts: dict) -> tuple[set[str], set[str], set[str]]:
    """Every model name, percentage (a level) and points figure (a change)
    that a faithful commentary could use, derived only from `facts`."""
    rankings = facts["rankings"]
    models: set[str] = set()
    percents: set[str] = set()
    changes: set[str] = set()

    def _add_share(value: float | None) -> None:
        if value is not None:
            percents.update(_fmt_pct(value))

    def _add_change(value: float | None) -> None:
        if value is not None:
            changes.update(_fmt_pct(abs(value)))

    def _add_model(model: str, provider: str | None) -> None:
        models.update(_slug_variants(model))
        # LLM prose commonly recombines facts' own 'provider' display name
        # with the model's slug suffix (e.g. "Moonshot AI/kimi-k3-...")
        # instead of quoting the raw permaslug — a faithful reference to the
        # same facts, so it must validate too, not just the raw slug form.
        if provider and "/" in model:
            suffix = model.split("/", 1)[1]
            models.update(f"{provider}/{v}" for v in _slug_variants(suffix))

    for m in rankings["movers"]:
        _add_model(m["model"], m.get("provider"))
        _add_share(m["token_share_today"])
        for key in ("token_share_delta_1d", "token_share_delta_7d", "token_share_delta_30d"):
            _add_change(m.get(key))
    for e in rankings["new_entrants"]:
        _add_model(e["model"], e.get("provider"))
        _add_share(e["token_share"])
    for d in rankings["dropouts"]:
        _add_model(d["model"], d.get("provider"))
        _add_share(d["last_token_share"])
    for r in rankings["records"]:
        _add_model(r["model"], r.get("provider"))
        _add_share(r["value"])
    for p in rankings["provider_share"]:
        _add_share(p["token_share_today"])
        for key in ("delta_1d", "delta_7d", "delta_30d"):
            _add_change(p.get(key))
    for s in facts.get("stories", []):
        text = _story_text(s)
        percents.update(_PERCENT_MENTION_RE.findall(text))
        changes.update(_POINTS_MENTION_RE.findall(text))

    # The one aggregation a faithful commentary reliably reaches for: the
    # combined share of the top N providers ("the big three now command X%").
    # facts.py precomputes these (`provider_share_cumulative`) so the prompt
    # can tell the LLM to quote them verbatim rather than sum shares itself
    # (which it does unreliably — observed live emitting 53.3% for a real
    # 51.3% sum). Whitelist those exact figures; also keep deriving the
    # descending prefix sums directly as a fallback for older facts payloads
    # and for the rounding the LLM may still apply.
    for entry in rankings.get("provider_share_cumulative", []):
        _add_share(entry.get("token_share"))

    today_shares = sorted(
        (
            p["token_share_today"]
            for p in rankings["provider_share"]
            if p.get("provider") != "other" and p.get("token_share_today") is not None
        ),
        reverse=True,
    )
    running = 0.0
    for share in today_shares:
        running += share
        _add_share(running)

    return models, percents, changes


def _story_text(story: dict) -> str:
    return " ".join(story[k] for k in ("headline", "text", "context", "caveat") if story.get(k))


def _check_numbers(text: str, facts: dict, allowed_models: set[str]) -> list[str]:
    """Any other number (rank, price, count, or a version inside a model name)
    must appear in the brief. Standalone whole numbers up to 10 are let
    through: they are mostly small counts written in passing."""
    known = set(_NUMBER_RE.findall(json.dumps(build_brief(facts), ensure_ascii=False)))
    known |= {n for m in allowed_models for n in _NUMBER_RE.findall(m)}
    for r in facts["rankings"]["records"]:
        known.add(str(r.get("streak_days", 1)))
    for m in facts["rankings"]["movers"]:
        known |= {str(m["rank_today"]), *(str(abs(m[k])) for k in m if k.startswith("rank_delta") and m[k])}
    known |= {str(d["last_rank"]) for d in facts["rankings"]["dropouts"]}
    known |= {"7", "24", "30", "50"}  # "7 days", "24 hours", "30 days", "top 50"
    rest = _POINTS_MENTION_RE.sub(" ", _PERCENT_MENTION_RE.sub(" ", text))
    violations = []
    for match in _NUMBER_RE.finditer(rest):
        number = match.group()
        before = rest[match.start() - 1] if match.start() else " "
        after = rest[match.end()] if match.end() < len(rest) else " "
        standalone = not (before.isalnum() or before in "-$." or after.isalnum())
        if number not in known and not (standalone and number.isdigit() and int(number) <= 10):
            violations.append(f"unverified number referenced: {number}")
    return violations


def validate_entities_and_numbers(parsed: dict, facts: dict) -> list[str]:
    """Every model slug and percentage figure mentioned in the commentary text
    must trace back to `facts`. Approximate for free text (formatting/rounding
    variance, case, and trailing sentence punctuation swept up by the regex),
    but catches fabricated models and made-up figures."""
    allowed_models, allowed_percents, allowed_changes = _collect_allowed_entities(facts)
    allowed_models_lower = {m.lower() for m in allowed_models}
    text = " ".join([parsed["headline"], parsed["summary"], *parsed["highlights"]])

    # Provider display names with a space (e.g. "Moonshot AI", "Zhipu AI")
    # break _MODEL_MENTION_RE, which stops at the first space — it would only
    # ever see the truncated tail ("AI/kimi-k3-...") and reject it as unknown.
    # Mask any literal occurrence of a known full "{provider}/{suffix}" alias
    # first so the regex below never re-derives (and rejects) just its tail.
    masked_text = text
    for alias in sorted(allowed_models, key=len, reverse=True):
        if " " in alias:
            masked_text = re.sub(re.escape(alias), "", masked_text, flags=re.IGNORECASE)

    violations = []
    for match in _MODEL_MENTION_RE.findall(masked_text):
        # LLM prose often narrates a model as "{ProviderDisplayName}/{suffix}"
        # (both fields come straight from facts, just recombined with the
        # provider's display-name casing) rather than quoting the raw slug
        # verbatim — that's a faithful reference, not a fabrication, so match
        # case-insensitively and ignore trailing sentence punctuation the
        # regex's character class happens to include (':', '.').
        candidate = match.rstrip(":.").lower()
        # A faithful narration also drops interior "incidental" segments the
        # LLM judges not part of the name — e.g. an MoE param tag sitting
        # between the base name and the date suffix (observed live 2026-09-10:
        # "nvidia/nemotron-3-super-120b" for the real
        # "nvidia/nemotron-3-super-120b-a12b-20230311:free"). Accept a mention
        # that is a real slug truncated at a '-'/':' boundary; a fabricated
        # model is astronomically unlikely to also be a prefix of a real one.
        if candidate not in allowed_models_lower and not any(
            allowed.startswith(candidate + "-") or allowed.startswith(candidate + ":")
            for allowed in allowed_models_lower
        ):
            violations.append(f"unknown model referenced: {match!r}")
    for match in _PERCENT_MENTION_RE.findall(text):
        if match not in allowed_percents:
            violations.append(f"unverified percentage referenced: {match}%")
    for match in _POINTS_MENTION_RE.findall(text):
        if match not in allowed_changes:
            violations.append(f"unverified change referenced: {match} points")
    relative = {n for s in facts.get("stories", []) for c in s["relative_changes"] for n in _NUMBER_RE.findall(c)}
    for groups in _CHANGE_PERCENT_RE.findall(text):
        figure = next(g for g in groups if g)
        if figure not in relative:
            violations.append(f"change in a share written as {figure}%: changes must be in points")
    return [*violations, *_check_numbers(text, facts, allowed_models)]


def render_template_commentary(facts: dict) -> dict:
    """Always produces schema-valid, facts-only commentary with no LLM call."""
    rankings = facts["rankings"]
    tone = compute_tone(facts)
    if stories := facts.get("stories"):
        lead = stories[0]
        return {
            "headline": lead["headline"],
            "summary": " ".join(filter(None, [lead["text"], lead["context"]])),
            "highlights": [f"{s['headline']}. {s['text']}" for s in stories[1:]],
            "tone": tone,
            "source": "template",
        }

    highlights: list[str] = []
    for r in rankings["records"]:
        pct = f"{r['value'] * 100:.1f}"
        streak_days = r.get("streak_days", 1)
        if r["type"] == "first_time_rank1":
            highlights.append(f"{r['model']} ({r['provider']}) reached #1 for the first time at {pct}%")
        elif streak_days > 1:
            highlights.append(
                f"{r['model']} ({r['provider']}) extends its all-time-high streak to {streak_days} "
                f"straight days, now at {pct}%"
            )
        else:
            highlights.append(f"{r['model']} ({r['provider']}) hit a highest-ever token share at {pct}%")

    for e in sorted(rankings["new_entrants"], key=lambda x: x["rank"])[:5]:
        highlights.append(f"{e['model']} ({e['provider']}) entered the top rankings at rank {e['rank']}")

    for d in sorted(rankings["dropouts"], key=lambda x: x["last_rank"])[:5]:
        highlights.append(f"{d['model']} ({d['provider']}) dropped out of the top rankings (last rank {d['last_rank']})")

    big_movers = sorted(
        (m for m in rankings["movers"] if m["rank_delta_1d"] is not None and abs(m["rank_delta_1d"]) >= 5),
        key=lambda m: -abs(m["rank_delta_1d"]),
    )
    for m in big_movers[:5]:
        direction = "up" if m["rank_delta_1d"] > 0 else "down"
        highlights.append(f"{m['model']} moved {direction} {abs(m['rank_delta_1d'])} ranks to #{m['rank_today']}")

    if not highlights:
        headline = "A quiet day in the rankings"
        summary = "No new entrants, dropouts, records, or significant movers today."
    else:
        headline = highlights[0][:100]
        summary = f"{len(highlights)} notable change(s) in today's rankings."

    return {"headline": headline, "summary": summary, "highlights": highlights, "tone": tone, "source": "template"}


def _call_openrouter_chat(system_prompt: str, user_message: str) -> tuple[dict, dict]:
    if not OPENROUTER_API_KEY:
        raise CommentaryError("OPENROUTER_API_KEY is not set")

    body = {
        "model": COMMENTARY_MODEL,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_message},
        ],
        "response_format": {"type": "json_object"},
        "usage": {"include": True},
        "temperature": 0.3,
    }
    headers = {"Authorization": f"Bearer {OPENROUTER_API_KEY}"}
    try:
        resp = requests.post(OPENROUTER_CHAT_URL, json=body, headers=headers, timeout=_TIMEOUT)
        resp.raise_for_status()
        payload = resp.json()
    except (requests.RequestException, ValueError) as e:
        raise CommentaryError(f"OpenRouter chat completion failed: {e}") from e

    try:
        content = payload["choices"][0]["message"]["content"]
        parsed = json.loads(_strip_code_fence(content))
    except (KeyError, IndexError, TypeError, json.JSONDecodeError) as e:
        raise CommentaryError(f"OpenRouter chat completion returned unparseable content: {e}") from e

    return parsed, payload.get("usage", {})


def generate_commentary(facts: dict) -> dict:
    tone = compute_tone(facts)

    if not COMMENTARY_ENABLED:
        return render_template_commentary(facts)

    ledger = spend_ledger.load_ledger()
    if not spend_ledger.within_budget(ledger):
        notify.notify(
            title="AI Pulse: commentary skipped (spend cap)",
            message=f"Month-to-date spend at/over ${SPEND_CAP_USD_PER_MONTH:.2f} cap; using template commentary.",
            priority="high",
            tags="warning",
        )
        return render_template_commentary(facts)

    system_prompt = _load_system_prompt()
    last_error: Exception | None = None
    for _attempt in range(COMMENTARY_MAX_RETRIES + 1):
        started_at = datetime.now(UTC)
        raw: dict | None = None
        parsed_dict: dict | None = None
        try:
            rejected = str(last_error) if last_error else None
            raw, usage = _call_openrouter_chat(system_prompt, _render_user_message(facts, tone, rejected))
            parsed_dict = CommentaryOutput.model_validate(raw).model_dump()
            parsed_dict["tone"] = tone  # deterministic, never trusted from the LLM
            parsed_dict["source"] = "llm"

            violations = validate_entities_and_numbers(parsed_dict, facts)
            if violations:
                raise CommentaryError("entity/number validation failed: " + "; ".join(violations))
        except (CommentaryError, ValidationError) as e:
            last_error = e
            ended_at = datetime.now(UTC)
            tracing.trace_commentary_call(
                prompt_version=COMMENTARY_PROMPT_VERSION,
                input_facts=facts,
                # Failed output still matters for diagnosing *why* it failed
                # (e.g. which entity/number tripped the validator) — prefer the
                # parsed+schema-valid dict (has the offending text in context),
                # falling back to the raw LLM JSON if schema validation itself
                # is what failed. Never leave this None on a failure path — a
                # prior incident was undiagnosable because it was.
                output=parsed_dict if parsed_dict is not None else raw,
                model=COMMENTARY_MODEL,
                input_tokens=0,
                output_tokens=0,
                cost_usd=0.0,
                latency_ms=(ended_at - started_at).total_seconds() * 1000,
                started_at=started_at,
                ended_at=ended_at,
                error=str(e),
            )
            continue
        else:
            ended_at = datetime.now(UTC)
            input_tokens = usage.get("prompt_tokens", 0)
            output_tokens = usage.get("completion_tokens", 0)
            cost_usd = usage.get("cost") or 0.0
            ledger = spend_ledger.record_call(
                ledger, cost_usd=cost_usd, input_tokens=input_tokens, output_tokens=output_tokens
            )
            spend_ledger.save_ledger(ledger)
            tracing.trace_commentary_call(
                prompt_version=COMMENTARY_PROMPT_VERSION,
                input_facts=facts,
                output=parsed_dict,
                model=COMMENTARY_MODEL,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cost_usd=cost_usd,
                latency_ms=(ended_at - started_at).total_seconds() * 1000,
                started_at=started_at,
                ended_at=ended_at,
            )
            return parsed_dict

    print(f"[commentary] all attempts failed, using template fallback: {last_error}", file=sys.stderr)
    notify.notify(
        title="AI Pulse: commentary fell back to template",
        message=str(last_error),
        priority="default",
        tags="warning",
    )
    return render_template_commentary(facts)

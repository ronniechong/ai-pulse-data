"""Shared identity for providers and ranked models.

providers.json is the crosswalk from each source's own naming to one provider
id. model-identity.json gives every model that has ever ranked its provider,
its catalog listing and its open-weight class, so clients do not each repeat
the join.
"""

import re
from collections.abc import Callable, Iterable

from aipulse.config import PACKAGE_PROVIDERS, VERCEL_LAB_ALIASES
from aipulse.providers import (
    GATEWAY_ONLY_PROVIDERS,
    OTHER_PROVIDER_KEY,
    PREFIX_ALIASES,
    PROVIDER_MAP,
    provider_id,
    resolve_provider,
)

# Model-name openings that only one provider uses. Needed because Vercel names
# models without a lab, and retired models are no longer in the catalog.
_NAME_RULES = (
    (r"claude", "anthropic"),
    (r"gpt|o\d|codex", "openai"),
    (r"gemini|gemma|nano banana", "google"),
    (r"deepseek", "deepseek"),
    (r"glm", "z-ai"),
    (r"kimi", "moonshotai"),
    (r"minimax", "minimax"),
    (r"grok", "x-ai"),
    (r"step", "stepfun"),
    (r"nemotron", "nvidia"),
    (r"beam", "reflection"),
    (r"muse|llama", "meta"),
    (r"qwen", "qwen"),
    (r"nova|ergo", "amazon"),
    (r"mistral|ministral|devstral|codestral|magistral|pixtral", "mistralai"),
    (r"mimo", "xiaomi"),
    (r"sonar", "perplexity"),
)


def build_catalog_index(catalog: list[dict]) -> dict[str, dict]:
    """Ranking slug -> catalog listing. Several listings share one
    canonical_slug at different prices (standard, :batch, :tee, :free), so
    the standard listing wins, then any paid variant, then :free."""
    index: dict[str, dict] = {}
    passes: list[Callable[[dict], bool]] = [
        lambda m: ":" not in m["id"],
        lambda m: not m["free"],
        lambda m: True,
    ]
    for wanted in passes:
        for m in catalog:
            if m["canonical_slug"] and wanted(m):
                index.setdefault(m["canonical_slug"], m)
    for m in catalog:
        index.setdefault(m["id"], m)
    return index


def lookup_model(index: dict[str, dict], slug: str) -> dict | None:
    return index.get(slug) or index.get(slug.removesuffix(":free"))


def model_family(slug: str) -> str:
    """google/gemini-2.5-flash -> google/gemini"""
    _, _, rest = slug.partition("/")
    return f"{provider_id(slug)}/{re.split(r'[-:]', rest)[0]}"


def _uniform_flags(catalog: list[dict], key: Callable[[str], str]) -> dict[str, bool]:
    """Open-weight flag per group, only where every catalog model agrees."""
    groups: dict[str, set[bool]] = {}
    for m in catalog:
        # "~" ids are moving aliases and openrouter/ ids are routers.
        if m["is_open_weight"] is None or m["id"].startswith(("~", "openrouter/")):
            continue
        groups.setdefault(key(m["id"]), set()).add(m["is_open_weight"])
    return {k: next(iter(v)) for k, v in groups.items() if len(v) == 1}


def compute_model_identity(
    slugs: Iterable[str], catalog: list[dict], previous: dict | None, generated_at: str
) -> dict:
    """open_weight_basis says where the class came from: "catalog" (stated by
    the listing), "rule" (every current model in its family, else provider,
    agrees) or null (unresolved, never guessed).

    Models leave the catalog but keep ranking, and rules shift as the catalog
    changes. A class once stated by the catalog is therefore kept after the
    listing goes, and any earlier class is kept over none."""
    index = build_catalog_index(catalog)
    by_family = _uniform_flags(catalog, model_family)
    by_provider = _uniform_flags(catalog, provider_id)
    prior = {m["model"]: m for m in (previous or {}).get("models", [])}

    models = []
    for slug in sorted(slugs):
        if slug == OTHER_PROVIDER_KEY:
            continue
        listing = lookup_model(index, slug)
        old = prior.get(slug, {})
        rule = by_family.get(model_family(slug), by_provider.get(provider_id(slug)))
        if listing and listing["is_open_weight"] is not None:
            is_open, basis = listing["is_open_weight"], "catalog"
        elif old.get("open_weight_basis") == "catalog":
            is_open, basis = old["is_open_weight"], "catalog"
        elif rule is not None:
            is_open, basis = rule, "rule"
        else:
            is_open, basis = old.get("is_open_weight"), old.get("open_weight_basis")
        models.append(
            {
                "model": slug,
                "provider_id": provider_id(slug),
                "catalog_id": listing["id"] if listing else None,
                "is_open_weight": is_open,
                "open_weight_basis": basis,
            }
        )
    return {"generated_at": generated_at, "models": models}


def lab_provider_id(lab: str) -> str:
    return VERCEL_LAB_ALIASES.get(lab, lab)


def _name_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def describe_gateway_models(names: Iterable[str], catalog: list[dict]) -> list[dict]:
    """Provider and catalog listing for Vercel's bare model names. Unmatched
    names get null, never a guess; "Other" is a bucket, not a model."""
    by_name: dict[str, dict] = {}
    for m in sorted(catalog, key=lambda m: ":" in m["id"]):  # standard listing first
        if not m["id"].startswith("~"):
            by_name.setdefault(_name_key(m["name"].split(": ", 1)[-1]), m)
    out = []
    for name in sorted(set(names) - {"Other"}):
        listing = by_name.get(_name_key(name))
        rule = next((pid for pattern, pid in _NAME_RULES if re.match(pattern, name, re.IGNORECASE)), None)
        out.append(
            {
                "name": name,
                "provider_id": provider_id(listing["id"]) if listing else rule,
                "catalog_id": listing["id"] if listing else None,
            }
        )
    return out


def compute_providers(
    slugs: Iterable[str], catalog: list[dict], generated_at: str, gateway_labs: Iterable[str] = ()
) -> dict:
    """Every known provider, plus any unmapped prefix seen in the data
    (flagged, so a new provider is visible instead of silently missing)."""
    seen = {s for s in slugs if s != OTHER_PROVIDER_KEY} | {m["id"] for m in catalog if "/" in m["id"]}
    names = PROVIDER_MAP | GATEWAY_ONLY_PROVIDERS
    known = set(names)
    labs: dict[str, list[str]] = {}
    for lab in sorted(set(gateway_labs)):
        labs.setdefault(lab_provider_id(lab), []).append(lab)
    for slug in sorted(seen):
        if provider_id(slug) not in names:
            names[provider_id(slug)] = resolve_provider(slug)
    on_openrouter = set(PROVIDER_MAP) | {provider_id(s) for s in seen}
    for pid in labs:
        names.setdefault(pid, pid)
    return {
        "generated_at": generated_at,
        "providers": [
            {
                "id": pid,
                "name": name,
                "mapped": pid in known,
                "openrouter_prefixes": [pid, *sorted(a for a, target in PREFIX_ALIASES.items() if target == pid)]
                if pid in on_openrouter
                else [],
                "vercel_labs": labs.get(pid, []),
                "packages": [
                    {"ecosystem": eco, "package": pkg}
                    for (eco, pkg), owner in PACKAGE_PROVIDERS.items()
                    if owner == pid
                ],
            }
            for pid, name in sorted(names.items())
        ],
    }

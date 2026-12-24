"""Model-slug-prefix -> provider identity mapping.

A provider's stable id is its current OpenRouter prefix. PREFIX_ALIASES folds
older or parallel prefixes of the same provider into that id, so a rename
upstream does not split one provider's history in two.

Explicit table rather than parsing the raw prefix, so slug renames/drift and
human-readable display names are curated by hand instead of assumed stable.
Unmapped prefixes fail open (see resolve_provider) rather than blocking a run.
"""

import sys

# provider id (current OpenRouter prefix) -> display name. Covers every prefix
# in the full rankings history plus the current model catalog, not just a
# single day's top-51 — a single day misses smaller/older providers entirely.
# Names must be unique and must not contain "/", which commentary validation
# reads as a model mention.
PROVIDER_MAP: dict[str, str] = {
    "anthropic": "Anthropic",
    "openai": "OpenAI",
    "google": "Google",
    "deepseek": "DeepSeek",
    "mistralai": "Mistral AI",
    "x-ai": "xAI",
    "qwen": "Qwen",
    "moonshotai": "Moonshot AI",
    "z-ai": "Zhipu AI",
    "minimax": "MiniMax",
    "nvidia": "NVIDIA",
    "tencent": "Tencent",
    "xiaomi": "Xiaomi",
    "stepfun": "StepFun",
    "poolside": "Poolside",
    "alibaba": "Alibaba",
    "amazon": "Amazon",
    "anthracite-org": "Anthracite",
    "arcee-ai": "Arcee AI",
    "baai": "BAAI",
    "bytedance-seed": "ByteDance",
    "cognitivecomputations": "Cognitive Computations",
    "cohere": "Cohere",
    "gryphe": "Gryphe",
    "inclusionai": "InclusionAI",
    "infermatic": "Infermatic",
    "intfloat": "intfloat",
    "kwaipilot": "Kwaipilot",
    "liquid": "Liquid AI",
    "meta": "Meta",
    "microsoft": "Microsoft",
    "neversleep": "NeverSleep",
    "nex-agi": "Nex AGI",
    "nousresearch": "Nous Research",
    "openchat": "OpenChat",
    "openrouter": "OpenRouter",
    "perplexity": "Perplexity",
    "sao10k": "Sao10K",
    "sentence-transformers": "Sentence Transformers",
    "thedrummer": "TheDrummer",
    "tngtech": "TNG Technology Consulting",
    "aion-labs": "AionLabs",
    "baidu": "Baidu",
    "dots-studio": "Dots Studio",
    "elorian": "Elorian",
    "fireworks": "Fireworks",
    "ibm-granite": "IBM",
    "inference-net": "Inference.net",
    "juice": "MagicPath",
    "kt": "KT",
    "langchain": "LangChain",
    "morph": "Morph",
    "motif-technologies": "Motif Technologies",
    "particle-ai": "Particle AI",
    "perceptron": "Perceptron",
    "prime-intellect": "Prime Intellect",
    "prism-ml": "PrismML",
    "radixark": "RadixArk",
    "recursive": "Recursive",
    "reflection": "Reflection",
    "rekaai": "Reka AI",
    "relace": "Relace",
    "ricursiveai": "Ricursive",
    "sakana": "Sakana",
    "scaledown": "ScaleDown",
    # OpenRouter's prefix for pre-release models whose maker is undisclosed.
    # Several labs may share it, so it is not one real company.
    "stealth": "Stealth (unnamed)",
    "subquadratic": "Subquadratic",
    "thinkingmachines": "Thinking Machines",
    "typesafe": "TypeSafe",
    "upstage": "Upstage",
    "writer": "Writer",
}

# Providers seen on Vercel AI Gateway but in no OpenRouter ranking or catalog.
# Their id is Vercel's lab id.
GATEWAY_ONLY_PROVIDERS: dict[str, str] = {
    "callstack": "Callstack",
    "humansand": "Humans&",
    "inception": "Inception",
    "interfaze": "Interfaze",
    "meituan": "Meituan",
    "mixedbread": "Mixedbread",
    "paperinstruments": "Paper Instruments",
    "quiverai": "QuiverAI",
}

# other prefix -> provider id. Meta's models moved from meta-llama to meta.
PREFIX_ALIASES: dict[str, str] = {
    "meta-llama": "meta",
    "bytedance": "bytedance-seed",
}

# Pseudo-provider for OpenRouter's aggregate "other" bucket (no "/" in the slug).
# Excluded from provider-share leaderboard framing — see facts.py.
OTHER_PROVIDER_KEY = "other"


def provider_id(model_slug: str) -> str:
    """Stable provider id for a model slug. Unmapped prefixes pass through."""
    if "/" not in model_slug:
        return OTHER_PROVIDER_KEY
    prefix = model_slug.split("/", 1)[0].lstrip("~")
    return PREFIX_ALIASES.get(prefix, prefix)


def resolve_provider(model_permaslug: str) -> str:
    """Returns a display-name provider for a model_permaslug. Fails open: an
    unmapped prefix is used verbatim (as both id and display name) with a
    warning, so a new/renamed provider never blocks a pipeline run."""
    pid = provider_id(model_permaslug)
    if pid == OTHER_PROVIDER_KEY:
        return OTHER_PROVIDER_KEY
    name = PROVIDER_MAP.get(pid)
    if name is None:
        print(f"[providers] unmapped prefix {pid!r} (model {model_permaslug!r}) — add to PROVIDER_MAP", file=sys.stderr)
        return pid
    return name

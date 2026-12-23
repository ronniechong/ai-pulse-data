from datetime import date as date_type
from typing import Literal

from pydantic import BaseModel, ConfigDict


class OpenRouterRankingRow(BaseModel):
    """One (date, model) row from GET /api/v1/datasets/rankings-daily.

    total_tokens comes back as a numeric string over the wire (exceeds
    JS safe-integer range) — pydantic coerces it to int here.
    """

    model_config = ConfigDict(extra="ignore")

    date: date_type
    model_permaslug: str
    total_tokens: int


class OpenRouterAppRow(BaseModel):
    """One app row from GET /api/v1/datasets/app-rankings.

    This is a single current-window top-50 snapshot (rank-ordered), not a
    per-day series — unlike rankings-daily there's no `date` field per row.
    """

    model_config = ConfigDict(extra="ignore")

    rank: int
    app_id: int
    app_name: str
    total_tokens: int
    total_requests: int


class HFModelRow(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    author: str | None = None
    downloads: int = 0
    downloadsAllTime: int | None = None
    likes: int = 0
    trendingScore: float = 0
    pipeline_tag: str | None = None
    library_name: str | None = None


class OpenRouterModelRow(BaseModel):
    """One model from GET /api/v1/models (the public catalog). Prices are
    USD per token as decimal strings; router/meta models use "-1"."""

    model_config = ConfigDict(extra="ignore")

    id: str
    canonical_slug: str | None = None
    name: str
    created: int
    context_length: int | None = None
    is_open_weight: bool | None = None
    hugging_face_id: str | None = None
    knowledge_cutoff: str | None = None
    architecture: dict = {}
    pricing: dict = {}
    supported_parameters: list[str] | None = None
    benchmarks: dict | None = None


class ClickPyCountryRow(BaseModel):
    model_config = ConfigDict(extra="ignore")

    country_code: str
    downloads: int


class CommentaryOutput(BaseModel):
    """LLM-generated commentary. Schema-valid is necessary but not sufficient —
    commentary.py additionally checks every entity/number against facts.json
    before this is accepted (see validate_entities_and_numbers)."""

    model_config = ConfigDict(extra="forbid")

    headline: str
    summary: str
    highlights: list[str]
    tone: Literal["quiet", "notable", "big_day"]
    # Never supplied by the LLM itself — commentary.py stamps this onto the
    # dict after validation (llm on success, template on fallback). Declared
    # here (rather than left as an extra field) so eval_runner's schema check
    # of render_template_commentary's output doesn't trip the extra="forbid"
    # guard.
    source: Literal["llm", "template"] = "llm"

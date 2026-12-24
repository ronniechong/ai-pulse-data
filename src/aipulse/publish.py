import json
from datetime import UTC, datetime

from aipulse.config import DATA_DIR, LATEST_DIR, MANIFEST_PATH, SCHEMA_VERSION

SOURCE_FILENAMES = {
    "rankings": "rankings.json",
    "apps": "apps.json",
    "hf_trending": "hf-trending.json",
    "models": "models.json",
    "sdk_geo": "sdk-geo.json",
    "geo_adoption": "geo-adoption.json",
    "geo_regions": "geo-regions.json",
    "sdk_geo_trend": "sdk-geo-trend.json",
    "occupations": "occupations.json",
    "usage_profile": "usage-profile.json",
    "facts": "facts.json",
    "commentary": "commentary.json",
    "ai_transparency": "ai-transparency.json",
    "providers": "providers.json",
    "model_identity": "model-identity.json",
    "ai_usage_poll": "ai-usage-poll.json",
    "metrics": "metrics.json",
    "current": "current.json",
}


def load_previous(source_key: str) -> dict | None:
    path = LATEST_DIR / SOURCE_FILENAMES[source_key]
    if not path.exists():
        return None
    return json.loads(path.read_text())


def write_source(source_key: str, normalized: dict, date_str: str) -> None:
    filename = SOURCE_FILENAMES[source_key]
    dated_dir = DATA_DIR / date_str
    dated_dir.mkdir(parents=True, exist_ok=True)
    LATEST_DIR.mkdir(parents=True, exist_ok=True)

    payload = json.dumps(normalized, indent=2, sort_keys=False) + "\n"
    (dated_dir / filename).write_text(payload)
    (LATEST_DIR / filename).write_text(payload)


def write_latest(source_key: str, normalized: dict) -> None:
    """Publishes to data/latest only, for reference data that describes the
    whole history and so has no meaningful daily snapshot."""
    LATEST_DIR.mkdir(parents=True, exist_ok=True)
    (LATEST_DIR / SOURCE_FILENAMES[source_key]).write_text(json.dumps(normalized, indent=2) + "\n")


def _series_dir():
    # Derived from LATEST_DIR so tests that redirect it isolate this too.
    return LATEST_DIR.parent / "series"


def load_series(name: str) -> dict | None:
    path = _series_dir() / f"{name}.json"
    return json.loads(path.read_text()) if path.exists() else None


def write_series(name: str, payload: dict) -> None:
    """One entity per line and no whitespace: small to download, and a daily
    run only changes the lines of entities that moved."""
    head = json.dumps({k: v for k, v in payload.items() if k != "series"}, separators=(",", ":"))[:-1]
    lines = ",\n".join(
        f"{json.dumps(k)}:{json.dumps(v, separators=(',', ':'))}" for k, v in sorted(payload["series"].items())
    )
    _series_dir().mkdir(parents=True, exist_ok=True)
    (_series_dir() / f"{name}.json").write_text(f'{head},"series":{{\n{lines}\n}}}}\n')


def dated_snapshots(source_key: str, since: str = "") -> list[tuple[str, dict]]:
    """(date, payload) for every dated daily copy of a source from `since` on."""
    paths = sorted(DATA_DIR.glob(f"????-??-??/{SOURCE_FILENAMES[source_key]}"))
    return [(p.parent.name, json.loads(p.read_text())) for p in paths if p.parent.name >= since]


def load_manifest() -> dict:
    if not MANIFEST_PATH.exists():
        return {"sources": {}}
    return json.loads(MANIFEST_PATH.read_text())


def write_manifest(date_str: str, source_statuses: dict[str, dict]) -> None:
    manifest = load_manifest()
    sources = manifest.get("sources", {})
    for source_key, status in source_statuses.items():
        sources[source_key] = status

    manifest = {
        "generated_at": datetime.now(UTC).isoformat(),
        "data_version": date_str,
        "schema_version": SCHEMA_VERSION,
        "sources": sources,
    }
    MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST_PATH.write_text(json.dumps(manifest, indent=2) + "\n")

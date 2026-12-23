"""Quarterly-manual ingest of the Anthropic Economic Index "how Claude.ai is
used" profile into data/latest/usage-profile.json.

Same release and CSV as scripts/ingest_geo_adoption.py and
scripts/ingest_occupations.py; re-run when a new release lands. Those two
take country usage share and per-occupation splits. This one takes the
category_name='overall' metrics they leave out:

- artifact_*_pct: what the conversation produces (code, docs, charts...)
- collaboration_*_pct: interaction mode (directive, feedback loop, ...),
  plus the automation vs augmentation buckets
- use_case_*_pct: work / personal / coursework
- *_mean and remaining *_pct: kept raw under `other_metrics`, as published
  (units per the Economic Index documentation, not reinterpreted here)

Global values are published for the latest and the previous period (so the
client can show change); per-country values for the latest period only,
limited to the use-case and collaboration-bucket splits.

Usage: uv run python scripts/ingest_usage_profile.py [path/to/local.csv]
"""

import csv
import sys
from datetime import UTC, date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from aipulse import publish  # noqa: E402
from aipulse.economic_index import download, find_claude_ai_csv, find_latest_release  # noqa: E402

COUNTRY_METRICS = {
    "use_case_work_pct",
    "use_case_personal_pct",
    "use_case_coursework_pct",
    "collaboration_bucket_automation_pct",
    "collaboration_bucket_augmentation_pct",
}
_SKIP = {"usage_pct", "usage_per_capita_index"}  # already in geo-adoption.json


def _group(metrics: dict[str, float]) -> dict:
    out: dict = {"artifacts": {}, "collaboration": {}, "use_case": {}, "other_metrics": {}}
    for metric_id, value in sorted(metrics.items()):
        if metric_id in _SKIP:
            continue
        if metric_id.startswith("artifact_") and metric_id.endswith("_pct"):
            out["artifacts"][metric_id[len("artifact_"):-len("_pct")]] = value
        elif metric_id.startswith("collaboration_") and metric_id.endswith("_pct"):
            out["collaboration"][metric_id[len("collaboration_"):-len("_pct")]] = value
        elif metric_id.startswith("use_case_") and metric_id.endswith("_pct"):
            out["use_case"][metric_id[len("use_case_"):-len("_pct")]] = value
        else:
            out["other_metrics"][metric_id] = value
    out["artifacts"] = dict(sorted(out["artifacts"].items(), key=lambda kv: -kv[1]))
    return out


def extract_usage_profile(csv_path: Path) -> dict:
    global_by_period: dict[tuple[str, str], dict[str, float]] = {}
    country_by_period: dict[tuple[str, str], dict[str, dict[str, float]]] = {}
    with csv_path.open(newline="") as f:
        for row in csv.DictReader(f):
            if row["category_name"] != "overall" or not row["value"]:
                continue
            period = (row["date_start"], row["date_end"])
            if row["geo_level"] == "global":
                global_by_period.setdefault(period, {})[row["metric_id"]] = float(row["value"])
            elif row["geo_level"] == "country" and row["metric_id"] in COUNTRY_METRICS:
                country_by_period.setdefault(period, {}).setdefault(row["geo_id"], {})[row["metric_id"]] = float(
                    row["value"]
                )
    if not global_by_period:
        raise RuntimeError("No global overall rows found")

    periods = sorted(global_by_period, reverse=True)
    latest = periods[0]
    countries = [
        {"country_code": code, **{k.removesuffix("_pct"): v for k, v in sorted(m.items())}}
        for code, m in sorted(country_by_period.get(latest, {}).items())
        if code
    ]
    return {
        "global": [
            {"period": {"start": p[0], "end": p[1]}, **_group(global_by_period[p])} for p in periods[:2]
        ],
        "countries": {"period": {"start": latest[0], "end": latest[1]}, "rows": countries},
    }


def main() -> None:
    if len(sys.argv) > 1:
        release, csv_path, cleanup = "local", Path(sys.argv[1]), False
    else:
        release = find_latest_release()
        csv_relpath = find_claude_ai_csv(release)
        print(f"Downloading {csv_relpath} ...")
        csv_path, cleanup = download(csv_relpath), True
    try:
        profile = extract_usage_profile(csv_path)
    finally:
        if cleanup:
            csv_path.unlink(missing_ok=True)

    normalized = {
        "generated_at": datetime.now(UTC).isoformat(),
        "source": "Anthropic Economic Index (huggingface.co/datasets/Anthropic/EconomicIndex, CC-BY)",
        "release": release,
        "country_code_set": "ISO 3166-1 alpha-3",
        **profile,
    }
    today_str = date.today().isoformat()
    publish.write_source("usage_profile", normalized, today_str)
    publish.write_manifest(
        today_str,
        {"usage_profile": {"status": "ok", "last_success": today_str, "path": "data/latest/usage-profile.json"}},
    )
    g = profile["global"][0]
    print(f"Published {len(g['artifacts'])} artifact types, {len(profile['countries']['rows'])} countries")


if __name__ == "__main__":
    main()

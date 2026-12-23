import csv
import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "ingest_usage_profile", Path(__file__).resolve().parents[1] / "scripts" / "ingest_usage_profile.py"
)
ingest = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ingest)

_COLS = ["date_start", "date_end", "geo_id", "geo_level", "category_name", "hierarchy_level",
         "metric_id", "value", "node_name", "node_external_id"]


def _write(tmp_path, rows):
    path = tmp_path / "aei.csv"
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=_COLS)
        w.writeheader()
        for r in rows:
            w.writerow({c: "" for c in _COLS} | r)
    return path


def _r(metric, value, geo_level="global", geo_id="GLOBAL", start="2026-05-01", category="overall"):
    return {"date_start": start, "date_end": "x", "geo_level": geo_level, "geo_id": geo_id,
            "category_name": category, "metric_id": metric, "value": str(value)}


def test_groups_global_metrics_and_orders_periods(tmp_path):
    path = _write(tmp_path, [
        _r("artifact_code_fix_or_debug_pct", 3), _r("artifact_translation_pct", 9),
        _r("collaboration_directive_pct", 31), _r("use_case_work_pct", 43),
        _r("ai_autonomy_mean", 2.7), _r("usage_pct", 100),
        _r("use_case_work_pct", 40, start="2026-04-01"),
        _r("pct", 5, category="soc_occupation"),
    ])
    out = ingest.extract_usage_profile(path)
    latest, previous = out["global"]
    assert latest["period"]["start"] == "2026-05-01" and previous["period"]["start"] == "2026-04-01"
    assert list(latest["artifacts"]) == ["translation", "code_fix_or_debug"]
    assert latest["collaboration"] == {"directive": 31.0}
    assert latest["use_case"] == {"work": 43.0}
    assert latest["other_metrics"] == {"ai_autonomy_mean": 2.7}


def test_countries_keep_only_split_metrics_for_latest_period(tmp_path):
    path = _write(tmp_path, [
        _r("use_case_work_pct", 43),
        _r("use_case_work_pct", 50, geo_level="country", geo_id="AUS"),
        _r("artifact_translation_pct", 9, geo_level="country", geo_id="AUS"),
        _r("use_case_work_pct", 10, geo_level="country", geo_id="AUS", start="2026-04-01"),
    ])
    rows = ingest.extract_usage_profile(path)["countries"]["rows"]
    assert rows == [{"country_code": "AUS", "use_case_work": 50.0}]

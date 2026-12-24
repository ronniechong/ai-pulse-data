"""Daily share of tokens, spend and requests on Vercel AI Gateway, by lab and
by model (text models). Shares only: Vercel publishes no absolute volumes.

Models are requested one day at a time. For a longer range the API picks one
set of top models for the whole range and folds the rest into "Other", so the
same day comes back with different models depending on the range asked for. A
single-day request returns that day's real top 10 per metric. Labs are always
listed in full, so any range is safe.
"""

import time
from datetime import date, timedelta

import requests

from aipulse.config import VERCEL_LEADERBOARD_URL, VERCEL_MAX_WINDOW_DAYS
from aipulse.errors import SourceFetchError

_TIMEOUT = 30
_PAUSE_S = 0.5
_RETRY_BACKOFF_S = (5, 20)
METRICS = ("tokens", "spend", "requests")
_LICENSE = "CC-BY-4.0"
_SUM_TOLERANCE = 0.5  # percentage points


def _get(dataset: str, start: date, end: date) -> list[dict]:
    params = {"dataset": dataset, "modality": "text", "from": start.isoformat(), "to": end.isoformat()}
    label = f"Vercel {dataset} {start}..{end}"
    for attempt in range(len(_RETRY_BACKOFF_S) + 1):
        try:
            resp = requests.get(VERCEL_LEADERBOARD_URL, params=params, timeout=_TIMEOUT)
            if resp.status_code == 429 and attempt < len(_RETRY_BACKOFF_S):
                time.sleep(_RETRY_BACKOFF_S[attempt])
                continue
            resp.raise_for_status()
            payload = resp.json()
            break
        except (requests.RequestException, ValueError) as e:
            raise SourceFetchError(f"{label}: {e}") from e
    if not isinstance(payload, dict) or not isinstance(payload.get("rows"), list):
        raise SourceFetchError(f"{label}: unexpected payload {str(payload)[:200]}")
    # Republishing depends on this licence, so a change must stop the import.
    if payload.get("license") != _LICENSE:
        raise SourceFetchError(f"{label}: licence is {payload.get('license')!r}, expected {_LICENSE}")
    return payload["rows"]


def _pivot(raw: list[dict], start: date, end: date) -> list[dict]:
    """One row per (date, name). A metric is None when the name was not listed
    for it (for models: outside that day's top 10), which is not zero."""
    rows: dict[tuple[str, str], dict] = {}
    sums: dict[tuple[str, str], float] = {}
    try:
        for r in raw:
            day, name, metric, pct = r["date"], r["name"], r["metric"], float(r["share_percent"])
            if metric not in METRICS or not start.isoformat() <= day <= end.isoformat():
                continue
            row = rows.setdefault((day, name), {"date": day, "name": name, **dict.fromkeys(METRICS)})
            row[metric] = round(pct / 100, 6)
            sums[(day, metric)] = sums.get((day, metric), 0.0) + pct
    except (KeyError, TypeError, ValueError) as e:
        raise SourceFetchError(f"Vercel: malformed row: {e!r}") from e
    for day in {d for d, _ in sums}:
        for metric in METRICS:
            total = sums.get((day, metric), 0.0)
            if abs(total - 100) > _SUM_TOLERANCE:
                raise SourceFetchError(f"Vercel: {metric} shares on {day} add up to {total:.2f}%, not 100%")
    return list(rows.values())


def _fetch(dataset: str, start: date, end: date, step_days: int) -> list[dict]:
    rows: list[dict] = []
    chunk_start = start
    while chunk_start <= end:
        chunk_end = min(end, chunk_start + timedelta(days=step_days - 1))
        if chunk_start != start:
            time.sleep(_PAUSE_S)
        rows.extend(_pivot(_get(dataset, chunk_start, chunk_end), chunk_start, chunk_end))
        chunk_start = chunk_end + timedelta(days=1)
    return rows


def fetch_labs(start: date, end: date) -> list[dict]:
    return _fetch("labs", start, end, VERCEL_MAX_WINDOW_DAYS)


def fetch_models(start: date, end: date) -> list[dict]:
    return _fetch("models", start, end, 1)

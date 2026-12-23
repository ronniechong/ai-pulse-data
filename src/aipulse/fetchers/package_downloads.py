"""Daily total downloads for the PACKAGE_DOWNLOADS set, from npm
(api.npmjs.org) and PyPI (pypistats.org). Each ecosystem is fetched
independently so one being down never blanks the other."""

import time
from datetime import date, timedelta
from urllib.parse import quote

import requests

from aipulse.config import NPM_DOWNLOADS_URL, NPM_MAX_WINDOW_DAYS, PACKAGE_DOWNLOADS, PYPISTATS_URL
from aipulse.errors import SourceFetchError

_TIMEOUT = 30
_PAUSE_S = 1.0  # both APIs rate-limit; stay gentle between calls
_RETRY_BACKOFF_S = (5, 20)  # waits before 2nd and 3rd attempt on HTTP 429


def _get_json(url: str, **kwargs) -> dict:
    for attempt in range(len(_RETRY_BACKOFF_S) + 1):
        try:
            resp = requests.get(url, timeout=_TIMEOUT, **kwargs)
            if resp.status_code == 429 and attempt < len(_RETRY_BACKOFF_S):
                time.sleep(_RETRY_BACKOFF_S[attempt])
                continue
            resp.raise_for_status()
            return resp.json()
        except (requests.RequestException, ValueError) as e:
            raise SourceFetchError(f"{url}: {e}") from e
    raise SourceFetchError(f"{url}: still rate-limited after retries")


def _packages(ecosystem: str) -> list[str]:
    return [pkg for (eco, pkg) in PACKAGE_DOWNLOADS if eco == ecosystem]


def fetch_npm(start: date, end: date) -> list[dict]:
    rows = []
    for package in _packages("npm"):
        pkg_rows: list[dict] = []
        chunk_start = start
        while chunk_start <= end:
            chunk_end = min(end, chunk_start + timedelta(days=NPM_MAX_WINDOW_DAYS - 1))
            # Scoped names need the slash encoded; bulk lookups reject scopes.
            url = f"{NPM_DOWNLOADS_URL}/{chunk_start}:{chunk_end}/{quote(package, safe='@')}"
            if rows or pkg_rows:
                time.sleep(_PAUSE_S)
            payload = _get_json(url)
            days = payload.get("downloads")
            if not isinstance(days, list):
                raise SourceFetchError(f"npm {package}: unexpected payload {str(payload)[:200]}")
            for d in days:
                pkg_rows.append({"date": d["day"], "ecosystem": "npm", "package": package, "downloads": int(d["downloads"])})
            chunk_start = chunk_end + timedelta(days=1)
        # npm reports days it hasn't published yet as 0 rather than omitting
        # them; drop trailing zeros so they never read as a collapse. The
        # next run's trailing window picks those days up once published.
        while pkg_rows and pkg_rows[-1]["downloads"] == 0:
            pkg_rows.pop()
        rows.extend(pkg_rows)
    return rows


def fetch_pypi(start: date, end: date) -> list[dict]:
    rows = []
    for i, package in enumerate(_packages("pypi")):
        if i:
            time.sleep(_PAUSE_S)
        payload = _get_json(f"{PYPISTATS_URL}/{package}/overall", params={"mirrors": "false"})
        data = payload.get("data")
        if not isinstance(data, list):
            raise SourceFetchError(f"pypistats {package}: unexpected payload {str(payload)[:200]}")
        for d in data:
            if d.get("category") != "without_mirrors":
                continue
            if start.isoformat() <= d["date"] <= end.isoformat():
                rows.append({"date": d["date"], "ecosystem": "pypi", "package": package, "downloads": int(d["downloads"])})
    return rows

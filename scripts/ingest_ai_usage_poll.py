"""Monthly-manual ingest of one wave of Epoch AI's poll of US adults (run
with Ipsos) into data/latest/ai-usage-poll.json: the share who used each AI
service in the past 7 days, for personal use and for work.

Not part of the daily pipeline, because question wording can change between
waves and a changed question may not be comparable. A wave is only accepted
when its wording is already listed in ACCEPTED_WORDING; read the new wording
and the wave's documentation before adding to it.

Usage: uv run python scripts/ingest_ai_usage_poll.py 2026-11
"""

import csv
import io
import re
import sys
from datetime import UTC, date, datetime
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from aipulse import publish  # noqa: E402

CSV_URL = "https://epoch.ai/data/polling/polling_on_ai_usage_{month}_{year}.csv"
PAGE_URL = "https://epoch.ai/data/polling/{wave}"

QUESTIONS = {"personal": "us2_personal_services", "work": "us4_work_services"}

# The two personal wordings differ only in where "in the past 7 days" sits.
ACCEPTED_WORDING = {
    "personal": {
        "Which, if any, of the following AI services have you used in the past 7 days for personal use?",
        "Which, if any, of the following AI services have you used for personal use in the past 7 days?",
    },
    "work": {"Which, if any, of these AI services have you used for work in the past 7 days?"},
}

SERVICE_PROVIDERS = {
    "ChatGPT": "openai",
    "Claude": "anthropic",
    "Google Gemini": "google",
    "Microsoft Copilot": "microsoft",
    "Grok": "x-ai",
    "Meta AI": "meta",
    "Perplexity": "perplexity",
}
# Answers that are not a named service. "None" is kept separately as `none`.
_NOT_SERVICES = {"Other", "No answer"}


def _share(value: str) -> float:
    return round(float(value) / 100, 4)


def parse_wave(csv_text: str, wave: str) -> dict:
    rows = [r for r in csv.DictReader(io.StringIO(csv_text)) if r["demographic"] == "full_sample"]
    out: dict = {"wave": wave, "source_url": PAGE_URL.format(wave=wave)}
    for use, key in QUESTIONS.items():
        answers = [r for r in rows if r["question"] == key]
        if not answers:
            raise ValueError(f"{wave}: question {key} not found")
        question = answers[0]["question_verbatim"]
        if not any(w in question for w in ACCEPTED_WORDING[use]):
            raise ValueError(f"{wave}: unreviewed wording for {use} use: {question}")
        services, none = [], None
        for r in answers:
            if r["response"].startswith("None"):
                none = _share(r["pct"])
            elif r["response"] in SERVICE_PROVIDERS:
                services.append(
                    {
                        "service": r["response"],
                        "provider_id": SERVICE_PROVIDERS[r["response"]],
                        "share": _share(r["pct"]),
                        "ci_low": _share(r["ci_lo"]),
                        "ci_high": _share(r["ci_hi"]),
                    }
                )
            elif r["response"] not in _NOT_SERVICES:
                raise ValueError(f"{wave}: unknown answer {r['response']!r}; map it before ingesting")
        out[use] = {
            "question": question,
            "respondents": int(answers[0]["n_base"]),
            "none": none,
            "services": sorted(services, key=lambda s: -s["share"]),
        }
    return out


def merge_wave(previous: dict | None, wave: dict) -> list[dict]:
    waves = {w["wave"]: w for w in (previous or {}).get("waves", [])}
    waves[wave["wave"]] = wave
    return [waves[k] for k in sorted(waves)]


def main(wave: str) -> None:
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", wave):
        raise SystemExit("pass the wave as YYYY-MM, e.g. 2026-11")
    month = date.fromisoformat(f"{wave}-01").strftime("%b").lower()
    resp = requests.get(CSV_URL.format(month=month, year=wave[:4]), timeout=30)
    resp.raise_for_status()
    resp.encoding = "utf-8"
    waves = merge_wave(publish.load_previous("ai_usage_poll"), parse_wave(resp.text, wave))
    publish.write_latest(
        "ai_usage_poll",
        {
            "generated_at": datetime.now(UTC).isoformat(),
            "source": "Epoch AI, 'Polling on AI usage', in collaboration with Ipsos (epoch.ai/data/polling, CC BY)",
            "population": "US adults",
            "confidence_level": 0.9,
            "waves": waves,
        },
    )
    today_str = date.today().isoformat()
    path = f"data/latest/{publish.SOURCE_FILENAMES['ai_usage_poll']}"
    publish.write_manifest(today_str, {"ai_usage_poll": {"status": "ok", "last_success": today_str, "path": path}})
    print(f"Published wave {wave}; file now holds {', '.join(w['wave'] for w in waves)}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    main(sys.argv[1])

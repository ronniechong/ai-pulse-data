import csv
import importlib.util
import io
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "ingest_ai_usage_poll", Path(__file__).resolve().parents[1] / "scripts" / "ingest_ai_usage_poll.py"
)
ingest = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ingest)

PERSONAL = "Which, if any, of the following AI services have you used for personal use in the past 7 days?"
WORK = "Which, if any, of these AI services have you used for work in the past 7 days?"


def _csv(personal=PERSONAL, extra=()):
    answers = [
        ("us2_personal_services", personal, "full_sample", "ChatGPT", 35.47),
        ("us2_personal_services", personal, "age_group", "ChatGPT", 60),
        ("us2_personal_services", personal, "full_sample", "None (no personal AI use)", 38.28),
        ("us2_personal_services", personal, "full_sample", "No answer", 0.5),
        ("us4_work_services", WORK, "full_sample", "Claude", 8.46),
        *extra,
    ]
    cols = ["question", "question_verbatim", "demographic", "response", "pct", "n_base", "ci_lo", "ci_hi"]
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(cols)
    for question, wording, demographic, response, pct in answers:
        writer.writerow([question, wording, demographic, response, pct, 2013, pct - 1, pct + 1])
    return out.getvalue()


def test_parse_uses_full_sample_only():
    wave = ingest.parse_wave(_csv(), "2026-11")
    assert wave["personal"]["none"] == 0.3828
    assert wave["personal"]["respondents"] == 2013
    assert wave["personal"]["services"] == [
        {"service": "ChatGPT", "provider_id": "openai", "share": 0.3547, "ci_low": 0.3447, "ci_high": 0.3647}
    ]
    assert wave["work"]["services"][0]["provider_id"] == "anthropic"


def test_changed_wording_is_refused():
    with pytest.raises(ValueError, match="unreviewed wording"):
        ingest.parse_wave(_csv(personal="Which services have you ever used?"), "2026-12")


def test_new_service_must_be_mapped():
    extra = [("us4_work_services", WORK, "full_sample", "BrandNewBot", 3)]
    with pytest.raises(ValueError, match="BrandNewBot"):
        ingest.parse_wave(_csv(extra=extra), "2026-12")


def test_merge_replaces_a_wave_and_sorts():
    waves = ingest.merge_wave({"waves": [{"wave": "2026-11", "v": 1}]}, {"wave": "2026-10"})
    waves = ingest.merge_wave({"waves": waves}, {"wave": "2026-11", "v": 2})
    assert waves == [{"wave": "2026-10"}, {"wave": "2026-11", "v": 2}]

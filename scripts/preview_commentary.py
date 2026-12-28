"""Shows how recent days would read with the current rules and prompt, next to
what was published. Writes nothing and publishes nothing.

Without OPENROUTER_API_KEY it prints the rule-written text only. With one it
also asks the LLM (about a cent per day) and reports validation problems.

Usage: uv run python scripts/preview_commentary.py [days, default 5]
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from aipulse import history_rollup  # noqa: E402
from aipulse.commentary import (  # noqa: E402
    _call_openrouter_chat,
    _load_system_prompt,
    _render_user_message,
    render_template_commentary,
    validate_entities_and_numbers,
)
from aipulse.commentary_archive import build_archive_index  # noqa: E402
from aipulse.config import DATA_DIR, OPENROUTER_API_KEY  # noqa: E402
from aipulse.errors import CommentaryError  # noqa: E402
from aipulse.facts import compute_facts, compute_tone  # noqa: E402
from aipulse.pipeline import add_stories, load_story_context  # noqa: E402


def show(label: str, c: dict) -> None:
    print(f"\n[{label}] {c.get('tone', '')}\n{c['headline']}\n{c['summary']}")
    for h in c["highlights"]:
        print(f"  - {h}")


def main(days: int) -> None:
    history = history_rollup.rollup_to_history("rankings")
    context = load_story_context()
    published = {}
    for entry in build_archive_index():
        facts_path = DATA_DIR / entry["date"] / "facts.json"
        if facts_path.exists():
            published[json.loads(facts_path.read_text())["date"]] = entry
    for i in range(len(history) - days, len(history)):
        facts = add_stories(compute_facts(history[: i + 1]), context)
        tone = compute_tone(facts)
        print(f"\n{'=' * 20} {facts['date']}")
        if facts["date"] in published:
            show("published", published[facts["date"]])
        show("rules only", render_template_commentary(facts))
        if OPENROUTER_API_KEY:
            try:
                answer, _ = _call_openrouter_chat(_load_system_prompt(), _render_user_message(facts, tone))
                show("AI-worded", answer | {"tone": tone})
                print("problems:", validate_entities_and_numbers(answer, facts) or "none")
            except (CommentaryError, KeyError) as e:
                print("AI-worded: failed:", e)


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 5)

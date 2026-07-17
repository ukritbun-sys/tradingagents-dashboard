"""Lightweight batch translation for dashboard content into Simplified Chinese.

This is a translation-only pass over text TradingAgents has already
generated — it never re-runs any analysis. One structured LLM call
translates every field in a batch at once (all of a signal's reports, or
every agent's grade text, or every screened ticker's summary), which is
far cheaper than the multi-agent analysis that produced the English text
in the first place.

Best-effort throughout: any failure (a provider without structured-output
support, a transient API error) returns {} rather than raising, so a
translation hiccup never blocks saving the underlying English data.
"""
import logging
from typing import Any

from pydantic import create_model

from tradingagents.agents.utils.structured import bind_structured

logger = logging.getLogger(__name__)


def translate_to_chinese(llm: Any, fields: dict[str, str]) -> dict[str, str]:
    """Translate every non-empty value in ``fields`` to Simplified Chinese.

    ``fields`` maps arbitrary (must be valid Python-identifier) keys to
    English text. Returns a dict with the same keys mapped to their
    Simplified Chinese translation, or {} if nothing could be translated.
    Keys with empty/None values are skipped (not included in the result).
    """
    non_empty = {k: v for k, v in fields.items() if v and v.strip()}
    if not non_empty:
        return {}

    # A schema built from exactly the fields we're translating gets the same
    # provider-native structured-output reliability the rest of the app
    # already relies on (see tradingagents/agents/schemas.py), instead of
    # asking the model to hand back ad-hoc JSON and hoping it parses.
    translation_schema = create_model(
        "Translation", **{k: (str, ...) for k in non_empty}
    )
    structured_llm = bind_structured(llm, translation_schema, "Translator")
    if structured_llm is None:
        return {}

    prompt = (
        "Translate each of the following fields into Simplified Chinese (简体中文). "
        "Preserve markdown formatting, numbers, ticker symbols, and company names "
        "as-is. Translate naturally — do not translate word-for-word if it reads "
        "awkwardly. Return a translation for every field listed, using the exact "
        "same field names.\n\n"
        + "\n\n".join(f"### {key}\n{value}" for key, value in non_empty.items())
    )

    try:
        result = structured_llm.invoke(prompt)
    except Exception as exc:  # noqa: BLE001 - best-effort, never block saving English data
        logger.warning("Translation failed: %s", exc)
        return {}
    if result is None:
        return {}
    return result.model_dump()

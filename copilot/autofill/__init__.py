"""Playwright autofill engine and answer bank management."""

from copilot.autofill.answer_bank import (
    AnswerBank,
    AnswerDraft,
    load_answer_bank,
    match_question,
    save_answer_entry,
)
from copilot.autofill.engine import (
    AutofillFieldResult,
    AutofillReport,
    autofill_application,
    detect_portal_type,
    find_chromium_executable,
)

__all__ = [
    "AnswerBank",
    "AnswerDraft",
    "AutofillFieldResult",
    "AutofillReport",
    "autofill_application",
    "detect_portal_type",
    "find_chromium_executable",
    "load_answer_bank",
    "match_question",
    "save_answer_entry",
]

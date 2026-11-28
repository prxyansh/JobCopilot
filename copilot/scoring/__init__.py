"""Job filtering, ghost detection, explainable scoring, and evaluation pipeline."""

from copilot.scoring.extractors import (
    extract_experience_range,
    extract_salary_range,
    extract_skills_from_text,
    normalize_skill_name,
)
from copilot.scoring.filters import FilterResult, evaluate_filters
from copilot.scoring.scorer import ScoreBreakdown, score_job
from copilot.scoring.pipeline import ScoringSummary, run_scoring, score_single_job_in_db

__all__ = [
    "FilterResult",
    "ScoreBreakdown",
    "ScoringSummary",
    "evaluate_filters",
    "extract_experience_range",
    "extract_salary_range",
    "extract_skills_from_text",
    "normalize_skill_name",
    "run_scoring",
    "score_job",
    "score_single_job_in_db",
]

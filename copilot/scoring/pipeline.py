"""Batch filtering and scoring pipeline persisting results to SQLite."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Callable

from copilot.config import AIConfig, AppConfig
from copilot.resume import build_candidate_profile_context
from copilot.scoring.filters import evaluate_filters
from copilot.scoring.scorer import score_job
from copilot.scoring.similarity import TfidfSimilarity, fetch_ollama_embedding

if TYPE_CHECKING:
    from copilot.db import Database

EmbedFn = Callable[[str, AIConfig], list[float] | None]


@dataclass
class ScoringSummary:
    evaluated: int = 0
    passed: int = 0
    filtered_out: int = 0
    ghost_flagged: int = 0
    similarity_method: str = "tfidf"
    top_jobs: list[dict[str, Any]] = field(default_factory=list)


def _evaluate_and_persist_job(
    cfg: AppConfig,
    db: Database,
    job: dict[str, Any],
    *,
    user_skills: list[str],
    resume_text: str,
    tfidf: TfidfSimilarity,
    current: datetime,
    use_ollama: bool = False,
    resume_vec: list[float] | None = None,
    embed_fn: EmbedFn = fetch_ollama_embedding,
) -> tuple[bool, list[str], ScoreBreakdown]:
    filt = evaluate_filters(job, cfg, now=current)

    enriched_row = dict(job)
    if enriched_row.get("experience_min") is None and filt.experience_min is not None:
        enriched_row["experience_min"] = filt.experience_min
    if enriched_row.get("experience_max") is None and filt.experience_max is not None:
        enriched_row["experience_max"] = filt.experience_max
    if enriched_row.get("salary_min") is None and filt.salary_min is not None:
        enriched_row["salary_min"] = filt.salary_min
    if enriched_row.get("salary_max") is None and filt.salary_max is not None:
        enriched_row["salary_max"] = filt.salary_max
    if not enriched_row.get("salary_currency") and filt.salary_currency:
        enriched_row["salary_currency"] = filt.salary_currency

    job_vec: list[float] | None = None
    if use_ollama and resume_vec is not None:
        job_vec = embed_fn(f"{job['title']}\n{job['description']}", cfg.ai)

    breakdown = score_job(
        enriched_row,
        cfg,
        user_skills=user_skills,
        resume_text=resume_text,
        tfidf=tfidf,
        resume_embedding=resume_vec,
        job_embedding=job_vec,
    )

    db.save_job_evaluation(
        job_id=int(job["id"]),
        filter_passed=filt.passed,
        filter_reasons=filt.all_reasons,
        score=breakdown.total_score,
        score_breakdown=breakdown.to_dict(),
        experience_min=filt.experience_min,
        experience_max=filt.experience_max,
        salary_min=filt.salary_min,
        salary_max=filt.salary_max,
        salary_currency=filt.salary_currency,
        now=current,
    )
    return filt.passed, filt.all_reasons, breakdown, filt.is_ghost_suspected


def score_single_job_in_db(
    cfg: AppConfig,
    db: Database,
    job_id: int,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Filter and score one stored job immediately (used after Chrome tab capture/enrichment)."""
    job = db.get_job(job_id)
    if job is None:
        raise ValueError(f"Job id {job_id} not found.")
    current = now or datetime.now(timezone.utc)
    user_skills, resume_text = build_candidate_profile_context(cfg)
    corpus = [resume_text, f"{job['title']}\n{job['description']}"]
    tfidf = TfidfSimilarity(corpus)
    passed, reasons, breakdown, _ = _evaluate_and_persist_job(
        cfg,
        db,
        job,
        user_skills=user_skills,
        resume_text=resume_text,
        tfidf=tfidf,
        current=current,
    )
    return {
        "job_id": job_id,
        "filter_passed": passed,
        "filter_reasons": reasons,
        "score": breakdown.total_score,
        "score_breakdown": breakdown.to_dict(),
    }


def run_scoring(
    cfg: AppConfig,
    db: Database,
    *,
    rescore: bool = False,
    now: datetime | None = None,
    embed_fn: EmbedFn = fetch_ollama_embedding,
) -> ScoringSummary:
    """Filter and score stored jobs, persisting breakdown and filter diagnostics in SQLite."""
    current = now or datetime.now(timezone.utc)
    jobs = db.get_jobs_for_scoring(rescore=rescore)
    summary = ScoringSummary()
    if not jobs:
        summary.top_jobs = db.get_top_ranked_jobs(limit=cfg.followup.digest_top_n)
        return summary

    user_skills, resume_text = build_candidate_profile_context(cfg)
    corpus = [resume_text, *(f"{j['title']}\n{j['description']}" for j in jobs)]
    tfidf = TfidfSimilarity(corpus)

    resume_vec: list[float] | None = None
    use_ollama = cfg.ai.provider == "ollama"
    if use_ollama:
        resume_vec = embed_fn(resume_text, cfg.ai)
        if resume_vec is None:
            use_ollama = False
        else:
            summary.similarity_method = "ollama"

    for job in jobs:
        passed, _, _, is_ghost = _evaluate_and_persist_job(
            cfg,
            db,
            job,
            user_skills=user_skills,
            resume_text=resume_text,
            tfidf=tfidf,
            current=current,
            use_ollama=use_ollama,
            resume_vec=resume_vec,
            embed_fn=embed_fn,
        )

        summary.evaluated += 1
        if passed:
            summary.passed += 1
        else:
            summary.filtered_out += 1
        if is_ghost:
            summary.ghost_flagged += 1

    summary.top_jobs = db.get_top_ranked_jobs(limit=cfg.followup.digest_top_n)
    return summary

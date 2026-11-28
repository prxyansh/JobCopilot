"""Explainable 0-100 job scoring across title, skills, similarity, seniority, and salary."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any, Sequence

from copilot.collectors.normalize import normalize_title
from copilot.config import AppConfig
from copilot.scoring.extractors import (
    convert_salary_currency,
    extract_experience_range,
    extract_salary_range,
    extract_skills_from_text,
    normalize_skill_name,
)
from copilot.scoring.similarity import TfidfSimilarity, cosine_dense

_GENERIC_ROLE_WORDS = {
    "engineer",
    "developer",
    "programmer",
    "specialist",
    "analyst",
    "associate",
    "senior",
    "junior",
    "staff",
    "lead",
    "principal",
    "i",
    "ii",
    "iii",
    "iv",
    "1",
    "2",
    "3",
}


@dataclass(frozen=True)
class ScoreBreakdown:
    total_score: float
    sub_scores: dict[str, float]
    similarity_method: str
    matched_skills: list[str] = field(default_factory=list)
    missing_skills: list[str] = field(default_factory=list)
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_score": self.total_score,
            "sub_scores": self.sub_scores,
            "similarity_method": self.similarity_method,
            "matched_skills": self.matched_skills,
            "missing_skills": self.missing_skills,
            "reason": self.reason,
        }


def _score_title(job_title: str, target_roles: tuple[str, ...]) -> tuple[float, str]:
    if not target_roles:
        return 70.0, "no target_roles configured"
    norm_job = normalize_title(job_title)
    job_tokens = set(norm_job.split())
    job_domain = job_tokens - _GENERIC_ROLE_WORDS

    best = 0.0
    best_role = target_roles[0]
    for role in target_roles:
        norm_role = normalize_title(role)
        if not norm_role:
            continue
        if norm_role == norm_job or norm_role in norm_job:
            return 100.0, f"direct match for '{role}'"

        role_tokens = set(norm_role.split())
        role_domain = role_tokens - _GENERIC_ROLE_WORDS
        if role_domain:
            domain_overlap = len(role_domain & job_domain) / len(role_domain)
        else:
            domain_overlap = 0.0
        full_overlap = len(role_tokens & job_tokens) / max(1, len(role_tokens | job_tokens))
        candidate = 100.0 * (0.75 * domain_overlap + 0.25 * full_overlap)
        if candidate > best:
            best = candidate
            best_role = role

    rounded = round(min(100.0, best), 1)
    if rounded >= 75:
        return rounded, f"strong title overlap with '{best_role}'"
    if rounded >= 40:
        return rounded, f"partial title overlap with '{best_role}'"
    return rounded, f"weak title overlap with target roles"


def _score_skills(
    jd_text: str, user_skills: tuple[str, ...]
) -> tuple[float, list[str], list[str], str]:
    user_map: dict[str, str] = {}
    for s in user_skills:
        canon = normalize_skill_name(s)
        user_map[canon.lower()] = canon

    jd_skills = extract_skills_from_text(jd_text, extra_skills=user_skills)
    if not jd_skills:
        return 50.0, [], [], "no specific skills extracted from description"

    matched = [s for s in jd_skills if s.lower() in user_map]
    missing = [s for s in jd_skills if s.lower() not in user_map]

    recall = len(matched) / max(len(jd_skills), 3)
    depth_bonus = min(1.0, len(matched) / 5.0)
    score = round(100.0 * (0.75 * recall + 0.25 * depth_bonus), 1)
    note = f"matches {len(matched)}/{len(jd_skills)} listed skills"
    return score, matched, missing, note


def _infer_title_years(title: str) -> tuple[float, float] | None:
    low = title.lower()
    if re.search(r"\bintern\b", low):
        return 0.0, 1.0
    if re.search(r"\b(junior|jr\.?|entry|graduate|fresher)\b", low):
        return 0.0, 2.0
    if re.search(r"\b(principal|distinguished|director)\b", low):
        return 9.0, 16.0
    if re.search(r"\b(staff|architect)\b", low):
        return 7.0, 13.0
    if re.search(r"\b(senior|sr\.?|lead|iii)\b", low):
        return 4.0, 9.0
    if re.search(r"\b(ii|mid)\b", low):
        return 2.0, 5.0
    return None


def _score_seniority(
    title: str,
    exp_min: float | None,
    exp_max: float | None,
    user_years: float,
) -> tuple[float, str]:
    lo, hi = exp_min, exp_max
    inferred = False
    if lo is None and hi is None:
        title_range = _infer_title_years(title)
        if title_range is not None:
            lo, hi = title_range
            inferred = True

    if lo is None and hi is None:
        return 70.0, "seniority unspecified"

    eff_lo = lo if lo is not None else 0.0
    eff_hi = hi if hi is not None else eff_lo + 4.0

    if eff_lo - 0.5 <= user_years <= eff_hi + 1.5:
        label = "title level" if inferred else f"{eff_lo:g}+ yrs"
        return 100.0, f"experience ({user_years:g}y) fits {label}"

    if user_years > eff_hi + 1.5:
        over = user_years - eff_hi
        score = max(55.0, round(90.0 - 8.0 * over, 1))
        return score, f"may be slightly overqualified ({user_years:g}y vs {eff_lo:g}-{eff_hi:g}y)"

    gap = eff_lo - user_years
    score = max(15.0, round(85.0 - 25.0 * gap, 1))
    return score, f"stretch seniority ({user_years:g}y vs {eff_lo:g}+ yrs)"


def _score_salary(
    sal_min: int | None,
    sal_max: int | None,
    sal_curr: str | None,
    floor: int,
    user_currency: str,
) -> tuple[float, str]:
    if floor <= 0:
        return 75.0, "no salary floor set"
    if sal_min is None and sal_max is None:
        return 60.0, "salary unlisted"

    ref = sal_max if sal_max is not None else sal_min
    assert ref is not None
    converted = convert_salary_currency(int(ref), sal_curr, user_currency)
    ratio = converted / float(floor)
    curr_label = sal_curr or user_currency

    if ratio >= 1.15:
        return 100.0, f"salary ({int(ref):,} {curr_label}) well above floor"
    if ratio >= 1.0:
        return 85.0, f"salary ({int(ref):,} {curr_label}) meets floor"
    if ratio >= 0.85:
        return 50.0, f"salary ({int(ref):,} {curr_label}) slightly below floor"
    return 15.0, f"salary ({int(ref):,} {curr_label}) below floor"


def score_job(
    job_row: dict[str, Any],
    cfg: AppConfig,
    *,
    user_skills: tuple[str, ...],
    resume_text: str,
    tfidf: TfidfSimilarity,
    resume_embedding: Sequence[float] | None = None,
    job_embedding: Sequence[float] | None = None,
) -> ScoreBreakdown:
    """Compute an explainable 0-100 score and skill/reason breakdown for a job."""
    title = str(job_row.get("title") or "")
    description = str(job_row.get("description") or "")
    combined_text = f"{title}\n{description}"

    title_score, title_note = _score_title(title, cfg.profile.target_roles)
    skills_score, matched, missing, skills_note = _score_skills(combined_text, user_skills)

    if resume_embedding is not None and job_embedding is not None:
        raw_sim = cosine_dense(resume_embedding, job_embedding)
        sim_score = round(max(0.0, min(100.0, ((raw_sim - 0.20) / 0.65) * 100.0)), 1)
        sim_method = "ollama"
    else:
        raw_sim = tfidf.similarity(resume_text, combined_text)
        sim_score = round(max(0.0, min(100.0, raw_sim * 180.0)), 1)
        sim_method = "tfidf"

    exp_min = job_row.get("experience_min")
    exp_max = job_row.get("experience_max")
    if exp_min is None and exp_max is None:
        exp_min, exp_max = extract_experience_range(description, title)
    seniority_score, seniority_note = _score_seniority(
        title, exp_min, exp_max, cfg.profile.experience_years
    )

    sal_min = job_row.get("salary_min")
    sal_max = job_row.get("salary_max")
    sal_curr = job_row.get("salary_currency")
    if sal_min is None and sal_max is None:
        sal_min, sal_max, sal_curr = extract_salary_range(
            description, default_currency=cfg.profile.salary_currency
        )
    floor = max(cfg.filters.min_salary, cfg.profile.salary_floor)
    salary_score, salary_note = _score_salary(
        sal_min, sal_max, sal_curr, floor, cfg.profile.salary_currency
    )

    w = cfg.scoring.weights
    total = (
        w.title_match * title_score
        + w.skills_overlap * skills_score
        + w.text_similarity * sim_score
        + w.seniority_fit * seniority_score
        + w.salary_fit * salary_score
    )
    total_rounded = round(max(0.0, min(100.0, total)), 1)

    sub_scores = {
        "title_match": title_score,
        "skills_overlap": skills_score,
        "text_similarity": sim_score,
        "seniority_fit": seniority_score,
        "salary_fit": salary_score,
    }

    matched_preview = f" ({', '.join(matched[:6])})" if matched else ""
    missing_preview = f"; missing: {', '.join(missing[:4])}" if missing else ""
    reason = (
        f"{title_note}; {skills_note}{matched_preview}{missing_preview}; "
        f"{seniority_note}; {salary_note}."
    )

    return ScoreBreakdown(
        total_score=total_rounded,
        sub_scores=sub_scores,
        similarity_method=sim_method,
        matched_skills=matched,
        missing_skills=missing,
        reason=reason,
    )

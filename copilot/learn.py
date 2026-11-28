"""Outcome learning analytics and conservative scoring weight recommendations."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import re
from typing import TYPE_CHECKING, Any

import yaml

from copilot.config import AppConfig, ScoringWeights

if TYPE_CHECKING:
    from copilot.db import Database

_POSITIVE_STATUSES = {"replied", "interview", "offer"}
_TRACKED_OUTCOME_STATUSES = {"applied", "replied", "interview", "offer", "rejected"}
_WEIGHT_KEYS = (
    "title_match",
    "skills_overlap",
    "text_similarity",
    "seniority_fit",
    "salary_fit",
)


@dataclass(frozen=True)
class GroupStats:
    label: str
    total: int
    positive: int
    reply_rate: float


@dataclass(frozen=True)
class WeightSuggestion:
    enough_data: bool
    sample_size: int
    current_weights: dict[str, float]
    suggested_weights: dict[str, float]
    rationale: str


@dataclass(frozen=True)
class LearningReport:
    total_outcomes: int
    positive_outcomes: int
    overall_reply_rate: float
    by_role: list[GroupStats] = field(default_factory=list)
    by_score_band: list[GroupStats] = field(default_factory=list)
    by_company: list[GroupStats] = field(default_factory=list)
    by_source: list[GroupStats] = field(default_factory=list)
    weight_suggestion: WeightSuggestion | None = None


def _role_bucket(title: str) -> str:
    low = (title or "").lower()
    if "intern" in low:
        return "Intern"
    if any(k in low for k in ("ai", "ml", "machine learning", "llm")):
        return "AI / ML"
    if "full stack" in low or "fullstack" in low:
        return "Full Stack"
    if "backend" in low or "back-end" in low:
        return "Backend"
    if "data" in low:
        return "Data"
    if "frontend" in low or "front-end" in low:
        return "Frontend"
    return "Software Engineer"


def _score_band(score: float | None) -> str:
    if score is None:
        return "unscored"
    if score >= 80:
        return "80-100"
    if score >= 60:
        return "60-79"
    if score >= 40:
        return "40-59"
    return "0-39"


def _aggregate_groups(rows: list[dict[str, Any]], key_fn: Any) -> list[GroupStats]:
    counts: dict[str, list[int]] = {}
    for row in rows:
        label = str(key_fn(row))
        total, pos = counts.get(label, [0, 0])
        total += 1
        if row["status"] in _POSITIVE_STATUSES:
            pos += 1
        counts[label] = [total, pos]

    stats = [
        GroupStats(
            label=label,
            total=tot,
            positive=pos,
            reply_rate=round(pos / tot, 3) if tot else 0.0,
        )
        for label, (tot, pos) in counts.items()
    ]
    stats.sort(key=lambda g: (-g.reply_rate, -g.total, g.label))
    return stats


def _compute_weight_suggestion(
    rows: list[dict[str, Any]], weights: ScoringWeights, min_samples: int = 5
) -> WeightSuggestion:
    current = {
        "title_match": round(weights.title_match, 4),
        "skills_overlap": round(weights.skills_overlap, 4),
        "text_similarity": round(weights.text_similarity, 4),
        "seniority_fit": round(weights.seniority_fit, 4),
        "salary_fit": round(weights.salary_fit, 4),
    }

    scored_rows: list[tuple[bool, dict[str, float]]] = []
    for row in rows:
        raw_bd = row.get("score_breakdown_json")
        if not raw_bd:
            continue
        try:
            bd = json.loads(raw_bd)
            subs = bd.get("sub_scores")
        except ValueError:
            continue
        if isinstance(subs, dict) and all(k in subs for k in _WEIGHT_KEYS):
            scored_rows.append((row["status"] in _POSITIVE_STATUSES, subs))

    pos_rows = [s for is_pos, s in scored_rows if is_pos]
    neg_rows = [s for is_pos, s in scored_rows if not is_pos]

    if len(scored_rows) < min_samples or len(pos_rows) < 2 or len(neg_rows) < 2:
        return WeightSuggestion(
            enough_data=False,
            sample_size=len(scored_rows),
            current_weights=current,
            suggested_weights=current,
            rationale=(
                f"Only {len(scored_rows)} scored outcomes logged "
                f"({len(pos_rows)} positive, {len(neg_rows)} non-positive). "
                f"Log at least {min_samples} outcomes (>=2 positive and >=2 non-positive) "
                "before adjusting scoring weights."
            ),
        )

    diffs: dict[str, float] = {}
    for key in _WEIGHT_KEYS:
        pos_mean = sum(float(s[key]) for s in pos_rows) / len(pos_rows)
        neg_mean = sum(float(s[key]) for s in neg_rows) / len(neg_rows)
        diffs[key] = pos_mean - neg_mean

    # Conservative bounded nudges (max +/- 0.05 before renormalization), floor >= 0.05
    raw_suggested: dict[str, float] = {}
    for key in _WEIGHT_KEYS:
        nudge = max(-0.05, min(0.05, diffs[key] / 400.0))
        raw_suggested[key] = max(0.05, current[key] + nudge)

    total_w = sum(raw_suggested.values())
    suggested = {k: round(v / total_w, 4) for k, v in raw_suggested.items()}
    # Adjust rounding drift onto the largest key so sum == 1.0000
    largest = max(suggested, key=lambda k: suggested[k])
    drift = round(1.0 - sum(suggested.values()), 4)
    suggested[largest] = round(suggested[largest] + drift, 4)

    strongest_pos = max(_WEIGHT_KEYS, key=lambda k: diffs[k])
    rationale = (
        f"Across {len(scored_rows)} outcomes ({len(pos_rows)} replies/interviews/offers), "
        f"'{strongest_pos}' showed the strongest positive lift (+{diffs[strongest_pos]:.1f} avg sub-score). "
        "Applied bounded <=5% weight nudges."
    )
    return WeightSuggestion(
        enough_data=True,
        sample_size=len(scored_rows),
        current_weights=current,
        suggested_weights=suggested,
        rationale=rationale,
    )


def analyze_outcomes(db: Database, cfg: AppConfig) -> LearningReport:
    """Summarize reply/interview rates by role, score band, company, source, and suggest weights."""
    rows = [
        r
        for r in db.get_outcome_jobs()
        if r.get("status") in _TRACKED_OUTCOME_STATUSES
    ]
    total = len(rows)
    pos = sum(1 for r in rows if r.get("status") in _POSITIVE_STATUSES)
    rate = round(pos / total, 3) if total else 0.0

    return LearningReport(
        total_outcomes=total,
        positive_outcomes=pos,
        overall_reply_rate=rate,
        by_role=_aggregate_groups(rows, lambda r: _role_bucket(r.get("title", ""))),
        by_score_band=_aggregate_groups(rows, lambda r: _score_band(r.get("score"))),
        by_company=_aggregate_groups(rows, lambda r: r.get("company", "Unknown")),
        by_source=_aggregate_groups(rows, lambda r: r.get("source", "unknown")),
        weight_suggestion=_compute_weight_suggestion(rows, cfg.scoring.weights),
    )


def apply_suggested_weights(config_path: str | Path, weights: dict[str, float]) -> None:
    """Write approved scoring weights back into `config.yaml`."""
    p = Path(config_path)
    raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"Expected YAML mapping in {p}")
    scoring_sec = raw.get("scoring")
    if not isinstance(scoring_sec, dict):
        scoring_sec = {}
    scoring_sec["weights"] = {k: float(weights[k]) for k in _WEIGHT_KEYS}
    raw["scoring"] = scoring_sec
    p.write_text(yaml.safe_dump(raw, sort_keys=False, allow_unicode=True), encoding="utf-8")


def format_learning_report(report: LearningReport) -> str:
    """Format LearningReport into human-readable CLI output."""
    lines = [
        f"OUTCOME LEARNING REPORT — Tracked: {report.total_outcomes}, "
        f"Positive replies/interviews/offers: {report.positive_outcomes} "
        f"({report.overall_reply_rate * 100:.1f}%)",
        "-" * 72,
    ]
    if report.total_outcomes == 0:
        lines.append("No applied/outcome jobs logged yet. Mark applications via `copilot status <id> applied`.")
        return "\n".join(lines)

    for title, groups in (
        ("By Role", report.by_role),
        ("By Score Band", report.by_score_band),
        ("By Source", report.by_source),
        ("By Company", report.by_company[:10]),
    ):
        if not groups:
            continue
        lines.append(f"{title}:")
        for g in groups:
            lines.append(
                f"  - {g.label:<22} {g.positive}/{g.total} positive ({g.reply_rate * 100:.1f}%)"
            )

    ws = report.weight_suggestion
    if ws is not None:
        lines.append("-" * 72)
        lines.append(f"Weight Suggestion: {ws.rationale}")
        if ws.enough_data:
            for k in _WEIGHT_KEYS:
                lines.append(
                    f"  {k:<18} current={ws.current_weights[k]:.3f} -> suggested={ws.suggested_weights[k]:.3f}"
                )
    return "\n".join(lines)

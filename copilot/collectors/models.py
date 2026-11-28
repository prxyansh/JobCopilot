"""Shared data models for job collectors."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class CollectedJob:
    """Normalized representation of a job posting returned by any collector."""

    source: str
    source_name: str
    title: str
    company: str
    apply_url: str
    description: str = ""
    external_id: str | None = None
    company_slug: str | None = None
    location: str = ""
    remote_type: str = "unknown"
    posted_at: str | None = None
    salary_min: int | None = None
    salary_max: int | None = None
    salary_currency: str | None = None
    experience_min: float | None = None
    experience_max: float | None = None
    canonical_url: str | None = None
    raw_metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class SourceOutcome:
    """Isolated execution outcome for a single collector source."""

    source_name: str
    collector_type: str
    status: str  # "ok" | "error" | "skipped"
    jobs: list[CollectedJob] = field(default_factory=list)
    duration_ms: int = 0
    error_message: str | None = None


@dataclass(slots=True)
class CollectionSummary:
    """Aggregate summary across all collector sources for one run."""

    run_id: str
    outcomes: list[SourceOutcome] = field(default_factory=list)
    total_fetched: int = 0
    total_new: int = 0
    total_updated: int = 0
    total_merged: int = 0
    total_reposted: int = 0
    errors: list[str] = field(default_factory=list)

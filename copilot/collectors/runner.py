"""Isolated collector orchestrator and health reporting."""

from __future__ import annotations

from datetime import datetime, timezone
import logging
import time
from typing import TYPE_CHECKING, Any, Callable
import uuid

from copilot.collectors.aggregators import PUBLIC_BOARD_COLLECTORS
from copilot.collectors.ashby import collect_ashby_board
from copilot.collectors.ats_extended import (
    collect_recruitee_board,
    collect_smartrecruiters_board,
    collect_workable_board,
)
from copilot.collectors.career_page import collect_career_page
from copilot.collectors.email_alerts import IMAPFactory, collect_email_alerts
from copilot.collectors.greenhouse import collect_greenhouse_board
from copilot.collectors.http_client import HttpClient
from copilot.collectors.lever import collect_lever_board
from copilot.collectors.models import CollectedJob, CollectionSummary, SourceOutcome
from copilot.collectors.rss import collect_rss_feed
from copilot.config import AppConfig

if TYPE_CHECKING:
    from copilot.db import Database

logger = logging.getLogger("copilot.collectors.runner")


def _run_isolated(
    source_name: str,
    collector_type: str,
    fn: Callable[[], list[CollectedJob]],
) -> SourceOutcome:
    start = time.monotonic()
    try:
        jobs = fn()
        elapsed_ms = int((time.monotonic() - start) * 1000)
        logger.info("Collector %s succeeded: %d jobs in %dms", source_name, len(jobs), elapsed_ms)
        return SourceOutcome(
            source_name=source_name,
            collector_type=collector_type,
            status="ok",
            jobs=jobs,
            duration_ms=elapsed_ms,
        )
    except Exception as exc:
        elapsed_ms = int((time.monotonic() - start) * 1000)
        logger.error("Collector %s failed (%dms): %s", source_name, elapsed_ms, exc)
        return SourceOutcome(
            source_name=source_name,
            collector_type=collector_type,
            status="error",
            jobs=[],
            duration_ms=elapsed_ms,
            error_message=str(exc),
        )


def run_collection(
    cfg: AppConfig,
    db: Database,
    *,
    http_client: HttpClient | None = None,
    imap_factory: IMAPFactory | None = None,
    now: datetime | None = None,
) -> CollectionSummary:
    """Execute all configured collectors in isolation, persist jobs, and log health."""
    run_id = uuid.uuid4().hex[:12]
    run_dt = now or datetime.now(timezone.utc)
    client = http_client or HttpClient(
        timeout_seconds=cfg.collectors.http_timeout_seconds,
        max_retries=cfg.collectors.max_retries,
        backoff_seconds=cfg.collectors.retry_backoff_seconds,
        user_agent=cfg.collectors.user_agent,
    )

    tasks: list[tuple[str, str, Callable[[], list[CollectedJob]]]] = []

    for slug in cfg.collectors.greenhouse_slugs:
        tasks.append(
            (
                f"greenhouse:{slug}",
                "greenhouse",
                lambda s=slug: collect_greenhouse_board(s, client),
            )
        )
    for slug in cfg.collectors.lever_slugs:
        tasks.append(
            (
                f"lever:{slug}",
                "lever",
                lambda s=slug: collect_lever_board(s, client),
            )
        )
    for slug in cfg.collectors.ashby_slugs:
        tasks.append(
            (
                f"ashby:{slug}",
                "ashby",
                lambda s=slug: collect_ashby_board(s, client),
            )
        )
    for feed in cfg.collectors.rss_feeds:
        tasks.append(
            (
                f"rss:{feed.name}",
                "rss",
                lambda f=feed: collect_rss_feed(f.name, f.url, client),
            )
        )
    for slug in cfg.collectors.workable_slugs:
        tasks.append(
            (
                f"workable:{slug}",
                "workable",
                lambda s=slug: collect_workable_board(s, client),
            )
        )
    for slug in cfg.collectors.smartrecruiters_slugs:
        tasks.append(
            (
                f"smartrecruiters:{slug}",
                "smartrecruiters",
                lambda s=slug: collect_smartrecruiters_board(s, client),
            )
        )
    for slug in cfg.collectors.recruitee_slugs:
        tasks.append(
            (
                f"recruitee:{slug}",
                "recruitee",
                lambda s=slug: collect_recruitee_board(s, client),
            )
        )
    for page in cfg.collectors.career_pages:
        tasks.append(
            (
                f"career:{page.name}",
                "career_page",
                lambda p=page: collect_career_page(
                    p.name, p.url, client, max_links=p.max_links
                ),
            )
        )
    for board in cfg.collectors.public_boards:
        fn = PUBLIC_BOARD_COLLECTORS[board]
        tasks.append(
            (
                f"board:{board}",
                board,
                lambda f=fn: f(client),
            )
        )

    summary = CollectionSummary(run_id=run_id)

    for source_name, collector_type, fn in tasks:
        outcome = _run_isolated(source_name, collector_type, fn)
        _persist_outcome(db, run_id, outcome, summary, run_dt)

    if cfg.collectors.email_imap.enabled:
        imap_kwargs: dict[str, Any] = {"now": run_dt}
        if imap_factory is not None:
            imap_kwargs["imap_factory"] = imap_factory
        outcome = _run_isolated(
            f"email_imap:{cfg.collectors.email_imap.folder}",
            "email_imap",
            lambda: collect_email_alerts(cfg.collectors.email_imap, **imap_kwargs),
        )
        _persist_outcome(db, run_id, outcome, summary, run_dt)
    else:
        db.record_collector_run(
            run_id=run_id,
            source_name=f"email_imap:{cfg.collectors.email_imap.folder}",
            collector_type="email_imap",
            status="skipped",
            started_at=run_dt,
        )

    return summary


def _persist_outcome(
    db: Database,
    run_id: str,
    outcome: SourceOutcome,
    summary: CollectionSummary,
    run_dt: datetime,
) -> None:
    summary.outcomes.append(outcome)
    jobs_new = 0
    jobs_updated = 0

    if outcome.status == "ok":
        for job in outcome.jobs:
            res = db.upsert_job(job, now=run_dt)
            summary.total_fetched += 1
            if res.action == "inserted":
                jobs_new += 1
                summary.total_new += 1
            elif res.action == "merged":
                jobs_updated += 1
                summary.total_merged += 1
            elif res.action == "reposted":
                jobs_updated += 1
                summary.total_reposted += 1
            else:
                jobs_updated += 1
                summary.total_updated += 1
    elif outcome.error_message:
        summary.errors.append(f"{outcome.source_name}: {outcome.error_message}")

    db.record_collector_run(
        run_id=run_id,
        source_name=outcome.source_name,
        collector_type=outcome.collector_type,
        status=outcome.status,
        jobs_fetched=len(outcome.jobs),
        jobs_new=jobs_new,
        jobs_updated=jobs_updated,
        duration_ms=outcome.duration_ms,
        error_message=outcome.error_message,
        started_at=run_dt,
    )


def format_health_report(rows: list[dict[str, Any]]) -> str:
    """Format collector health report rows into an ASCII summary table."""
    if not rows:
        return "No collector runs recorded yet. Run `python -m copilot collect` first."

    name_width = max(26, max(len(str(r["source_name"])) for r in rows) + 2)
    sep_width = name_width + 52
    lines = [
        "SOURCE HEALTH REPORT",
        "-" * sep_width,
        f"{'Source':<{name_width}} {'Health':<10} {'Runs':>4} {'Err':>4} {'Fetched':>7}  Last Error",
        "-" * sep_width,
    ]
    for row in rows:
        err = (row["last_error"] or "-")[:42]
        lines.append(
            f"{row['source_name']:<{name_width}} {row['health']:<10} "
            f"{row['total_runs']:>4} {row['error_count']:>4} "
            f"{row['last_fetched']:>7}  {err}"
        )
    failing = [r["source_name"] for r in rows if r["health"] in {"failing", "degraded"}]
    if failing:
        lines.append("-" * sep_width)
        lines.append(f"ATTENTION: Unhealthy sources: {', '.join(failing)}")
    return "\n".join(lines)

"""Job collectors for public ATS APIs, RSS/Atom feeds, IMAP alerts, and manual URLs."""

from copilot.collectors.aggregators import (
    PUBLIC_BOARD_COLLECTORS,
    collect_arbeitnow,
    collect_himalayas,
    collect_jobicy,
    collect_remoteok,
    collect_remotive,
)
from copilot.collectors.ashby import collect_ashby_board, fetch_single_ashby_job
from copilot.collectors.ats_extended import (
    collect_recruitee_board,
    collect_smartrecruiters_board,
    collect_workable_board,
)
from copilot.collectors.career_page import collect_career_page
from copilot.collectors.email_alerts import collect_email_alerts, parse_alert_email_bytes
from copilot.collectors.enrich import EnrichmentSummary, enrich_incomplete_jobs
from copilot.collectors.greenhouse import collect_greenhouse_board, fetch_single_greenhouse_job
from copilot.collectors.http_client import CollectorError, HttpClient
from copilot.collectors.lever import collect_lever_board, fetch_single_lever_job
from copilot.collectors.manual import collect_manual_url, is_login_walled_url
from copilot.collectors.models import CollectedJob, CollectionSummary, SourceOutcome
from copilot.collectors.runner import format_health_report, run_collection

__all__ = [
    "CollectedJob",
    "CollectionSummary",
    "CollectorError",
    "EnrichmentSummary",
    "HttpClient",
    "PUBLIC_BOARD_COLLECTORS",
    "SourceOutcome",
    "collect_arbeitnow",
    "collect_ashby_board",
    "collect_career_page",
    "collect_email_alerts",
    "collect_greenhouse_board",
    "collect_himalayas",
    "collect_jobicy",
    "collect_lever_board",
    "collect_manual_url",
    "collect_recruitee_board",
    "collect_remoteok",
    "collect_remotive",
    "collect_smartrecruiters_board",
    "collect_workable_board",
    "enrich_incomplete_jobs",
    "fetch_single_ashby_job",
    "fetch_single_greenhouse_job",
    "fetch_single_lever_job",
    "format_health_report",
    "is_login_walled_url",
    "parse_alert_email_bytes",
    "run_collection",
]

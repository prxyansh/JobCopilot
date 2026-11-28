"""Public-page JD enrichment for email-alert snippets (never scrapes login-walled portals)."""

from __future__ import annotations

from dataclasses import dataclass, field
import logging
from typing import TYPE_CHECKING

from copilot.collectors.http_client import CollectorError, HttpClient
from copilot.collectors.manual import collect_manual_url, is_login_walled_url
from copilot.collectors.normalize import html_to_text

if TYPE_CHECKING:
    from copilot.db import Database

logger = logging.getLogger("copilot.collectors.enrich")


@dataclass(frozen=True)
class EnrichmentSummary:
    candidates: int
    enriched: int
    skipped_login_walled: int
    failed: int
    enriched_job_ids: list[int] = field(default_factory=list)


def enrich_incomplete_jobs(
    db: Database,
    http_client: HttpClient,
    *,
    limit: int = 30,
    min_desc_len: int = 250,
) -> EnrichmentSummary:
    """Fetch full JDs for short email-alert jobs whose URLs point to public ATS/career pages."""
    candidates = db.get_jobs_needing_enrichment(limit=limit, min_desc_len=min_desc_len)
    enriched_ids: list[int] = []
    skipped_login_walled = 0
    failed = 0

    for row in candidates:
        job_id = int(row["id"])
        apply_url = str(row.get("apply_url") or "").strip()
        if not apply_url or is_login_walled_url(apply_url):
            skipped_login_walled += 1
            continue

        try:
            collected = collect_manual_url(apply_url, http_client)
        except CollectorError as exc:
            logger.debug("Enrichment skipped/failed for job #%d (%s): %s", job_id, apply_url, exc)
            failed += 1
            continue
        except Exception as exc:
            logger.warning("Unexpected enrichment error for job #%d (%s): %s", job_id, apply_url, exc)
            failed += 1
            continue

        new_desc = html_to_text(collected.description) if "<" in collected.description else collected.description.strip()
        old_desc = str(row.get("description") or "").strip()
        if new_desc and len(new_desc) > len(old_desc) + 30:
            db.update_enriched_description(
                job_id,
                description=new_desc,
                location=collected.location or None,
                remote_type=collected.remote_type if collected.remote_type != "unknown" else None,
            )
            enriched_ids.append(job_id)

    return EnrichmentSummary(
        candidates=len(candidates),
        enriched=len(enriched_ids),
        skipped_login_walled=skipped_login_walled,
        failed=failed,
        enriched_job_ids=enriched_ids,
    )

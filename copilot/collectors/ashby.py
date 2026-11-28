"""Collector for the public Ashby Posting API."""

from __future__ import annotations

import re
from typing import Any

from copilot.collectors.http_client import CollectorError, HttpClient
from copilot.collectors.models import CollectedJob
from copilot.collectors.normalize import html_to_text, infer_remote_type

_BOARD_API = "https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true"


def _format_company_name(slug: str) -> str:
    return " ".join(part.capitalize() for part in re.split(r"[-_]+", slug) if part)


def _extract_compensation(raw: dict[str, Any]) -> tuple[int | None, int | None, str | None]:
    comp = raw.get("compensation")
    if not isinstance(comp, dict):
        return None, None, None

    summary_components = comp.get("summaryComponents")
    if isinstance(summary_components, list):
        for component in summary_components:
            if not isinstance(component, dict):
                continue
            if str(component.get("compensationType", "")).lower() == "salary":
                min_val = component.get("minValue")
                max_val = component.get("maxValue")
                currency = component.get("currencyCode")
                interval = str(component.get("interval") or "").lower()
                mult = 12 if "month" in interval else (2080 if "hour" in interval else 1)
                return (
                    int(min_val * mult) if isinstance(min_val, (int, float)) else None,
                    int(max_val * mult) if isinstance(max_val, (int, float)) else None,
                    str(currency) if currency else None,
                )
    return None, None, None


def parse_ashby_job(raw: dict[str, Any], slug: str) -> CollectedJob:
    """Convert an Ashby posting JSON dict into a CollectedJob."""
    job_id = str(raw.get("id", "")).strip()
    title = str(raw.get("title", "")).strip()
    apply_url = str(raw.get("jobUrl") or raw.get("applyUrl") or "").strip()
    if not title or not apply_url:
        raise CollectorError(f"Malformed Ashby job entry for slug '{slug}': missing title/url.")

    location = str(raw.get("location") or "").strip()
    if not location and isinstance(raw.get("secondaryLocations"), list):
        secondary = [
            str(item.get("location", "")).strip()
            for item in raw["secondaryLocations"]
            if isinstance(item, dict) and item.get("location")
        ]
        location = ", ".join(secondary)

    is_remote = raw.get("isRemote")
    workplace = str(raw.get("workplaceType") or ("remote" if is_remote else "")).strip()
    description = str(raw.get("descriptionPlain") or "").strip()
    if not description and raw.get("descriptionHtml"):
        description = html_to_text(str(raw["descriptionHtml"]))

    sal_min, sal_max, sal_curr = _extract_compensation(raw)

    return CollectedJob(
        source="ashby",
        source_name=f"ashby:{slug}",
        external_id=job_id or None,
        company=_format_company_name(slug),
        company_slug=slug,
        title=title,
        location=location,
        remote_type=infer_remote_type(location, explicit=workplace),
        description=description,
        apply_url=apply_url,
        posted_at=str(raw["publishedAt"]) if raw.get("publishedAt") else None,
        salary_min=sal_min,
        salary_max=sal_max,
        salary_currency=sal_curr,
        raw_metadata={
            "department": raw.get("department"),
            "team": raw.get("team"),
            "employmentType": raw.get("employmentType"),
            "compensationSummary": (raw.get("compensation") or {}).get(
                "compensationTierSummary"
            )
            if isinstance(raw.get("compensation"), dict)
            else None,
        },
    )


def collect_ashby_board(slug: str, http_client: HttpClient) -> list[CollectedJob]:
    """Fetch all listed postings for an Ashby company slug."""
    url = _BOARD_API.format(slug=slug)
    payload = http_client.get_json(url)
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
        raise CollectorError(f"Unexpected Ashby payload shape for '{slug}'.")

    jobs: list[CollectedJob] = []
    for item in payload["jobs"]:
        if isinstance(item, dict) and item.get("isListed", True):
            jobs.append(parse_ashby_job(item, slug))
    return jobs


def fetch_single_ashby_job(slug: str, job_id: str, http_client: HttpClient) -> CollectedJob:
    """Look up a single Ashby posting from the board's public JSON endpoint."""
    for job in collect_ashby_board(slug, http_client):
        if job.external_id == job_id:
            return job
    raise CollectorError(f"Ashby posting '{job_id}' not found on board '{slug}'.")

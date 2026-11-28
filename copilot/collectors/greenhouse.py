"""Collector for the public Greenhouse Job Board JSON API."""

from __future__ import annotations

import re
from typing import Any

from copilot.collectors.http_client import CollectorError, HttpClient
from copilot.collectors.models import CollectedJob
from copilot.collectors.normalize import html_to_text, infer_remote_type

_BOARD_API = "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"
_SINGLE_JOB_API = "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{job_id}"


def _format_company_name(slug: str) -> str:
    return " ".join(part.capitalize() for part in re.split(r"[-_]+", slug) if part)


def _extract_compensation(raw: dict[str, Any]) -> tuple[int | None, int | None, str | None]:
    pay_ranges = raw.get("pay_input_ranges") or []
    if isinstance(pay_ranges, list) and pay_ranges:
        first = pay_ranges[0]
        if isinstance(first, dict):
            min_cents = first.get("min_cents")
            max_cents = first.get("max_cents")
            currency = first.get("currency_type")
            sal_min = int(min_cents // 100) if isinstance(min_cents, (int, float)) else None
            sal_max = int(max_cents // 100) if isinstance(max_cents, (int, float)) else None
            return sal_min, sal_max, str(currency) if currency else None
    return None, None, None


def parse_greenhouse_job(raw: dict[str, Any], slug: str, company_name: str | None = None) -> CollectedJob:
    """Convert a single Greenhouse API job payload into a CollectedJob."""
    job_id = str(raw.get("id", "")).strip()
    title = str(raw.get("title", "")).strip()
    apply_url = str(raw.get("absolute_url", "")).strip()
    if not title or not apply_url:
        raise CollectorError(f"Malformed Greenhouse job entry for slug '{slug}': missing title/url.")

    loc_raw = raw.get("location")
    location = ""
    if isinstance(loc_raw, dict):
        location = str(loc_raw.get("name", "")).strip()
    elif isinstance(loc_raw, str):
        location = loc_raw.strip()

    company = (company_name or str(raw.get("company_name") or "")).strip() or _format_company_name(
        slug
    )
    description = html_to_text(str(raw.get("content", "") or ""))
    posted_at = raw.get("first_published") or raw.get("updated_at")
    sal_min, sal_max, sal_curr = _extract_compensation(raw)

    departments = [
        d.get("name")
        for d in (raw.get("departments") or [])
        if isinstance(d, dict) and d.get("name")
    ]
    offices = [
        o.get("name")
        for o in (raw.get("offices") or [])
        if isinstance(o, dict) and o.get("name")
    ]

    return CollectedJob(
        source="greenhouse",
        source_name=f"greenhouse:{slug}",
        external_id=job_id or None,
        company=company,
        company_slug=slug,
        title=title,
        location=location,
        remote_type=infer_remote_type(location),
        description=description,
        apply_url=apply_url,
        posted_at=str(posted_at) if posted_at else None,
        salary_min=sal_min,
        salary_max=sal_max,
        salary_currency=sal_curr,
        raw_metadata={
            "departments": departments,
            "offices": offices,
            "updated_at": raw.get("updated_at"),
        },
    )


def collect_greenhouse_board(slug: str, http_client: HttpClient) -> list[CollectedJob]:
    """Fetch all public postings for a Greenhouse company slug."""
    url = _BOARD_API.format(slug=slug)
    payload = http_client.get_json(url)
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
        raise CollectorError(f"Unexpected Greenhouse payload shape for '{slug}'.")

    jobs: list[CollectedJob] = []
    for item in payload["jobs"]:
        if isinstance(item, dict):
            jobs.append(parse_greenhouse_job(item, slug))
    return jobs


def fetch_single_greenhouse_job(slug: str, job_id: str, http_client: HttpClient) -> CollectedJob:
    """Fetch a single Greenhouse posting by board slug and numeric job ID."""
    url = _SINGLE_JOB_API.format(slug=slug, job_id=job_id)
    payload = http_client.get_json(url)
    if not isinstance(payload, dict):
        raise CollectorError(f"Unexpected Greenhouse job payload for '{slug}/{job_id}'.")
    return parse_greenhouse_job(payload, slug)

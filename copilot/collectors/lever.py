"""Collector for the public Lever Postings JSON API."""

from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Any

from copilot.collectors.http_client import CollectorError, HttpClient
from copilot.collectors.models import CollectedJob
from copilot.collectors.normalize import html_to_text, infer_remote_type

_BOARD_API = "https://api.lever.co/v0/postings/{slug}?mode=json"
_SINGLE_JOB_API = "https://api.lever.co/v0/postings/{slug}/{job_id}"


def _format_company_name(slug: str) -> str:
    return " ".join(part.capitalize() for part in re.split(r"[-_]+", slug) if part)


def _epoch_ms_to_iso(value: Any) -> str | None:
    if isinstance(value, (int, float)) and value > 0:
        return datetime.fromtimestamp(value / 1000.0, tz=timezone.utc).isoformat()
    return None


def _build_description(raw: dict[str, Any]) -> str:
    sections: list[str] = []
    intro = str(raw.get("descriptionPlain") or "").strip()
    if not intro and raw.get("description"):
        intro = html_to_text(str(raw["description"]))
    if intro:
        sections.append(intro)

    for block in raw.get("lists") or []:
        if not isinstance(block, dict):
            continue
        heading = str(block.get("text") or "").strip()
        content = html_to_text(str(block.get("content") or ""))
        if heading and content:
            sections.append(f"{heading}\n{content}")
        elif content:
            sections.append(content)

    additional = str(raw.get("additionalPlain") or "").strip()
    if not additional and raw.get("additional"):
        additional = html_to_text(str(raw["additional"]))
    if additional:
        sections.append(additional)

    return "\n\n".join(sections)


def _extract_salary(raw: dict[str, Any]) -> tuple[int | None, int | None, str | None]:
    sal = raw.get("salaryRange")
    if not isinstance(sal, dict):
        return None, None, None
    interval = str(sal.get("interval") or "").lower()
    multiplier = 1
    if "month" in interval:
        multiplier = 12
    elif "hour" in interval:
        multiplier = 2080

    sal_min = sal.get("min")
    sal_max = sal.get("max")
    currency = sal.get("currency")
    return (
        int(sal_min * multiplier) if isinstance(sal_min, (int, float)) else None,
        int(sal_max * multiplier) if isinstance(sal_max, (int, float)) else None,
        str(currency) if currency else None,
    )


def parse_lever_job(raw: dict[str, Any], slug: str) -> CollectedJob:
    """Convert a single Lever posting JSON dict into a CollectedJob."""
    job_id = str(raw.get("id", "")).strip()
    title = str(raw.get("text", "")).strip()
    apply_url = str(raw.get("hostedUrl") or raw.get("applyUrl") or "").strip()
    if not title or not apply_url:
        raise CollectorError(f"Malformed Lever job entry for slug '{slug}': missing title/url.")

    categories = raw.get("categories") if isinstance(raw.get("categories"), dict) else {}
    location = str(categories.get("location") or "").strip()
    workplace = str(raw.get("workplaceType") or "").strip()
    sal_min, sal_max, sal_curr = _extract_salary(raw)

    return CollectedJob(
        source="lever",
        source_name=f"lever:{slug}",
        external_id=job_id or None,
        company=_format_company_name(slug),
        company_slug=slug,
        title=title,
        location=location,
        remote_type=infer_remote_type(location, explicit=workplace),
        description=_build_description(raw),
        apply_url=apply_url,
        posted_at=_epoch_ms_to_iso(raw.get("createdAt")),
        salary_min=sal_min,
        salary_max=sal_max,
        salary_currency=sal_curr,
        raw_metadata={
            "team": categories.get("team"),
            "department": categories.get("department"),
            "commitment": categories.get("commitment"),
            "workplaceType": workplace,
        },
    )


def collect_lever_board(slug: str, http_client: HttpClient) -> list[CollectedJob]:
    """Fetch all public postings for a Lever company slug."""
    url = _BOARD_API.format(slug=slug)
    payload = http_client.get_json(url)
    if not isinstance(payload, list):
        raise CollectorError(f"Unexpected Lever payload shape for '{slug}'.")
    return [parse_lever_job(item, slug) for item in payload if isinstance(item, dict)]


def fetch_single_lever_job(slug: str, job_id: str, http_client: HttpClient) -> CollectedJob:
    """Fetch a single Lever posting by company slug and posting UUID."""
    url = _SINGLE_JOB_API.format(slug=slug, job_id=job_id)
    payload = http_client.get_json(url)
    if not isinstance(payload, dict):
        raise CollectorError(f"Unexpected Lever job payload for '{slug}/{job_id}'.")
    return parse_lever_job(payload, slug)

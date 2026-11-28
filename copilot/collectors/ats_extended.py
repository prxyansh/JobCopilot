"""Collectors for additional public startup/enterprise ATS APIs (Workable, SmartRecruiters, Recruitee)."""

from __future__ import annotations

import re
from typing import Any

from copilot.collectors.http_client import CollectorError, HttpClient
from copilot.collectors.models import CollectedJob
from copilot.collectors.normalize import html_to_text, infer_remote_type

_WORKABLE_WIDGET_API = "https://apply.workable.com/api/v1/widget/accounts/{slug}"
_SMARTRECRUITERS_API = "https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=100"
_SMARTRECRUITERS_SINGLE_API = "https://api.smartrecruiters.com/v1/companies/{slug}/postings/{job_id}"
_RECRUITEE_API = "https://{slug}.recruitee.com/api/offers"


def _format_company(slug: str) -> str:
    return " ".join(part.capitalize() for part in re.split(r"[-_]+", slug) if part)


def collect_workable_board(slug: str, http_client: HttpClient) -> list[CollectedJob]:
    """Fetch public postings from Workable's public widget JSON endpoint."""
    payload = http_client.get_json(_WORKABLE_WIDGET_API.format(slug=slug))
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
        raise CollectorError(f"Unexpected Workable payload shape for '{slug}'.")

    company = str(payload.get("name") or "").strip() or _format_company(slug)
    jobs: list[CollectedJob] = []
    for item in payload["jobs"]:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        url = str(item.get("application_url") or item.get("url") or "").strip()
        shortcode = str(item.get("shortcode") or "").strip()
        if not url and shortcode:
            url = f"https://apply.workable.com/{slug}/j/{shortcode}/"
        if not title or not url:
            continue

        loc_parts = [
            str(item.get(k) or "").strip()
            for k in ("city", "state", "country")
            if item.get(k)
        ]
        location = ", ".join(loc_parts)
        explicit = "remote" if item.get("telecommuting") else ""
        desc = html_to_text(str(item.get("description") or ""))
        if not desc:
            dept = str(item.get("department") or "").strip()
            emp = str(item.get("employment_type") or "").strip()
            desc = " | ".join(x for x in (title, dept, emp, location) if x)

        jobs.append(
            CollectedJob(
                source="workable",
                source_name=f"workable:{slug}",
                external_id=shortcode or None,
                company=company,
                company_slug=slug,
                title=title,
                location=location or ("Remote" if item.get("telecommuting") else ""),
                remote_type=infer_remote_type(location, explicit=explicit),
                description=desc,
                apply_url=url,
                posted_at=str(item["published_on"]) if item.get("published_on") else None,
                raw_metadata={
                    "department": item.get("department"),
                    "employment_type": item.get("employment_type"),
                },
            )
        )
    return jobs


def collect_smartrecruiters_board(slug: str, http_client: HttpClient) -> list[CollectedJob]:
    """Fetch public postings from SmartRecruiters public Posting API."""
    payload = http_client.get_json(_SMARTRECRUITERS_API.format(slug=slug))
    if not isinstance(payload, dict) or not isinstance(payload.get("content"), list):
        raise CollectorError(f"Unexpected SmartRecruiters payload shape for '{slug}'.")

    jobs: list[CollectedJob] = []
    for item in payload["content"]:
        if not isinstance(item, dict):
            continue
        parsed = _parse_smartrecruiters_item(item, slug)
        if parsed is not None:
            jobs.append(parsed)
    return jobs


def fetch_single_smartrecruiters_job(
    slug: str, job_id: str, http_client: HttpClient
) -> CollectedJob:
    payload = http_client.get_json(_SMARTRECRUITERS_SINGLE_API.format(slug=slug, job_id=job_id))
    if not isinstance(payload, dict):
        raise CollectorError(f"Unexpected SmartRecruiters posting payload for '{slug}/{job_id}'.")
    job = _parse_smartrecruiters_item(payload, slug)
    if job is None:
        raise CollectorError(f"Malformed SmartRecruiters posting '{slug}/{job_id}'.")
    return job


def _parse_smartrecruiters_item(item: dict[str, Any], slug: str) -> CollectedJob | None:
    job_id = str(item.get("id") or "").strip()
    title = str(item.get("name") or "").strip()
    if not title:
        return None
    apply_url = str(item.get("applyUrl") or "").strip()
    if not apply_url and job_id:
        apply_url = f"https://jobs.smartrecruiters.com/{slug}/{job_id}"
    if not apply_url:
        return None

    comp_obj = item.get("company") if isinstance(item.get("company"), dict) else {}
    company = str(comp_obj.get("name") or "").strip() or _format_company(slug)

    loc_obj = item.get("location") if isinstance(item.get("location"), dict) else {}
    loc_parts = [
        str(loc_obj.get(k) or "").strip()
        for k in ("city", "region", "country")
        if loc_obj.get(k)
    ]
    location = ", ".join(loc_parts)
    is_remote = bool(loc_obj.get("remote"))
    explicit = "remote" if is_remote else ""

    sections_text: list[str] = []
    job_ad = item.get("jobAd") if isinstance(item.get("jobAd"), dict) else {}
    sections = job_ad.get("sections") if isinstance(job_ad.get("sections"), dict) else {}
    for sec in sections.values():
        if isinstance(sec, dict) and sec.get("text"):
            sections_text.append(html_to_text(str(sec["text"])))
    desc = "\n\n".join(s for s in sections_text if s) or title

    return CollectedJob(
        source="smartrecruiters",
        source_name=f"smartrecruiters:{slug}",
        external_id=job_id or None,
        company=company,
        company_slug=slug,
        title=title,
        location=location or ("Remote" if is_remote else ""),
        remote_type=infer_remote_type(location, explicit=explicit),
        description=desc,
        apply_url=apply_url,
        posted_at=str(item["releasedDate"]) if item.get("releasedDate") else None,
        raw_metadata={"department": (item.get("department") or {}).get("label") if isinstance(item.get("department"), dict) else None},
    )


def collect_recruitee_board(slug: str, http_client: HttpClient) -> list[CollectedJob]:
    """Fetch public job offers from a Recruitee career board JSON API."""
    payload = http_client.get_json(_RECRUITEE_API.format(slug=slug))
    if not isinstance(payload, dict) or not isinstance(payload.get("offers"), list):
        raise CollectorError(f"Unexpected Recruitee payload shape for '{slug}'.")

    jobs: list[CollectedJob] = []
    for item in payload["offers"]:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        url = str(item.get("careers_url") or item.get("careers_apply_url") or "").strip()
        if not title or not url:
            continue
        company = str(item.get("company_name") or "").strip() or _format_company(slug)
        location = str(item.get("location") or "").strip()
        explicit = "hybrid" if item.get("hybrid") else ("remote" if item.get("remote") else "")
        desc_parts = [
            html_to_text(str(item.get("description") or "")),
            html_to_text(str(item.get("requirements") or "")),
        ]
        desc = "\n\n".join(p for p in desc_parts if p)
        jobs.append(
            CollectedJob(
                source="recruitee",
                source_name=f"recruitee:{slug}",
                external_id=str(item.get("id")) if item.get("id") is not None else None,
                company=company,
                company_slug=slug,
                title=title,
                location=location,
                remote_type=infer_remote_type(location, explicit=explicit),
                description=desc,
                apply_url=url,
                posted_at=str(item["created_at"]) if item.get("created_at") else None,
                raw_metadata={"department": item.get("department")},
            )
        )
    return jobs

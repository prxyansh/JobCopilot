"""Free, public multi-company job board API collectors (Remotive, Arbeitnow, RemoteOK, Himalayas, Jobicy)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from dateutil import parser as date_parser

from copilot.collectors.http_client import CollectorError, HttpClient
from copilot.collectors.models import CollectedJob
from copilot.collectors.normalize import html_to_text, infer_remote_type
from copilot.scoring.extractors import extract_salary_range

VALID_PUBLIC_BOARDS = (
    "remotive",
    "arbeitnow",
    "remoteok",
    "himalayas",
    "jobicy",
)

_REMOTIVE_URL = "https://remotive.com/api/remote-jobs?category=software-dev"
_ARBEITNOW_URL = "https://www.arbeitnow.com/api/job-board-api"
_REMOTEOK_URL = "https://remoteok.com/api"
_HIMALAYAS_URL = "https://himalayas.app/jobs/api?limit=50"
_JOBICY_URL = "https://jobicy.com/api/v2/remote-jobs?count=50&industry=dev"


def _parse_timestamp(value: Any) -> str | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)) and value > 0:
        # Handle ms vs seconds epoch cleanly
        secs = value / 1000.0 if value > 1e11 else float(value)
        return datetime.fromtimestamp(secs, tz=timezone.utc).isoformat()
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.isdigit():
            return _parse_timestamp(int(stripped))
        try:
            dt = date_parser.parse(stripped)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc).isoformat()
        except (ValueError, TypeError):
            return None
    return None


def collect_remotive(http_client: HttpClient) -> list[CollectedJob]:
    """Fetch remote software engineering jobs across companies from Remotive's public API."""
    payload = http_client.get_json(_REMOTIVE_URL)
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
        raise CollectorError("Unexpected Remotive payload shape.")

    jobs: list[CollectedJob] = []
    for item in payload["jobs"]:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        company = str(item.get("company_name") or "").strip()
        url = str(item.get("url") or "").strip()
        if not title or not company or not url:
            continue
        location = str(item.get("candidate_required_location") or "Remote").strip()
        desc = html_to_text(str(item.get("description") or ""))
        sal_min, sal_max, sal_curr = extract_salary_range(str(item.get("salary") or ""))

        jobs.append(
            CollectedJob(
                source="remotive",
                source_name="board:remotive",
                external_id=str(item.get("id")) if item.get("id") is not None else None,
                company=company,
                title=title,
                location=location,
                remote_type="remote",
                description=desc,
                apply_url=url,
                posted_at=_parse_timestamp(item.get("publication_date")),
                salary_min=sal_min,
                salary_max=sal_max,
                salary_currency=sal_curr,
                raw_metadata={"tags": item.get("tags"), "job_type": item.get("job_type")},
            )
        )
    return jobs


def collect_arbeitnow(http_client: HttpClient) -> list[CollectedJob]:
    """Fetch jobs across companies from Arbeitnow's public JSON API."""
    payload = http_client.get_json(_ARBEITNOW_URL)
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise CollectorError("Unexpected Arbeitnow payload shape.")

    jobs: list[CollectedJob] = []
    for item in payload["data"]:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        company = str(item.get("company_name") or "").strip()
        url = str(item.get("url") or "").strip()
        if not title or not company or not url:
            continue
        location = str(item.get("location") or "").strip()
        explicit = "remote" if item.get("remote") else ""
        desc = html_to_text(str(item.get("description") or ""))
        jobs.append(
            CollectedJob(
                source="arbeitnow",
                source_name="board:arbeitnow",
                external_id=str(item.get("slug") or "") or None,
                company=company,
                title=title,
                location=location or ("Remote" if item.get("remote") else ""),
                remote_type=infer_remote_type(location, explicit=explicit),
                description=desc,
                apply_url=url,
                posted_at=_parse_timestamp(item.get("created_at")),
                raw_metadata={"tags": item.get("tags"), "job_types": item.get("job_types")},
            )
        )
    return jobs


def collect_remoteok(http_client: HttpClient) -> list[CollectedJob]:
    """Fetch remote tech postings across companies from RemoteOK's public JSON feed."""
    payload = http_client.get_json(_REMOTEOK_URL)
    if not isinstance(payload, list):
        raise CollectorError("Unexpected RemoteOK payload shape.")

    jobs: list[CollectedJob] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        # Element 0 is typically RemoteOK's legal metadata entry without position/company.
        title = str(item.get("position") or "").strip()
        company = str(item.get("company") or "").strip()
        url = str(item.get("apply_url") or item.get("url") or "").strip()
        if not title or not company or not url:
            continue
        location = str(item.get("location") or "Remote").strip() or "Remote"
        desc = html_to_text(str(item.get("description") or ""))
        sal_min = item.get("salary_min")
        sal_max = item.get("salary_max")
        s_min = int(sal_min) if isinstance(sal_min, (int, float)) and sal_min > 0 else None
        s_max = int(sal_max) if isinstance(sal_max, (int, float)) and sal_max > 0 else None

        jobs.append(
            CollectedJob(
                source="remoteok",
                source_name="board:remoteok",
                external_id=str(item.get("id")) if item.get("id") is not None else None,
                company=company,
                title=title,
                location=location,
                remote_type="remote",
                description=desc,
                apply_url=url,
                posted_at=_parse_timestamp(item.get("date") or item.get("epoch")),
                salary_min=s_min,
                salary_max=s_max,
                salary_currency="USD" if (s_min or s_max) else None,
                raw_metadata={"tags": item.get("tags")},
            )
        )
    return jobs


def collect_himalayas(http_client: HttpClient) -> list[CollectedJob]:
    """Fetch remote jobs across companies from Himalayas' public API."""
    payload = http_client.get_json(_HIMALAYAS_URL)
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
        raise CollectorError("Unexpected Himalayas payload shape.")

    jobs: list[CollectedJob] = []
    for item in payload["jobs"]:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        company = str(item.get("companyName") or "").strip()
        url = str(item.get("applicationLink") or item.get("guid") or "").strip()
        if not title or not company or not url:
            continue

        loc_list = item.get("locationRestrictions")
        if isinstance(loc_list, list) and loc_list:
            location = "Remote - " + ", ".join(str(x).strip() for x in loc_list if str(x).strip())
        else:
            location = "Remote"

        desc = html_to_text(str(item.get("description") or item.get("excerpt") or ""))
        period = str(item.get("salaryPeriod") or "").lower()
        mult = 12 if "month" in period else (2080 if "hour" in period else 1)
        raw_min = item.get("minSalary")
        raw_max = item.get("maxSalary")
        s_min = int(raw_min * mult) if isinstance(raw_min, (int, float)) and raw_min > 0 else None
        s_max = int(raw_max * mult) if isinstance(raw_max, (int, float)) and raw_max > 0 else None
        curr = str(item.get("currency") or "").strip() or None

        jobs.append(
            CollectedJob(
                source="himalayas",
                source_name="board:himalayas",
                external_id=str(item.get("guid") or "") or None,
                company=company,
                company_slug=str(item.get("companySlug") or "") or None,
                title=title,
                location=location,
                remote_type="remote",
                description=desc,
                apply_url=url,
                posted_at=_parse_timestamp(item.get("pubDate")),
                salary_min=s_min,
                salary_max=s_max,
                salary_currency=curr if (s_min or s_max) else None,
                raw_metadata={
                    "seniority": item.get("seniority"),
                    "categories": item.get("categories"),
                },
            )
        )
    return jobs


def collect_jobicy(http_client: HttpClient) -> list[CollectedJob]:
    """Fetch remote developer jobs across companies from Jobicy's public v2 API."""
    payload = http_client.get_json(_JOBICY_URL)
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
        raise CollectorError("Unexpected Jobicy payload shape.")

    jobs: list[CollectedJob] = []
    for item in payload["jobs"]:
        if not isinstance(item, dict):
            continue
        title = str(item.get("jobTitle") or "").strip()
        company = str(item.get("companyName") or "").strip()
        url = str(item.get("url") or "").strip()
        if not title or not company or not url:
            continue
        geo = str(item.get("jobGeo") or "Remote").strip()
        location = "Remote" if geo.lower() in {"anywhere", "worldwide", ""} else f"Remote - {geo}"
        desc = html_to_text(str(item.get("jobDescription") or item.get("jobExcerpt") or ""))

        raw_min = item.get("annualSalaryMin") or item.get("salaryMin")
        raw_max = item.get("annualSalaryMax") or item.get("salaryMax")
        s_min = int(float(raw_min)) if str(raw_min or "").replace(".", "", 1).isdigit() and float(raw_min) > 0 else None
        s_max = int(float(raw_max)) if str(raw_max or "").replace(".", "", 1).isdigit() and float(raw_max) > 0 else None
        curr = str(item.get("salaryCurrency") or "").strip() or None

        jobs.append(
            CollectedJob(
                source="jobicy",
                source_name="board:jobicy",
                external_id=str(item.get("id")) if item.get("id") is not None else None,
                company=company,
                title=title,
                location=location,
                remote_type="remote",
                description=desc,
                apply_url=url,
                posted_at=_parse_timestamp(item.get("pubDate")),
                salary_min=s_min,
                salary_max=s_max,
                salary_currency=curr if (s_min or s_max) else None,
                raw_metadata={"jobLevel": item.get("jobLevel"), "jobType": item.get("jobType")},
            )
        )
    return jobs


PUBLIC_BOARD_COLLECTORS = {
    "remotive": collect_remotive,
    "arbeitnow": collect_arbeitnow,
    "remoteok": collect_remoteok,
    "himalayas": collect_himalayas,
    "jobicy": collect_jobicy,
}

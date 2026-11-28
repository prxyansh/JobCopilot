"""Manual job URL collector supporting ATS links, public JSON-LD career pages, and overrides."""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from copilot.collectors.ashby import fetch_single_ashby_job
from copilot.collectors.ats_extended import fetch_single_smartrecruiters_job
from copilot.collectors.greenhouse import fetch_single_greenhouse_job
from copilot.collectors.http_client import CollectorError, HttpClient
from copilot.collectors.lever import fetch_single_lever_job
from copilot.collectors.models import CollectedJob
from copilot.collectors.normalize import canonicalize_url, html_to_text, infer_remote_type

_LOGIN_WALLED_HOSTS = (
    "linkedin.com",
    "naukri.com",
    "indeed.com",
    "glassdoor.com",
    "glassdoor.co.in",
)

_GREENHOUSE_URL_RE = re.compile(
    r"^(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/([^/]+)/jobs/(\d+)", re.IGNORECASE
)
_LEVER_URL_RE = re.compile(
    r"^jobs\.lever\.co/([^/]+)/(?!apply(?:$|[/?#]))([^/?#]+)", re.IGNORECASE
)
_ASHBY_URL_RE = re.compile(
    r"^jobs\.ashbyhq\.com/([^/]+)/(?!application(?:$|[/?#]))([^/?#]+)", re.IGNORECASE
)
_SMARTRECRUITERS_URL_RE = re.compile(
    r"^jobs\.smartrecruiters\.com/([^/]+)/([^/?#]+)", re.IGNORECASE
)


def is_login_walled_url(url: str) -> bool:
    """Return True when the URL belongs to a login-walled site that must never be scraped."""
    parsed = urlsplit(canonicalize_url(url) or (url or ""))
    netloc = parsed.netloc.lower()
    return any(
        netloc == blocked or netloc.endswith(f".{blocked}")
        for blocked in _LOGIN_WALLED_HOSTS
    )


def _iter_json_ld_objects(data: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if isinstance(data, dict):
        found.append(data)
        graph = data.get("@graph")
        if isinstance(graph, list):
            for item in graph:
                found.extend(_iter_json_ld_objects(item))
    elif isinstance(data, list):
        for item in data:
            found.extend(_iter_json_ld_objects(item))
    return found


def _extract_job_posting_ld(soup: BeautifulSoup) -> dict[str, Any] | None:
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        raw = script.string or script.get_text() or ""
        if not raw.strip():
            continue
        try:
            parsed = json.loads(raw)
        except ValueError:
            continue
        for obj in _iter_json_ld_objects(parsed):
            obj_type = obj.get("@type")
            if obj_type == "JobPosting" or (
                isinstance(obj_type, list) and "JobPosting" in obj_type
            ):
                return obj
    return None


def _extract_ld_location(job_ld: dict[str, Any]) -> str:
    loc = job_ld.get("jobLocation")
    if isinstance(loc, list) and loc:
        loc = loc[0]
    if isinstance(loc, dict):
        address = loc.get("address")
        if isinstance(address, dict):
            parts = [
                str(address.get(k) or "").strip()
                for k in ("addressLocality", "addressRegion", "addressCountry")
                if address.get(k)
            ]
            if parts:
                return ", ".join(parts)
    if str(job_ld.get("jobLocationType") or "").upper() == "TELECOMMUTE":
        return "Remote"
    return ""


def collect_manual_url(
    url: str,
    http_client: HttpClient,
    *,
    title: str | None = None,
    company: str | None = None,
    location: str | None = None,
    description: str | None = None,
    posted_at: str | None = None,
) -> CollectedJob:
    """Collect a single job from a pasted URL (or explicit manual metadata overrides)."""
    canon = canonicalize_url(url)
    if not canon:
        raise CollectorError("Provided URL is empty or invalid.")
    parsed = urlsplit(canon)
    host_and_path = f"{parsed.netloc}{parsed.path}"

    # If user supplied explicit title + description (e.g. copied from a login-walled site),
    # record it directly without touching the remote site.
    if title and description:
        loc = (location or "").strip()
        explicit_remote = (
            "hybrid"
            if "hybrid" in f"{loc} {title}".lower()
            else ("remote" if "remote" in f"{loc} {title}".lower() else None)
        )
        return CollectedJob(
            source="manual",
            source_name="manual:url",
            company=(company or parsed.netloc or "Unknown Company").strip(),
            title=title.strip(),
            location=loc,
            remote_type=infer_remote_type(loc, explicit=explicit_remote),
            description=description.strip(),
            apply_url=canon,
            canonical_url=canon,
            posted_at=posted_at,
            raw_metadata={"manual_override": True},
        )

    if is_login_walled_url(canon):
        raise CollectorError(
            f"Refusing to scrape login-walled site '{parsed.netloc}'. "
            "Use IMAP job-alert emails for LinkedIn/Naukri/Indeed, or pass "
            "--title, --company, and --description-file to add it manually."
        )

    # Prefer structured public ATS JSON APIs when URL matches Greenhouse, Lever, or Ashby.
    gh_match = _GREENHOUSE_URL_RE.match(host_and_path)
    if gh_match:
        job = fetch_single_greenhouse_job(gh_match.group(1), gh_match.group(2), http_client)
        if title:
            job.title = title
        if company:
            job.company = company
        if location:
            job.location = location
        return job

    lever_match = _LEVER_URL_RE.match(host_and_path)
    if lever_match:
        job = fetch_single_lever_job(lever_match.group(1), lever_match.group(2), http_client)
        if title:
            job.title = title
        if company:
            job.company = company
        if location:
            job.location = location
        return job

    ashby_match = _ASHBY_URL_RE.match(host_and_path)
    if ashby_match:
        job = fetch_single_ashby_job(ashby_match.group(1), ashby_match.group(2), http_client)
        if title:
            job.title = title
        if company:
            job.company = company
        if location:
            job.location = location
        return job

    sr_match = _SMARTRECRUITERS_URL_RE.match(host_and_path)
    if sr_match:
        job = fetch_single_smartrecruiters_job(sr_match.group(1), sr_match.group(2), http_client)
        if title:
            job.title = title
        if company:
            job.company = company
        if location:
            job.location = location
        return job

    # Generic public career page fetch + JSON-LD / HTML extraction.
    page_html = http_client.get_text(canon)
    soup = BeautifulSoup(page_html, "lxml")
    ld = _extract_job_posting_ld(soup)

    extracted_title = title or ""
    extracted_company = company or ""
    extracted_location = location or ""
    extracted_desc = description or ""
    extracted_posted = posted_at

    if ld:
        extracted_title = extracted_title or str(ld.get("title") or "").strip()
        org = ld.get("hiringOrganization")
        if isinstance(org, dict) and not extracted_company:
            extracted_company = str(org.get("name") or "").strip()
        extracted_location = extracted_location or _extract_ld_location(ld)
        if not extracted_desc and ld.get("description"):
            extracted_desc = html_to_text(str(ld["description"]))
        if not extracted_posted and ld.get("datePosted"):
            extracted_posted = str(ld["datePosted"])

    if not extracted_title:
        og_title = soup.find("meta", attrs={"property": "og:title"})
        if og_title and og_title.get("content"):
            extracted_title = str(og_title["content"]).strip()
    if not extracted_title and soup.find("h1"):
        extracted_title = soup.find("h1").get_text(" ", strip=True)
    if not extracted_title and soup.title:
        extracted_title = soup.title.get_text(" ", strip=True)

    if not extracted_company:
        og_site = soup.find("meta", attrs={"property": "og:site_name"})
        if og_site and og_site.get("content"):
            extracted_company = str(og_site["content"]).strip()
        else:
            extracted_company = parsed.netloc

    if not extracted_desc:
        main = soup.find("main") or soup.find("article") or soup.body
        extracted_desc = html_to_text(str(main)) if main else ""

    if not extracted_title:
        raise CollectorError(
            f"Could not extract job title from '{canon}'. Pass --title explicitly."
        )

    explicit_remote = (
        "hybrid"
        if "hybrid" in f"{extracted_location} {extracted_title}".lower()
        else ("remote" if "remote" in f"{extracted_location} {extracted_title}".lower() else None)
    )
    return CollectedJob(
        source="manual",
        source_name="manual:url",
        company=extracted_company,
        title=extracted_title,
        location=extracted_location,
        remote_type=infer_remote_type(extracted_location, explicit=explicit_remote),
        description=extracted_desc,
        apply_url=canon,
        canonical_url=canon,
        posted_at=extracted_posted,
        raw_metadata={"used_json_ld": bool(ld)},
    )

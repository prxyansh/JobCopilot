"""Universal public career-page collector for startup sites and niche job boards."""

from __future__ import annotations

import logging
import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from copilot.collectors.ashby import collect_ashby_board
from copilot.collectors.ats_extended import (
    collect_recruitee_board,
    collect_smartrecruiters_board,
    collect_workable_board,
)
from copilot.collectors.greenhouse import collect_greenhouse_board
from copilot.collectors.http_client import HttpClient
from copilot.collectors.lever import collect_lever_board
from copilot.collectors.manual import (
    _extract_job_posting_ld,
    _extract_ld_location,
    collect_manual_url,
)
from copilot.collectors.models import CollectedJob
from copilot.collectors.normalize import canonicalize_url, html_to_text, infer_remote_type
from copilot.collectors.rss import collect_rss_feed

logger = logging.getLogger("copilot.collectors.career_page")

_EMBED_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "greenhouse",
        re.compile(
            r"https?://(?:boards|job-boards|boards-api)(?:\.eu)?\.greenhouse\.io/(?:v1/boards/)?([a-z0-9_-]+)",
            re.IGNORECASE,
        ),
    ),
    (
        "lever",
        re.compile(r"https?://(?:jobs|api)\.lever\.co/(?:v0/postings/)?([a-z0-9_-]+)", re.IGNORECASE),
    ),
    (
        "ashby",
        re.compile(
            r"https?://(?:jobs|api)\.ashbyhq\.com/(?:posting-api/job-board/)?([a-z0-9_-]+)",
            re.IGNORECASE,
        ),
    ),
    (
        "workable",
        re.compile(r"https?://apply\.workable\.com/(?:api/v\d/(?:widget/)?accounts/)?([a-z0-9_-]+)", re.IGNORECASE),
    ),
    (
        "smartrecruiters",
        re.compile(r"https?://(?:jobs|api)\.smartrecruiters\.com/(?:v1/companies/)?([a-z0-9_-]+)", re.IGNORECASE),
    ),
    (
        "recruitee",
        re.compile(r"https?://([a-z0-9-]+)\.recruitee\.com", re.IGNORECASE),
    ),
)

_IGNORED_SLUGS = {"embed", "v1", "v0", "api", "j", "jobs", "posting-api", "accounts", "www"}

_JOB_LINK_HINT_RE = re.compile(
    r"/(?:jobs?|careers?|openings?|positions?|roles?|apply|opportunity|opportunities)/[^/?#]+",
    re.IGNORECASE,
)
_SKIP_LINK_WORDS = (
    "login",
    "signin",
    "sign-in",
    "signup",
    "privacy",
    "terms",
    "cookie",
    "blog",
    "press",
    "about",
    "contact",
    "mailto:",
    "javascript:",
    ".pdf",
    ".png",
    ".jpg",
)


def _discover_embedded_ats(page_html: str) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for provider, pattern in _EMBED_PATTERNS:
        for m in pattern.finditer(page_html):
            slug = m.group(1).strip().lower()
            if not slug or slug in _IGNORED_SLUGS:
                continue
            pair = (provider, slug)
            if pair not in seen:
                seen.add(pair)
                found.append(pair)
    return found


def collect_career_page(
    name: str,
    url: str,
    http_client: HttpClient,
    *,
    max_links: int = 20,
) -> list[CollectedJob]:
    """Collect jobs from any public career/startup/niche page via ATS discovery, RSS, JSON-LD, or links."""
    page_html = http_client.get_text(url)
    soup = BeautifulSoup(page_html, "lxml")
    jobs: list[CollectedJob] = []
    seen_urls: set[str] = set()

    def _add(item: CollectedJob) -> None:
        canon = canonicalize_url(item.apply_url)
        if canon not in seen_urls:
            seen_urls.add(canon)
            jobs.append(item)

    # 1. Auto-discover embedded/linked Greenhouse, Lever, Ashby, Workable, SmartRecruiters, Recruitee
    for provider, slug in _discover_embedded_ats(page_html):
        try:
            if provider == "greenhouse":
                fetched = collect_greenhouse_board(slug, http_client)
            elif provider == "lever":
                fetched = collect_lever_board(slug, http_client)
            elif provider == "ashby":
                fetched = collect_ashby_board(slug, http_client)
            elif provider == "workable":
                fetched = collect_workable_board(slug, http_client)
            elif provider == "smartrecruiters":
                fetched = collect_smartrecruiters_board(slug, http_client)
            elif provider == "recruitee":
                fetched = collect_recruitee_board(slug, http_client)
            else:
                fetched = []
            for j in fetched:
                _add(j)
        except Exception as exc:
            logger.warning("Embedded ATS %s:%s failed from %s: %s", provider, slug, url, exc)

    if jobs:
        return jobs

    # 2. Check for advertised RSS/Atom feeds in <link rel="alternate">
    for link_tag in soup.find_all("link", attrs={"rel": True, "href": True}):
        rels = " ".join(link_tag.get("rel") or []).lower()
        ltype = str(link_tag.get("type") or "").lower()
        if "alternate" in rels and ("rss" in ltype or "atom" in ltype or "xml" in ltype):
            feed_url = urljoin(url, str(link_tag["href"]))
            try:
                for j in collect_rss_feed(name, feed_url, http_client):
                    _add(j)
                if jobs:
                    return jobs
            except Exception as exc:
                logger.warning("Discovered feed %s failed: %s", feed_url, exc)

    # 3. Check inline JSON-LD JobPosting on the page itself
    ld = _extract_job_posting_ld(soup)
    if ld and ld.get("title"):
        org = ld.get("hiringOrganization")
        company = str(org.get("name") or "").strip() if isinstance(org, dict) else name
        loc = _extract_ld_location(ld)
        _add(
            CollectedJob(
                source="career_page",
                source_name=f"career:{name}",
                company=company or name,
                title=str(ld["title"]).strip(),
                location=loc,
                remote_type=infer_remote_type(loc),
                description=html_to_text(str(ld.get("description") or "")),
                apply_url=str(ld.get("url") or url),
                posted_at=str(ld["datePosted"]) if ld.get("datePosted") else None,
            )
        )

    # 4. Crawl candidate job-detail links on the same host (or direct ATS links)
    base_host = urlsplit(url).netloc.lower()
    candidate_links: list[str] = []
    for anchor in soup.find_all("a", href=True):
        href = str(anchor["href"]).strip()
        if not href or href.startswith("#"):
            continue
        abs_url = urljoin(url, href)
        low = abs_url.lower()
        if any(skip in low for skip in _SKIP_LINK_WORDS):
            continue
        parsed = urlsplit(abs_url)
        if parsed.scheme not in {"http", "https"}:
            continue
        if parsed.netloc.lower() != base_host:
            continue
        if canonicalize_url(abs_url) == canonicalize_url(url):
            continue
        if _JOB_LINK_HINT_RE.search(parsed.path):
            canon = canonicalize_url(abs_url)
            if canon not in candidate_links:
                candidate_links.append(canon)
        if len(candidate_links) >= max_links:
            break

    for detail_url in candidate_links:
        try:
            item = collect_manual_url(detail_url, http_client, company=name)
            item.source = "career_page"
            item.source_name = f"career:{name}"
            _add(item)
        except Exception as exc:
            logger.debug("Skipping candidate career link %s: %s", detail_url, exc)

    return jobs

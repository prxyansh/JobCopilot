"""Read-only IMAP email job-alert parser (LinkedIn, Naukri, Indeed, generic)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from email import message_from_bytes
from email.header import decode_header
from email.message import Message
from email.utils import parseaddr, parsedate_to_datetime
import imaplib
import logging
import re
from typing import Any, Callable
from urllib.parse import parse_qs, unquote, urlsplit

from bs4 import BeautifulSoup

from copilot.collectors.http_client import CollectorError
from copilot.collectors.models import CollectedJob
from copilot.collectors.normalize import canonicalize_url, infer_remote_type
from copilot.config import EmailIMAPConfig

logger = logging.getLogger("copilot.collectors.email")

IMAPFactory = Callable[[str, int], imaplib.IMAP4_SSL]

_NON_JOB_LINK_WORDS = (
    "unsubscribe",
    "manage-alerts",
    "preferences",
    "privacy",
    "terms",
    "help",
    "support",
    "settings",
    "optout",
    "opt-out",
    "view-all",
    "see more jobs",
    "sign in",
    "login",
    "facebook.com",
    "twitter.com",
    "x.com",
    "instagram.com",
)

_LINKEDIN_JOB_URL_RE = re.compile(r"linkedin\.com/(?:comm/)?jobs/view/\d+", re.IGNORECASE)
_NAUKRI_JOB_URL_RE = re.compile(r"naukri\.com/(?:job-listings[-/]|jd/)", re.IGNORECASE)
_INDEED_JOB_URL_RE = re.compile(r"indeed\.[a-z.]+/(?:viewjob|rc/clk|pagead/clk)", re.IGNORECASE)


def _decode_mime_header(value: str | None) -> str:
    if not value:
        return ""
    parts: list[str] = []
    for chunk, encoding in decode_header(value):
        if isinstance(chunk, bytes):
            enc = encoding or "utf-8"
            try:
                parts.append(chunk.decode(enc, errors="replace"))
            except LookupError:
                parts.append(chunk.decode("utf-8", errors="replace"))
        else:
            parts.append(str(chunk))
    return "".join(parts).strip()


def _extract_bodies(msg: Message) -> tuple[str, str]:
    html_parts: list[str] = []
    text_parts: list[str] = []

    if msg.is_multipart():
        for part in msg.walk():
            disposition = str(part.get("Content-Disposition") or "").lower()
            if "attachment" in disposition:
                continue
            ctype = (part.get_content_type() or "").lower()
            payload = part.get_payload(decode=True)
            if not payload:
                continue
            charset = part.get_content_charset() or "utf-8"
            try:
                decoded = payload.decode(charset, errors="replace")
            except LookupError:
                decoded = payload.decode("utf-8", errors="replace")
            if ctype == "text/html":
                html_parts.append(decoded)
            elif ctype == "text/plain":
                text_parts.append(decoded)
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            try:
                decoded = payload.decode(charset, errors="replace")
            except LookupError:
                decoded = payload.decode("utf-8", errors="replace")
            if (msg.get_content_type() or "").lower() == "text/html":
                html_parts.append(decoded)
            else:
                text_parts.append(decoded)

    return "\n".join(html_parts), "\n".join(text_parts)


def _unwrap_tracking_url(raw_url: str) -> str:
    url = raw_url.strip()
    if not url:
        return ""
    parsed = urlsplit(url)
    qs = parse_qs(parsed.query)
    for param in ("url", "u", "dest", "destination", "redirect", "target"):
        values = qs.get(param)
        if values and values[0].startswith(("http://", "https://")):
            return unquote(values[0])
    return url


def _is_noise_link(url: str, anchor_text: str) -> bool:
    combined = f"{url} {anchor_text}".lower()
    if not url.startswith(("http://", "https://")):
        return True
    if any(word in combined for word in _NON_JOB_LINK_WORDS):
        return True
    if "linkedin.com/in/" in url.lower():
        return True
    return len(anchor_text.strip()) < 3


def _split_company_location(lines: list[str], title: str) -> tuple[str, str]:
    cleaned = [line.strip() for line in lines if line.strip() and line.strip() != title]
    company = ""
    location = ""
    for line in cleaned:
        # Common formats: "Acme Corp · Bengaluru, India" or "Acme Corp - Remote"
        parts = re.split(r"\s*[·•|]\s*|\s+-\s+", line, maxsplit=1)
        if len(parts) == 2 and not company:
            company = parts[0].strip()
            location = parts[1].strip()
            break
        if not company and len(line) <= 80:
            company = line
        elif not location and len(line) <= 80:
            location = line
            break
    return company or "Unknown Company", location


def _parse_cards_by_url_pattern(
    html_body: str,
    url_pattern: re.Pattern[str],
    source: str,
    source_name: str,
    posted_at: str | None,
    subject: str,
) -> list[CollectedJob]:
    soup = BeautifulSoup(html_body, "lxml")
    jobs: list[CollectedJob] = []
    seen_urls: set[str] = set()

    for anchor in soup.find_all("a", href=True):
        raw_href = str(anchor["href"]).strip()
        target_url = _unwrap_tracking_url(raw_href)
        if not url_pattern.search(target_url):
            continue
        title = " ".join(anchor.get_text(" ", strip=True).split())
        if _is_noise_link(target_url, title):
            continue
        canon = canonicalize_url(target_url)
        if canon in seen_urls:
            continue
        seen_urls.add(canon)

        card = anchor.find_parent(["tr", "td", "div", "li", "table"])
        card_text = card.get_text("\n", strip=True) if card else title
        if card is not None and card_text == title:
            outer = card.find_parent(["tr", "td", "div", "li"])
            if outer is not None:
                card_text = outer.get_text("\n", strip=True)
        card_lines = [line.strip() for line in card_text.splitlines() if line.strip()]
        company, location = _split_company_location(card_lines, title)

        explicit_remote = (
            "hybrid"
            if "hybrid" in f"{location} {title}".lower()
            else ("remote" if "remote" in f"{location} {title}".lower() else None)
        )
        jobs.append(
            CollectedJob(
                source=source,
                source_name=source_name,
                company=company,
                title=title,
                location=location,
                remote_type=infer_remote_type(location, explicit=explicit_remote),
                description=card_text,
                apply_url=canon,
                canonical_url=canon,
                posted_at=posted_at,
                raw_metadata={"email_subject": subject, "needs_jd_enrichment": True},
            )
        )
    return jobs


def _parse_generic_email(
    html_body: str,
    text_body: str,
    sender: str,
    subject: str,
    posted_at: str | None,
) -> list[CollectedJob]:
    jobs: list[CollectedJob] = []
    seen_urls: set[str] = set()

    if html_body:
        soup = BeautifulSoup(html_body, "lxml")
        for anchor in soup.find_all("a", href=True):
            target_url = _unwrap_tracking_url(str(anchor["href"]).strip())
            title = " ".join(anchor.get_text(" ", strip=True).split())
            if _is_noise_link(target_url, title):
                continue
            low_url = target_url.lower()
            if not any(k in low_url for k in ("job", "career", "apply", "posting", "position")):
                continue
            canon = canonicalize_url(target_url)
            if canon in seen_urls:
                continue
            seen_urls.add(canon)
            card = anchor.find_parent(["tr", "td", "div", "li"])
            card_text = card.get_text("\n", strip=True) if card else title
            company, location = _split_company_location(card_text.splitlines(), title)
            explicit_remote = (
                "hybrid"
                if "hybrid" in f"{location} {title}".lower()
                else ("remote" if "remote" in f"{location} {title}".lower() else None)
            )
            jobs.append(
                CollectedJob(
                    source="email_generic",
                    source_name="email:generic",
                    company=company,
                    title=title,
                    location=location,
                    remote_type=infer_remote_type(location, explicit=explicit_remote),
                    description=card_text,
                    apply_url=canon,
                    canonical_url=canon,
                    posted_at=posted_at,
                    raw_metadata={
                        "email_sender": sender,
                        "email_subject": subject,
                        "needs_jd_enrichment": True,
                    },
                )
            )
    elif text_body:
        for url in re.findall(r"https?://\S+", text_body):
            target_url = _unwrap_tracking_url(url.rstrip(").,;>"))
            if not any(k in target_url.lower() for k in ("job", "career", "viewjob")):
                continue
            canon = canonicalize_url(target_url)
            if canon in seen_urls:
                continue
            seen_urls.add(canon)
            jobs.append(
                CollectedJob(
                    source="email_generic",
                    source_name="email:generic",
                    company="Unknown Company",
                    title=subject or "Job Alert",
                    location="",
                    remote_type="unknown",
                    description=text_body[:1000],
                    apply_url=canon,
                    canonical_url=canon,
                    posted_at=posted_at,
                    raw_metadata={
                        "email_sender": sender,
                        "email_subject": subject,
                        "needs_jd_enrichment": True,
                    },
                )
            )

    return jobs


def parse_alert_email_bytes(
    raw_bytes: bytes, allowed_senders: tuple[str, ...] = ()
) -> list[CollectedJob]:
    """Parse one raw RFC-822 job-alert email into zero or more CollectedJob objects."""
    msg = message_from_bytes(raw_bytes)
    sender_header = _decode_mime_header(msg.get("From"))
    _, sender_addr = parseaddr(sender_header)
    sender_low = sender_addr.lower()

    if allowed_senders and not any(domain.lower() in sender_low for domain in allowed_senders):
        return []

    subject = _decode_mime_header(msg.get("Subject"))
    posted_at: str | None = None
    raw_date = msg.get("Date")
    if raw_date:
        try:
            dt = parsedate_to_datetime(raw_date)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            posted_at = dt.astimezone(timezone.utc).isoformat()
        except (TypeError, ValueError):
            posted_at = None

    html_body, text_body = _extract_bodies(msg)

    if "linkedin.com" in sender_low and html_body:
        jobs = _parse_cards_by_url_pattern(
            html_body,
            _LINKEDIN_JOB_URL_RE,
            source="email_linkedin",
            source_name="email:linkedin",
            posted_at=posted_at,
            subject=subject,
        )
        if jobs:
            return jobs

    if "naukri.com" in sender_low and html_body:
        jobs = _parse_cards_by_url_pattern(
            html_body,
            _NAUKRI_JOB_URL_RE,
            source="email_naukri",
            source_name="email:naukri",
            posted_at=posted_at,
            subject=subject,
        )
        if jobs:
            return jobs

    if "indeed." in sender_low and html_body:
        jobs = _parse_cards_by_url_pattern(
            html_body,
            _INDEED_JOB_URL_RE,
            source="email_indeed",
            source_name="email:indeed",
            posted_at=posted_at,
            subject=subject,
        )
        if jobs:
            return jobs

    return _parse_generic_email(html_body, text_body, sender_low, subject, posted_at)


def _build_imap_search_query(since_str: str, allowed_senders: tuple[str, ...]) -> str:
    """Build an IMAP SEARCH query filtering by date and optional allowed sender domains."""
    cleaned = [s.strip().replace('"', "") for s in allowed_senders if s.strip()]
    if not cleaned:
        return f'(SINCE "{since_str}")'
    terms = [f'FROM "{domain}"' for domain in cleaned]
    or_expr = terms[0]
    for term in terms[1:]:
        or_expr = f"OR {or_expr} {term}"
    return f'(SINCE "{since_str}" {or_expr})'


def collect_email_alerts(
    imap_cfg: EmailIMAPConfig,
    imap_factory: IMAPFactory = imaplib.IMAP4_SSL,
    now: datetime | None = None,
) -> list[CollectedJob]:
    """Connect read-only via IMAP and parse recent job-alert emails."""
    if not imap_cfg.username:
        raise CollectorError("email_imap.enabled is true, but email_imap.username is empty.")
    password = imap_cfg.resolve_password()
    if not password:
        raise CollectorError(
            f"IMAP app password environment variable '{imap_cfg.password_env}' is not set."
        )

    current = now or datetime.now(timezone.utc)
    since_str = (current - timedelta(days=imap_cfg.lookback_days)).strftime("%d-%b-%Y")
    search_query = _build_imap_search_query(since_str, imap_cfg.allowed_senders)

    conn: Any = None
    jobs: list[CollectedJob] = []
    try:
        conn = imap_factory(imap_cfg.host, imap_cfg.port)
        conn.login(imap_cfg.username, password)
        status, _ = conn.select(imap_cfg.folder, readonly=True)
        if status != "OK":
            raise CollectorError(f"Failed selecting IMAP folder '{imap_cfg.folder}' read-only.")

        status, data = conn.uid("search", None, search_query)
        if status != "OK":
            raise CollectorError(f"IMAP search failed in folder '{imap_cfg.folder}'.")

        raw_uids = data[0].split() if data and data[0] else []
        recent_uids = raw_uids[-imap_cfg.max_messages :]

        for uid in recent_uids:
            try:
                fetch_status, msg_data = conn.uid("fetch", uid, "(BODY.PEEK[])")
                if fetch_status != "OK" or not msg_data:
                    continue
                for part in msg_data:
                    if isinstance(part, tuple) and len(part) >= 2 and isinstance(part[1], bytes):
                        jobs.extend(
                            parse_alert_email_bytes(part[1], imap_cfg.allowed_senders)
                        )
            except Exception as exc:
                logger.warning("Failed parsing IMAP UID %s: %s", uid, exc)
    except CollectorError:
        raise
    except Exception as exc:
        raise CollectorError(f"IMAP connection error ({imap_cfg.host}): {exc}") from exc
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
            try:
                conn.logout()
            except Exception:
                pass

    return jobs

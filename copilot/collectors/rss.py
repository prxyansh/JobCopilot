"""RSS 2.0 and Atom job feed collector using Python's standard XML parser."""

from __future__ import annotations

from datetime import timezone
from email.utils import parsedate_to_datetime
import re
import xml.etree.ElementTree as ET

from dateutil import parser as date_parser

from copilot.collectors.http_client import CollectorError, HttpClient
from copilot.collectors.models import CollectedJob
from copilot.collectors.normalize import html_to_text, infer_remote_type


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _child_text(element: ET.Element, *names: str) -> str:
    wanted = {n.lower() for n in names}
    for child in element:
        if _local_name(child.tag) in wanted and child.text:
            return child.text.strip()
    return ""


def _parse_date(raw_date: str) -> str | None:
    if not raw_date:
        return None
    try:
        dt = parsedate_to_datetime(raw_date)
    except (TypeError, ValueError):
        try:
            dt = date_parser.parse(raw_date)
        except (ValueError, TypeError):
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def _split_company_title(raw_title: str, default_company: str) -> tuple[str, str]:
    text = raw_title.strip()
    if ": " in text:
        left, right = text.split(": ", 1)
        if 1 <= len(left.split()) <= 5:
            return left.strip(), right.strip()
    match = re.match(r"^(.+?)\s+(?:at|@)\s+(.+?)$", text, re.IGNORECASE)
    if match:
        return match.group(2).strip(), match.group(1).strip()
    return default_company, text


def parse_feed_xml(xml_text: str, feed_name: str) -> list[CollectedJob]:
    """Parse RSS 2.0 or Atom XML text into CollectedJob instances."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise CollectorError(f"Invalid XML in RSS/Atom feed '{feed_name}': {exc}") from exc

    root_tag = _local_name(root.tag)
    jobs: list[CollectedJob] = []

    if root_tag == "rss" or root.find("channel") is not None:
        channel = root.find("channel") or root
        feed_title = _child_text(channel, "title") or feed_name
        for item in channel:
            if _local_name(item.tag) != "item":
                continue
            raw_title = _child_text(item, "title")
            link = _child_text(item, "link")
            if not raw_title or not link:
                continue
            guid = _child_text(item, "guid") or None
            pub_date = _parse_date(_child_text(item, "pubDate", "date"))
            raw_desc = _child_text(item, "encoded", "description")
            location = _child_text(item, "location", "region")
            explicit_company = _child_text(item, "company", "author")
            if explicit_company:
                company, title = explicit_company, raw_title
            else:
                company, title = _split_company_title(raw_title, feed_title)

            desc_text = html_to_text(raw_desc)
            explicit_workplace = ""
            # Only scan description text for remote hints when feed doesn't pin a non-remote location.
            hint_blob = (
                f"{location} {title} {desc_text[:300]}".lower()
                if (not location or "anywhere" in location.lower() or "remote" in location.lower())
                else f"{location} {title}".lower()
            )
            if "hybrid" in hint_blob:
                explicit_workplace = "hybrid"
            elif "remote" in hint_blob:
                explicit_workplace = "remote"

            jobs.append(
                CollectedJob(
                    source="rss",
                    source_name=f"rss:{feed_name}",
                    external_id=guid,
                    company=company,
                    title=title,
                    location=location,
                    remote_type=infer_remote_type(location, explicit=explicit_workplace),
                    description=desc_text,
                    apply_url=link,
                    posted_at=pub_date,
                    raw_metadata={"feed_name": feed_name},
                )
            )
        return jobs

    if root_tag == "feed":
        feed_title = _child_text(root, "title") or feed_name
        for entry in root:
            if _local_name(entry.tag) != "entry":
                continue
            raw_title = _child_text(entry, "title")
            link = ""
            for child in entry:
                if _local_name(child.tag) == "link":
                    rel = (child.attrib.get("rel") or "alternate").lower()
                    href = (child.attrib.get("href") or "").strip()
                    if href and (rel == "alternate" or not link):
                        link = href
            if not raw_title or not link:
                continue

            entry_id = _child_text(entry, "id") or None
            pub_date = _parse_date(_child_text(entry, "published", "updated"))
            raw_desc = _child_text(entry, "content", "summary")
            author_name = ""
            for child in entry:
                if _local_name(child.tag) == "author":
                    author_name = _child_text(child, "name")
                    break
            if author_name:
                company, title = author_name, raw_title
            else:
                company, title = _split_company_title(raw_title, feed_title)

            desc_text = html_to_text(raw_desc)
            explicit_workplace = ""
            hint_blob = f"{title} {desc_text[:300]}".lower()
            if "hybrid" in hint_blob:
                explicit_workplace = "hybrid"
            elif "remote" in hint_blob:
                explicit_workplace = "remote"

            jobs.append(
                CollectedJob(
                    source="rss",
                    source_name=f"rss:{feed_name}",
                    external_id=entry_id,
                    company=company,
                    title=title,
                    location="",
                    remote_type=infer_remote_type("", explicit=explicit_workplace),
                    description=desc_text,
                    apply_url=link,
                    posted_at=pub_date,
                    raw_metadata={"feed_name": feed_name},
                )
            )
        return jobs

    raise CollectorError(f"Unsupported feed root element '<{root.tag}>' for '{feed_name}'.")


def collect_rss_feed(feed_name: str, url: str, http_client: HttpClient) -> list[CollectedJob]:
    """Fetch and parse an RSS 2.0 or Atom feed."""
    xml_text = http_client.get_text(url)
    return parse_feed_xml(xml_text, feed_name)

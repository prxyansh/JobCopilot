"""Tests for ATS, RSS, IMAP email-alert, manual URL collectors, and failure isolation."""

from __future__ import annotations

from email.message import EmailMessage
import json
from pathlib import Path
from typing import Any

import pytest
import requests

from copilot.collectors.ashby import collect_ashby_board
from copilot.collectors.email_alerts import collect_email_alerts, parse_alert_email_bytes
from copilot.collectors.greenhouse import collect_greenhouse_board
from copilot.collectors.http_client import CollectorError, HttpClient
from copilot.collectors.lever import collect_lever_board
from copilot.collectors.manual import collect_manual_url
from copilot.collectors.rss import parse_feed_xml
from copilot.collectors.runner import format_health_report, run_collection
from copilot.config import EmailIMAPConfig, load_config
from copilot.db import Database


class _FakeResponse:
    def __init__(
        self,
        status_code: int,
        payload: Any = None,
        text: str = "",
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = text if text else (json.dumps(payload) if payload is not None else "")
        self.headers = headers or {}

    def json(self) -> Any:
        if isinstance(self._payload, ValueError):
            raise self._payload
        return self._payload


class _FakeSession:
    def __init__(self, handler: Any) -> None:
        self.headers: dict[str, str] = {}
        self._handler = handler
        self.calls: list[str] = []

    def get(self, url: str, timeout: int = 15, headers: dict[str, str] | None = None) -> _FakeResponse:
        self.calls.append(url)
        result = self._handler(url)
        if isinstance(result, Exception):
            raise result
        return result


def test_http_client_retries_429_and_503_then_succeeds() -> None:
    attempts = {"n": 0}
    sleeps: list[float] = []

    def handler(url: str) -> _FakeResponse:
        attempts["n"] += 1
        if attempts["n"] == 1:
            return _FakeResponse(429, headers={"Retry-After": "2"}, text="rate limited")
        if attempts["n"] == 2:
            return _FakeResponse(503, text="unavailable")
        return _FakeResponse(200, payload={"ok": True})

    client = HttpClient(
        max_retries=3,
        backoff_seconds=1.0,
        session=_FakeSession(handler),  # type: ignore[arg-type]
        sleep_fn=sleeps.append,
    )
    assert client.get_json("https://api.example/jobs") == {"ok": True}
    assert attempts["n"] == 3
    assert sleeps == [2.0, 2.0]


def test_http_client_does_not_retry_404() -> None:
    sleeps: list[float] = []
    session = _FakeSession(lambda url: _FakeResponse(404, text="Not Found"))
    client = HttpClient(
        max_retries=3,
        backoff_seconds=1.0,
        session=session,  # type: ignore[arg-type]
        sleep_fn=sleeps.append,
    )
    with pytest.raises(CollectorError) as exc_info:
        client.get_json("https://api.example/missing")
    assert exc_info.value.status_code == 404
    assert len(session.calls) == 1
    assert sleeps == []


def test_greenhouse_lever_and_ashby_parsers() -> None:
    def handler(url: str) -> _FakeResponse:
        if "greenhouse.io" in url:
            return _FakeResponse(
                200,
                payload={
                    "jobs": [
                        {
                            "id": 101,
                            "title": "Backend Engineer",
                            "absolute_url": "https://boards.greenhouse.io/acme/jobs/101",
                            "location": {"name": "Bengaluru, India"},
                            "content": "<p>Build <b>Python</b> APIs.</p>",
                            "first_published": "2026-11-20T10:00:00Z",
                            "pay_input_ranges": [
                                {"min_cents": 250000000, "max_cents": 350000000, "currency_type": "INR"}
                            ],
                        }
                    ]
                },
            )
        if "lever.co" in url:
            return _FakeResponse(
                200,
                payload=[
                    {
                        "id": "lev-1",
                        "text": "Data Engineer",
                        "hostedUrl": "https://jobs.lever.co/beta/lev-1",
                        "categories": {"location": "Remote - India", "team": "Data"},
                        "workplaceType": "remote",
                        "createdAt": 1763632800000,
                        "descriptionPlain": "Build warehouse pipelines.",
                        "lists": [{"text": "Requirements", "content": "<li>SQL and Python</li>"}],
                        "salaryRange": {"min": 150000, "max": 200000, "currency": "INR", "interval": "per-month"},
                    }
                ],
            )
        if "ashbyhq.com" in url:
            return _FakeResponse(
                200,
                payload={
                    "jobs": [
                        {
                            "id": "ash-1",
                            "title": "Platform Engineer",
                            "jobUrl": "https://jobs.ashbyhq.com/gamma/ash-1",
                            "location": "Hyderabad",
                            "isRemote": False,
                            "isListed": True,
                            "publishedAt": "2026-11-22T09:00:00Z",
                            "descriptionPlain": "Own Kubernetes and CI.",
                            "compensation": {
                                "summaryComponents": [
                                    {
                                        "compensationType": "Salary",
                                        "minValue": 2400000,
                                        "maxValue": 3200000,
                                        "currencyCode": "INR",
                                        "interval": "1 YEAR",
                                    }
                                ]
                            },
                        },
                        {
                            "id": "ash-hidden",
                            "title": "Unlisted Role",
                            "jobUrl": "https://jobs.ashbyhq.com/gamma/ash-hidden",
                            "isListed": False,
                        },
                    ]
                },
            )
        return _FakeResponse(404)

    client = HttpClient(session=_FakeSession(handler))  # type: ignore[arg-type]

    gh_jobs = collect_greenhouse_board("acme", client)
    assert len(gh_jobs) == 1
    assert gh_jobs[0].company == "Acme"
    assert gh_jobs[0].salary_min == 2500000
    assert "Build Python APIs." in gh_jobs[0].description

    lever_jobs = collect_lever_board("beta", client)
    assert len(lever_jobs) == 1
    assert lever_jobs[0].remote_type == "remote"
    assert lever_jobs[0].salary_min == 1800000
    assert "SQL and Python" in lever_jobs[0].description

    ashby_jobs = collect_ashby_board("gamma", client)
    assert len(ashby_jobs) == 1
    assert ashby_jobs[0].external_id == "ash-1"
    assert ashby_jobs[0].salary_max == 3200000


def test_rss_and_atom_parsers() -> None:
    rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0">
      <channel>
        <title>Remote Jobs</title>
        <item>
          <title>Acme: Senior Python Developer</title>
          <link>https://acme.example/jobs/99</link>
          <guid>job-99</guid>
          <pubDate>Tue, 24 Nov 2026 12:00:00 +0000</pubDate>
          <description>&lt;p&gt;Remote backend role.&lt;/p&gt;</description>
        </item>
      </channel>
    </rss>"""
    rss_jobs = parse_feed_xml(rss_xml, "remote-feed")
    assert len(rss_jobs) == 1
    assert rss_jobs[0].company == "Acme"
    assert rss_jobs[0].title == "Senior Python Developer"
    assert rss_jobs[0].remote_type == "remote"

    atom_xml = """<?xml version="1.0" encoding="utf-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <title>Engineering Jobs</title>
      <entry>
        <title>Backend Engineer at Delta Labs</title>
        <link rel="alternate" href="https://delta.example/careers/5"/>
        <id>tag:delta,5</id>
        <updated>2026-11-25T08:30:00Z</updated>
        <summary>Work on distributed Python queues.</summary>
      </entry>
    </feed>"""
    atom_jobs = parse_feed_xml(atom_xml, "atom-feed")
    assert len(atom_jobs) == 1
    assert atom_jobs[0].company == "Delta Labs"
    assert atom_jobs[0].title == "Backend Engineer"


def _build_html_email(sender: str, subject: str, html_body: str) -> bytes:
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = "user@example.com"
    msg["Subject"] = subject
    msg["Date"] = "Wed, 25 Nov 2026 09:00:00 +0000"
    msg.set_content("View HTML version.")
    msg.add_alternative(html_body, subtype="html")
    return msg.as_bytes()


def test_email_alert_parser_linkedin_naukri_indeed_and_readonly_imap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    linkedin_bytes = _build_html_email(
        "LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>",
        "Backend Engineer jobs in Bengaluru",
        """
        <html><body>
          <table>
            <tr><td>
              <a href="https://www.linkedin.com/comm/jobs/view/5551234/?trackingId=xyz">Backend Engineer</a>
              <div>Razorpay · Bengaluru, India</div>
            </td></tr>
            <tr><td>
              <a href="https://www.linkedin.com/jobs/settings/unsubscribe">Unsubscribe</a>
            </td></tr>
          </table>
        </body></html>
        """,
    )
    li_jobs = parse_alert_email_bytes(linkedin_bytes, ("linkedin.com", "naukri.com", "indeed.com"))
    assert len(li_jobs) == 1
    assert li_jobs[0].source == "email_linkedin"
    assert li_jobs[0].company == "Razorpay"
    assert li_jobs[0].location == "Bengaluru, India"
    assert li_jobs[0].apply_url == "https://www.linkedin.com/jobs/view/5551234"

    naukri_bytes = _build_html_email(
        "Naukri Alerts <alerts@naukri.com>",
        "New Python jobs",
        """
        <html><body>
          <div>
            <a href="https://track.naukri.com/click?url=https%3A%2F%2Fwww.naukri.com%2Fjob-listings-python-dev-123">Python Developer</a>
            <div>FinStack - Hyderabad</div>
          </div>
        </body></html>
        """,
    )
    naukri_jobs = parse_alert_email_bytes(naukri_bytes, ("linkedin.com", "naukri.com", "indeed.com"))
    assert len(naukri_jobs) == 1
    assert naukri_jobs[0].source == "email_naukri"
    assert naukri_jobs[0].company == "FinStack"
    assert naukri_jobs[0].apply_url == "https://www.naukri.com/job-listings-python-dev-123"

    # Verify IMAP collector enforces readonly=True and BODY.PEEK[].
    observed: dict[str, Any] = {}

    class _FakeIMAP:
        def login(self, user: str, pwd: str) -> tuple[str, list[bytes]]:
            observed["login"] = (user, pwd)
            return "OK", [b"logged in"]

        def select(self, folder: str, readonly: bool = False) -> tuple[str, list[bytes]]:
            observed["select"] = (folder, readonly)
            return "OK", [b"1"]

        def uid(self, cmd: str, *args: Any) -> tuple[str, list[Any]]:
            observed.setdefault("uid_cmds", []).append((cmd, args))
            if cmd == "search":
                return "OK", [b"10"]
            if cmd == "fetch":
                return "OK", [(b"10 (BODY.PEEK[] {123})", linkedin_bytes)]
            return "BAD", []

        def close(self) -> tuple[str, list[bytes]]:
            return "OK", []

        def logout(self) -> tuple[str, list[bytes]]:
            return "OK", []

    monkeypatch.setenv("TEST_IMAP_PASS", "app-pw")
    cfg = EmailIMAPConfig(
        enabled=True,
        username="me@example.com",
        password_env="TEST_IMAP_PASS",
        folder="JobAlerts",
    )
    jobs = collect_email_alerts(cfg, imap_factory=lambda h, p: _FakeIMAP())  # type: ignore[arg-type]
    assert len(jobs) == 1
    assert observed["select"] == ("JobAlerts", True)
    assert any(cmd == "fetch" and "(BODY.PEEK[])" in args for cmd, args in observed["uid_cmds"])


def test_manual_url_collector_blocks_login_wall_and_parses_json_ld() -> None:
    html_page = """
    <html><head>
      <script type="application/ld+json">
      {
        "@context": "https://schema.org/",
        "@type": "JobPosting",
        "title": "Staff Python Engineer",
        "hiringOrganization": {"name": "CloudScale"},
        "jobLocation": {"address": {"addressLocality": "Pune", "addressCountry": "IN"}},
        "description": "<p>Design distributed systems.</p>",
        "datePosted": "2026-11-20"
      }
      </script>
    </head><body></body></html>
    """
    client = HttpClient(
        session=_FakeSession(lambda url: _FakeResponse(200, text=html_page))  # type: ignore[arg-type]
    )

    with pytest.raises(CollectorError, match="Refusing to scrape login-walled site"):
        collect_manual_url("https://www.linkedin.com/jobs/view/12345", client)

    # Manual overrides still work cleanly without scraping LinkedIn.
    manual_override = collect_manual_url(
        "https://www.linkedin.com/jobs/view/12345",
        client,
        title="Backend Engineer",
        company="LocalCo",
        description="Pasted description.",
    )
    assert manual_override.source == "manual"
    assert manual_override.company == "LocalCo"

    parsed = collect_manual_url("https://careers.cloudscale.example/jobs/77", client)
    assert parsed.title == "Staff Python Engineer"
    assert parsed.company == "CloudScale"
    assert parsed.location == "Pune, IN"


def test_failure_isolation_keeps_healthy_sources_and_reports_errors(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        """
paths:
  db_path: data/test.db
  log_path: data/test.log
collectors:
  max_retries: 0
  greenhouse_slugs:
    - broken-co
    - healthy-co
  lever_slugs:
    - timeout-co
  email_imap:
    enabled: true
    username: ""
""",
        encoding="utf-8",
    )
    cfg = load_config(cfg_file)

    def handler(url: str) -> _FakeResponse:
        if "broken-co" in url:
            return _FakeResponse(404, text="Not Found")
        if "timeout-co" in url:
            raise requests.Timeout("timed out")
        if "healthy-co" in url:
            return _FakeResponse(
                200,
                payload={
                    "jobs": [
                        {
                            "id": 7,
                            "title": "Software Engineer",
                            "absolute_url": "https://boards.greenhouse.io/healthy-co/jobs/7",
                            "location": {"name": "Remote"},
                            "content": "<p>Python</p>",
                        }
                    ]
                },
            )
        return _FakeResponse(500)

    client = HttpClient(
        max_retries=0,
        session=_FakeSession(handler),  # type: ignore[arg-type]
        sleep_fn=lambda _: None,
    )

    with Database(cfg.paths.db_path) as db:
        summary = run_collection(cfg, db, http_client=client)
        assert summary.total_new == 1
        assert len(summary.errors) == 3  # broken-co, timeout-co, missing IMAP username
        jobs = db.list_jobs()
        assert len(jobs) == 1
        assert jobs[0]["company"] == "Healthy Co"

        health_text = format_health_report(db.get_health_report())
        assert "greenhouse:healthy-co" in health_text
        assert "greenhouse:broken-co" in health_text
        assert "lever:timeout-co" in health_text
        assert "ATTENTION: Unhealthy sources" in health_text


def test_http_client_network_timeout_exhausts_retries() -> None:
    sleeps: list[float] = []
    client = HttpClient(
        max_retries=2,
        backoff_seconds=1.0,
        session=_FakeSession(lambda url: requests.Timeout("connect timeout")),  # type: ignore[arg-type]
        sleep_fn=sleeps.append,
    )
    with pytest.raises(CollectorError, match="Network error"):
        client.get_text("https://api.example/slow")
    assert sleeps == [1.0, 2.0]


def test_email_alert_indeed_sender_filter_and_corrupt_uid_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    indeed_bytes = _build_html_email(
        "Indeed <alert@indeed.com>",
        "=?utf-8?B?QmFja2VuZCDwn5qAIGpvYnM=?=",
        """
        <html><body>
          <div>
            <a href="https://in.indeed.com/rc/clk?jk=xyz999&from=email">Data Engineer</a>
            <div>ByteCorp · Pune, India</div>
          </div>
        </body></html>
        """,
    )
    spam_bytes = _build_html_email(
        "Promo <promo@spam.example>",
        "Promo job",
        '<a href="https://spam.example/jobs/1">Click here</a>',
    )

    assert parse_alert_email_bytes(spam_bytes, ("linkedin.com", "naukri.com", "indeed.com")) == []
    indeed_jobs = parse_alert_email_bytes(indeed_bytes, ("indeed.com",))
    assert len(indeed_jobs) == 1
    assert indeed_jobs[0].source == "email_indeed"
    assert indeed_jobs[0].apply_url == "https://in.indeed.com/viewjob?jk=xyz999"
    assert indeed_jobs[0].company == "ByteCorp"

    class _MixedIMAP:
        def login(self, user: str, pwd: str) -> tuple[str, list[bytes]]:
            return "OK", [b"ok"]

        def select(self, folder: str, readonly: bool = False) -> tuple[str, list[bytes]]:
            return "OK", [b"2"]

        def uid(self, cmd: str, *args: Any) -> tuple[str, list[Any]]:
            if cmd == "search":
                return "OK", [b"1 2"]
            if cmd == "fetch" and args[0] == b"1":
                raise RuntimeError("corrupt MIME stream")
            return "OK", [(b"2 (BODY.PEEK[] {100})", indeed_bytes)]

        def close(self) -> tuple[str, list[bytes]]:
            return "OK", []

        def logout(self) -> tuple[str, list[bytes]]:
            return "OK", []

    monkeypatch.setenv("IMAP_PW_TEST", "secret")
    cfg = EmailIMAPConfig(enabled=True, username="me@example.com", password_env="IMAP_PW_TEST")
    jobs = collect_email_alerts(cfg, imap_factory=lambda h, p: _MixedIMAP())  # type: ignore[arg-type]
    assert len(jobs) == 1
    assert jobs[0].company == "ByteCorp"

    monkeypatch.delenv("IMAP_PW_TEST")
    with pytest.raises(CollectorError, match="IMAP app password"):
        collect_email_alerts(cfg)


def test_manual_url_ats_routing_and_plain_html_fallback() -> None:
    def handler(url: str) -> _FakeResponse:
        if "boards-api.greenhouse.io/v1/boards/acme/jobs/101" in url:
            return _FakeResponse(
                200,
                payload={
                    "id": 101,
                    "title": "API Engineer",
                    "absolute_url": "https://job-boards.eu.greenhouse.io/acme/jobs/101",
                    "location": {"name": "Remote"},
                    "content": "<p>Greenhouse EU role</p>",
                },
            )
        if "api.lever.co/v0/postings/beta/lev-1" in url:
            return _FakeResponse(
                200,
                payload={
                    "id": "lev-1",
                    "text": "Platform Engineer",
                    "hostedUrl": "https://jobs.lever.co/beta/lev-1",
                    "categories": {"location": "Bengaluru"},
                    "descriptionPlain": "Lever role",
                },
            )
        if "api.ashbyhq.com/posting-api/job-board/gamma" in url:
            return _FakeResponse(
                200,
                payload={
                    "jobs": [
                        {
                            "id": "ash-1",
                            "title": "ML Engineer",
                            "jobUrl": "https://jobs.ashbyhq.com/gamma/ash-1",
                            "location": "Remote",
                            "isRemote": True,
                            "descriptionPlain": "Ashby role",
                        }
                    ]
                },
            )
        return _FakeResponse(
            200,
            text=(
                "<html><head><meta property='og:site_name' content='PlainCo'></head>"
                "<body><main><h1>Systems Engineer</h1><p>Rust and Python.</p></main></body></html>"
            ),
        )

    client = HttpClient(session=_FakeSession(handler))  # type: ignore[arg-type]

    gh = collect_manual_url("https://job-boards.eu.greenhouse.io/acme/jobs/101", client)
    assert gh.source == "greenhouse"
    assert gh.title == "API Engineer"

    lv = collect_manual_url("https://jobs.lever.co/beta/lev-1/apply", client)
    assert lv.source == "lever"
    assert lv.title == "Platform Engineer"

    ab = collect_manual_url("https://jobs.ashbyhq.com/gamma/ash-1/application", client)
    assert ab.source == "ashby"
    assert ab.title == "ML Engineer"

    plain = collect_manual_url("https://careers.plainco.example/syseng", client)
    assert plain.source == "manual"
    assert plain.company == "PlainCo"
    assert plain.title == "Systems Engineer"
    assert "Rust and Python." in plain.description


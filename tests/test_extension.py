"""Tests for MV3 Chrome extension, artifacts DB migration, PDF HTML rendering, and JD enrichment."""

from __future__ import annotations

import json
from pathlib import Path
import re
import sqlite3
from typing import Any

from copilot.collectors.enrich import enrich_incomplete_jobs
from copilot.cli import _build_parser
from copilot.collectors.http_client import HttpClient
from copilot.collectors.models import CollectedJob
from copilot.config import load_config
from copilot.db import Database
from copilot.render import render_resume_html, render_resume_pdf
from copilot.scoring import score_single_job_in_db
from copilot.tailor.tailor import TailoredResume

_REPO_ROOT = Path(__file__).resolve().parents[1]
_EXT_DIR = _REPO_ROOT / "extension"


class _FakeResp:
    def __init__(self, status_code: int, text: str = "") -> None:
        self.status_code = status_code
        self.text = text
        self.headers: dict[str, str] = {}

    def json(self) -> Any:
        return json.loads(self.text) if self.text else {}


class _FakeSession:
    def __init__(self, handler: Any) -> None:
        self.headers: dict[str, str] = {}
        self._handler = handler

    def get(self, url: str, timeout: int = 15, headers: dict[str, str] | None = None) -> _FakeResp:
        return self._handler(url)


def test_mv3_extension_manifest_csp_and_structure() -> None:
    manifest_path = _EXT_DIR / "manifest.json"
    assert manifest_path.is_file()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    assert manifest["manifest_version"] == 3
    assert "action" in manifest and "browser_action" not in manifest
    assert "tabs" in manifest.get("permissions", [])
    assert "http://127.0.0.1/*" in manifest.get("host_permissions", [])

    popup_file = _EXT_DIR / manifest["action"]["default_popup"]
    sw_file = _EXT_DIR / manifest["background"]["service_worker"]
    assert popup_file.is_file()
    assert sw_file.is_file()
    for cs in manifest.get("content_scripts", []):
        for js_name in cs.get("js", []):
            assert (_EXT_DIR / js_name).is_file()

    # MV3 CSP forbids inline scripts and inline event handlers in popup.html
    popup_html = popup_file.read_text(encoding="utf-8")
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", popup_html, re.IGNORECASE)
    assert not re.search(r"\bon[a-z]+\s*=", popup_html, re.IGNORECASE)
    assert '<script src="popup.js"></script>' in popup_html

    for js_file in ("service_worker.js", "popup.js", "content.js"):
        src = (_EXT_DIR / js_file).read_text(encoding="utf-8")
        assert len(src.strip()) > 100
        assert ".then(" not in src

    sw_src = sw_file.read_text(encoding="utf-8")
    content_src = (_EXT_DIR / "content.js").read_text(encoding="utf-8")
    assert "chrome.runtime.onMessage.addListener" in sw_src
    assert "return true;" in sw_src
    assert "return true;" in content_src
    assert "submit" in content_src.lower()


def test_db_migrates_legacy_artifacts_adds_resume_pdf_path(tmp_path: Path) -> None:
    db_file = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_file)
    conn.executescript(
        """
        CREATE TABLE jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            canonical_url TEXT UNIQUE,
            fingerprint TEXT NOT NULL,
            company_title_key TEXT NOT NULL,
            source TEXT NOT NULL,
            company TEXT NOT NULL,
            title TEXT NOT NULL,
            location TEXT NOT NULL DEFAULT '',
            remote_type TEXT NOT NULL DEFAULT 'unknown',
            description TEXT NOT NULL DEFAULT '',
            description_hash TEXT NOT NULL,
            apply_url TEXT NOT NULL,
            first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'new',
            score REAL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE artifacts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id INTEGER NOT NULL,
            resume_docx_path TEXT,
            cover_note_path TEXT,
            verifier_passed INTEGER NOT NULL DEFAULT 0,
            verifier_report_json TEXT,
            created_at TEXT NOT NULL
        );
        """
    )
    conn.close()

    with Database(db_file) as db:
        cols = {
            str(r["name"])
            for r in db.conn.execute("PRAGMA table_info(artifacts)").fetchall()
        }
        assert "resume_pdf_path" in cols


def test_render_resume_html_escaping_and_pdf_writer_hook(tmp_path: Path) -> None:
    resume = TailoredResume(
        basics={
            "name": "Priyansh <Dev>",
            "headline": "MCA Student",
            "email": "p@example.com",
            "phone": "+91-999",
        },
        summary="Built <b>Python</b> APIs.",
        skills_by_category={"languages": ("Python", "TypeScript")},
        experience=(),
        projects=(),
        education=(),
        certifications=(),
    )
    html_doc = render_resume_html(resume)
    assert "Priyansh &lt;Dev&gt;" in html_doc
    assert "<b>Python</b>" not in html_doc

    captured: dict[str, Any] = {}

    def _fake_launcher(html_text: str, out_file: Path) -> None:
        captured["html"] = html_text
        out_file.write_bytes(b"%PDF-1.4\n%fake\n")

    pdf_out = render_resume_pdf(resume, tmp_path / "resume.pdf", browser_launcher=_fake_launcher)
    assert pdf_out.exists()
    assert pdf_out.read_bytes().startswith(b"%PDF-")
    assert "Python, TypeScript" in captured["html"]


def test_enrich_incomplete_jobs_skips_login_walled_and_enriches_public(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        """
profile:
  name: "Priyansh Kumar Paswan"
  target_roles: ["Software Engineer", "Backend Engineer"]
  experience_years: 0.0
  preferred_locations: ["Bengaluru", "Remote"]
  skills: ["Python", "Docker", "PostgreSQL"]
filters:
  max_experience_years: 1.0
  include_unspecified_experience: true
paths:
  db_path: data/jobs.db
  log_path: data/copilot.log
  master_resume_path: master_resume.yaml
  answer_bank_path: answer_bank.yaml
  output_dir: outputs
""",
        encoding="utf-8",
    )
    (tmp_path / "master_resume.yaml").write_text(
        """
basics:
  name: "Priyansh Kumar Paswan"
skills:
  languages: ["Python"]
  tools: ["Docker", "PostgreSQL"]
""",
        encoding="utf-8",
    )
    cfg = load_config(cfg_file)

    called_urls: list[str] = []

    def handler(url: str) -> _FakeResp:
        called_urls.append(url)
        if "acme.example/jobs/backend" in url:
            ld = {
                "@type": "JobPosting",
                "title": "Junior Backend Engineer",
                "hiringOrganization": {"name": "AcmeIndia"},
                "jobLocation": {
                    "@type": "Place",
                    "address": {"addressLocality": "Bengaluru", "addressCountry": "India"},
                },
                "description": (
                    "<p>We are hiring a Junior Backend Engineer (0-1 years experience) in Bengaluru. "
                    "You will build Python microservices, PostgreSQL queries, and Docker containers "
                    "for high-scale backend APIs cleanly with our core engineering team.</p>"
                ),
            }
            return _FakeResp(
                200,
                text=f'<html><head><script type="application/ld+json">{json.dumps(ld)}</script></head><body></body></html>',
            )
        return _FakeResp(404)

    client = HttpClient(session=_FakeSession(handler))  # type: ignore[arg-type]

    with Database(cfg.paths.db_path) as db:
        r_li = db.upsert_job(
            CollectedJob(
                source="email_linkedin",
                source_name="email:linkedin",
                company="BigCo",
                title="Software Engineer",
                description="Short email snippet",
                apply_url="https://www.linkedin.com/jobs/view/123456",
                raw_metadata={"needs_jd_enrichment": True},
            )
        )
        r_pub = db.upsert_job(
            CollectedJob(
                source="email_generic",
                source_name="email:generic",
                company="AcmeIndia",
                title="Junior Backend Engineer",
                description="Short alert link",
                apply_url="https://acme.example/jobs/backend",
                raw_metadata={"needs_jd_enrichment": True},
            )
        )

        summary = enrich_incomplete_jobs(db, client, limit=10)
        assert summary.candidates == 2
        assert summary.skipped_login_walled == 1
        assert summary.enriched == 1
        assert summary.enriched_job_ids == [r_pub.job_id]
        assert not any("linkedin.com" in u for u in called_urls)

        updated = db.get_job(r_pub.job_id)
        assert updated is not None
        assert "PostgreSQL queries" in updated["description"]
        assert updated["location"] == "Bengaluru, India"

        # Single-job scoring works cleanly on enriched row (and skips nothing from email_linkedin test)
        sc = score_single_job_in_db(cfg, db, r_pub.job_id)
        assert sc["filter_passed"] is True
        assert sc["score"] > 30
        assert db.get_job(r_li.job_id) is not None

    # CLI parser accepts enrich and autofill --max-steps
    parser = _build_parser()
    args_enrich = parser.parse_args(["enrich", "--limit", "15", "--no-rescore"])
    assert args_enrich.command == "enrich" and args_enrich.limit == 15 and args_enrich.no_rescore is True
    args_auto = parser.parse_args(["autofill", "42", "--headless", "--max-steps", "4"])
    assert args_auto.command == "autofill" and args_auto.max_steps == 4

"""Tests for Stage 3 tailoring, voice learning, single-column DOCX, extended ATS & career-page collectors."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from docx import Document
import pytest
import requests

from copilot.cli import main
from copilot.collectors.aggregators import (
    collect_arbeitnow,
    collect_himalayas,
    collect_jobicy,
    collect_remoteok,
    collect_remotive,
)
from copilot.collectors.ats_extended import (
    collect_recruitee_board,
    collect_smartrecruiters_board,
    collect_workable_board,
)
from copilot.collectors.career_page import collect_career_page
from copilot.collectors.http_client import HttpClient
from copilot.collectors.runner import run_collection
from copilot.config import load_config
from copilot.db import Database
from copilot.render import render_resume_docx
from copilot.resume import load_master_resume
from copilot.scoring.extractors import extract_salary_range
from copilot.tailor import learn_voice_profile, tailor_application_package


class _FakeResp:
    def __init__(self, status_code: int, payload: Any = None, text: str = "") -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = text if text else (json.dumps(payload) if payload is not None else "")
        self.headers: dict[str, str] = {}

    def json(self) -> Any:
        return self._payload


class _FakeSession:
    def __init__(self, handler: Any) -> None:
        self.headers: dict[str, str] = {}
        self._handler = handler

    def get(self, url: str, timeout: int = 15, headers: dict[str, str] | None = None) -> _FakeResp:
        return self._handler(url)


def test_monthly_salary_extraction_for_30k_floor() -> None:
    assert extract_salary_range("Stipend: ₹30,000/month for 6 months") == (360000, None, "INR")
    assert extract_salary_range("Salary 35k - 50k per month") == (420000, 600000, "INR")


def test_extended_ats_and_universal_career_page_collector() -> None:
    def handler(url: str) -> _FakeResp:
        if "apply.workable.com/api/v1/widget/accounts/startco" in url:
            return _FakeResp(
                200,
                payload={
                    "name": "StartCo",
                    "jobs": [
                        {
                            "title": "Full Stack Intern",
                            "shortcode": "ABC123",
                            "url": "https://apply.workable.com/startco/j/ABC123/",
                            "city": "Bengaluru",
                            "country": "India",
                            "telecommuting": False,
                            "published_on": "2026-11-24",
                        }
                    ],
                },
            )
        if "api.smartrecruiters.com/v1/companies/entco/postings" in url:
            return _FakeResp(
                200,
                payload={
                    "content": [
                        {
                            "id": "sr-1",
                            "name": "Software Engineer",
                            "company": {"name": "EntCo"},
                            "location": {"city": "Pune", "country": "IN", "remote": False},
                            "releasedDate": "2026-11-25T00:00:00Z",
                        }
                    ]
                },
            )
        if "nicheco.recruitee.com/api/offers" in url:
            return _FakeResp(
                200,
                payload={
                    "offers": [
                        {
                            "id": 9,
                            "title": "Python AI Developer",
                            "company_name": "NicheCo",
                            "careers_url": "https://nicheco.recruitee.com/o/python-ai",
                            "location": "Remote",
                            "remote": True,
                            "description": "<p>LangGraph and Docker</p>",
                        }
                    ]
                },
            )
        if url == "https://mystartup.example/careers":
            return _FakeResp(
                200,
                text="""
                <html><body>
                  <h1>Join MyStartup</h1>
                  <a href="https://mystartup.example/jobs/backend-intern">Backend Intern</a>
                  <a href="https://mystartup.example/about">About</a>
                </body></html>
                """,
            )
        if url == "https://mystartup.example/jobs/backend-intern":
            return _FakeResp(
                200,
                text="""
                <html><head>
                  <script type="application/ld+json">
                  {"@type": "JobPosting", "title": "Backend Intern",
                   "hiringOrganization": {"name": "MyStartup"},
                   "jobLocation": {"address": {"addressLocality": "Remote"}},
                   "description": "<p>Python and Node.js. Stipend ₹35,000/month.</p>"}
                  </script>
                </head><body></body></html>
                """,
            )
        if url == "https://embedded.example/careers":
            return _FakeResp(
                200,
                text='<iframe src="https://apply.workable.com/startco"></iframe>',
            )
        return _FakeResp(404)

    client = HttpClient(session=_FakeSession(handler))  # type: ignore[arg-type]

    assert len(collect_workable_board("startco", client)) == 1
    assert len(collect_smartrecruiters_board("entco", client)) == 1
    assert len(collect_recruitee_board("nicheco", client)) == 1

    crawled = collect_career_page("MyStartup", "https://mystartup.example/careers", client)
    assert len(crawled) == 1
    assert crawled[0].title == "Backend Intern"
    assert crawled[0].source == "career_page"

    embedded = collect_career_page("EmbeddedCo", "https://embedded.example/careers", client)
    assert len(embedded) == 1
    assert embedded[0].source == "workable"


def test_tailor_ai_hallucination_rejected_docx_single_column_and_cli(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        """
profile:
  name: "Priyansh Kumar Paswan"
  target_roles: ["Full Stack Developer", "AI Engineer"]
  experience_years: 1.0
  salary_floor: 360000
  salary_currency: "INR"
  skills: ["Python", "TypeScript", "Next.js", "React", "Docker", "LangGraph"]
paths:
  db_path: data/jobs.db
  log_path: data/copilot.log
  master_resume_path: master_resume.yaml
  answer_bank_path: answer_bank.yaml
  output_dir: outputs
ai:
  provider: gemini
""",
        encoding="utf-8",
    )
    (tmp_path / "master_resume.yaml").write_text(
        """
basics:
  name: "Priyansh Kumar Paswan"
  headline: "MCA Candidate | Full-Stack & AI Developer"
  email: "priyanshupaswan@gmail.com"
  phone: "+91-8595315996"
  location: "New Delhi, India"
  links:
    github: "https://github.com/prxyansh"
summary: "Building web apps and AI workflows with TypeScript, Next.js, Python, and Docker."
skills:
  languages: ["C++", "Python", "TypeScript"]
  frameworks: ["React", "Next.js", "LangGraph"]
  tools: ["Docker", "Ollama", "Git"]
experience:
  - company: "Carversal Pvt. Ltd."
    title: "Product & Development Intern"
    location: "New Delhi"
    start_date: "May 2025"
    end_date: "Jul 2025"
    bullets:
      - "Built smart listing modules in React and Node.js."
      - "Coordinated a 4-member team across search and AI features."
projects:
  - name: "CodeForge AI"
    tech: ["LangGraph", "Ollama", "Docker", "Python"]
    bullets:
      - "Built 8 collaborating agents in Docker sandboxes."
  - name: "CodeClarity"
    tech: ["Next.js", "TypeScript"]
    bullets:
      - "Evaluated 13 metrics for C static analysis."
education:
  - institution: "NIT Trichy"
    degree: "Master of Computer Applications (M.C.A)"
    graduation_year: "2027"
certifications:
  - "AWS Cloud Computing Foundation"
""",
        encoding="utf-8",
    )
    (tmp_path / "answer_bank.yaml").write_text(
        """
voice_samples:
  - "Hi team, I'm an MCA student shipping Next.js and Python AI tools. Would love to help!"
""",
        encoding="utf-8",
    )

    cfg = load_config(cfg_file)
    master = load_master_resume(cfg.paths.master_resume_path)
    voice = learn_voice_profile(["Hi team, I'm shipping Next.js apps. Thanks,"])
    assert voice.uses_contractions is True

    job_row = {
        "id": 1,
        "title": "AI Software Engineer",
        "company": "TargetAI",
        "description": "Looking for Python, LangGraph, Docker, and Kubernetes expertise.",
        "status": "new",
    }

    # AI tries to hallucinate Kubernetes and 99% -> verifier must reject AI text and keep clean deterministic output!
    pkg = tailor_application_package(
        job_row,
        master,
        cfg,
        ai_fn=lambda prompt: "Expert in Python, Docker, and Kubernetes improving speed by 99%.",
    )
    assert pkg.resume_verification.passed is True
    assert pkg.cover_verification.passed is True
    assert pkg.used_ai is False
    assert "Kubernetes" not in pkg.resume.to_plain_text()
    assert pkg.resume.projects[0].name == "CodeForge AI"
    assert pkg.resume.skills_by_category["languages"][0] == "Python"
    assert "TargetAI" in pkg.cover_note
    assert "I'm applying" in pkg.cover_note

    docx_path = render_resume_docx(pkg.resume, tmp_path / "out.docx")
    assert docx_path.exists()
    doc = Document(str(docx_path))
    assert len(doc.tables) == 0  # Strictly single-column ATS layout (no tables!)
    all_doc_text = "\n".join(p.text for p in doc.paragraphs)
    assert "Priyansh Kumar Paswan" in all_doc_text
    assert "CodeForge AI" in all_doc_text

    # CLI end-to-end tailor test
    with Database(cfg.paths.db_path) as db:
        from copilot.collectors.models import CollectedJob

        res = db.upsert_job(
            CollectedJob(
                source="manual",
                source_name="manual:url",
                company="TargetAI",
                title="AI Software Engineer",
                location="Bengaluru",
                description="Need Python, LangGraph, and Docker. ₹40,000/month.",
                apply_url="https://targetai.example/jobs/1",
            )
        )
        assert res.job_id == 1

    # Switch provider to none for clean deterministic CLI test
    cfg_file.write_text(cfg_file.read_text().replace("provider: gemini", "provider: none"))
    assert main(["--config", str(cfg_file), "tailor", "1"]) == 0
    with Database(cfg.paths.db_path) as db:
        art = db.get_latest_artifact(1)
        job = db.get_job(1)
        assert art is not None and art["verifier_passed"] == 1
        assert Path(art["resume_docx_path"]).exists()
        assert Path(art["cover_note_path"]).exists()
        assert job is not None and job["status"] == "prepared"


def test_ai_provider_gemini_and_ollama_http_paths_and_cli_tailor_top(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from copilot.tailor.tailor import _call_ai_provider

    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        """
profile:
  name: "Priyansh Kumar Paswan"
  target_roles: ["Software Engineer"]
  experience_years: 1.0
  skills: ["Python", "Docker"]
paths:
  db_path: data/jobs.db
  log_path: data/copilot.log
  master_resume_path: master_resume.yaml
  answer_bank_path: answer_bank.yaml
  output_dir: outputs
ai:
  provider: gemini
  gemini_api_key_env: TEST_GEMINI_KEY
""",
        encoding="utf-8",
    )
    (tmp_path / "master_resume.yaml").write_text(
        """
basics:
  name: "Priyansh Kumar Paswan"
  headline: "Software Developer"
summary: "Built Python and Docker tools."
skills:
  languages: ["Python"]
  tools: ["Docker"]
experience:
  - company: "Carversal Pvt. Ltd."
    title: "Intern"
    bullets: ["Built Python services."]
education:
  - institution: "NIT Trichy"
    degree: "Master of Computer Applications (M.C.A)"
    graduation_year: "2027"
""",
        encoding="utf-8",
    )
    (tmp_path / "answer_bank.yaml").write_text("voice_samples: ['Hi team,']\n", encoding="utf-8")

    # Missing key -> returns None safely
    monkeypatch.delenv("TEST_GEMINI_KEY", raising=False)
    cfg = load_config(cfg_file)
    assert _call_ai_provider("hello", cfg) is None

    # Valid Gemini response via mocked requests.post (uses x-goog-api-key header, never URL query)
    monkeypatch.setenv("TEST_GEMINI_KEY", "fake-key")
    seen_req: dict[str, Any] = {}

    def _fake_gemini_post(url: str, json: Any = None, timeout: int = 20, **kwargs: Any) -> _FakeResp:
        seen_req["url"] = url
        seen_req["headers"] = kwargs.get("headers") or {}
        return _FakeResp(
            200,
            payload={"candidates": [{"content": {"parts": [{"text": "Verified Gemini output."}]}}]},
        )

    monkeypatch.setattr(requests, "post", _fake_gemini_post)
    assert _call_ai_provider("hello", cfg) == "Verified Gemini output."
    assert "fake-key" not in seen_req["url"]
    assert seen_req["headers"].get("x-goog-api-key") == "fake-key"

    # HTTP 429 -> returns None safely
    monkeypatch.setattr(
        requests,
        "post",
        lambda url, json=None, timeout=20, **kwargs: _FakeResp(429, text="quota"),
    )
    assert _call_ai_provider("hello", cfg) is None

    # Ollama path
    cfg_file.write_text(cfg_file.read_text().replace("provider: gemini", "provider: ollama"))
    cfg_ollama = load_config(cfg_file)
    monkeypatch.setattr(
        requests,
        "post",
        lambda url, json, timeout: _FakeResp(200, payload={"response": "Ollama output."}),
    )
    assert _call_ai_provider("hello", cfg_ollama) == "Ollama output."

    # CLI `tailor --top 1` & error codes
    cfg_file.write_text(cfg_file.read_text().replace("provider: ollama", "provider: none"))
    with Database(load_config(cfg_file).paths.db_path) as db:
        from copilot.collectors.models import CollectedJob

        res = db.upsert_job(
            CollectedJob(
                source="manual",
                source_name="manual:url",
                company="StartCo",
                title="Software Engineer",
                location="Bengaluru",
                description="Apply at https://startco.example/apply. Requires Docker and Python.",
                apply_url="https://startco.example/jobs/1",
            )
        )
        db.save_job_evaluation(
            job_id=res.job_id,
            filter_passed=True,
            filter_reasons=[],
            score=85.0,
            score_breakdown={"total_score": 85.0},
        )

    assert main(["--config", str(cfg_file), "tailor", "--top", "1"]) == 0
    with Database(load_config(cfg_file).paths.db_path) as db:
        art = db.get_latest_artifact(1)
        assert art is not None
        cov = Path(art["cover_note_path"]).read_text(encoding="utf-8")
        assert "Docker" in cov
        assert "HTTPS" not in cov
    assert main(["--config", str(cfg_file), "tailor", "999"]) == 1
    assert main(["--config", str(cfg_file), "tailor"]) == 1


def test_public_multi_company_aggregator_collectors(tmp_path: Path) -> None:
    def handler(url: str) -> _FakeResp:
        if "remotive.com" in url:
            return _FakeResp(
                200,
                payload={
                    "jobs": [
                        {
                            "id": 11,
                            "title": "Full Stack Engineer",
                            "company_name": "RemotiveCo",
                            "url": "https://remotive.com/jobs/11",
                            "candidate_required_location": "Anywhere",
                            "salary": "$60k - $80k",
                            "description": "<p>Next.js and Python</p>",
                            "publication_date": "2026-11-26T10:00:00",
                        }
                    ]
                },
            )
        if "arbeitnow.com" in url:
            return _FakeResp(
                200,
                payload={
                    "data": [
                        {
                            "slug": "arb-1",
                            "company_name": "ArbeitCo",
                            "title": "Backend Developer",
                            "description": "<p>Python and Docker</p>",
                            "remote": True,
                            "url": "https://arbeitnow.com/jobs/arb-1",
                            "location": "Remote",
                            "created_at": 1764000000,
                        }
                    ]
                },
            )
        if "remoteok.com" in url:
            return _FakeResp(
                200,
                payload=[
                    {"legal": "Notice"},
                    {
                        "id": 909,
                        "company": "ROKCo",
                        "position": "AI Engineer",
                        "location": "Worldwide",
                        "apply_url": "https://remoteok.com/l/909",
                        "description": "<p>LangGraph</p>",
                        "salary_min": 50000,
                        "salary_max": 70000,
                        "date": "2026-11-25T00:00:00+00:00",
                    },
                ],
            )
        if "himalayas.app" in url:
            return _FakeResp(
                200,
                payload={
                    "jobs": [
                        {
                            "guid": "him-1",
                            "title": "Software Developer",
                            "companyName": "HimCo",
                            "applicationLink": "https://himalayas.app/jobs/him-1",
                            "locationRestrictions": ["India", "Remote"],
                            "minSalary": 40000,
                            "maxSalary": 60000,
                            "salaryPeriod": "month",
                            "currency": "INR",
                            "description": "<p>TypeScript</p>",
                            "pubDate": 1764100000,
                        }
                    ]
                },
            )
        if "jobicy.com" in url:
            return _FakeResp(
                200,
                payload={
                    "jobs": [
                        {
                            "id": 33,
                            "jobTitle": "Python Developer",
                            "companyName": "JobicyCo",
                            "url": "https://jobicy.com/jobs/33",
                            "jobGeo": "Anywhere",
                            "jobDescription": "<p>FastAPI</p>",
                            "pubDate": "2026-11-24 12:00:00",
                        }
                    ]
                },
            )
        return _FakeResp(404)

    client = HttpClient(session=_FakeSession(handler))  # type: ignore[arg-type]
    assert collect_remotive(client)[0].salary_min == 60000
    assert collect_arbeitnow(client)[0].remote_type == "remote"
    assert collect_remoteok(client)[0].company == "ROKCo"
    assert collect_himalayas(client)[0].salary_min == 480000  # monthly * 12
    assert collect_jobicy(client)[0].company == "JobicyCo"

    cfg_file = tmp_path / "agg_config.yaml"
    cfg_file.write_text(
        """
paths:
  db_path: data/agg.db
  log_path: data/agg.log
collectors:
  public_boards:
    - remotive
    - arbeitnow
    - remoteok
    - himalayas
    - jobicy
""",
        encoding="utf-8",
    )
    cfg = load_config(cfg_file)
    with Database(cfg.paths.db_path) as db:
        summary = run_collection(cfg, db, http_client=client)
        assert summary.total_new == 5
        assert summary.errors == []

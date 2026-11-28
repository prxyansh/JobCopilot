"""Tests for Stage 2 filters, ghost detection, explainable scoring, and daily digest."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest

from copilot.collectors.models import CollectedJob
from copilot.config import load_config
from copilot.db import Database
from copilot.render import write_daily_digest
from copilot.scoring import (
    evaluate_filters,
    extract_experience_range,
    extract_salary_range,
    extract_skills_from_text,
    run_scoring,
)


def _write_test_config(tmp_path: Path, extra_yaml: str = "") -> Path:
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        f"""
profile:
  name: "Test Dev"
  target_roles:
    - "Backend Engineer"
    - "Data Engineer"
  experience_years: 3.0
  preferred_locations:
    - "Bengaluru"
    - "Remote"
  remote_ok: true
  salary_floor: 1800000
  salary_currency: "INR"
  skills:
    - "Python"
    - "SQL"
    - "PostgreSQL"
    - "FastAPI"
    - "Docker"
    - "AWS"
  deal_breakers:
    - "unpaid"
paths:
  db_path: data/jobs.db
  log_path: data/copilot.log
  master_resume_path: master_resume.yaml
  output_dir: outputs
filters:
  allowed_locations:
    - "Bengaluru"
    - "Hyderabad"
    - "India"
    - "Remote"
  exclude_title_keywords:
    - "intern"
    - "vp"
    - "sales"
  max_posting_age_days: 30
  max_experience_gap_years: 2.0
  min_salary: 1800000
  deal_breaker_phrases:
    - "night shift"
    - "bond"
  ghost_repost_threshold: 3
  ghost_max_age_days: 60
{extra_yaml}
""",
        encoding="utf-8",
    )
    return cfg


def test_extractors_experience_salary_and_skills() -> None:
    assert extract_experience_range("Requires 3-5 years of backend work.") == (3.0, 5.0)
    assert extract_experience_range("At least 6 years experience in Go.") == (6.0, None)
    assert extract_experience_range("Founded 2020-2025 with 500 users.") == (None, None)

    assert extract_salary_range("Compensation: 18 LPA - 25 LPA plus ESOPs.") == (
        1800000,
        2500000,
        "INR",
    )
    assert extract_salary_range("Package: $120k - $150k per year.") == (120000, 150000, "USD")
    assert extract_salary_range("Handles 100k requests per second and 401k match.") == (
        None,
        None,
        None,
    )

    skills = extract_skills_from_text(
        "We use Python, Postgres, k8s, Node.js, C++, and Go. Let us go build APIs!",
        extra_skills=("Playwright",),
    )
    assert "PostgreSQL" in skills
    assert "Kubernetes" in skills
    assert "Node.js" in skills
    assert "C++" in skills
    assert "Go" in skills


def test_filters_word_boundaries_location_salary_experience_and_ghosts(tmp_path: Path) -> None:
    cfg = load_config(_write_test_config(tmp_path))
    now = datetime(2026, 11, 28, tzinfo=timezone.utc)

    # Word boundary checks: "Internal Tools" and "DevOps" must NOT be rejected by "intern" / "vp".
    good_row = {
        "title": "Internal DevOps & Backend Engineer",
        "description": "Build Python, FastAPI, and PostgreSQL tools. 2-4 years experience. 20-26 LPA.",
        "location": "Bangalore, Karnataka",
        "remote_type": "onsite",
        "posted_at": (now - timedelta(days=5)).isoformat(),
        "repost_count": 0,
        "source": "greenhouse",
    }
    res_good = evaluate_filters(good_row, cfg, now=now)
    assert res_good.passed is True
    assert res_good.salary_min == 2000000

    # Title exclusion, deal-breaker, experience gap, low salary
    bad_row = {
        "title": "VP Engineering",
        "description": "Night shift required. 8+ years experience. Salary 10-12 LPA.",
        "location": "Remote - US Only",
        "remote_type": "remote",
        "posted_at": (now - timedelta(days=40)).isoformat(),
        "repost_count": 0,
        "source": "lever",
    }
    res_bad = evaluate_filters(bad_row, cfg, now=now)
    assert res_bad.passed is False
    joined = " | ".join(res_bad.all_reasons)
    assert "excluded title keyword 'vp'" in joined
    assert "deal-breaker phrase 'night shift'" in joined
    assert "location mismatch" in joined
    assert "posting age 40d" in joined
    assert "requires 8+ yrs" in joined
    assert "below floor" in joined

    # USD remote job above INR floor via FX conversion should pass salary check
    usd_row = {
        "title": "Backend Engineer",
        "description": "Python and SQL. Compensation $130k - $150k.",
        "location": "Remote",
        "remote_type": "remote",
        "posted_at": (now - timedelta(days=2)).isoformat(),
        "repost_count": 0,
        "source": "ashby",
    }
    assert evaluate_filters(usd_row, cfg, now=now).passed is True
    assert evaluate_filters({**usd_row, "location": "Remote (US)"}, cfg, now=now).passed is False
    assert evaluate_filters({**usd_row, "location": "Remote - Ireland"}, cfg, now=now).passed is False

    # Zero-experience fresher cap (`max_experience_years: 1.0`)
    fresher_cfg = load_config(
        _write_test_config(
            tmp_path,
            extra_yaml="""
profile:
  experience_years: 0.0
  salary_floor: 360000
filters:
  max_experience_gap_years: 1.0
  max_experience_years: 1.0
  min_salary: 360000
""",
        )
    )
    assert evaluate_filters(
        {
            "title": "Graduate Software Engineer",
            "description": "0-1 years experience in Python and Next.js. Stipend ₹35,000/month.",
            "location": "Bengaluru",
            "remote_type": "onsite",
            "posted_at": (now - timedelta(days=1)).isoformat(),
            "repost_count": 0,
            "source": "greenhouse",
        },
        fresher_cfg,
        now=now,
    ).passed is True
    assert evaluate_filters(
        {
            "title": "Backend Engineer",
            "description": "Requires 2+ years experience in Python.",
            "location": "Bengaluru",
            "remote_type": "onsite",
            "posted_at": (now - timedelta(days=1)).isoformat(),
            "repost_count": 0,
            "source": "greenhouse",
        },
        fresher_cfg,
        now=now,
    ).passed is False

    # Ghost detection: repost threshold + evergreen boilerplate + vague non-email description
    repost_ghost = {
        "title": "Backend Engineer",
        "description": "Build Python APIs and PostgreSQL services for our team.",
        "location": "Bengaluru",
        "remote_type": "onsite",
        "posted_at": (now - timedelta(days=3)).isoformat(),
        "repost_count": 3,
        "source": "greenhouse",
    }
    res_repost = evaluate_filters(repost_ghost, cfg, now=now)
    assert res_repost.passed is False
    assert res_repost.is_ghost_suspected is True

    evergreen_ghost = {
        "title": "Software Engineer",
        "description": "Join our talent community for future openings across teams.",
        "location": "Remote",
        "remote_type": "remote",
        "posted_at": (now - timedelta(days=2)).isoformat(),
        "repost_count": 0,
        "source": "greenhouse",
    }
    assert evaluate_filters(evergreen_ghost, cfg, now=now).is_ghost_suspected is True

    # Short email snippet must NOT be flagged vague ghost
    email_snippet = {
        "title": "Backend Engineer",
        "description": "Acme Corp · Bengaluru",
        "location": "Bengaluru",
        "remote_type": "onsite",
        "posted_at": (now - timedelta(days=1)).isoformat(),
        "repost_count": 0,
        "source": "email_linkedin",
    }
    assert evaluate_filters(email_snippet, cfg, now=now).passed is True


def test_explainable_scoring_ranking_ollama_fallback_and_digest(tmp_path: Path) -> None:
    cfg_path = _write_test_config(
        tmp_path,
        extra_yaml="""
ai:
  provider: ollama
""",
    )
    (tmp_path / "master_resume.yaml").write_text(
        """
basics:
  headline: "Backend Engineer"
summary: "3 years building Python FastAPI microservices and PostgreSQL pipelines."
skills:
  languages: ["Python", "SQL"]
  tools: ["FastAPI", "PostgreSQL", "Docker", "AWS", "Redis"]
experience:
  - company: "Example Tech"
    title: "Software Engineer"
    bullets:
      - "Built REST APIs in FastAPI and optimized PostgreSQL with Redis."
""",
        encoding="utf-8",
    )
    cfg = load_config(cfg_path)
    now = datetime(2026, 11, 28, tzinfo=timezone.utc)

    strong_job = CollectedJob(
        source="greenhouse",
        source_name="greenhouse:acme",
        external_id="1",
        company="Acme",
        title="Backend Engineer",
        location="Bengaluru, India",
        description=(
            "We need a Backend Engineer with 2-4 years experience in Python, FastAPI, "
            "PostgreSQL, Docker, AWS, and Kubernetes to build REST APIs. Salary: 22-28 LPA."
        ),
        apply_url="https://boards.greenhouse.io/acme/jobs/1",
        posted_at=(now - timedelta(days=2)).isoformat(),
    )
    weak_job = CollectedJob(
        source="lever",
        source_name="lever:beta",
        external_id="2",
        company="Beta",
        title="Frontend UI Developer",
        location="Bengaluru, India",
        description=(
            "Looking for React, TypeScript, Next.js, and CSS specialist with 1-3 years "
            "experience building design systems. Salary: 19 LPA."
        ),
        apply_url="https://jobs.lever.co/beta/2",
        posted_at=(now - timedelta(days=2)).isoformat(),
    )
    filtered_job = CollectedJob(
        source="ashby",
        source_name="ashby:gamma",
        external_id="3",
        company="Gamma",
        title="Backend Engineer Intern",
        location="Bengaluru, India",
        description="Unpaid internship in Python.",
        apply_url="https://jobs.ashbyhq.com/gamma/3",
        posted_at=(now - timedelta(days=1)).isoformat(),
    )

    with Database(cfg.paths.db_path) as db:
        r_strong = db.upsert_job(strong_job, now=now)
        r_weak = db.upsert_job(weak_job, now=now)
        r_filt = db.upsert_job(filtered_job, now=now)

        # Simulate Ollama unavailable -> falls back cleanly to TF-IDF without error.
        summary = run_scoring(
            cfg,
            db,
            now=now,
            embed_fn=lambda text, ai_cfg: None,
        )
        assert summary.evaluated == 3
        assert summary.passed == 2
        assert summary.filtered_out == 1
        assert summary.similarity_method == "tfidf"
        assert [j["id"] for j in summary.top_jobs] == [r_strong.job_id, r_weak.job_id]

        strong_stored = db.get_job(r_strong.job_id)
        weak_stored = db.get_job(r_weak.job_id)
        filt_stored = db.get_job(r_filt.job_id)
        assert strong_stored is not None and weak_stored is not None and filt_stored is not None
        assert strong_stored["score"] > weak_stored["score"]
        assert filt_stored["filter_passed"] == 0

        bd = json.loads(strong_stored["score_breakdown_json"])
        assert "Python" in bd["matched_skills"]
        assert "FastAPI" in bd["matched_skills"]
        assert "Kubernetes" in bd["missing_skills"]
        assert "missing: Kubernetes" in bd["reason"]

        # Verify Ollama dense embedding path when embed_fn succeeds on rescore.
        def fake_embed(text: str, _ai_cfg: object) -> list[float]:
            if "FastAPI" in text or "Backend Engineer" in text:
                return [1.0, 0.2, 0.0]
            return [0.0, 0.1, 1.0]

        rescore_summary = run_scoring(cfg, db, rescore=True, now=now, embed_fn=fake_embed)
        assert rescore_summary.similarity_method == "ollama"

        digest_path = write_daily_digest(
            cfg.paths.output_dir,
            rescore_summary.top_jobs,
            [{"source_name": "lever:broken", "health": "failing", "last_error": "HTTP 404"}],
            stats={"evaluated": 3, "passed": 2, "filtered_out": 1, "ghost_flagged": 0},
            now=now,
        )
        assert digest_path.exists()
        digest_md = digest_path.read_text(encoding="utf-8")
        assert "Backend Engineer — Acme" in digest_md
        assert "Matched skills:" in digest_md
        assert "Missing skills:" in digest_md
        assert "lever:broken" in digest_md
        assert "Backend Engineer Intern" not in digest_md

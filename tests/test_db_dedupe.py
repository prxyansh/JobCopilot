"""Tests for SQLite persistence, cross-source deduplication, repost detection, and health."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import sys

import pytest

from copilot.collectors.models import CollectedJob
from copilot.collectors.normalize import canonicalize_url
from copilot.db import Database


def test_exact_url_dedupe_with_tracking_params(tmp_path: Path) -> None:
    db_path = tmp_path / "jobs.db"
    t1 = datetime(2026, 11, 1, 9, 0, tzinfo=timezone.utc)
    t2 = t1 + timedelta(days=1)

    job1 = CollectedJob(
        source="greenhouse",
        source_name="greenhouse:acme",
        external_id="1001",
        company="Acme Corp",
        company_slug="acme",
        title="Backend Engineer",
        location="Bengaluru, India",
        description="Build Python services and APIs.",
        apply_url="https://boards.greenhouse.io/acme/jobs/1001?utm_source=rss",
    )
    job2 = CollectedJob(
        source="greenhouse",
        source_name="greenhouse:acme",
        external_id="1001",
        company="Acme Corp",
        company_slug="acme",
        title="Backend Engineer",
        location="Bengaluru, India",
        description="Build Python services and APIs.",
        apply_url="https://boards.greenhouse.io/acme/jobs/1001/?gh_src=linkedin",
    )

    with Database(db_path) as db:
        r1 = db.upsert_job(job1, now=t1)
        r2 = db.upsert_job(job2, now=t2)
        assert r1.action == "inserted"
        assert r2.action == "updated"
        assert r1.job_id == r2.job_id

        stored = db.get_job(r1.job_id)
        assert stored is not None
        assert stored["seen_count"] == 2
        assert stored["repost_count"] == 0
        assert stored["canonical_url"] == "https://boards.greenhouse.io/acme/jobs/1001"


def test_cross_source_dedupe_prefers_direct_ats_and_records_both_sources(tmp_path: Path) -> None:
    db_path = tmp_path / "jobs.db"
    email_job = CollectedJob(
        source="email_linkedin",
        source_name="email:linkedin",
        company="Acme Corp Pvt Ltd",
        title="Sr. Backend Engineer",
        location="Bangalore, Karnataka, India",
        description="Short alert snippet.",
        apply_url="https://www.linkedin.com/jobs/view/987654321/?trk=eml",
    )
    gh_job = CollectedJob(
        source="greenhouse",
        source_name="greenhouse:acme",
        external_id="42",
        company="Acme Corp",
        company_slug="acme",
        title="Senior Backend Engineer",
        location="Bengaluru",
        description="Full detailed job description covering Python, FastAPI, PostgreSQL, and AWS.",
        apply_url="https://boards.greenhouse.io/acme/jobs/42",
    )

    with Database(db_path) as db:
        r1 = db.upsert_job(email_job)
        r2 = db.upsert_job(gh_job)
        assert r1.action == "inserted"
        assert r2.action == "merged"
        assert r1.job_id == r2.job_id

        stored = db.get_job(r1.job_id)
        assert stored is not None
        assert stored["source"] == "greenhouse"
        assert stored["apply_url"] == "https://boards.greenhouse.io/acme/jobs/42"
        assert "Full detailed job description" in stored["description"]
        assert stored["repost_count"] == 0
        assert len(stored["sources"]) == 2


def test_repost_detection_increments_on_new_id_same_role(tmp_path: Path) -> None:
    db_path = tmp_path / "jobs.db"
    t1 = datetime(2026, 10, 1, tzinfo=timezone.utc)
    t2 = datetime(2026, 10, 20, tzinfo=timezone.utc)

    first = CollectedJob(
        source="lever",
        source_name="lever:beta",
        external_id="uuid-1",
        company="Beta",
        company_slug="beta",
        title="Data Engineer",
        location="Remote",
        description="ETL pipelines.",
        apply_url="https://jobs.lever.co/beta/uuid-1",
    )
    repost = CollectedJob(
        source="lever",
        source_name="lever:beta",
        external_id="uuid-2",
        company="Beta",
        company_slug="beta",
        title="Data Engineer",
        location="Remote",
        description="ETL pipelines.",
        apply_url="https://jobs.lever.co/beta/uuid-2",
    )

    with Database(db_path) as db:
        r1 = db.upsert_job(first, now=t1)
        r2 = db.upsert_job(repost, now=t2)
        assert r2.action == "reposted"
        assert r1.job_id == r2.job_id
        stored = db.get_job(r1.job_id)
        assert stored is not None
        assert stored["repost_count"] == 1


def test_status_transitions_and_followup_schedule(tmp_path: Path) -> None:
    db_path = tmp_path / "jobs.db"
    now = datetime(2026, 11, 20, 10, 0, tzinfo=timezone.utc)
    job = CollectedJob(
        source="manual",
        source_name="manual:url",
        company="Delta",
        title="Software Engineer",
        apply_url="https://delta.example/jobs/1",
    )

    with Database(db_path) as db:
        res = db.upsert_job(job, now=now)
        db.update_job_status(res.job_id, "applied", note="Submitted via portal", remind_after_days=7, now=now)
        stored = db.get_job(res.job_id)
        assert stored is not None
        assert stored["status"] == "applied"
        assert stored["applied_at"] == now.isoformat()
        assert stored["followup_due_at"] == (now + timedelta(days=7)).isoformat()

        with pytest.raises(ValueError, match="Invalid status"):
            db.update_job_status(res.job_id, "ghosted")


def test_health_report_detects_failing_and_degraded_sources(tmp_path: Path) -> None:
    db_path = tmp_path / "jobs.db"
    base = datetime(2026, 11, 25, 8, 0, tzinfo=timezone.utc)

    with Database(db_path) as db:
        db.record_collector_run(
            run_id="r1",
            source_name="greenhouse:good",
            collector_type="greenhouse",
            status="ok",
            jobs_fetched=10,
            started_at=base,
        )
        db.record_collector_run(
            run_id="r1",
            source_name="lever:broken",
            collector_type="lever",
            status="error",
            error_message="HTTP 404",
            started_at=base,
        )
        db.record_collector_run(
            run_id="r2",
            source_name="lever:broken",
            collector_type="lever",
            status="error",
            error_message="HTTP 404",
            started_at=base + timedelta(hours=12),
        )

        report = {row["source_name"]: row for row in db.get_health_report(days=7, now=base + timedelta(days=1))}
        assert report["greenhouse:good"]["health"] == "healthy"
        assert report["lever:broken"]["health"] == "failing"
        assert report["lever:broken"]["consecutive_failures"] == 2


def test_linkedin_slug_indeed_canonicalization_and_any_location_merge(tmp_path: Path) -> None:
    assert (
        canonicalize_url(
            "https://in.linkedin.com/jobs/view/backend-engineer-at-stripe-4012345678/?trk=public_jobs"
        )
        == "https://www.linkedin.com/jobs/view/4012345678"
    )
    assert (
        canonicalize_url("https://in.indeed.com/rc/clk?jk=abc123&from=serp&utm_source=email")
        == "https://in.indeed.com/viewjob?jk=abc123"
    )

    db_path = tmp_path / "jobs.db"
    # Direct ATS inserted first without location, then email sighting adds location.
    ats_job = CollectedJob(
        source="ashby",
        source_name="ashby:linear",
        external_id="ash-99",
        company="Linear",
        company_slug="linear",
        title="Backend Engineer",
        location="",
        description="Full Ashby job description covering Python and SQL systems.",
        apply_url="https://jobs.ashbyhq.com/linear/ash-99",
    )
    email_job = CollectedJob(
        source="email_indeed",
        source_name="email:indeed",
        company="Linear Inc.",
        title="Backend Engineer",
        location="Bengaluru, India",
        description="Short alert",
        apply_url="https://in.indeed.com/viewjob?jk=abc123",
    )

    with Database(db_path) as db:
        r1 = db.upsert_job(ats_job)
        r2 = db.upsert_job(email_job)
        assert r1.job_id == r2.job_id
        assert r2.action == "merged"

        stored = db.get_job(r1.job_id)
        assert stored is not None
        assert stored["source"] == "ashby"
        assert stored["apply_url"] == "https://jobs.ashbyhq.com/linear/ash-99"
        assert stored["location"] == "Bengaluru, India"
        assert len(stored["sources"]) == 2


def test_health_report_degraded_and_recovery_lifecycle(tmp_path: Path) -> None:
    db_path = tmp_path / "jobs.db"
    base = datetime(2026, 11, 20, 8, 0, tzinfo=timezone.utc)

    with Database(db_path) as db:
        db.record_collector_run(
            run_id="r1",
            source_name="rss:feed",
            collector_type="rss",
            status="ok",
            jobs_fetched=5,
            started_at=base,
        )
        db.record_collector_run(
            run_id="r2",
            source_name="rss:feed",
            collector_type="rss",
            status="error",
            error_message="Timeout",
            started_at=base + timedelta(days=1),
        )
        degraded = db.get_health_report(days=7, now=base + timedelta(days=2))[0]
        assert degraded["health"] == "degraded"
        assert degraded["consecutive_failures"] == 1

        db.record_collector_run(
            run_id="r3",
            source_name="rss:feed",
            collector_type="rss",
            status="ok",
            jobs_fetched=6,
            started_at=base + timedelta(days=2),
        )
        recovered = db.get_health_report(days=7, now=base + timedelta(days=2))[0]
        assert recovered["health"] == "healthy"
        assert recovered["consecutive_failures"] == 0


def test_import_order_has_no_circular_dependency() -> None:
    proc_db_first = subprocess.run(
        [sys.executable, "-c", "import copilot.db, copilot.collectors"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_db_first.returncode == 0, proc_db_first.stderr

    proc_col_first = subprocess.run(
        [sys.executable, "-c", "import copilot.collectors, copilot.db"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_col_first.returncode == 0, proc_col_first.stderr


def test_concurrent_same_source_openings_stay_distinct_and_dont_repost(tmp_path: Path) -> None:
    db_path = tmp_path / "jobs.db"
    t1 = datetime(2026, 11, 25, 9, 0, tzinfo=timezone.utc)
    t2 = t1 + timedelta(days=1)

    req1 = CollectedJob(
        source="greenhouse",
        source_name="greenhouse:stripe",
        external_id="1001",
        company="Stripe",
        company_slug="stripe",
        title="Software Engineer",
        location="Bengaluru",
        apply_url="https://stripe.com/jobs/search?gh_jid=1001",
    )
    req2 = CollectedJob(
        source="greenhouse",
        source_name="greenhouse:stripe",
        external_id="1002",
        company="Stripe",
        company_slug="stripe",
        title="Software Engineer",
        location="Bengaluru",
        apply_url="https://stripe.com/jobs/search?gh_jid=1002",
    )

    with Database(db_path) as db:
        r1 = db.upsert_job(req1, now=t1)
        r2 = db.upsert_job(req2, now=t1)
        assert r1.action == "inserted"
        assert r2.action == "inserted"
        assert r1.job_id != r2.job_id

        u1 = db.upsert_job(req1, now=t2)
        u2 = db.upsert_job(req2, now=t2)
        assert u1.action == "updated"
        assert u2.action == "updated"
        assert db.get_job(r1.job_id)["repost_count"] == 0
        assert db.get_job(r2.job_id)["repost_count"] == 0


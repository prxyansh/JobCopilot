"""SQLite storage, cross-source deduplication, status tracking, and health reports."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
from typing import TYPE_CHECKING, Any

from copilot.collectors.normalize import (
    canonicalize_url,
    hash_description,
    infer_remote_type,
    make_company_title_key,
    make_job_fingerprint,
)

if TYPE_CHECKING:
    from copilot.collectors.models import CollectedJob

VALID_STATUSES = (
    "new",
    "prepared",
    "applied",
    "replied",
    "interview",
    "offer",
    "rejected",
)

# Higher rank wins when merging canonical apply URLs across sources.
_SOURCE_PRIORITY = {
    "greenhouse": 50,
    "lever": 50,
    "ashby": 50,
    "workable": 50,
    "smartrecruiters": 50,
    "recruitee": 50,
    "career_page": 40,
    "manual": 40,
    "rss": 30,
    "remotive": 25,
    "arbeitnow": 25,
    "remoteok": 25,
    "himalayas": 25,
    "jobicy": 25,
    "email_linkedin": 20,
    "email_naukri": 20,
    "email_indeed": 20,
    "email_generic": 10,
}

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    canonical_url TEXT UNIQUE,
    fingerprint TEXT NOT NULL,
    company_title_key TEXT NOT NULL,
    source TEXT NOT NULL,
    external_id TEXT,
    company TEXT NOT NULL,
    company_slug TEXT,
    title TEXT NOT NULL,
    location TEXT NOT NULL DEFAULT '',
    remote_type TEXT NOT NULL DEFAULT 'unknown',
    salary_min INTEGER,
    salary_max INTEGER,
    salary_currency TEXT,
    experience_min REAL,
    experience_max REAL,
    description TEXT NOT NULL DEFAULT '',
    description_hash TEXT NOT NULL,
    apply_url TEXT NOT NULL,
    posted_at TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    seen_count INTEGER NOT NULL DEFAULT 1,
    repost_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'new'
        CHECK (status IN ('new', 'prepared', 'applied', 'replied', 'interview', 'offer', 'rejected')),
    filter_passed INTEGER,
    filter_reasons_json TEXT,
    score REAL,
    score_breakdown_json TEXT,
    notes TEXT,
    referral_contact TEXT,
    applied_at TEXT,
    followup_due_at TEXT,
    followup_sent_at TEXT,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_jobs_fingerprint ON jobs(fingerprint);
CREATE INDEX IF NOT EXISTS idx_jobs_company_title_key ON jobs(company_title_key);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_jobs_score ON jobs(score DESC);

CREATE TABLE IF NOT EXISTS job_sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    source TEXT NOT NULL,
    source_name TEXT NOT NULL,
    source_url TEXT NOT NULL,
    external_id TEXT,
    raw_metadata_json TEXT,
    seen_at TEXT NOT NULL,
    UNIQUE(job_id, source, source_url)
);

CREATE TABLE IF NOT EXISTS status_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    old_status TEXT,
    new_status TEXT NOT NULL,
    changed_at TEXT NOT NULL,
    note TEXT
);

CREATE TABLE IF NOT EXISTS collector_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    source_name TEXT NOT NULL,
    collector_type TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('ok', 'error', 'skipped')),
    jobs_fetched INTEGER NOT NULL DEFAULT 0,
    jobs_new INTEGER NOT NULL DEFAULT 0,
    jobs_updated INTEGER NOT NULL DEFAULT 0,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    error_message TEXT,
    started_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_collector_runs_source ON collector_runs(source_name, started_at DESC);

CREATE TABLE IF NOT EXISTS artifacts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    resume_docx_path TEXT,
    resume_pdf_path TEXT,
    cover_note_path TEXT,
    verifier_passed INTEGER NOT NULL DEFAULT 0,
    verifier_report_json TEXT,
    created_at TEXT NOT NULL
);
"""


@dataclass(frozen=True)
class UpsertResult:
    job_id: int
    action: str  # "inserted" | "updated" | "merged" | "reposted"


def _utc_now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except ValueError:
        return None


class Database:
    """SQLite persistence layer for jobs, dedupe, status tracking, and health metrics."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON;")
        self.conn.execute("PRAGMA journal_mode = WAL;")

    def __enter__(self) -> Database:
        self.init_schema()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def close(self) -> None:
        self.conn.close()

    def init_schema(self) -> None:
        with self.conn:
            self.conn.executescript(_SCHEMA_SQL)
            art_cols = {
                str(r["name"])
                for r in self.conn.execute("PRAGMA table_info(artifacts)").fetchall()
            }
            if "resume_pdf_path" not in art_cols:
                self.conn.execute("ALTER TABLE artifacts ADD COLUMN resume_pdf_path TEXT")

    def _find_existing_job(
        self, canonical_url: str, fingerprint: str, company_title_key: str
    ) -> tuple[sqlite3.Row | None, str]:
        if canonical_url:
            row = self.conn.execute(
                "SELECT * FROM jobs WHERE canonical_url = ?", (canonical_url,)
            ).fetchone()
            if row is not None:
                return row, "url"

        row = self.conn.execute(
            "SELECT * FROM jobs WHERE fingerprint = ? ORDER BY id ASC LIMIT 1",
            (fingerprint,),
        ).fetchone()
        if row is not None:
            return row, "fingerprint"

        # If one side lacks a specific location, fall back to company+title matching.
        loc_bucket = fingerprint.rsplit("|", 1)[-1]
        candidates = self.conn.execute(
            "SELECT * FROM jobs WHERE company_title_key = ? ORDER BY id ASC",
            (company_title_key,),
        ).fetchall()
        for candidate in candidates:
            existing_bucket = str(candidate["fingerprint"]).rsplit("|", 1)[-1]
            if loc_bucket == "any" or existing_bucket == "any":
                return candidate, "company_title"

        return None, "none"

    def _record_source_sighting(
        self, job_id: int, job: CollectedJob, canonical_url: str, seen_at: str
    ) -> None:
        source_url = canonical_url or job.apply_url
        metadata_json = json.dumps(job.raw_metadata or {}, ensure_ascii=False, sort_keys=True)
        self.conn.execute(
            """
            INSERT INTO job_sources (job_id, source, source_name, source_url, external_id, raw_metadata_json, seen_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(job_id, source, source_url) DO UPDATE SET
                seen_at = excluded.seen_at,
                external_id = COALESCE(excluded.external_id, job_sources.external_id),
                raw_metadata_json = excluded.raw_metadata_json
            """,
            (
                job_id,
                job.source,
                job.source_name,
                source_url,
                job.external_id,
                metadata_json,
                seen_at,
            ),
        )

    def upsert_job(self, job: CollectedJob, now: datetime | None = None) -> UpsertResult:
        """Insert a job or merge/update an existing canonical match in SQLite."""
        current_dt = _utc_now(now)
        now_iso = _iso(current_dt)

        canonical_url = canonicalize_url(job.canonical_url or job.apply_url)
        apply_url = job.apply_url.strip() or canonical_url
        remote_type = (
            job.remote_type
            if job.remote_type != "unknown"
            else infer_remote_type(job.location)
        )
        fingerprint = make_job_fingerprint(job.company, job.title, job.location, remote_type)
        company_title_key = make_company_title_key(job.company, job.title)
        desc_hash = hash_description(job.description)

        with self.conn:
            existing, match_kind = self._find_existing_job(
                canonical_url, fingerprint, company_title_key
            )

            if existing is None:
                cur = self.conn.execute(
                    """
                    INSERT INTO jobs (
                        canonical_url, fingerprint, company_title_key, source, external_id,
                        company, company_slug, title, location, remote_type,
                        salary_min, salary_max, salary_currency,
                        experience_min, experience_max,
                        description, description_hash, apply_url, posted_at,
                        first_seen_at, last_seen_at, seen_count, repost_count,
                        status, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 0, 'new', ?)
                    """,
                    (
                        canonical_url or None,
                        fingerprint,
                        company_title_key,
                        job.source,
                        job.external_id,
                        job.company.strip(),
                        job.company_slug,
                        job.title.strip(),
                        job.location.strip(),
                        remote_type,
                        job.salary_min,
                        job.salary_max,
                        job.salary_currency,
                        job.experience_min,
                        job.experience_max,
                        job.description,
                        desc_hash,
                        apply_url,
                        job.posted_at,
                        now_iso,
                        now_iso,
                        now_iso,
                    ),
                )
                job_id = int(cur.lastrowid)
                self._record_source_sighting(job_id, job, canonical_url, now_iso)
                self.conn.execute(
                    """
                    INSERT INTO status_history (job_id, old_status, new_status, changed_at, note)
                    VALUES (?, NULL, 'new', ?, ?)
                    """,
                    (job_id, now_iso, f"Collected from {job.source_name}"),
                )
                return UpsertResult(job_id=job_id, action="inserted")

            job_id = int(existing["id"])
            action = "updated"
            repost_count = int(existing["repost_count"])

            existing_source = str(existing["source"])
            existing_ext_id = existing["external_id"]
            existing_url = str(existing["canonical_url"] or "")
            last_seen_dt = _parse_iso(existing["last_seen_at"])
            days_since_seen = (
                (current_dt - last_seen_dt).total_seconds() / 86400.0
                if last_seen_dt
                else 0.0
            )

            # Cross-source duplicates merge immediately; same-source matches with a new URL/ID
            # within 7 days are treated as separate concurrent team openings rather than reposts.
            if match_kind != "url":
                is_different_url = bool(
                    canonical_url and existing_url and canonical_url != existing_url
                )
                is_different_ext = bool(
                    job.external_id and existing_ext_id and job.external_id != existing_ext_id
                )
                if job.source == existing_source:
                    if days_since_seen < 7.0 and (is_different_url or is_different_ext):
                        existing = None
                    else:
                        repost_count += 1
                        action = "reposted"
                else:
                    if days_since_seen >= 14.0 and (is_different_url or is_different_ext):
                        repost_count += 1
                        action = "reposted"
                    else:
                        action = "merged"

            if existing is None:
                cur = self.conn.execute(
                    """
                    INSERT INTO jobs (
                        canonical_url, fingerprint, company_title_key, source, external_id,
                        company, company_slug, title, location, remote_type,
                        salary_min, salary_max, salary_currency,
                        experience_min, experience_max,
                        description, description_hash, apply_url, posted_at,
                        first_seen_at, last_seen_at, seen_count, repost_count,
                        status, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 0, 'new', ?)
                    """,
                    (
                        canonical_url or None,
                        fingerprint,
                        company_title_key,
                        job.source,
                        job.external_id,
                        job.company.strip(),
                        job.company_slug,
                        job.title.strip(),
                        job.location.strip(),
                        remote_type,
                        job.salary_min,
                        job.salary_max,
                        job.salary_currency,
                        job.experience_min,
                        job.experience_max,
                        job.description,
                        desc_hash,
                        apply_url,
                        job.posted_at,
                        now_iso,
                        now_iso,
                        now_iso,
                    ),
                )
                new_job_id = int(cur.lastrowid)
                self._record_source_sighting(new_job_id, job, canonical_url, now_iso)
                self.conn.execute(
                    """
                    INSERT INTO status_history (job_id, old_status, new_status, changed_at, note)
                    VALUES (?, NULL, 'new', ?, ?)
                    """,
                    (new_job_id, now_iso, f"Collected from {job.source_name}"),
                )
                return UpsertResult(job_id=new_job_id, action="inserted")

            # Prefer higher-priority source URLs (e.g. direct ATS over LinkedIn email alerts).
            existing_prio = _SOURCE_PRIORITY.get(existing_source, 0)
            new_prio = _SOURCE_PRIORITY.get(job.source, 0)
            chosen_source = existing_source
            chosen_canonical_url = existing["canonical_url"]
            chosen_apply_url = existing["apply_url"]
            chosen_external_id = existing_ext_id
            chosen_slug = existing["company_slug"] or job.company_slug

            if new_prio > existing_prio and canonical_url:
                # Only overwrite canonical_url if no other row already owns it.
                collision = self.conn.execute(
                    "SELECT id FROM jobs WHERE canonical_url = ? AND id != ?",
                    (canonical_url, job_id),
                ).fetchone()
                if collision is None:
                    chosen_canonical_url = canonical_url
                chosen_source = job.source
                chosen_apply_url = apply_url
                chosen_external_id = job.external_id or existing_ext_id
                chosen_slug = job.company_slug or existing["company_slug"]
            elif action == "reposted" and canonical_url:
                collision = self.conn.execute(
                    "SELECT id FROM jobs WHERE canonical_url = ? AND id != ?",
                    (canonical_url, job_id),
                ).fetchone()
                if collision is None:
                    chosen_canonical_url = canonical_url
                chosen_apply_url = apply_url
                chosen_external_id = job.external_id or existing_ext_id

            # Enrich missing or noticeably shorter fields.
            existing_desc = str(existing["description"] or "")
            if len(job.description) > max(len(existing_desc) * 1.25, len(existing_desc) + 40):
                chosen_desc = job.description
                chosen_desc_hash = desc_hash
            else:
                chosen_desc = existing_desc or job.description
                chosen_desc_hash = (
                    existing["description_hash"] if existing_desc else desc_hash
                )

            chosen_location = existing["location"] or job.location.strip()
            if len(job.location.strip()) > len(str(existing["location"] or "")):
                chosen_location = job.location.strip()
            chosen_remote = (
                existing["remote_type"]
                if existing["remote_type"] != "unknown"
                else remote_type
            )
            chosen_fingerprint = make_job_fingerprint(
                existing["company"], existing["title"], chosen_location, chosen_remote
            )

            self.conn.execute(
                """
                UPDATE jobs SET
                    canonical_url = ?,
                    fingerprint = ?,
                    source = ?,
                    external_id = ?,
                    company_slug = ?,
                    location = ?,
                    remote_type = ?,
                    salary_min = COALESCE(jobs.salary_min, ?),
                    salary_max = COALESCE(jobs.salary_max, ?),
                    salary_currency = COALESCE(jobs.salary_currency, ?),
                    experience_min = COALESCE(jobs.experience_min, ?),
                    experience_max = COALESCE(jobs.experience_max, ?),
                    description = ?,
                    description_hash = ?,
                    apply_url = ?,
                    posted_at = COALESCE(jobs.posted_at, ?),
                    last_seen_at = ?,
                    seen_count = jobs.seen_count + 1,
                    repost_count = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    chosen_canonical_url,
                    chosen_fingerprint,
                    chosen_source,
                    chosen_external_id,
                    chosen_slug,
                    chosen_location,
                    chosen_remote,
                    job.salary_min,
                    job.salary_max,
                    job.salary_currency,
                    job.experience_min,
                    job.experience_max,
                    chosen_desc,
                    chosen_desc_hash,
                    chosen_apply_url,
                    job.posted_at,
                    now_iso,
                    repost_count,
                    now_iso,
                    job_id,
                ),
            )
            self._record_source_sighting(job_id, job, canonical_url, now_iso)
            return UpsertResult(job_id=job_id, action=action)

    def record_collector_run(
        self,
        *,
        run_id: str,
        source_name: str,
        collector_type: str,
        status: str,
        jobs_fetched: int = 0,
        jobs_new: int = 0,
        jobs_updated: int = 0,
        duration_ms: int = 0,
        error_message: str | None = None,
        started_at: datetime | None = None,
    ) -> None:
        started_iso = _iso(_utc_now(started_at))
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO collector_runs (
                    run_id, source_name, collector_type, status,
                    jobs_fetched, jobs_new, jobs_updated, duration_ms,
                    error_message, started_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    source_name,
                    collector_type,
                    status,
                    jobs_fetched,
                    jobs_new,
                    jobs_updated,
                    duration_ms,
                    error_message,
                    started_iso,
                ),
            )

    def update_job_status(
        self,
        job_id: int,
        new_status: str,
        note: str | None = None,
        remind_after_days: int = 7,
        now: datetime | None = None,
    ) -> None:
        if new_status not in VALID_STATUSES:
            raise ValueError(
                f"Invalid status '{new_status}'. Expected one of: {', '.join(VALID_STATUSES)}."
            )
        current_dt = _utc_now(now)
        now_iso = _iso(current_dt)
        with self.conn:
            row = self.conn.execute(
                "SELECT status, applied_at, followup_due_at FROM jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"Job id {job_id} not found.")
            old_status = row["status"]
            applied_at = row["applied_at"]
            followup_due_at = row["followup_due_at"]
            if new_status == "applied":
                applied_at = applied_at or now_iso
                followup_due_at = followup_due_at or _iso(
                    current_dt + timedelta(days=remind_after_days)
                )

            self.conn.execute(
                """
                UPDATE jobs
                SET status = ?, applied_at = ?, followup_due_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_status, applied_at, followup_due_at, now_iso, job_id),
            )
            self.conn.execute(
                """
                INSERT INTO status_history (job_id, old_status, new_status, changed_at, note)
                VALUES (?, ?, ?, ?, ?)
                """,
                (job_id, old_status, new_status, now_iso, note),
            )

    def get_job(self, job_id: int) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            return None
        data = dict(row)
        sources = self.conn.execute(
            "SELECT source, source_name, source_url, seen_at FROM job_sources WHERE job_id = ? ORDER BY id",
            (job_id,),
        ).fetchall()
        data["sources"] = [dict(s) for s in sources]
        return data

    def list_jobs(
        self, status: str | None = None, limit: int = 50, source: str | None = None
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            if status not in VALID_STATUSES:
                raise ValueError(f"Invalid status '{status}'.")
            clauses.append("status = ?")
            params.append(status)
        if source:
            clauses.append("source = ?")
            params.append(source)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        rows = self.conn.execute(
            f"""
            SELECT id, title, company, location, remote_type, source, status,
                   filter_passed, filter_reasons_json, score, score_breakdown_json,
                   seen_count, repost_count, apply_url, posted_at, first_seen_at, last_seen_at
            FROM jobs
            {where_sql}
            ORDER BY COALESCE(score, -1) DESC, last_seen_at DESC, id DESC
            LIMIT ?
            """,
            params,
        ).fetchall()
        return [dict(r) for r in rows]

    def get_jobs_for_scoring(self, rescore: bool = False) -> list[dict[str, Any]]:
        """Fetch jobs needing filtering and scoring (or all jobs when rescore=True)."""
        where_sql = "" if rescore else "WHERE score IS NULL OR filter_passed IS NULL"
        rows = self.conn.execute(
            f"""
            SELECT j.*,
                   (SELECT js.raw_metadata_json FROM job_sources js WHERE js.job_id = j.id ORDER BY js.id ASC LIMIT 1)
                   AS raw_metadata_json
            FROM jobs j
            {where_sql}
            ORDER BY j.id ASC
            """
        ).fetchall()
        return [dict(r) for r in rows]

    def save_job_evaluation(
        self,
        *,
        job_id: int,
        filter_passed: bool,
        filter_reasons: list[str],
        score: float,
        score_breakdown: dict[str, Any],
        experience_min: float | None = None,
        experience_max: float | None = None,
        salary_min: int | None = None,
        salary_max: int | None = None,
        salary_currency: str | None = None,
        now: datetime | None = None,
    ) -> None:
        now_iso = _iso(_utc_now(now))
        with self.conn:
            self.conn.execute(
                """
                UPDATE jobs SET
                    filter_passed = ?,
                    filter_reasons_json = ?,
                    score = ?,
                    score_breakdown_json = ?,
                    experience_min = COALESCE(jobs.experience_min, ?),
                    experience_max = COALESCE(jobs.experience_max, ?),
                    salary_min = COALESCE(jobs.salary_min, ?),
                    salary_max = COALESCE(jobs.salary_max, ?),
                    salary_currency = COALESCE(jobs.salary_currency, ?),
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    1 if filter_passed else 0,
                    json.dumps(filter_reasons, ensure_ascii=False),
                    float(score),
                    json.dumps(score_breakdown, ensure_ascii=False),
                    experience_min,
                    experience_max,
                    salary_min,
                    salary_max,
                    salary_currency,
                    now_iso,
                    job_id,
                ),
            )

    def get_top_ranked_jobs(
        self, limit: int = 15, *, include_filtered: bool = False
    ) -> list[dict[str, Any]]:
        """Return highest-scoring active jobs suitable for the daily digest."""
        clauses = ["status IN ('new', 'prepared')", "score IS NOT NULL"]
        if not include_filtered:
            clauses.append("filter_passed = 1")
        where_sql = " AND ".join(clauses)
        rows = self.conn.execute(
            f"""
            SELECT id, title, company, location, remote_type, source, status,
                   description, salary_min, salary_max, salary_currency,
                   experience_min, experience_max,
                   filter_passed, filter_reasons_json, score, score_breakdown_json,
                   apply_url, posted_at, first_seen_at
            FROM jobs
            WHERE {where_sql}
            ORDER BY score DESC, last_seen_at DESC, id ASC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    def record_artifact(
        self,
        *,
        job_id: int,
        resume_docx_path: str,
        cover_note_path: str,
        verifier_passed: bool,
        verifier_report: dict[str, Any],
        resume_pdf_path: str | None = None,
        now: datetime | None = None,
    ) -> int:
        """Persist generated resume/cover artifact paths and verifier report."""
        now_iso = _iso(_utc_now(now))
        with self.conn:
            cur = self.conn.execute(
                """
                INSERT INTO artifacts (
                    job_id, resume_docx_path, resume_pdf_path, cover_note_path,
                    verifier_passed, verifier_report_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    resume_docx_path,
                    resume_pdf_path,
                    cover_note_path,
                    1 if verifier_passed else 0,
                    json.dumps(verifier_report, ensure_ascii=False),
                    now_iso,
                ),
            )
            return int(cur.lastrowid)

    def get_latest_artifact(self, job_id: int) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM artifacts WHERE job_id = ? ORDER BY id DESC LIMIT 1",
            (job_id,),
        ).fetchone()
        return dict(row) if row is not None else None

    def get_health_report(self, days: int = 7, now: datetime | None = None) -> list[dict[str, Any]]:
        """Summarize per-source collector health, consecutive errors, and recent output."""
        cutoff_iso = _iso(_utc_now(now) - timedelta(days=days))
        rows = self.conn.execute(
            """
            SELECT source_name, collector_type, status, jobs_fetched, jobs_new,
                   duration_ms, error_message, started_at
            FROM collector_runs
            WHERE started_at >= ?
            ORDER BY source_name ASC, started_at DESC, id DESC
            """,
            (cutoff_iso,),
        ).fetchall()

        grouped: dict[str, list[sqlite3.Row]] = {}
        for row in rows:
            grouped.setdefault(row["source_name"], []).append(row)

        report: list[dict[str, Any]] = []
        for source_name, runs in grouped.items():
            latest = runs[0]
            consecutive_failures = 0
            for r in runs:
                if r["status"] == "error":
                    consecutive_failures += 1
                else:
                    break
            ok_runs = [r for r in runs if r["status"] == "ok"]
            err_runs = [r for r in runs if r["status"] == "error"]
            last_ok = ok_runs[0]["started_at"] if ok_runs else None
            last_err = err_runs[0]["error_message"] if err_runs else None

            if latest["status"] == "error":
                health = "failing" if consecutive_failures >= 2 or not ok_runs else "degraded"
            elif latest["status"] == "skipped":
                health = "skipped"
            else:
                health = "healthy"

            report.append(
                {
                    "source_name": source_name,
                    "collector_type": latest["collector_type"],
                    "health": health,
                    "latest_status": latest["status"],
                    "total_runs": len(runs),
                    "error_count": len(err_runs),
                    "consecutive_failures": consecutive_failures,
                    "last_fetched": latest["jobs_fetched"],
                    "last_ok_at": last_ok,
                    "last_error": last_err,
                    "latest_run_at": latest["started_at"],
                }
            )
        return report

    def get_outcome_jobs(self) -> list[dict[str, Any]]:
        """Return jobs with logged application/outcome statuses for learning analytics."""
        rows = self.conn.execute(
            """
            SELECT id, title, company, source, status, score, score_breakdown_json,
                   applied_at, updated_at
            FROM jobs
            WHERE status IN ('applied', 'replied', 'interview', 'offer', 'rejected')
            ORDER BY updated_at DESC, id DESC
            """
        ).fetchall()
        return [dict(r) for r in rows]

    def get_due_followups(self, now: datetime | None = None) -> list[dict[str, Any]]:
        """Return applied jobs whose follow-up reminder date has passed and not yet sent."""
        now_iso = _iso(_utc_now(now))
        rows = self.conn.execute(
            """
            SELECT id, title, company, description, apply_url, applied_at,
                   followup_due_at, referral_contact, notes
            FROM jobs
            WHERE status = 'applied'
              AND followup_sent_at IS NULL
              AND followup_due_at IS NOT NULL
              AND followup_due_at <= ?
            ORDER BY followup_due_at ASC, id ASC
            """,
            (now_iso,),
        ).fetchall()
        return [dict(r) for r in rows]

    def mark_followup_sent(self, job_id: int, now: datetime | None = None) -> None:
        now_iso = _iso(_utc_now(now))
        with self.conn:
            cur = self.conn.execute(
                "UPDATE jobs SET followup_sent_at = ?, updated_at = ? WHERE id = ?",
                (now_iso, now_iso, job_id),
            )
            if cur.rowcount == 0:
                raise ValueError(f"Job id {job_id} not found.")

    def set_referral_contact(self, job_id: int, contact: str) -> None:
        now_iso = _iso(_utc_now())
        with self.conn:
            cur = self.conn.execute(
                "UPDATE jobs SET referral_contact = ?, updated_at = ? WHERE id = ?",
                (contact.strip(), now_iso, job_id),
            )
            if cur.rowcount == 0:
                raise ValueError(f"Job id {job_id} not found.")

    def update_job_notes(self, job_id: int, notes: str) -> None:
        now_iso = _iso(_utc_now())
        with self.conn:
            cur = self.conn.execute(
                "UPDATE jobs SET notes = ?, updated_at = ? WHERE id = ?",
                (notes.strip(), now_iso, job_id),
            )
            if cur.rowcount == 0:
                raise ValueError(f"Job id {job_id} not found.")

    def list_dashboard_jobs(
        self, *, include_filtered: bool = False, limit: int = 200
    ) -> list[dict[str, Any]]:
        """Fetch enriched job rows with latest tailored artifact paths for the local dashboard."""
        where_sql = "" if include_filtered else "WHERE COALESCE(j.filter_passed, 1) = 1"
        rows = self.conn.execute(
            f"""
            SELECT j.id, j.title, j.company, j.location, j.remote_type, j.source, j.status,
                   j.salary_min, j.salary_max, j.salary_currency,
                   j.filter_passed, j.filter_reasons_json, j.score, j.score_breakdown_json,
                   j.apply_url, j.posted_at, j.applied_at, j.followup_due_at, j.followup_sent_at,
                   j.referral_contact, j.notes, j.seen_count, j.repost_count,
                   a.resume_docx_path, a.resume_pdf_path, a.cover_note_path, a.verifier_passed
            FROM jobs j
            LEFT JOIN artifacts a ON a.id = (
                SELECT a2.id FROM artifacts a2 WHERE a2.job_id = j.id ORDER BY a2.id DESC LIMIT 1
            )
            {where_sql}
            ORDER BY
                CASE j.status
                    WHEN 'interview' THEN 0
                    WHEN 'replied' THEN 1
                    WHEN 'prepared' THEN 2
                    WHEN 'applied' THEN 3
                    WHEN 'new' THEN 4
                    ELSE 5
                END,
                COALESCE(j.score, -1) DESC,
                j.id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_status_counts(self) -> dict[str, int]:
        rows = self.conn.execute(
            "SELECT status, COUNT(*) AS cnt FROM jobs GROUP BY status"
        ).fetchall()
        counts = {s: 0 for s in VALID_STATUSES}
        for row in rows:
            counts[str(row["status"])] = int(row["cnt"])
        return counts

    def find_job_by_url(self, url: str) -> dict[str, Any] | None:
        """Look up a stored job by canonicalized posting or /apply URL, including latest artifact paths."""
        canon = canonicalize_url(url)
        if not canon:
            return None
        candidates = [canon]
        for suffix in ("/apply", "/application"):
            if canon.lower().endswith(suffix):
                candidates.append(canon[: -len(suffix)])
        for cand in candidates:
            row = self.conn.execute(
                """
                SELECT j.*, a.resume_docx_path, a.resume_pdf_path, a.cover_note_path
                FROM jobs j
                LEFT JOIN artifacts a ON a.id = (
                    SELECT a2.id FROM artifacts a2 WHERE a2.job_id = j.id ORDER BY a2.id DESC LIMIT 1
                )
                WHERE j.canonical_url = ? OR j.apply_url = ?
                ORDER BY j.id DESC LIMIT 1
                """,
                (cand, cand),
            ).fetchone()
            if row is not None:
                return dict(row)
        return None

    def get_jobs_needing_enrichment(
        self, *, limit: int = 30, min_desc_len: int = 250
    ) -> list[dict[str, Any]]:
        """Return jobs stored with short snippets or `needs_jd_enrichment` metadata."""
        rows = self.conn.execute(
            """
            SELECT j.*
            FROM jobs j
            WHERE LENGTH(COALESCE(j.description, '')) < ?
              AND (
                j.source LIKE 'email_%'
                OR EXISTS (
                    SELECT 1 FROM job_sources js
                    WHERE js.job_id = j.id
                      AND js.raw_metadata_json LIKE '%"needs_jd_enrichment": true%'
                )
              )
            ORDER BY j.last_seen_at DESC, j.id DESC
            LIMIT ?
            """,
            (min_desc_len, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def update_enriched_description(
        self,
        job_id: int,
        *,
        description: str,
        location: str | None = None,
        remote_type: str | None = None,
        now: datetime | None = None,
    ) -> None:
        """Replace a short alert snippet with full JD text and mark the job ready for re-scoring."""
        now_iso = _iso(_utc_now(now))
        desc_clean = description.strip()
        desc_hash = hash_description(desc_clean)
        with self.conn:
            row = self.conn.execute(
                "SELECT location, remote_type FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()
            if row is None:
                raise ValueError(f"Job id {job_id} not found.")
            new_loc = str(row["location"] or "")
            if location and len(location.strip()) > len(new_loc):
                new_loc = location.strip()
            new_remote = str(row["remote_type"] or "unknown")
            if new_remote == "unknown" and remote_type:
                new_remote = remote_type
            self.conn.execute(
                """
                UPDATE jobs SET
                    description = ?,
                    description_hash = ?,
                    location = ?,
                    remote_type = ?,
                    score = NULL,
                    filter_passed = NULL,
                    updated_at = ?
                WHERE id = ?
                """,
                (desc_clean, desc_hash, new_loc, new_remote, now_iso, job_id),
            )

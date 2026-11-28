"""Local HTTP dashboard server backed by SQLite, answer_bank.yaml, and analytics."""

from __future__ import annotations

from dataclasses import asdict
from functools import partial
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
from pathlib import Path
import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

from copilot.autofill.answer_bank import load_answer_bank, match_question, save_answer_entry
from copilot.autofill.engine import _choose_select_option, detect_portal_type
from copilot.collectors import CollectorError, HttpClient, collect_manual_url
from copilot.config import AppConfig
from copilot.dashboard.ui import DASHBOARD_HTML
from copilot.db import Database
from copilot.followup import collect_due_followups
from copilot.learn import analyze_outcomes
from copilot.resume import MasterResume, load_master_resume
from copilot.scoring import score_single_job_in_db
from copilot.tailor.tailor import _call_ai_provider

logger = logging.getLogger("copilot.dashboard")


def _parse_json_field(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except ValueError:
        return default


def build_overview_payload(
    cfg: AppConfig, db: Database, *, include_filtered: bool = False
) -> dict[str, Any]:
    """Assemble full JSON payload for the dashboard UI and static HTML export."""
    raw_jobs = db.list_dashboard_jobs(include_filtered=include_filtered, limit=250)
    jobs: list[dict[str, Any]] = []
    for row in raw_jobs:
        bd = _parse_json_field(row.get("score_breakdown_json"), {})
        filt_reasons = _parse_json_field(row.get("filter_reasons_json"), [])
        jobs.append(
            {
                **row,
                "matched_skills": bd.get("matched_skills") or [],
                "missing_skills": bd.get("missing_skills") or [],
                "score_reason": bd.get("reason") or "",
                "filter_reasons": filt_reasons,
            }
        )

    master = (
        load_master_resume(cfg.paths.master_resume_path)
        if cfg.paths.master_resume_path.exists()
        else MasterResume()
    )
    bank = load_answer_bank(cfg.paths.answer_bank_path)
    followups = [asdict(f) for f in collect_due_followups(db, master, bank)]
    learning = asdict(analyze_outcomes(db, cfg))
    health = db.get_health_report(days=7)

    return {
        "jobs": jobs,
        "status_counts": db.get_status_counts(),
        "followups": followups,
        "learning": learning,
        "health": health,
        "answer_bank": {
            "standard_answers": bank.standard_answers,
            "custom_templates": bank.custom_templates,
        },
    }


def _read_text_if_exists(path_str: str | None, max_chars: int = 16000) -> str:
    if not path_str:
        return ""
    p = Path(path_str)
    if not p.is_file():
        return ""
    return p.read_text(encoding="utf-8", errors="replace")[:max_chars].strip()


def build_extension_profile_payload(
    cfg: AppConfig, db: Database, *, url: str = ""
) -> dict[str, Any]:
    """Assemble grounded profile, answer bank, and matched stored job/artifacts for Chrome extension."""
    master = (
        load_master_resume(cfg.paths.master_resume_path)
        if cfg.paths.master_resume_path.exists()
        else MasterResume()
    )
    bank = load_answer_bank(cfg.paths.answer_bank_path)
    basics = master.basics
    full_name = str(basics.get("name") or cfg.profile.name or "").strip()
    parts = [p for p in full_name.split() if p]
    first_name = parts[0] if parts else ""
    last_name = " ".join(parts[1:]) if len(parts) > 1 else ""
    links = basics.get("links") if isinstance(basics.get("links"), dict) else {}
    top_edu = master.education[0] if master.education else None

    matched_job_payload: dict[str, Any] | None = None
    if url.strip():
        job = db.find_job_by_url(url.strip())
        if job is not None:
            matched_job_payload = {
                "id": int(job["id"]),
                "title": job["title"],
                "company": job["company"],
                "location": job["location"],
                "status": job["status"],
                "score": job["score"],
                "apply_url": job["apply_url"],
                "resume_docx_path": job.get("resume_docx_path") or "",
                "resume_pdf_path": job.get("resume_pdf_path") or "",
                "has_resume_pdf": bool(job.get("resume_pdf_path") and Path(job["resume_pdf_path"]).is_file()),
                "has_resume_docx": bool(job.get("resume_docx_path") and Path(job["resume_docx_path"]).is_file()),
                "cover_note": _read_text_if_exists(job.get("cover_note_path")),
            }

    return {
        "profile": {
            "name": full_name,
            "first_name": first_name,
            "last_name": last_name,
            "email": str(basics.get("email") or cfg.profile.email or "").strip(),
            "phone": str(basics.get("phone") or cfg.profile.phone or "").strip(),
            "location": str(basics.get("location") or "").strip(),
            "linkedin": str(links.get("linkedin") or cfg.profile.linkedin_url or "").strip(),
            "github": str(links.get("github") or cfg.profile.github_url or "").strip(),
            "experience_years": cfg.profile.experience_years,
            "institution": top_edu.institution if top_edu else "",
            "degree": top_edu.degree if top_edu else "",
            "graduation_year": top_edu.graduation_year if top_edu else "",
        },
        "answer_bank": {
            "standard_answers": bank.standard_answers,
            "custom_templates": bank.custom_templates,
        },
        "matched_job": matched_job_payload,
    }


def match_extension_fields_payload(
    cfg: AppConfig, db: Database, body: dict[str, Any]
) -> dict[str, Any]:
    """Match scraped browser form fields against grounded master_resume, answer_bank, and cover note."""
    url = str(body.get("url") or "").strip()
    page_html = str(body.get("page_html") or "")
    portal_type = detect_portal_type(url, page_html)
    stored_job = db.find_job_by_url(url) if url else None

    job_row: dict[str, Any] = {
        "id": int(stored_job["id"]) if stored_job else 0,
        "title": str(body.get("title") or (stored_job["title"] if stored_job else "") or "").strip(),
        "company": str(body.get("company") or (stored_job["company"] if stored_job else "") or "").strip(),
        "location": str(body.get("location") or (stored_job["location"] if stored_job else "") or "").strip(),
        "description": str(body.get("description") or (stored_job["description"] if stored_job else "") or "").strip(),
        "apply_url": url or (stored_job["apply_url"] if stored_job else ""),
    }
    cover_note = _read_text_if_exists(stored_job.get("cover_note_path")) if stored_job else ""

    master = (
        load_master_resume(cfg.paths.master_resume_path)
        if cfg.paths.master_resume_path.exists()
        else MasterResume()
    )
    bank = load_answer_bank(cfg.paths.answer_bank_path)

    use_ai = bool(body.get("use_ai", False)) and cfg.ai.provider != "none"
    ai_calls = 0

    def _limited_ai(prompt: str) -> str | None:
        nonlocal ai_calls
        if not use_ai or ai_calls >= 2:
            return None
        ai_calls += 1
        return _call_ai_provider(prompt, cfg)

    raw_fields = body.get("fields")
    fields_list = raw_fields if isinstance(raw_fields, list) else []
    results: list[dict[str, Any]] = []

    for f in fields_list:
        if not isinstance(f, dict):
            continue
        selector = str(f.get("selector") or "")
        tag = str(f.get("tag") or "input").lower()
        ftype = str(f.get("type") or "text").lower()
        label = str(
            f.get("label")
            or f.get("labelText")
            or f.get("ariaLabel")
            or f.get("placeholder")
            or f.get("dataAutomationId")
            or f.get("name")
            or f.get("id")
            or selector
        ).strip()
        hint_key = " ".join(
            str(f.get(k) or "")
            for k in ("label", "labelText", "ariaLabel", "placeholder", "dataAutomationId", "name", "id")
        ).lower()

        if ftype == "file":
            if "cover" in hint_key:
                results.append(
                    {
                        "selector": selector,
                        "label": label,
                        "action": "skip",
                        "answer": "",
                        "confident": False,
                        "source": "cover_letter_file",
                        "reason": "Optional cover letter file upload",
                    }
                )
                continue
            accept = str(f.get("accept") or "").lower()
            wants_docx = (
                ".doc" in accept or "wordprocessingml" in accept or "msword" in accept
            ) and ".pdf" not in accept
            has_pdf = bool(
                stored_job
                and stored_job.get("resume_pdf_path")
                and Path(stored_job["resume_pdf_path"]).is_file()
            )
            has_docx = bool(
                stored_job
                and stored_job.get("resume_docx_path")
                and Path(stored_job["resume_docx_path"]).is_file()
            )
            fmt = "docx" if (wants_docx and has_docx) or (not has_pdf and has_docx) else "pdf"
            results.append(
                {
                    "selector": selector,
                    "label": label,
                    "action": "upload_resume",
                    "recommended_format": fmt,
                    "answer": "",
                    "confident": bool(stored_job and (has_pdf or has_docx)),
                    "source": f"tailored_{fmt}" if stored_job else "no_artifact",
                    "reason": "" if stored_job else "Run `copilot tailor <id>` or capture & tailor job first",
                }
            )
            continue

        if tag == "textarea" and cover_note and any(
            k in hint_key for k in ("cover letter", "cover note", "additional information", "anything else")
        ):
            results.append(
                {
                    "selector": selector,
                    "label": label,
                    "action": "fill",
                    "answer": cover_note,
                    "confident": True,
                    "source": "cover_note",
                    "reason": "",
                }
            )
            continue

        if ftype in {"checkbox", "radio"}:
            results.append(
                {
                    "selector": selector,
                    "label": label,
                    "action": "flag",
                    "answer": "",
                    "confident": False,
                    "source": "manual_control",
                    "reason": "Checkbox/radio requires manual review",
                }
            )
            continue

        query = " ".join(
            str(f.get(k) or "")
            for k in ("label", "labelText", "dataAutomationId", "name", "placeholder")
            if f.get(k)
        )
        draft = match_question(
            query or label,
            job_row=job_row,
            master=master,
            cfg=cfg,
            bank=bank,
            ai_fn=_limited_ai if tag == "textarea" else None,
        )

        selected_option: str | None = None
        if tag == "select" and draft.answer:
            opts = f.get("options")
            norm_opts = [
                {"value": str(o.get("value") or ""), "text": str(o.get("text") or "")}
                for o in (opts if isinstance(opts, list) else [])
                if isinstance(o, dict)
            ]
            selected_option = _choose_select_option(draft.answer, norm_opts)
            if selected_option is None:
                results.append(
                    {
                        "selector": selector,
                        "label": label,
                        "action": "flag",
                        "answer": "",
                        "confident": False,
                        "source": draft.source,
                        "reason": draft.reason or "Dropdown option needs manual selection",
                    }
                )
                continue

        results.append(
            {
                "selector": selector,
                "label": label,
                "action": "fill" if draft.answer else "flag",
                "answer": draft.answer,
                "selected_option": selected_option,
                "confident": draft.confident,
                "source": draft.source,
                "reason": draft.reason,
            }
        )

    return {
        "portal_type": portal_type,
        "matched_job_id": int(stored_job["id"]) if stored_job else None,
        "results": results,
    }


def capture_job_payload(cfg: AppConfig, db: Database, body: dict[str, Any]) -> dict[str, Any]:
    """Save or enrich a job captured from the user's active browser tab and immediately score it."""
    url = str(body.get("url") or "").strip()
    title = str(body.get("title") or "").strip()
    company = str(body.get("company") or "").strip()
    location = str(body.get("location") or "").strip()
    description = str(body.get("description") or "").strip()
    if not url or not title or not description:
        raise ValueError("url, title, and description are required.")

    client = HttpClient(
        timeout_seconds=cfg.collectors.http_timeout_seconds,
        max_retries=cfg.collectors.max_retries,
        backoff_seconds=cfg.collectors.retry_backoff_seconds,
        user_agent=cfg.collectors.user_agent,
    )
    collected = collect_manual_url(
        url,
        client,
        title=title,
        company=company or None,
        location=location or None,
        description=description,
    )
    upsert = db.upsert_job(collected)
    stored = db.get_job(upsert.job_id)
    if stored and len(description) > len(str(stored.get("description") or "")):
        db.update_enriched_description(
            upsert.job_id,
            description=description,
            location=location or None,
            remote_type=collected.remote_type if collected.remote_type != "unknown" else None,
        )
    scored = score_single_job_in_db(cfg, db, upsert.job_id)
    return {
        "ok": True,
        "job_id": upsert.job_id,
        "action": upsert.action,
        "title": collected.title,
        "company": collected.company,
        "score": scored["score"],
        "filter_passed": scored["filter_passed"],
        "filter_reasons": scored["filter_reasons"],
    }


class _DashboardHandler(BaseHTTPRequestHandler):
    def __init__(self, *args: Any, cfg: AppConfig, **kwargs: Any) -> None:
        self.cfg = cfg
        super().__init__(*args, **kwargs)

    def log_message(self, format: str, *args: Any) -> None:
        logger.debug("Dashboard HTTP: " + format, *args)

    def _send_cors_headers(self) -> None:
        origin = (self.headers.get("Origin") or "").strip()
        if origin.startswith(("chrome-extension://", "moz-extension://", "http://127.0.0.1", "http://localhost")):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")

    def do_OPTIONS(self) -> None:
        self.send_response(HTTPStatus.NO_CONTENT)
        self._send_cors_headers()
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _send_json(self, code: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self._send_cors_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("JSON body must be an object.")
        return data

    def do_GET(self) -> None:
        parsed = urlsplit(self.path)
        if parsed.path == "/":
            html_bytes = DASHBOARD_HTML.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html_bytes)))
            self.end_headers()
            self.wfile.write(html_bytes)
            return

        if parsed.path == "/api/overview":
            qs = parse_qs(parsed.query)
            include_filtered = qs.get("include_filtered", ["0"])[0] == "1"
            with Database(self.cfg.paths.db_path) as db:
                payload = build_overview_payload(
                    self.cfg, db, include_filtered=include_filtered
                )
            self._send_json(HTTPStatus.OK, payload)
            return

        if parsed.path == "/api/extension/profile":
            qs = parse_qs(parsed.query)
            tab_url = qs.get("url", [""])[0]
            with Database(self.cfg.paths.db_path) as db:
                payload = build_extension_profile_payload(self.cfg, db, url=tab_url)
            self._send_json(HTTPStatus.OK, payload)
            return

        m_resume = re.match(r"^/api/jobs/(\d+)/resume$", parsed.path)
        if m_resume:
            job_id = int(m_resume.group(1))
            qs = parse_qs(parsed.query)
            fmt = qs.get("format", ["pdf"])[0].lower()
            with Database(self.cfg.paths.db_path) as db:
                art = db.get_latest_artifact(job_id)
            if not art:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "No artifact for job"})
                return
            col = "resume_pdf_path" if fmt == "pdf" else "resume_docx_path"
            fallback_col = "resume_docx_path" if fmt == "pdf" else "resume_pdf_path"
            chosen_str = art.get(col) or art.get(fallback_col)
            if not chosen_str:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "No resume file recorded"})
                return
            resolved = Path(chosen_str).resolve()
            allowed_root = self.cfg.paths.output_dir.resolve()
            if not resolved.is_relative_to(allowed_root) or not resolved.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Resume file not accessible"})
                return
            data = resolved.read_bytes()
            ctype = (
                "application/pdf"
                if resolved.suffix.lower() == ".pdf"
                else "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            )
            self.send_response(HTTPStatus.OK)
            self._send_cors_headers()
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Disposition", f'inline; filename="{resolved.name}"')
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

    def do_POST(self) -> None:
        parsed = urlsplit(self.path)
        try:
            body = self._read_json_body()
        except Exception as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Invalid JSON: {exc}"})
            return

        if parsed.path == "/api/extension/match-answers":
            with Database(self.cfg.paths.db_path) as db:
                payload = match_extension_fields_payload(self.cfg, db, body)
            self._send_json(HTTPStatus.OK, payload)
            return

        if parsed.path == "/api/jobs/capture":
            try:
                with Database(self.cfg.paths.db_path) as db:
                    payload = capture_job_payload(self.cfg, db, body)
            except (ValueError, CollectorError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, payload)
            return

        m_status = re.match(r"^/api/jobs/(\d+)/status$", parsed.path)
        if m_status:
            job_id = int(m_status.group(1))
            new_status = str(body.get("status") or "")
            note = body.get("note")
            try:
                with Database(self.cfg.paths.db_path) as db:
                    db.update_job_status(
                        job_id,
                        new_status,
                        note=str(note) if note else None,
                        remind_after_days=self.cfg.followup.remind_after_days,
                    )
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, {"ok": True, "job_id": job_id, "status": new_status})
            return

        m_ref = re.match(r"^/api/jobs/(\d+)/referral$", parsed.path)
        if m_ref:
            job_id = int(m_ref.group(1))
            contact = str(body.get("contact") or "")
            try:
                with Database(self.cfg.paths.db_path) as db:
                    db.set_referral_contact(job_id, contact)
            except ValueError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, {"ok": True, "job_id": job_id})
            return

        m_fu = re.match(r"^/api/jobs/(\d+)/followup-sent$", parsed.path)
        if m_fu:
            job_id = int(m_fu.group(1))
            try:
                with Database(self.cfg.paths.db_path) as db:
                    db.mark_followup_sent(job_id)
            except ValueError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, {"ok": True, "job_id": job_id})
            return

        if parsed.path == "/api/answer-bank":
            section = str(body.get("section") or "standard_answers")
            key = str(body.get("key") or "").strip()
            value = str(body.get("value") or "").strip()
            if not key or not value:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "key and value required"})
                return
            try:
                save_answer_entry(self.cfg.paths.answer_bank_path, section, key, value)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, {"ok": True})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})


def create_dashboard_server(
    cfg: AppConfig, host: str = "127.0.0.1", port: int = 8765
) -> ThreadingHTTPServer:
    """Create a local-only HTTP server for the Job Copilot dashboard."""
    handler = partial(_DashboardHandler, cfg=cfg)
    return ThreadingHTTPServer((host, port), handler)


def export_static_dashboard_html(
    cfg: AppConfig, db: Database, output_path: str | Path | None = None
) -> Path:
    """Export a standalone read-only HTML snapshot of the current dashboard state."""
    target = Path(output_path) if output_path else (cfg.paths.output_dir / "dashboard.html")
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = build_overview_payload(cfg, db, include_filtered=True)
    # Escape </script> safely inside embedded JSON payload.
    safe_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    injection = f"<script>window.__COPILOT_STATIC_DATA__ = {safe_json};</script>\n</head>"
    html_out = DASHBOARD_HTML.replace("</head>", injection, 1)
    target.write_text(html_out, encoding="utf-8")
    return target

"""Tests for answer bank, outcome learning, 7-day follow-ups, referrals, and local dashboard."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import threading
from urllib.request import Request, urlopen

from copilot.autofill import load_answer_bank, match_question, save_answer_entry
from copilot.collectors.models import CollectedJob
from copilot.config import load_config
from copilot.dashboard import create_dashboard_server, export_static_dashboard_html
from copilot.db import Database
from copilot.followup import build_referral_prompts, collect_due_followups
from copilot.learn import analyze_outcomes, apply_suggested_weights
from copilot.resume import load_master_resume


def _seed_workspace(tmp_path: Path) -> Path:
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        """
profile:
  name: "Priyansh Kumar Paswan"
  email: "priyanshupaswan@gmail.com"
  experience_years: 1.0
  skills: ["Python", "TypeScript", "Docker"]
paths:
  db_path: data/jobs.db
  log_path: data/copilot.log
  master_resume_path: master_resume.yaml
  answer_bank_path: answer_bank.yaml
  output_dir: outputs
scoring:
  weights:
    title_match: 0.25
    skills_overlap: 0.30
    text_similarity: 0.20
    seniority_fit: 0.15
    salary_fit: 0.10
""",
        encoding="utf-8",
    )
    (tmp_path / "master_resume.yaml").write_text(
        """
basics:
  name: "Priyansh Kumar Paswan"
  email: "priyanshupaswan@gmail.com"
skills:
  languages: ["Python", "TypeScript"]
  tools: ["Docker"]
experience:
  - company: "Carversal Pvt. Ltd."
    title: "Intern"
    bullets: ["Built listing APIs."]
education:
  - institution: "NIT Trichy"
    degree: "Master of Computer Applications (M.C.A)"
    graduation_year: "2027"
""",
        encoding="utf-8",
    )
    (tmp_path / "answer_bank.yaml").write_text(
        """
standard_answers:
  notice_period: "30 days"
voice_samples:
  - "Hi team, I'm shipping Python and TypeScript systems. Thanks,"
""",
        encoding="utf-8",
    )
    return cfg_file


def test_answer_bank_and_ai_grounding_rejection(tmp_path: Path) -> None:
    cfg_file = _seed_workspace(tmp_path)
    cfg = load_config(cfg_file)
    master = load_master_resume(cfg.paths.master_resume_path)

    save_answer_entry(cfg.paths.answer_bank_path, "standard_answers", "expected_salary", "35k/month")
    bank = load_answer_bank(cfg.paths.answer_bank_path)
    assert bank.standard_answers["expected_salary"] == "35k/month"

    # Grounded AI draft is allowed but flagged for review; fabricated AI draft is rejected.
    job = {"company": "StartCo", "title": "Backend Engineer", "description": "Python and Docker."}
    good_ai = match_question(
        "Describe your relevant work",
        job_row=job,
        master=master,
        cfg=cfg,
        bank=bank,
        ai_fn=lambda p: "I built listing APIs during my internship at Carversal Pvt. Ltd. using Python.",
    )
    assert good_ai.confident is False
    assert "Carversal" in good_ai.answer

    hallucinated_ai = match_question(
        "Describe your relevant work",
        job_row=job,
        master=master,
        cfg=cfg,
        bank=bank,
        ai_fn=lambda p: "I deployed Kubernetes clusters at Google for 5 years.",
    )
    assert hallucinated_ai.confident is False
    assert hallucinated_ai.answer == ""


def test_outcome_learning_and_weight_suggestions(tmp_path: Path) -> None:
    cfg_file = _seed_workspace(tmp_path)
    cfg = load_config(cfg_file)

    with Database(cfg.paths.db_path) as db:
        for idx in range(6):
            is_pos = idx < 3
            res = db.upsert_job(
                CollectedJob(
                    source="greenhouse" if is_pos else "rss",
                    source_name="greenhouse:co" if is_pos else "rss:board",
                    company=f"Co{idx}",
                    title="Backend Engineer" if is_pos else "Frontend Developer",
                    apply_url=f"https://example.com/jobs/{idx}",
                )
            )
            db.save_job_evaluation(
                job_id=res.job_id,
                filter_passed=True,
                filter_reasons=[],
                score=85.0 if is_pos else 45.0,
                score_breakdown={
                    "sub_scores": {
                        "title_match": 80.0 if is_pos else 40.0,
                        "skills_overlap": 95.0 if is_pos else 20.0,
                        "text_similarity": 70.0 if is_pos else 50.0,
                        "seniority_fit": 80.0,
                        "salary_fit": 60.0,
                    }
                },
            )
            db.update_job_status(res.job_id, "interview" if is_pos else "rejected")

        report = analyze_outcomes(db, cfg)
        assert report.total_outcomes == 6
        assert report.positive_outcomes == 3
        assert report.overall_reply_rate == 0.5
        assert report.weight_suggestion is not None
        assert report.weight_suggestion.enough_data is True
        suggested = report.weight_suggestion.suggested_weights
        assert abs(sum(suggested.values()) - 1.0) < 1e-3
        assert suggested["skills_overlap"] > report.weight_suggestion.current_weights["skills_overlap"]

        apply_suggested_weights(cfg.config_path, suggested)
        reloaded = load_config(cfg.config_path)
        assert abs(reloaded.scoring.weights.skills_overlap - suggested["skills_overlap"]) < 1e-3


def test_followups_referrals_and_local_dashboard_server(tmp_path: Path) -> None:
    cfg_file = _seed_workspace(tmp_path)
    cfg = load_config(cfg_file)
    master = load_master_resume(cfg.paths.master_resume_path)
    bank = load_answer_bank(cfg.paths.answer_bank_path)

    applied_time = datetime(2026, 11, 10, 9, 0, tzinfo=timezone.utc)
    now_time = applied_time + timedelta(days=8)

    with Database(cfg.paths.db_path) as db:
        r1 = db.upsert_job(
            CollectedJob(
                source="greenhouse",
                source_name="greenhouse:acme",
                company="Acme",
                title="Software Engineer",
                location="Bengaluru",
                description="Python and Docker backend systems.",
                apply_url="https://boards.greenhouse.io/acme/jobs/1",
            ),
            now=applied_time,
        )
        db.save_job_evaluation(
            job_id=r1.job_id,
            filter_passed=True,
            filter_reasons=[],
            score=78.5,
            score_breakdown={"matched_skills": ["Python", "Docker"], "missing_skills": [], "reason": "strong fit"},
            now=applied_time,
        )
        db.update_job_status(r1.job_id, "applied", remind_after_days=7, now=applied_time)

        r2 = db.upsert_job(
            CollectedJob(
                source="ashby",
                source_name="ashby:beta",
                company="BetaLabs",
                title="Full Stack Engineer",
                location="Remote",
                description="TypeScript and Python.",
                apply_url="https://jobs.ashbyhq.com/beta/2",
            ),
            now=now_time,
        )
        db.save_job_evaluation(
            job_id=r2.job_id,
            filter_passed=True,
            filter_reasons=[],
            score=82.0,
            score_breakdown={"matched_skills": ["TypeScript", "Python"], "missing_skills": [], "reason": "top fit"},
            now=now_time,
        )

        due = collect_due_followups(db, master, bank, now=now_time)
        assert len(due) == 1
        assert due[0].company == "Acme"
        assert "Python" in due[0].draft_message

        prompts = build_referral_prompts(db, cfg, limit=5)
        assert any("Who do I know at BetaLabs?" in p.prompt_text for p in prompts)

        snap = export_static_dashboard_html(cfg, db)
        assert snap.exists()
        assert "window.__COPILOT_STATIC_DATA__" in snap.read_text(encoding="utf-8")

        # Seed tailored PDF/DOCX artifact for job #1 so extension resume download endpoint can serve it
        art_dir = cfg.paths.output_dir / "tailored" / "1_acme_software-engineer"
        art_dir.mkdir(parents=True, exist_ok=True)
        pdf_file = art_dir / "resume.pdf"
        pdf_file.write_bytes(b"%PDF-1.4\n%test\n")
        docx_file = art_dir / "resume.docx"
        docx_file.write_bytes(b"PK-test")
        cover_file = art_dir / "cover_note.txt"
        cover_file.write_text("Hi Acme team, excited to apply!", encoding="utf-8")
        db.record_artifact(
            job_id=1,
            resume_docx_path=str(docx_file),
            resume_pdf_path=str(pdf_file),
            cover_note_path=str(cover_file),
            verifier_passed=True,
            verifier_report={"ok": True},
        )

    # Test live HTTP dashboard endpoints
    server = create_dashboard_server(cfg, host="127.0.0.1", port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        html = urlopen(f"{base}/").read().decode("utf-8")
        assert "Job Copilot Dashboard" in html

        overview = json.loads(urlopen(f"{base}/api/overview").read().decode("utf-8"))
        assert len(overview["jobs"]) == 2
        assert len(overview["followups"]) == 1

        req_ref = Request(
            f"{base}/api/jobs/2/referral",
            data=json.dumps({"contact": "Alumni Rahul"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        assert json.loads(urlopen(req_ref).read().decode("utf-8"))["ok"] is True

        req_fu = Request(
            f"{base}/api/jobs/1/followup-sent",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        assert json.loads(urlopen(req_fu).read().decode("utf-8"))["ok"] is True

        req_st = Request(
            f"{base}/api/jobs/2/status",
            data=json.dumps({"status": "applied"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        assert json.loads(urlopen(req_st).read().decode("utf-8"))["status"] == "applied"

        # Extension CORS preflight & profile lookup (including /apply URL stripping)
        req_opt = Request(
            f"{base}/api/extension/profile",
            headers={"Origin": "chrome-extension://mockextid"},
            method="OPTIONS",
        )
        with urlopen(req_opt) as resp_opt:
            assert resp_opt.status == 204
            assert resp_opt.headers.get("Access-Control-Allow-Origin") == "chrome-extension://mockextid"

        ext_prof = json.loads(
            urlopen(
                f"{base}/api/extension/profile?url=https://boards.greenhouse.io/acme/jobs/1/apply"
            )
            .read()
            .decode("utf-8")
        )
        assert ext_prof["profile"]["first_name"] == "Priyansh"
        assert ext_prof["matched_job"]["id"] == 1
        assert ext_prof["matched_job"]["has_resume_pdf"] is True
        assert "Hi Acme team" in ext_prof["matched_job"]["cover_note"]

        # Resume download endpoint serves stored PDF safely
        pdf_bytes = urlopen(f"{base}/api/jobs/1/resume?format=pdf").read()
        assert pdf_bytes.startswith(b"%PDF-")

        # Extension batch field matching (save work_authorization_india -> cover note + select + file upload + unknown)
        req_ab = Request(
            f"{base}/api/answer-bank",
            data=json.dumps({"section": "standard_answers", "key": "work_authorization_india", "value": "Yes"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        assert json.loads(urlopen(req_ab).read().decode("utf-8"))["ok"] is True

        req_match = Request(
            f"{base}/api/extension/match-answers",
            data=json.dumps(
                {
                    "url": "https://boards.greenhouse.io/acme/jobs/1/apply",
                    "fields": [
                        {"selector": "[data-copilot-ext-idx='0']", "tag": "input", "type": "text", "labelText": "First Name"},
                        {
                            "selector": "[data-copilot-ext-idx='1']",
                            "tag": "select",
                            "type": "select",
                            "labelText": "Are you legally authorized to work in India?",
                            "options": [{"value": "y", "text": "Yes"}, {"value": "n", "text": "No"}],
                        },
                        {"selector": "[data-copilot-ext-idx='2']", "tag": "input", "type": "file", "accept": ".pdf,.docx", "labelText": "Resume"},
                        {"selector": "[data-copilot-ext-idx='3']", "tag": "input", "type": "text", "labelText": "Favorite ice cream flavor"},
                    ],
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        matched_res = json.loads(urlopen(req_match).read().decode("utf-8"))
        assert matched_res["matched_job_id"] == 1
        by_lbl = {r["label"]: r for r in matched_res["results"]}
        assert by_lbl["First Name"]["answer"] == "Priyansh"
        assert by_lbl["Are you legally authorized to work in India?"]["selected_option"] == "y"
        assert by_lbl["Resume"]["action"] == "upload_resume"
        assert by_lbl["Resume"]["recommended_format"] == "pdf"
        assert by_lbl["Favorite ice cream flavor"]["action"] == "flag"

        # Active-tab full JD capture (works even for LinkedIn URLs without scraping from Python)
        req_cap = Request(
            f"{base}/api/jobs/capture",
            data=json.dumps(
                {
                    "url": "https://www.linkedin.com/jobs/view/987654321",
                    "title": "Software Engineer",
                    "company": "CaptureCorp",
                    "location": "Remote",
                    "description": "Build Python and Docker backend services cleanly. Fresh graduates (0-1 years) welcome.",
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        cap_res = json.loads(urlopen(req_cap).read().decode("utf-8"))
        assert cap_res["ok"] is True
        assert cap_res["action"] == "inserted"
        assert cap_res["score"] > 0

        with Database(cfg.paths.db_path) as db:
            j2 = db.get_job(2)
            assert j2 is not None
            assert j2["referral_contact"] == "Alumni Rahul"
            assert j2["status"] == "applied"
            assert db.get_due_followups(now=now_time) == []
            captured_row = db.get_job(cap_res["job_id"])
            assert captured_row is not None
            assert "Docker backend services" in captured_row["description"]
    finally:
        server.shutdown()
        server.server_close()

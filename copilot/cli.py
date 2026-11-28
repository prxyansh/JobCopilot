"""Command-line interface for Job Copilot."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import Sequence
import webbrowser

from copilot.autofill import (
    autofill_application,
    load_answer_bank,
    save_answer_entry,
)
from copilot.collectors import (
    CollectorError,
    HttpClient,
    collect_manual_url,
    enrich_incomplete_jobs,
    format_health_report,
    run_collection,
)
from copilot.config import ConfigError, init_workspace_files, load_config
from copilot.dashboard import create_dashboard_server, export_static_dashboard_html
from copilot.db import Database, VALID_STATUSES
from copilot.followup import build_referral_prompts, collect_due_followups
from copilot.learn import analyze_outcomes, apply_suggested_weights, format_learning_report
from copilot.logging_utils import setup_logging
from copilot.render import (
    build_tailored_output_dir,
    format_digest_text,
    render_resume_docx,
    render_resume_pdf,
    write_daily_digest,
)
from copilot.resume import load_master_resume
from copilot.scoring import run_scoring
from copilot.tailor import FabricationError, tailor_application_package


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="copilot",
        description="Local-first, zero-cost personal job search automation system.",
    )
    parser.add_argument(
        "--config",
        default="config.yaml",
        help="Path to config.yaml (default: config.yaml)",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Enable verbose debug logging.",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    init_cmd = sub.add_parser("init", help="Create config.yaml, master_resume.yaml, answer_bank.yaml from examples.")
    init_cmd.add_argument("--force", action="store_true", help="Overwrite existing config files.")

    sub.add_parser("collect", help="Collect jobs from all configured ATS APIs, RSS feeds, and IMAP alerts.")

    add_cmd = sub.add_parser("add-url", help="Manually add a single job URL to SQLite.")
    add_cmd.add_argument("url", help="Job posting URL.")
    add_cmd.add_argument("--title", help="Optional title override.")
    add_cmd.add_argument("--company", help="Optional company override.")
    add_cmd.add_argument("--location", help="Optional location override.")
    add_cmd.add_argument(
        "--description-file",
        type=Path,
        help="Optional path to a plain-text job description file.",
    )

    list_cmd = sub.add_parser("list", help="List stored jobs from SQLite.")
    list_cmd.add_argument("--status", choices=VALID_STATUSES, help="Filter by status.")
    list_cmd.add_argument("--limit", type=int, default=20, help="Max rows to print.")

    status_cmd = sub.add_parser("status", help="Update the tracking status of a job.")
    status_cmd.add_argument("job_id", type=int, help="Numeric job ID.")
    status_cmd.add_argument("new_status", choices=VALID_STATUSES, help="New status.")
    status_cmd.add_argument("--note", help="Optional note.")

    health_cmd = sub.add_parser("health", help="Show collector reliability and error report.")
    health_cmd.add_argument("--days", type=int, default=7, help="Lookback window in days.")

    score_cmd = sub.add_parser("score", help="Filter and score stored jobs (0-100 explainable).")
    score_cmd.add_argument("--rescore", action="store_true", help="Re-evaluate all jobs instead of only new/unscored ones.")

    digest_cmd = sub.add_parser("digest", help="Generate and print the Top-N daily digest.")
    digest_cmd.add_argument("--top", type=int, default=None, help="Number of top jobs to include (default from config).")

    run_cmd = sub.add_parser("run", help="Run daily pipeline: collect -> filter & score -> top-N digest.")
    run_cmd.add_argument("--rescore", action="store_true", help="Re-evaluate all jobs during scoring.")

    tailor_cmd = sub.add_parser(
        "tailor",
        help="Generate tailored single-column .docx + .pdf resume and voice-matched cover note (verified).",
    )
    tailor_cmd.add_argument("job_id", nargs="?", type=int, help="Specific job ID to tailor.")
    tailor_cmd.add_argument("--top", type=int, default=0, help="Tailor top N eligible new jobs.")

    enrich_cmd = sub.add_parser(
        "enrich",
        help="Fetch full JDs for short email-alert jobs pointing to public ATS/career URLs.",
    )
    enrich_cmd.add_argument("--limit", type=int, default=30, help="Max public alert URLs to fetch.")
    enrich_cmd.add_argument("--no-rescore", action="store_true", help="Skip re-scoring newly enriched jobs.")

    auto_cmd = sub.add_parser(
        "autofill",
        help="Open visible Playwright browser, fill application form + upload tailored resume, stop before Submit.",
    )
    auto_cmd.add_argument("job_id", type=int, help="Job ID to autofill.")
    auto_cmd.add_argument("--headless", action="store_true", help="Run headless (mainly for testing).")
    auto_cmd.add_argument("--max-steps", type=int, default=5, help="Max wizard steps to traverse (stops before Submit).")

    dash_cmd = sub.add_parser("dashboard", help="Launch local interactive HTML dashboard or export snapshot.")
    dash_cmd.add_argument("--port", type=int, default=8765, help="Local port (default: 8765).")
    dash_cmd.add_argument("--no-browser", action="store_true", help="Do not open browser automatically.")
    dash_cmd.add_argument("--export", action="store_true", help="Export static outputs/dashboard.html instead of serving.")

    learn_cmd = sub.add_parser("learn", help="Analyze reply rates across roles/scores/companies and suggest weight updates.")
    learn_cmd.add_argument("--apply", action="store_true", help="Apply suggested scoring weights to config.yaml.")

    fu_cmd = sub.add_parser("followup", help="Show due 7-day follow-ups and draft messages, or mark one sent.")
    fu_cmd.add_argument("--mark-sent", type=int, default=0, help="Mark follow-up sent for job ID.")

    ref_cmd = sub.add_parser("referral", help="Save or list 'who do I know at this company' referral contacts.")
    ref_cmd.add_argument("job_id", nargs="?", type=int, help="Job ID to attach referral contact to.")
    ref_cmd.add_argument("contact", nargs="?", help="Contact name/note.")

    ans_cmd = sub.add_parser("answer", help="View or update entries in answer_bank.yaml.")
    ans_cmd.add_argument("--set", nargs=2, metavar=("KEY", "VALUE"), help="Save standard_answers[KEY] = VALUE.")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "init":
        try:
            created = init_workspace_files(".", force=args.force)
        except ConfigError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        if created:
            for path in created:
                print(f"Created {path}")
        else:
            print("All config files already exist (use --force to overwrite).")
        return 0

    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 1

    setup_logging(cfg.paths.log_path, verbose=args.verbose)

    with Database(cfg.paths.db_path) as db:
        if args.command == "collect":
            summary = run_collection(cfg, db)
            print(
                f"Run {summary.run_id}: fetched={summary.total_fetched}, "
                f"new={summary.total_new}, updated={summary.total_updated}, "
                f"merged={summary.total_merged}, reposted={summary.total_reposted}, "
                f"errors={len(summary.errors)}"
            )
            print()
            print(format_health_report(db.get_health_report(days=7)))
            return 0 if not summary.errors else 2

        if args.command == "add-url":
            description = None
            if args.description_file:
                if not args.description_file.exists():
                    print(f"Error: description file not found: {args.description_file}", file=sys.stderr)
                    return 1
                description = args.description_file.read_text(encoding="utf-8")

            client = HttpClient(
                timeout_seconds=cfg.collectors.http_timeout_seconds,
                max_retries=cfg.collectors.max_retries,
                backoff_seconds=cfg.collectors.retry_backoff_seconds,
                user_agent=cfg.collectors.user_agent,
            )
            try:
                job = collect_manual_url(
                    args.url,
                    client,
                    title=args.title,
                    company=args.company,
                    location=args.location,
                    description=description,
                )
            except CollectorError as exc:
                print(f"Failed adding URL: {exc}", file=sys.stderr)
                return 1

            result = db.upsert_job(job)
            print(f"{result.action.upper()} job #{result.job_id}: {job.title} at {job.company}")
            return 0

        if args.command == "list":
            rows = db.list_jobs(status=args.status, limit=args.limit)
            if not rows:
                print("No jobs found.")
                return 0
            for row in rows:
                loc = row["location"] or row["remote_type"]
                score_str = f"{row['score']:.1f}" if row["score"] is not None else "--"
                filt_tag = ""
                if row["filter_passed"] == 0:
                    filt_tag = " [FILTERED]"
                print(
                    f"#{row['id']:<4} [{score_str:>5}] [{row['status']:<9}]{filt_tag} {row['title']} @ {row['company']} "
                    f"({loc}) [{row['source']}] seen={row['seen_count']} reposts={row['repost_count']}"
                )
            return 0

        if args.command == "status":
            try:
                db.update_job_status(
                    args.job_id,
                    args.new_status,
                    note=args.note,
                    remind_after_days=cfg.followup.remind_after_days,
                )
            except ValueError as exc:
                print(f"Error: {exc}", file=sys.stderr)
                return 1
            print(f"Updated job #{args.job_id} -> {args.new_status}")
            return 0

        if args.command == "health":
            print(format_health_report(db.get_health_report(days=args.days)))
            return 0

        if args.command == "score":
            sc_summary = run_scoring(cfg, db, rescore=args.rescore)
            print(
                f"Scored {sc_summary.evaluated} jobs ({sc_summary.similarity_method}): "
                f"passed={sc_summary.passed}, filtered_out={sc_summary.filtered_out}, "
                f"ghost_suspected={sc_summary.ghost_flagged}"
            )
            for job in sc_summary.top_jobs[:10]:
                print(f"  #{job['id']:<4} [{job['score']:.1f}] {job['title']} @ {job['company']}")
            return 0

        if args.command == "digest":
            top_n = args.top or cfg.followup.digest_top_n
            top_jobs = db.get_top_ranked_jobs(limit=top_n)
            health_rows = db.get_health_report(days=7)
            digest_path = write_daily_digest(cfg.paths.output_dir, top_jobs, health_rows)
            print(format_digest_text(top_jobs, health_rows))
            print(f"Saved digest to {digest_path}")
            return 0

        if args.command == "run":
            col_summary = run_collection(cfg, db)
            sc_summary = run_scoring(cfg, db, rescore=args.rescore)
            health_rows = db.get_health_report(days=7)
            stats = {
                "evaluated": sc_summary.evaluated,
                "passed": sc_summary.passed,
                "filtered_out": sc_summary.filtered_out,
                "ghost_flagged": sc_summary.ghost_flagged,
            }
            digest_path = write_daily_digest(
                cfg.paths.output_dir, sc_summary.top_jobs, health_rows, stats=stats
            )
            print(
                f"Collect {col_summary.run_id}: fetched={col_summary.total_fetched}, "
                f"new={col_summary.total_new}, errors={len(col_summary.errors)}"
            )
            print(
                f"Scoring ({sc_summary.similarity_method}): evaluated={sc_summary.evaluated}, "
                f"passed={sc_summary.passed}, filtered_out={sc_summary.filtered_out}, "
                f"ghost_suspected={sc_summary.ghost_flagged}"
            )
            print()
            print(format_digest_text(sc_summary.top_jobs, health_rows, stats=stats))
            print(f"Saved digest to {digest_path}")

            if cfg.paths.master_resume_path.exists():
                master = load_master_resume(cfg.paths.master_resume_path)
                bank = load_answer_bank(cfg.paths.answer_bank_path)
                due = collect_due_followups(db, master, bank)
                if due:
                    print(f"\n=== 7-DAY FOLLOW-UPS DUE ({len(due)}) ===")
                    for item in due:
                        print(f"  - #{item.job_id} {item.title} @ {item.company} (due {item.followup_due_at[:10]})")
            ref_prompts = build_referral_prompts(db, cfg, limit=5)
            if ref_prompts:
                print("\n=== REFERRAL CHECK ===")
                for rp in ref_prompts:
                    print(f"  - {rp.prompt_text}")

            return 0 if not col_summary.errors else 2

        if args.command == "tailor":
            try:
                master = load_master_resume(cfg.paths.master_resume_path)
            except ConfigError as exc:
                print(f"Error: {exc}", file=sys.stderr)
                return 1

            target_jobs: list[dict] = []
            if args.job_id is not None:
                job = db.get_job(args.job_id)
                if job is None:
                    print(f"Error: Job id {args.job_id} not found.", file=sys.stderr)
                    return 1
                target_jobs.append(job)
            elif args.top > 0:
                target_jobs.extend(db.get_top_ranked_jobs(limit=args.top))
            else:
                print("Provide a job_id or --top N.", file=sys.stderr)
                return 1

            if not target_jobs:
                print("No eligible scored jobs found to tailor.")
                return 0

            for job in target_jobs:
                try:
                    pkg = tailor_application_package(job, master, cfg)
                except FabricationError as exc:
                    print(f"REJECTED job #{job['id']}: {exc}", file=sys.stderr)
                    return 1

                out_dir = build_tailored_output_dir(
                    cfg.paths.output_dir, int(job["id"]), job["company"], job["title"]
                )
                docx_path = render_resume_docx(pkg.resume, out_dir / "resume.docx")
                pdf_path: Path | None = out_dir / "resume.pdf"
                try:
                    render_resume_pdf(pkg.resume, pdf_path)
                except Exception as exc:
                    print(f"Warning: could not render resume.pdf ({exc}); keeping .docx.", file=sys.stderr)
                    pdf_path = None
                cover_path = out_dir / "cover_note.txt"
                cover_path.write_text(pkg.cover_note + "\n", encoding="utf-8")

                report = {
                    "resume": pkg.resume_verification.to_dict(),
                    "cover_note": pkg.cover_verification.to_dict(),
                    "used_ai": pkg.used_ai,
                }
                db.record_artifact(
                    job_id=int(job["id"]),
                    resume_docx_path=str(docx_path),
                    resume_pdf_path=str(pdf_path) if pdf_path else None,
                    cover_note_path=str(cover_path),
                    verifier_passed=True,
                    verifier_report=report,
                )
                if job["status"] == "new":
                    db.update_job_status(int(job["id"]), "prepared", note="Tailored verified package")
                pdf_msg = f" + {pdf_path.name}" if pdf_path else ""
                print(
                    f"TAILORED job #{job['id']} ({job['title']} @ {job['company']}) -> "
                    f"{docx_path}{pdf_msg} [verifier=PASS]"
                )
            return 0

        if args.command == "enrich":
            client = HttpClient(
                timeout_seconds=cfg.collectors.http_timeout_seconds,
                max_retries=cfg.collectors.max_retries,
                backoff_seconds=cfg.collectors.retry_backoff_seconds,
                user_agent=cfg.collectors.user_agent,
            )
            summary = enrich_incomplete_jobs(db, client, limit=args.limit)
            print(
                f"Enrichment: candidates={summary.candidates}, enriched={summary.enriched}, "
                f"skipped_login_walled={summary.skipped_login_walled}, failed={summary.failed}"
            )
            if summary.enriched > 0 and not args.no_rescore:
                sc = run_scoring(cfg, db)
                print(f"Re-scored {sc.evaluated} enriched jobs ({sc.passed} passed filters).")
            return 0

        if args.command == "autofill":
            job = db.get_job(args.job_id)
            if job is None:
                print(f"Error: Job id {args.job_id} not found.", file=sys.stderr)
                return 1
            try:
                master = load_master_resume(cfg.paths.master_resume_path)
            except ConfigError as exc:
                print(f"Error: {exc}", file=sys.stderr)
                return 1

            art = db.get_latest_artifact(args.job_id)
            pdf_path: Path | None = None
            if art and art.get("resume_docx_path") and Path(art["resume_docx_path"]).exists():
                docx_path = Path(art["resume_docx_path"])
                if art.get("resume_pdf_path") and Path(art["resume_pdf_path"]).exists():
                    pdf_path = Path(art["resume_pdf_path"])
                cover_note = (
                    Path(art["cover_note_path"]).read_text(encoding="utf-8")
                    if art.get("cover_note_path") and Path(art["cover_note_path"]).exists()
                    else ""
                )
            else:
                try:
                    pkg = tailor_application_package(job, master, cfg)
                except FabricationError as exc:
                    print(f"Verification failed before autofill: {exc}", file=sys.stderr)
                    return 1
                out_dir = build_tailored_output_dir(
                    cfg.paths.output_dir, int(job["id"]), job["company"], job["title"]
                )
                docx_path = render_resume_docx(pkg.resume, out_dir / "resume.docx")
                pdf_path = out_dir / "resume.pdf"
                try:
                    render_resume_pdf(pkg.resume, pdf_path)
                except Exception:
                    pdf_path = None
                cover_path = out_dir / "cover_note.txt"
                cover_path.write_text(pkg.cover_note + "\n", encoding="utf-8")
                cover_note = pkg.cover_note
                db.record_artifact(
                    job_id=int(job["id"]),
                    resume_docx_path=str(docx_path),
                    resume_pdf_path=str(pdf_path) if pdf_path else None,
                    cover_note_path=str(cover_path),
                    verifier_passed=True,
                    verifier_report={
                        "resume": pkg.resume_verification.to_dict(),
                        "cover_note": pkg.cover_verification.to_dict(),
                    },
                )
                if job["status"] == "new":
                    db.update_job_status(int(job["id"]), "prepared", note="Prepared for autofill")

            report = autofill_application(
                job_row=job,
                resume_docx_path=docx_path,
                resume_pdf_path=pdf_path,
                cover_note=cover_note,
                master=master,
                cfg=cfg,
                headless=args.headless,
                wait_for_user=not args.headless,
                max_steps=args.max_steps,
            )
            print(report.message)
            for fl in report.flagged_fields:
                print(f"  [REVIEW] {fl.field_label}: {fl.reason}")
            return 0

        if args.command == "dashboard":
            if args.export:
                out = export_static_dashboard_html(cfg, db)
                print(f"Exported dashboard snapshot to {out}")
                return 0
            server = create_dashboard_server(cfg, host="127.0.0.1", port=args.port)
            url = f"http://127.0.0.1:{server.server_port}/"
            print(f"Serving Job Copilot Dashboard at {url} (Ctrl+C to stop)")
            if not args.no_browser:
                webbrowser.open(url)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                print("\nStopped dashboard.")
            finally:
                server.server_close()
            return 0

        if args.command == "learn":
            report = analyze_outcomes(db, cfg)
            print(format_learning_report(report))
            if args.apply:
                ws = report.weight_suggestion
                if ws and ws.enough_data:
                    apply_suggested_weights(cfg.config_path, ws.suggested_weights)
                    print(f"\nApplied suggested weights to {cfg.config_path}.")
                else:
                    print("\nNot enough outcome data to apply weight changes yet.")
            return 0

        if args.command == "followup":
            if args.mark_sent:
                try:
                    db.mark_followup_sent(args.mark_sent)
                except ValueError as exc:
                    print(f"Error: {exc}", file=sys.stderr)
                    return 1
                print(f"Marked follow-up sent for job #{args.mark_sent}")
                return 0
            master = load_master_resume(cfg.paths.master_resume_path)
            bank = load_answer_bank(cfg.paths.answer_bank_path)
            due = collect_due_followups(db, master, bank)
            if not due:
                print("No 7-day follow-ups due.")
                return 0
            for item in due:
                print(f"=== Job #{item.job_id}: {item.title} @ {item.company} (due {item.followup_due_at[:10]}) ===")
                print(item.draft_message)
                print()
            return 0

        if args.command == "referral":
            if args.job_id is not None and args.contact:
                try:
                    db.set_referral_contact(args.job_id, args.contact)
                except ValueError as exc:
                    print(f"Error: {exc}", file=sys.stderr)
                    return 1
                print(f"Saved referral contact for job #{args.job_id}: {args.contact}")
                return 0
            for rp in build_referral_prompts(db, cfg, limit=15):
                print(f"- {rp.prompt_text}")
            return 0

        if args.command == "answer":
            if args.set:
                key, val = args.set
                save_answer_entry(cfg.paths.answer_bank_path, "standard_answers", key, val)
                print(f"Saved standard_answers['{key}'] in {cfg.paths.answer_bank_path}")
                return 0
            bank = load_answer_bank(cfg.paths.answer_bank_path)
            for k, v in bank.standard_answers.items():
                print(f"{k}: {v}")
            return 0

    return 0

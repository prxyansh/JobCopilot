"""Answer bank persistence and grounded question-answering for application forms."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Any, Callable

import yaml

from copilot.config import AppConfig
from copilot.resume import MasterResume
from copilot.scoring.extractors import extract_skills_from_text
from copilot.tailor.verifier import verify_no_fabrication


@dataclass
class AnswerBank:
    standard_answers: dict[str, str] = field(default_factory=dict)
    custom_templates: dict[str, str] = field(default_factory=dict)
    voice_samples: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class AnswerDraft:
    answer: str
    confident: bool
    source: str
    reason: str = ""


def load_answer_bank(path: str | Path) -> AnswerBank:
    """Load `answer_bank.yaml` safely (returns empty AnswerBank if missing)."""
    p = Path(path)
    if not p.exists():
        return AnswerBank()
    try:
        raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError:
        return AnswerBank()
    if not isinstance(raw, dict):
        return AnswerBank()

    std = {
        str(k): str(v).strip()
        for k, v in (raw.get("standard_answers") or {}).items()
        if str(v).strip()
    }
    custom = {
        str(k): str(v).strip()
        for k, v in (raw.get("custom_templates") or {}).items()
        if str(v).strip()
    }
    voices = [str(v).strip() for v in (raw.get("voice_samples") or []) if str(v).strip()]
    return AnswerBank(standard_answers=std, custom_templates=custom, voice_samples=voices)


def save_answer_entry(
    path: str | Path, section: str, key: str, value: str
) -> AnswerBank:
    """Persist or update an entry in `answer_bank.yaml` (`standard_answers` or `custom_templates`)."""
    if section not in {"standard_answers", "custom_templates"}:
        raise ValueError("section must be 'standard_answers' or 'custom_templates'.")
    p = Path(path)
    raw: dict[str, Any] = {}
    if p.exists():
        loaded = yaml.safe_load(p.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            raw = loaded
    sec_dict = raw.get(section)
    if not isinstance(sec_dict, dict):
        sec_dict = {}
    sec_dict[key.strip()] = value.strip()
    raw[section] = sec_dict
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(yaml.safe_dump(raw, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return load_answer_bank(p)


def _split_name(full_name: str) -> tuple[str, str]:
    parts = [p for p in full_name.strip().split() if p]
    if not parts:
        return "", ""
    if len(parts) == 1:
        return parts[0], ""
    return parts[0], " ".join(parts[1:])


def match_question(
    question_label: str,
    *,
    job_row: dict[str, Any],
    master: MasterResume,
    cfg: AppConfig,
    bank: AnswerBank,
    ai_fn: Callable[[str], str | None] | None = None,
) -> AnswerDraft:
    """Match an application field/question to grounded answers or flag for human review."""
    camel_split = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", question_label or "")
    q = " ".join(camel_split.replace("_", " ").replace("-", " ").lower().split())
    if not q:
        return AnswerDraft("", False, "unanswered", "Empty field label")

    basics = master.basics
    full_name = str(basics.get("name") or cfg.profile.name or "").strip()
    first_name, last_name = _split_name(full_name)
    email = str(basics.get("email") or cfg.profile.email or "").strip()
    phone = str(basics.get("phone") or cfg.profile.phone or "").strip()
    location = str(basics.get("location") or "").strip()
    links = basics.get("links") if isinstance(basics.get("links"), dict) else {}
    linkedin = str(links.get("linkedin") or cfg.profile.linkedin_url or "").strip()
    github = str(links.get("github") or cfg.profile.github_url or "").strip()

    # Direct identity & contact fields
    if any(k in q for k in ("first name", "given name", "fname")):
        return AnswerDraft(first_name, bool(first_name), "master_resume")
    if any(k in q for k in ("last name", "family name", "surname", "lname")):
        return AnswerDraft(last_name, bool(last_name), "master_resume")
    if re.search(r"\b(full\s*name|your\s*name|name)\b", q) and "company" not in q:
        return AnswerDraft(full_name, bool(full_name), "master_resume")
    if "email" in q:
        return AnswerDraft(email, bool(email), "master_resume")
    if any(k in q for k in ("phone", "mobile", "contact number", "telephone")):
        return AnswerDraft(phone, bool(phone), "master_resume")
    if "linkedin" in q:
        return AnswerDraft(linkedin, bool(linkedin), "master_resume")
    if "github" in q or "git hub" in q:
        return AnswerDraft(github, bool(github), "master_resume")
    if any(k in q for k in ("portfolio", "website", "personal site")) and github:
        return AnswerDraft(github, True, "master_resume")
    if any(k in q for k in ("current location", "city", "where are you located", "location")):
        val = bank.standard_answers.get("current_location") or location
        return AnswerDraft(val, bool(val), "answer_bank")
    if re.search(r"\bcountry\b", q) and "authorized" not in q and "citizen" not in q:
        country_val = bank.standard_answers.get("country", "")
        if not country_val and "," in location:
            country_val = location.rsplit(",", 1)[-1].strip()
        return AnswerDraft(country_val, bool(country_val), "answer_bank", "" if country_val else "Missing country")

    # Standard HR / eligibility questions
    if any(k in q for k in ("notice period", "when can you start", "earliest start", "availability")):
        val = bank.standard_answers.get("notice_period", "")
        return AnswerDraft(val, bool(val), "answer_bank", "" if val else "Missing notice_period in answer_bank.yaml")
    if any(k in q for k in ("expected salary", "salary expectation", "expected ctc", "compensation", "stipend")):
        val = bank.standard_answers.get("expected_salary", "")
        return AnswerDraft(val, bool(val), "answer_bank", "" if val else "Missing expected_salary")
    if any(k in q for k in ("sponsor", "visa sponsorship")):
        val = bank.standard_answers.get("requires_sponsorship", "")
        return AnswerDraft(val, bool(val), "answer_bank", "" if val else "Missing requires_sponsorship")
    if any(k in q for k in ("authorized to work", "work authorization", "legally authorized", "eligible to work")):
        job_loc = str(job_row.get("location") or "").lower()
        if any(us in job_loc for us in ("us", "united states", "california", "new york")):
            val = bank.standard_answers.get("work_authorization_us") or bank.standard_answers.get("work_authorization_india", "")
            return AnswerDraft(val, False, "answer_bank", "Verify US/regional work authorization")
        val = bank.standard_answers.get("work_authorization_india", "")
        return AnswerDraft(val, bool(val), "answer_bank", "" if val else "Missing work_authorization_india")
    if "relocate" in q or "relocation" in q:
        val = bank.standard_answers.get("willing_to_relocate", "")
        return AnswerDraft(val, bool(val), "answer_bank")
    if "years of experience" in q or "how many years" in q:
        val = bank.standard_answers.get("years_of_experience") or str(cfg.profile.experience_years)
        return AnswerDraft(val, bool(val), "answer_bank")
    if any(k in q for k in ("degree", "education", "university", "college", "school", "graduation")):
        if master.education:
            top_edu = master.education[0]
            if "year" in q:
                return AnswerDraft(top_edu.graduation_year, bool(top_edu.graduation_year), "master_resume")
            if "university" in q or "college" in q or "school" in q or "institution" in q:
                return AnswerDraft(top_edu.institution, bool(top_edu.institution), "master_resume")
            return AnswerDraft(f"{top_edu.degree} — {top_edu.institution}", True, "master_resume")
        val = bank.standard_answers.get("highest_education", "")
        return AnswerDraft(val, bool(val), "answer_bank")
    if any(k in q for k in ("current company", "current employer", "most recent company")):
        if master.experience:
            return AnswerDraft(master.experience[0].company, True, "master_resume")

    # Custom grounded questions
    company = str(job_row.get("company") or "your team").strip()
    title = str(job_row.get("title") or "this role").strip()
    jd_desc = str(job_row.get("description") or "")
    matched_skills = extract_skills_from_text(
        f"{title}\n{jd_desc}", extra_skills=master.all_skills()
    )
    master_skill_set = {s.lower() for s in master.all_skills()}
    owned_matched = [s for s in matched_skills if s.lower() in master_skill_set]
    domain_hint = ", ".join(owned_matched[:3]) if owned_matched else title

    if any(k in q for k in ("why this company", "why do you want to work", "why are you interested", "why " + company.lower())):
        tmpl = bank.custom_templates.get("why_this_company", "")
        if tmpl:
            draft = tmpl.format(company=company, domain_hint=domain_hint, title=title).strip()
            check = verify_no_fabrication(
                draft, master, allowed_target_company=company, extra_jd_skills=matched_skills
            )
            if check.passed:
                return AnswerDraft(draft, True, "answer_bank_template")
            return AnswerDraft("", False, "rejected_template", "; ".join(check.violations))

    if any(k in q for k in ("proud project", "challenging project", "describe a project", "tell us about a project")):
        tmpl = bank.custom_templates.get("proud_project", "")
        if tmpl:
            check = verify_no_fabrication(tmpl, master, allowed_target_company=company)
            if check.passed:
                return AnswerDraft(tmpl, True, "answer_bank_template")

    # Optional grounded AI draft for unrecognized open-ended questions (always flagged for review)
    if ai_fn is not None:
        prompt = (
            "Draft a concise 2-3 sentence answer to this job application question using ONLY facts, "
            "skills, numbers, employers, and projects from the master resume below. "
            "If the resume does not contain enough facts to answer truthfully, reply exactly UNKNOWN.\n\n"
            f"Question: {question_label}\nTarget role: {title} at {company}\n"
            f"Master resume:\n{master.to_plain_text()}"
        )
        ai_ans = ai_fn(prompt)
        if ai_ans and "UNKNOWN" not in ai_ans.upper():
            check = verify_no_fabrication(
                ai_ans, master, allowed_target_company=company, extra_jd_skills=matched_skills
            )
            if check.passed:
                return AnswerDraft(
                    ai_ans.strip(),
                    False,
                    "ai_grounded_review",
                    "AI-drafted from master_resume; please review before submitting",
                )

    return AnswerDraft(
        "",
        False,
        "unanswered",
        f"Uncertain question '{question_label}' — not in answer_bank or master_resume",
    )

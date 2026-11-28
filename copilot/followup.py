"""7-day follow-up reminders, grounded follow-up drafts, and referral prompts."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from copilot.autofill.answer_bank import AnswerBank
from copilot.config import AppConfig
from copilot.resume import MasterResume
from copilot.scoring.extractors import extract_skills_from_text
from copilot.tailor.tailor import learn_voice_profile

if TYPE_CHECKING:
    from copilot.db import Database


@dataclass(frozen=True)
class FollowupItem:
    job_id: int
    title: str
    company: str
    applied_at: str
    followup_due_at: str
    apply_url: str
    referral_contact: str
    draft_message: str


@dataclass(frozen=True)
class ReferralPrompt:
    job_id: int
    title: str
    company: str
    score: float | None
    referral_contact: str
    prompt_text: str


def draft_followup_message(
    job_row: dict[str, Any],
    master: MasterResume,
    bank: AnswerBank,
) -> str:
    """Draft a short, truthful 7-day follow-up message grounded in master_resume."""
    voice = learn_voice_profile(bank.voice_samples)
    name = str(master.basics.get("name") or "").strip()
    title = str(job_row.get("title") or "the role").strip()
    company = str(job_row.get("company") or "your team").strip()
    desc = str(job_row.get("description") or "")

    jd_skills = extract_skills_from_text(f"{title}\n{desc}", extra_skills=master.all_skills())
    owned = {s.lower() for s in master.all_skills()}
    matched = [s for s in jd_skills if s.lower() in owned][:3]
    skill_clause = f" with my background in {', '.join(matched)}" if matched else ""

    if voice.uses_contractions:
        body = (
            f"{voice.greeting}\n\n"
            f"I'm following up on my application for the {title} role at {company}. "
            f"I remain very interested in contributing to your team{skill_clause}, and I'd be "
            f"glad to share any additional details.\n\n"
            f"{voice.signoff}"
        )
    else:
        body = (
            f"{voice.greeting}\n\n"
            f"I am following up on my application for the {title} role at {company}. "
            f"I remain enthusiastic about contributing to your team{skill_clause}, and I would be "
            f"happy to share any additional information.\n\n"
            f"{voice.signoff}"
        )
    if name:
        body += f"\n{name}"
    return body


def collect_due_followups(
    db: Database,
    master: MasterResume,
    bank: AnswerBank,
    *,
    now: datetime | None = None,
) -> list[FollowupItem]:
    """Return all applied jobs whose 7-day follow-up is due, with drafted messages."""
    due_rows = db.get_due_followups(now=now or datetime.now(timezone.utc))
    items: list[FollowupItem] = []
    for row in due_rows:
        items.append(
            FollowupItem(
                job_id=int(row["id"]),
                title=str(row["title"]),
                company=str(row["company"]),
                applied_at=str(row.get("applied_at") or ""),
                followup_due_at=str(row.get("followup_due_at") or ""),
                apply_url=str(row["apply_url"]),
                referral_contact=str(row.get("referral_contact") or ""),
                draft_message=draft_followup_message(row, master, bank),
            )
        )
    return items


def build_referral_prompts(db: Database, cfg: AppConfig, limit: int = 10) -> list[ReferralPrompt]:
    """Build 'Who do I know at <company>?' prompts for top ranked active jobs."""
    top = db.get_top_ranked_jobs(limit=limit)
    prompts: list[ReferralPrompt] = []
    seen_companies: set[str] = set()
    for row in top:
        company = str(row["company"])
        low_co = company.lower()
        if low_co in seen_companies:
            continue
        seen_companies.add(low_co)
        contact = str(row.get("referral_contact") or "").strip()
        if contact:
            msg = f"Referral saved for {company}: {contact} (job #{row['id']}: {row['title']})"
        else:
            msg = f"Who do I know at {company}? (for #{row['id']}: {row['title']})"
        prompts.append(
            ReferralPrompt(
                job_id=int(row["id"]),
                title=str(row["title"]),
                company=company,
                score=row.get("score"),
                referral_contact=contact,
                prompt_text=msg,
            )
        )
    return prompts

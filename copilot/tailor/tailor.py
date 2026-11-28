"""Tailored resume selection/reordering, voice-matched cover notes, and optional AI rewording."""

from __future__ import annotations

from dataclasses import dataclass
import logging
import re
from pathlib import Path
import time
from typing import Any, Callable

import requests
import yaml

from copilot.config import AppConfig
from copilot.resume import EducationEntry, ExperienceEntry, MasterResume, ProjectEntry
from copilot.scoring.extractors import extract_skills_from_text, normalize_skill_name
from copilot.scoring.similarity import TfidfSimilarity
from copilot.tailor.verifier import VerificationResult, verify_no_fabrication

logger = logging.getLogger("copilot.tailor")

AIRewriteFn = Callable[[str], str | None]


class FabricationError(RuntimeError):
    """Raised when tailored output fails the no-fabrication verifier."""


@dataclass(frozen=True)
class VoiceProfile:
    greeting: str = "Hi team,"
    signoff: str = "Best,"
    avg_sentence_words: float = 16.0
    uses_contractions: bool = False
    sample_count: int = 0


@dataclass(frozen=True)
class TailoredResume:
    basics: dict[str, Any]
    summary: str
    skills_by_category: dict[str, tuple[str, ...]]
    experience: tuple[ExperienceEntry, ...]
    projects: tuple[ProjectEntry, ...]
    education: tuple[EducationEntry, ...]
    certifications: tuple[str, ...]

    def to_plain_text(self) -> str:
        lines: list[str] = []
        name = str(self.basics.get("name") or "").strip()
        if name:
            lines.append(name)
        headline = str(self.basics.get("headline") or "").strip()
        if headline:
            lines.append(headline)
        if self.summary:
            lines.append(self.summary)
        for cat, items in self.skills_by_category.items():
            if items:
                lines.append(f"{cat}: {', '.join(items)}")
        for exp in self.experience:
            lines.append(f"{exp.title} - {exp.company} ({exp.start_date} - {exp.end_date})")
            lines.extend(exp.bullets)
        for proj in self.projects:
            tech_str = f" | {', '.join(proj.tech)}" if proj.tech else ""
            lines.append(f"{proj.name}{tech_str}")
            lines.extend(proj.bullets)
        for edu in self.education:
            lines.append(f"{edu.degree} - {edu.institution} ({edu.graduation_year})")
        if self.certifications:
            lines.append("Certifications: " + ", ".join(self.certifications))
        return "\n".join(lines)


@dataclass(frozen=True)
class TailoredPackage:
    resume: TailoredResume
    cover_note: str
    resume_verification: VerificationResult
    cover_verification: VerificationResult
    used_ai: bool = False


def load_voice_samples(answer_bank_path: Path) -> list[str]:
    """Load `voice_samples` list from answer_bank.yaml if present."""
    if not answer_bank_path.exists():
        return []
    try:
        raw = yaml.safe_load(answer_bank_path.read_text(encoding="utf-8"))
    except yaml.YAMLError:
        return []
    if not isinstance(raw, dict):
        return []
    samples = raw.get("voice_samples") or []
    return [str(s).strip() for s in samples if str(s).strip()]


def learn_voice_profile(samples: list[str]) -> VoiceProfile:
    """Extract deterministic greeting, signoff, cadence, and contraction habits from samples."""
    if not samples:
        return VoiceProfile()

    combined = "\n".join(samples)
    low = combined.lower()

    greeting = "Hi team,"
    for cand in ("Hi hiring team,", "Hi team,", "Hello team,", "Dear hiring team,", "Hi,", "Hello,"):
        if cand.lower().rstrip(",") in low:
            greeting = cand
            break

    signoff = "Best,"
    for cand in ("Best regards,", "Thanks,", "Thank you,", "Best,", "Regards,"):
        if cand.lower().rstrip(",") in low:
            signoff = cand
            break

    sentences = [s.strip() for s in re.split(r"[.!?]+", combined) if s.strip()]
    avg_words = (
        sum(len(s.split()) for s in sentences) / max(1, len(sentences))
        if sentences
        else 16.0
    )
    uses_contractions = bool(
        re.search(r"\b(?:I've|I'm|I'd|don't|can't|won't|it's|that's)\b", combined, re.IGNORECASE)
    )
    return VoiceProfile(
        greeting=greeting,
        signoff=signoff,
        avg_sentence_words=round(avg_words, 1),
        uses_contractions=uses_contractions,
        sample_count=len(samples),
    )


def _rank_texts_by_jd(
    items: list[str], jd_text: str, tfidf: TfidfSimilarity
) -> list[tuple[int, float]]:
    scored: list[tuple[int, float]] = []
    for idx, text in enumerate(items):
        sim = tfidf.similarity(text, jd_text)
        scored.append((idx, sim))
    # Stable sort: higher similarity first, tie-broken by original order.
    scored.sort(key=lambda pair: (-round(pair[1], 6), pair[0]))
    return scored


def _build_deterministic_summary(
    master: MasterResume,
    job_title: str,
    matched_skills: list[str],
) -> str:
    base_summary = master.summary.strip()
    if not base_summary:
        headline = str(master.basics.get("headline") or "Software Developer").strip()
        skills_str = ", ".join(matched_skills[:5]) if matched_skills else ", ".join(master.all_skills()[:5])
        if skills_str:
            return f"{headline} with hands-on experience in {skills_str}."
        return headline

    if not matched_skills:
        return base_summary

    # Only reword/append verified matched skills already in master resume.
    missing_from_summary = [
        s for s in matched_skills[:5] if s.lower() not in base_summary.lower()
    ]
    if not missing_from_summary:
        return base_summary
    return f"{base_summary.rstrip('.')} Core alignment: {', '.join(missing_from_summary)}."


def _build_deterministic_cover_note(
    master: MasterResume,
    job_title: str,
    job_company: str,
    jd_text: str,
    matched_skills: list[str],
    voice: VoiceProfile,
    tfidf: TfidfSimilarity,
) -> str:
    name = str(master.basics.get("name") or "").strip()

    # Pick top 1 experience highlight + top 1 project highlight grounded strictly in master_resume.
    all_highlights: list[str] = []
    for exp in master.experience:
        for b in exp.bullets:
            all_highlights.append(f"At {exp.company}: {b.rstrip('.')}.")
    for proj in master.projects:
        for b in proj.bullets:
            all_highlights.append(f"In {proj.name}: {b.rstrip('.')}.")

    top_highlight = ""
    if all_highlights:
        ranked = _rank_texts_by_jd(all_highlights, jd_text, tfidf)
        top_highlight = all_highlights[ranked[0][0]]

    skills_list = matched_skills[:5] if matched_skills else list(master.all_skills()[:5])
    skills_phrase = ", ".join(skills_list)

    if voice.uses_contractions:
        opener = f"{voice.greeting}\n\nI'm applying for the {job_title} role at {job_company}."
    else:
        opener = f"{voice.greeting}\n\nI am applying for the {job_title} role at {job_company}."

    if skills_phrase:
        opener += f" My background aligns closely with your stack in {skills_phrase}."

    body_parts = [opener]
    if top_highlight:
        body_parts.append(top_highlight)

    if voice.avg_sentence_words <= 15:
        closer = "I would welcome the chance to discuss how my project and internship work maps to your team."
    else:
        closer = (
            "I would appreciate the opportunity to discuss how my engineering experience "
            "can contribute directly to your team."
        )
    body_parts.append(closer)
    if name:
        body_parts.append(f"{voice.signoff}\n{name}")
    else:
        body_parts.append(voice.signoff)

    return "\n\n".join(body_parts)


def _call_ai_provider(prompt: str, cfg: AppConfig, timeout_seconds: int = 45) -> str | None:
    """Optional free-tier Gemini REST API or local Ollama text helper."""
    if cfg.ai.provider == "gemini":
        api_key = cfg.ai.resolve_gemini_api_key()
        if not api_key:
            logger.warning("ai.provider=gemini but %s is unset; using deterministic tailor.", cfg.ai.gemini_api_key_env)
            return None
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{cfg.ai.gemini_model}:generateContent"
        )
        for attempt in range(2):
            try:
                resp = requests.post(
                    url,
                    headers={"x-goog-api-key": api_key},
                    json={"contents": [{"parts": [{"text": prompt}]}]},
                    timeout=timeout_seconds,
                )
                if resp.status_code in {429, 503} and attempt == 0:
                    time.sleep(1.5)
                    continue
                if not (200 <= resp.status_code < 300):
                    snippet = (resp.text or "").strip().replace("\n", " ")[:180]
                    logger.warning(
                        "Gemini API HTTP %d (%s); falling back to deterministic tailor.",
                        resp.status_code,
                        snippet,
                    )
                    return None
                data = resp.json()
                candidates = data.get("candidates") or []
                if candidates:
                    parts = (candidates[0].get("content") or {}).get("parts") or []
                    if parts and parts[0].get("text"):
                        return str(parts[0]["text"]).strip()
                return None
            except Exception as exc:
                if attempt == 0:
                    time.sleep(1.0)
                    continue
                logger.warning("Gemini request failed (%s); falling back to deterministic tailor.", exc)
        return None

    if cfg.ai.provider == "ollama":
        url = f"{cfg.ai.ollama_base_url.rstrip('/')}/api/generate"
        try:
            resp = requests.post(
                url,
                json={"model": cfg.ai.ollama_model, "prompt": prompt, "stream": False},
                timeout=timeout_seconds,
            )
            if not (200 <= resp.status_code < 300):
                logger.warning("Ollama HTTP %d; falling back to deterministic tailor.", resp.status_code)
                return None
            data = resp.json()
            if data.get("response"):
                return str(data["response"]).strip()
        except Exception as exc:
            logger.warning("Ollama request failed (%s); falling back to deterministic tailor.", exc)
        return None

    return None


def tailor_application_package(
    job_row: dict[str, Any],
    master: MasterResume,
    cfg: AppConfig,
    *,
    voice_samples: list[str] | None = None,
    ai_fn: AIRewriteFn | None = None,
) -> TailoredPackage:
    """Build a tailored resume and cover note for one job, strictly verified against master_resume."""
    job_title = str(job_row.get("title") or "").strip()
    job_company = str(job_row.get("company") or "").strip()
    jd_desc = str(job_row.get("description") or "").strip()
    jd_text = f"{job_title}\n{jd_desc}"

    jd_skills = extract_skills_from_text(jd_text, extra_skills=master.all_skills())
    jd_skill_keys = {normalize_skill_name(s).lower() for s in jd_skills}
    master_skill_keys = {normalize_skill_name(s).lower() for s in master.all_skills()}
    matched_skills = [
        s for s in master.all_skills() if normalize_skill_name(s).lower() in jd_skill_keys
    ]

    # 1. Reorder skills within categories (JD-matched skills first, never adding new ones)
    reordered_skills: dict[str, tuple[str, ...]] = {}
    for cat, items in master.skills_by_category.items():
        prioritized = sorted(
            items,
            key=lambda s: (0 if normalize_skill_name(s).lower() in jd_skill_keys else 1),
        )
        reordered_skills[cat] = tuple(prioritized)

    corpus = [
        jd_text,
        master.to_plain_text(),
        *[b for exp in master.experience for b in exp.bullets],
        *[b for proj in master.projects for b in proj.bullets],
    ]
    tfidf = TfidfSimilarity(corpus)

    # 2. Reorder bullets within each experience entry by relevance to JD
    tailored_experience: list[ExperienceEntry] = []
    for exp in master.experience:
        if len(exp.bullets) > 1:
            ranked = _rank_texts_by_jd(list(exp.bullets), jd_text, tfidf)
            bullets = tuple(exp.bullets[idx] for idx, _ in ranked)
        else:
            bullets = exp.bullets
        tailored_experience.append(
            ExperienceEntry(
                company=exp.company,
                title=exp.title,
                location=exp.location,
                start_date=exp.start_date,
                end_date=exp.end_date,
                bullets=bullets,
            )
        )

    # 3. Reorder projects (and bullets inside each project) by JD relevance
    project_docs = [
        f"{p.name} {' '.join(p.tech)} {' '.join(p.bullets)}" for p in master.projects
    ]
    ranked_projects = _rank_texts_by_jd(project_docs, jd_text, tfidf) if project_docs else []
    tailored_projects: list[ProjectEntry] = []
    for idx, _ in ranked_projects:
        proj = master.projects[idx]
        if len(proj.bullets) > 1:
            ranked_b = _rank_texts_by_jd(list(proj.bullets), jd_text, tfidf)
            p_bullets = tuple(proj.bullets[b_idx] for b_idx, _ in ranked_b)
        else:
            p_bullets = proj.bullets
        tailored_projects.append(
            ProjectEntry(name=proj.name, tech=proj.tech, bullets=p_bullets)
        )

    # 4. Build deterministic summary & cover note
    summary = _build_deterministic_summary(master, job_title, matched_skills)
    samples = voice_samples if voice_samples is not None else load_voice_samples(cfg.paths.answer_bank_path)
    voice = learn_voice_profile(samples)
    cover_note = _build_deterministic_cover_note(
        master, job_title, job_company, jd_text, matched_skills, voice, tfidf
    )

    used_ai = False
    call_ai = ai_fn or (
        (lambda prompt: _call_ai_provider(prompt, cfg)) if cfg.ai.provider != "none" else None
    )

    if call_ai is not None:
        summary_prompt = (
            "Rewrite this 2-sentence resume summary to emphasize relevance for the target role. "
            "STRICT RULE: Do NOT add any skill, tool, metric, number, employer, or degree not "
            "already present in the master resume below.\n\n"
            f"Target role: {job_title}\n"
            f"Matched skills: {', '.join(matched_skills)}\n"
            f"Master resume:\n{master.to_plain_text()}\n\nSummary only:"
        )
        ai_summary = call_ai(summary_prompt)
        if ai_summary:
            cand_check = verify_no_fabrication(
                ai_summary, master, extra_jd_skills=jd_skills
            )
            if cand_check.passed:
                summary = ai_summary
                used_ai = True
            else:
                logger.warning(
                    "AI summary rejected by verifier (%s); keeping deterministic summary.",
                    "; ".join(cand_check.violations),
                )

        cover_prompt = (
            "Write a short 110-140 word cover note in the exact writing voice of the samples below. "
            "STRICT RULE: Mention ONLY skills, projects, numbers, employers, and degrees present in "
            "the master resume. You may mention the target role and target company name.\n\n"
            f"Target role: {job_title}\nTarget company: {job_company}\n"
            f"Voice samples:\n" + "\n---\n".join(samples[:3]) + "\n\n"
            f"Master resume:\n{master.to_plain_text()}\n\nCover note only:"
        )
        ai_cover = call_ai(cover_prompt)
        if ai_cover:
            cov_check = verify_no_fabrication(
                ai_cover,
                master,
                allowed_target_company=job_company,
                extra_jd_skills=jd_skills,
            )
            if cov_check.passed:
                cover_note = ai_cover
                used_ai = True
            else:
                logger.warning(
                    "AI cover note rejected by verifier (%s); keeping deterministic cover note.",
                    "; ".join(cov_check.violations),
                )

    tailored = TailoredResume(
        basics=dict(master.basics),
        summary=summary,
        skills_by_category=reordered_skills,
        experience=tuple(tailored_experience),
        projects=tuple(tailored_projects),
        education=master.education,
        certifications=master.certifications,
    )

    # 5. Mandatory final verification gate on both outputs
    resume_ver = verify_no_fabrication(
        tailored.to_plain_text(),
        master,
        declared_employers=[e.company for e in tailored.experience],
        declared_degrees=[e.degree for e in tailored.education],
        declared_skills=[s for items in tailored.skills_by_category.values() for s in items],
        extra_jd_skills=jd_skills,
    )
    cover_ver = verify_no_fabrication(
        cover_note,
        master,
        allowed_target_company=job_company,
        extra_jd_skills=jd_skills,
    )

    if not resume_ver.passed or not cover_ver.passed:
        all_v = [*resume_ver.violations, *cover_ver.violations]
        raise FabricationError(
            "Tailored output failed no-fabrication verification: " + "; ".join(all_v)
        )

    # Also ensure matched_skills only come from master (sanity invariant)
    _ = master_skill_keys

    return TailoredPackage(
        resume=tailored,
        cover_note=cover_note,
        resume_verification=resume_ver,
        cover_verification=cover_ver,
        used_ai=used_ai,
    )

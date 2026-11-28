"""Structured loader for master_resume.yaml used across scoring, tailoring, and verification."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from copilot.config import AppConfig, ConfigError


@dataclass(frozen=True)
class ExperienceEntry:
    company: str
    title: str
    location: str = ""
    start_date: str = ""
    end_date: str = ""
    bullets: tuple[str, ...] = ()


@dataclass(frozen=True)
class EducationEntry:
    institution: str
    degree: str
    graduation_year: str = ""


@dataclass(frozen=True)
class ProjectEntry:
    name: str
    tech: tuple[str, ...] = ()
    bullets: tuple[str, ...] = ()


@dataclass(frozen=True)
class MasterResume:
    basics: dict[str, Any] = field(default_factory=dict)
    summary: str = ""
    skills_by_category: dict[str, tuple[str, ...]] = field(default_factory=dict)
    experience: tuple[ExperienceEntry, ...] = ()
    education: tuple[EducationEntry, ...] = ()
    projects: tuple[ProjectEntry, ...] = ()
    certifications: tuple[str, ...] = ()

    def all_skills(self) -> tuple[str, ...]:
        seen: dict[str, str] = {}
        for items in self.skills_by_category.values():
            for s in items:
                seen.setdefault(s.lower(), s)
        for proj in self.projects:
            for s in proj.tech:
                seen.setdefault(s.lower(), s)
        return tuple(seen.values())

    def to_plain_text(self) -> str:
        parts: list[str] = []
        headline = str(self.basics.get("headline") or "").strip()
        if headline:
            parts.append(headline)
        if self.summary:
            parts.append(self.summary)
        skills = self.all_skills()
        if skills:
            parts.append("Skills: " + ", ".join(skills))
        for exp in self.experience:
            parts.append(f"{exp.title} at {exp.company}")
            parts.extend(exp.bullets)
        for proj in self.projects:
            parts.append(f"Project {proj.name} ({', '.join(proj.tech)})")
            parts.extend(proj.bullets)
        for edu in self.education:
            parts.append(f"{edu.degree} - {edu.institution}")
        if self.certifications:
            parts.append("Certifications: " + ", ".join(self.certifications))
        return "\n".join(parts)


def load_master_resume(path: str | Path) -> MasterResume:
    """Load and validate master_resume.yaml into a MasterResume dataclass."""
    resume_path = Path(path)
    if not resume_path.exists():
        raise ConfigError(
            f"Master resume file not found at '{resume_path}'. "
            "Run `python -m copilot init` or copy `master_resume.example.yaml` to `master_resume.yaml`."
        )
    try:
        raw = yaml.safe_load(resume_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"Failed parsing '{resume_path}': {exc}") from exc

    if not isinstance(raw, dict):
        raise ConfigError(f"Top-level YAML in '{resume_path}' must be a mapping.")

    basics = raw.get("basics") if isinstance(raw.get("basics"), dict) else {}
    summary = str(raw.get("summary") or "").strip()

    skills_raw = raw.get("skills")
    skills_by_category: dict[str, tuple[str, ...]] = {}
    if isinstance(skills_raw, dict):
        for cat, items in skills_raw.items():
            if isinstance(items, list):
                skills_by_category[str(cat)] = tuple(
                    str(item).strip() for item in items if str(item).strip()
                )
    elif isinstance(skills_raw, list):
        skills_by_category["general"] = tuple(
            str(item).strip() for item in skills_raw if str(item).strip()
        )

    exp_entries: list[ExperienceEntry] = []
    for item in raw.get("experience") or []:
        if not isinstance(item, dict):
            continue
        bullets = tuple(str(b).strip() for b in (item.get("bullets") or []) if str(b).strip())
        exp_entries.append(
            ExperienceEntry(
                company=str(item.get("company") or "").strip(),
                title=str(item.get("title") or "").strip(),
                location=str(item.get("location") or "").strip(),
                start_date=str(item.get("start_date") or "").strip(),
                end_date=str(item.get("end_date") or "").strip(),
                bullets=bullets,
            )
        )

    edu_entries: list[EducationEntry] = []
    for item in raw.get("education") or []:
        if not isinstance(item, dict):
            continue
        edu_entries.append(
            EducationEntry(
                institution=str(item.get("institution") or "").strip(),
                degree=str(item.get("degree") or "").strip(),
                graduation_year=str(item.get("graduation_year") or "").strip(),
            )
        )

    proj_entries: list[ProjectEntry] = []
    for item in raw.get("projects") or []:
        if not isinstance(item, dict):
            continue
        tech = tuple(str(t).strip() for t in (item.get("tech") or []) if str(t).strip())
        bullets = tuple(str(b).strip() for b in (item.get("bullets") or []) if str(b).strip())
        proj_entries.append(
            ProjectEntry(
                name=str(item.get("name") or "").strip(),
                tech=tech,
                bullets=bullets,
            )
        )

    certs = tuple(str(c).strip() for c in (raw.get("certifications") or []) if str(c).strip())

    return MasterResume(
        basics=dict(basics),
        summary=summary,
        skills_by_category=skills_by_category,
        experience=tuple(exp_entries),
        education=tuple(edu_entries),
        projects=tuple(proj_entries),
        certifications=certs,
    )


def build_candidate_profile_context(cfg: AppConfig) -> tuple[tuple[str, ...], str]:
    """Return merged candidate skills and profile text from master_resume.yaml + config.yaml."""
    resume_skills: tuple[str, ...] = ()
    resume_text = ""
    if cfg.paths.master_resume_path.exists():
        resume = load_master_resume(cfg.paths.master_resume_path)
        resume_skills = resume.all_skills()
        resume_text = resume.to_plain_text()

    merged_skills: dict[str, str] = {}
    for skill in (*cfg.profile.skills, *resume_skills):
        merged_skills.setdefault(skill.lower(), skill)

    if not resume_text:
        roles = ", ".join(cfg.profile.target_roles)
        skills_str = ", ".join(merged_skills.values())
        resume_text = f"{roles}\nSkills: {skills_str}\nExperience: {cfg.profile.experience_years} years"
    elif cfg.profile.target_roles:
        resume_text = f"Target roles: {', '.join(cfg.profile.target_roles)}\n{resume_text}"

    return tuple(merged_skills.values()), resume_text

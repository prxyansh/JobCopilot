"""Strict deterministic no-fabrication verifier for tailored resumes and cover notes."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Iterable, Sequence

from copilot.resume import MasterResume
from copilot.scoring.extractors import extract_skills_from_text, normalize_skill_name

_NUMBER_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_.])(\d[\d,]*(?:\.\d+)?)\s*(%|k\b|m\b|lpa\b)?",
    re.IGNORECASE,
)

# Degree abbreviations (case-sensitive for short dotted forms like M.S., B.E. to avoid "ms"/"be")
_DEGREE_ABBREV_CASE_INSENSITIVE = re.compile(
    r"\b(Ph\.?\s*D\.?|M\.?\s*Tech|B\.?\s*Tech|M\.?\s*C\.?\s*A\.?|B\.?\s*C\.?\s*A\.?|"
    r"M\.?\s*B\.?\s*A\.?|M\.?\s*Sc\.?|B\.?\s*Sc\.?|PGDM|Doctorate)\b",
    re.IGNORECASE,
)
_DEGREE_ABBREV_CASE_SENSITIVE = re.compile(r"\b(B\.E\.|M\.E\.|M\.S\.|B\.S\.)(?![A-Za-z])")
_DEGREE_PHRASE_RE = re.compile(
    r"\b((?:Bachelor|Master|Doctor|Associate)\s+of\s+[A-Za-z& ]{3,45})",
    re.IGNORECASE,
)

_DEGREE_EQUIVALENTS: dict[str, set[str]] = {
    "mca": {"mca", "master of computer applications"},
    "bca": {"bca", "bachelor of computer applications"},
    "btech": {"btech", "bachelor of technology", "be", "bachelor of engineering"},
    "mtech": {"mtech", "master of technology", "me", "master of engineering"},
    "msc": {"msc", "ms", "master of science"},
    "bsc": {"bsc", "bs", "bachelor of science"},
    "mba": {"mba", "master of business administration"},
    "phd": {"phd", "doctorate", "doctor of philosophy"},
}

_GENERIC_DOMAIN_PHRASES = {
    "ai systems",
    "operating systems",
    "distributed systems",
    "database systems",
    "design systems",
    "software systems",
    "embedded systems",
    "information systems",
}

_EMPLOYER_CONTEXT_RE = re.compile(
    r"(?:worked\s+at|interned\s+at|intern\s+at|engineer\s+at|developer\s+at|"
    r"joined|employed\s+at|experience\s+at|previously\s+at)\s+"
    r"([A-Z][A-Za-z0-9&.'-]*(?:\s+[A-Z][A-Za-z0-9&.'-]*){0,4})",
)
_CORP_SUFFIX_RE = re.compile(
    r"\b([A-Z][A-Za-z0-9&.'-]*(?:\s+[A-Z][A-Za-z0-9&.'-]*){0,3}\s+"
    r"(?:Pvt\.?\s*Ltd\.?|Private\s+Limited|Inc\.?|LLC|Ltd\.?|Corp\.?|Corporation|"
    r"Technologies|Solutions|Systems|LLP|GmbH|PLC))\b"
)


@dataclass(frozen=True)
class VerificationResult:
    passed: bool
    violations: list[str] = field(default_factory=list)
    categories: dict[str, list[str]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return {
            "passed": self.passed,
            "violations": self.violations,
            "categories": self.categories,
        }


def _normalize_number_token(num_raw: str, unit_raw: str | None) -> tuple[str, str]:
    clean_num = num_raw.replace(",", "")
    if "." in clean_num:
        try:
            clean_num = f"{float(clean_num):g}"
        except ValueError:
            pass
    else:
        try:
            clean_num = str(int(clean_num))
        except ValueError:
            pass
    unit = (unit_raw or "").strip().lower()
    return clean_num, unit


def _extract_number_signatures(text: str) -> set[tuple[str, str]]:
    sigs: set[tuple[str, str]] = set()
    for m in _NUMBER_TOKEN_RE.finditer(text or ""):
        num, unit = _normalize_number_token(m.group(1), m.group(2))
        sigs.add((num, unit))
    return sigs


def _build_master_number_signatures(master: MasterResume) -> set[tuple[str, str]]:
    chunks = [master.to_plain_text(), str(master.basics.get("phone") or "")]
    for exp in master.experience:
        chunks.extend([exp.start_date, exp.end_date, exp.company, exp.title])
    for edu in master.education:
        chunks.extend([edu.graduation_year, edu.degree, edu.institution])
    for proj in master.projects:
        chunks.append(proj.name)
    sigs = _extract_number_signatures("\n".join(chunks))
    # Also allow base number if master contains `unit` (e.g. `13+` -> `13`)
    return sigs


def _normalize_degree_token(raw: str) -> str:
    compact = re.sub(r"[.\s]+", "", raw).lower()
    return compact


def _extract_degrees(text: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for pat in (_DEGREE_ABBREV_CASE_INSENSITIVE, _DEGREE_ABBREV_CASE_SENSITIVE, _DEGREE_PHRASE_RE):
        for m in pat.finditer(text or ""):
            val = " ".join(m.group(1).split())
            key = _normalize_degree_token(val)
            if key not in seen:
                seen.add(key)
                found.append(val)
    return found


def _build_allowed_degree_keys(master: MasterResume) -> set[str]:
    allowed: set[str] = set()
    raw_texts = [edu.degree for edu in master.education] + list(master.certifications)
    for raw in raw_texts:
        norm = _normalize_degree_token(raw)
        if norm:
            allowed.add(norm)
        for deg in _extract_degrees(raw):
            dnorm = _normalize_degree_token(deg)
            allowed.add(dnorm)
            for canonical_key, aliases in _DEGREE_EQUIVALENTS.items():
                if dnorm == canonical_key or " ".join(deg.lower().split()) in aliases:
                    for alias in aliases:
                        allowed.add(_normalize_degree_token(alias))
    return allowed


def _normalize_org_name(name: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9\s]", " ", (name or "").lower()).split())


def _build_allowed_orgs(
    master: MasterResume, allowed_target_company: str | None = None
) -> set[str]:
    allowed: set[str] = set()
    raw_orgs = (
        [exp.company for exp in master.experience]
        + [edu.institution for edu in master.education]
        + [proj.name for proj in master.projects]
    )
    if allowed_target_company:
        raw_orgs.append(allowed_target_company)

    for org in raw_orgs:
        norm = _normalize_org_name(org)
        if norm:
            allowed.add(norm)
        # Split sub-parts like "Nisadya 2026, NIT Trichy" or "CDAC (MeitY)"
        for part in re.split(r"[,()\-/]+", org or ""):
            pnorm = _normalize_org_name(part)
            if len(pnorm) >= 2:
                allowed.add(pnorm)
    return allowed


def _is_org_allowed(candidate: str, allowed_orgs: set[str]) -> bool:
    norm = _normalize_org_name(candidate)
    if not norm:
        return True
    for allowed in allowed_orgs:
        if norm == allowed or norm in allowed or allowed in norm:
            return True
    return False


def verify_no_fabrication(
    output_text: str,
    master: MasterResume,
    *,
    declared_employers: Sequence[str] = (),
    declared_degrees: Sequence[str] = (),
    declared_skills: Sequence[str] = (),
    allowed_target_company: str | None = None,
    extra_jd_skills: Iterable[str] = (),
) -> VerificationResult:
    """Reject output containing any skill, number, employer, or degree absent from master_resume."""
    categories: dict[str, list[str]] = {
        "fabricated_skills": [],
        "fabricated_numbers": [],
        "fabricated_employers": [],
        "fabricated_degrees": [],
    }

    # 1. Skills check
    master_text = master.to_plain_text()
    master_skill_keys: set[str] = set()
    for sk in master.all_skills():
        master_skill_keys.add(normalize_skill_name(sk).lower())
    for sk in extract_skills_from_text(master_text, extra_skills=master.all_skills()):
        master_skill_keys.add(normalize_skill_name(sk).lower())

    check_vocab = (*master.all_skills(), *extra_jd_skills, *declared_skills)
    output_skills = list(
        extract_skills_from_text(output_text, extra_skills=check_vocab)
    )
    for sk in declared_skills:
        canon = normalize_skill_name(sk)
        if canon not in output_skills:
            output_skills.append(canon)

    for sk in output_skills:
        if normalize_skill_name(sk).lower() not in master_skill_keys:
            if sk not in categories["fabricated_skills"]:
                categories["fabricated_skills"].append(sk)

    # 2. Numbers check
    allowed_nums = _build_master_number_signatures(master)
    for num, unit in sorted(_extract_number_signatures(output_text)):
        if (num, unit) not in allowed_nums:
            # Allow plain integer when master had e.g. `13+` (already unit="")
            label = f"{num}{unit}"
            if label not in categories["fabricated_numbers"]:
                categories["fabricated_numbers"].append(label)

    # 3. Employers check
    allowed_orgs = _build_allowed_orgs(master, allowed_target_company=allowed_target_company)
    master_lower = master_text.lower()
    candidate_orgs: list[str] = [e for e in declared_employers if e.strip()]
    for m in _EMPLOYER_CONTEXT_RE.finditer(output_text or ""):
        candidate_orgs.append(m.group(1).strip())
    for m in _CORP_SUFFIX_RE.finditer(output_text or ""):
        cand = m.group(1).strip()
        if cand.lower() in _GENERIC_DOMAIN_PHRASES or cand.lower() in master_lower:
            continue
        candidate_orgs.append(cand)

    for org in candidate_orgs:
        if not _is_org_allowed(org, allowed_orgs):
            if org not in categories["fabricated_employers"]:
                categories["fabricated_employers"].append(org)

    # 4. Degrees check
    allowed_degrees = _build_allowed_degree_keys(master)
    candidate_degrees: list[str] = [d for d in declared_degrees if d.strip()]
    candidate_degrees.extend(_extract_degrees(output_text))
    for deg in candidate_degrees:
        dnorm = _normalize_degree_token(deg)
        if dnorm and not any(
            dnorm == a or dnorm in a or a in dnorm for a in allowed_degrees
        ):
            if deg not in categories["fabricated_degrees"]:
                categories["fabricated_degrees"].append(deg)

    violations: list[str] = []
    for cat, items in categories.items():
        if items:
            violations.append(f"{cat}: {', '.join(items)}")

    return VerificationResult(
        passed=(len(violations) == 0),
        violations=violations,
        categories=categories,
    )

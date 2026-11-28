"""Tests proving the no-fabrication verifier rejects skills, numbers, employers, and degrees."""

from __future__ import annotations

from pathlib import Path

from copilot.resume import EducationEntry, ExperienceEntry, MasterResume, ProjectEntry, load_master_resume
from copilot.tailor.verifier import verify_no_fabrication


def _sample_master() -> MasterResume:
    return MasterResume(
        basics={"name": "Priyansh Kumar Paswan", "headline": "MCA Candidate"},
        summary="Built full-stack web apps in TypeScript, Next.js, Python, and Docker.",
        skills_by_category={
            "languages": ("Python", "TypeScript", "SQL"),
            "tools": ("Next.js", "React", "Docker", "SQLite"),
        },
        experience=(
            ExperienceEntry(
                company="Carversal Pvt. Ltd.",
                title="Product & Development Intern",
                start_date="May 2025",
                end_date="Jul 2025",
                bullets=("Coordinated a 4-member team building React and Node.js modules.",),
            ),
        ),
        education=(
            EducationEntry(
                institution="NIT Trichy",
                degree="Master of Computer Applications (M.C.A)",
                graduation_year="2027",
            ),
            EducationEntry(
                institution="Maharaja Surajmal Institute",
                degree="Bachelor of Computer Applications (B.C.A)",
                graduation_year="2024",
            ),
        ),
        projects=(
            ProjectEntry(
                name="CodeForge AI",
                tech=("Python", "Docker"),
                bullets=("Built 8 collaborating agents with sub-180ms checks.",),
            ),
        ),
    )


def test_verifier_accepts_faithful_reordered_and_aliased_content() -> None:
    master = _sample_master()
    faithful = (
        "Priyansh Kumar Paswan\n"
        "Pursuing MCA at NIT Trichy (2027) after BCA (2024).\n"
        "Led a 4-member team at Carversal Pvt. Ltd. using ReactJS, NextJS, Python, and Docker.\n"
        "Built 8 collaborating agents with 180ms latency checks."
    )
    res = verify_no_fabrication(faithful, master)
    assert res.passed is True, res.violations


def test_verifier_rejects_fabricated_skill() -> None:
    master = _sample_master()
    fabricated = "Built production microservices using Python, Docker, and Kubernetes with GraphQL."
    res = verify_no_fabrication(fabricated, master, extra_jd_skills=("Kubernetes", "GraphQL"))
    assert res.passed is False
    assert "Kubernetes" in res.categories["fabricated_skills"]
    assert "GraphQL" in res.categories["fabricated_skills"]


def test_verifier_rejects_fabricated_number() -> None:
    master = _sample_master()
    fabricated = "Coordinated a 12-member team and improved throughput by 45%."
    res = verify_no_fabrication(fabricated, master)
    assert res.passed is False
    assert "12" in res.categories["fabricated_numbers"]
    assert "45%" in res.categories["fabricated_numbers"]


def test_verifier_rejects_fabricated_employer() -> None:
    master = _sample_master()
    fabricated = "Previously worked at Google and Razorpay Technologies Pvt. Ltd. building Python tools."
    res = verify_no_fabrication(fabricated, master)
    assert res.passed is False
    assert res.categories["fabricated_employers"]


def test_verifier_rejects_fabricated_degree() -> None:
    master = _sample_master()
    fabricated = "Holds an M.Tech in Computer Science and an MBA."
    res = verify_no_fabrication(fabricated, master)
    assert res.passed is False
    assert res.categories["fabricated_degrees"]


def test_verifier_unit_mismatch_and_cover_note_target_company() -> None:
    master = _sample_master()
    # Master has "4" and "8" (counts), NOT "4%" or "8M"
    res_unit = verify_no_fabrication("Improved reliability by 4% across 8M events.", master)
    assert res_unit.passed is False
    assert "4%" in res_unit.categories["fabricated_numbers"]
    assert "8m" in res_unit.categories["fabricated_numbers"]

    # Cover note may mention allowed_target_company, but NOT an unowned past employer
    ok_cover = verify_no_fabrication(
        "Hi team, applying to TargetAI after building React modules at Carversal Pvt. Ltd.",
        master,
        allowed_target_company="TargetAI",
    )
    assert ok_cover.passed is True, ok_cover.violations

    bad_cover = verify_no_fabrication(
        "Hi team, applying to TargetAI after I worked at Stripe building Python APIs.",
        master,
        allowed_target_company="TargetAI",
    )
    assert bad_cover.passed is False
    assert "Stripe" in bad_cover.categories["fabricated_employers"]


def test_personal_master_resume_yaml_verifies_cleanly() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    personal_resume = repo_root / "master_resume.yaml"
    if not personal_resume.exists():
        return
    master = load_master_resume(personal_resume)
    res = verify_no_fabrication(master.to_plain_text(), master)
    assert res.passed is True, res.violations

"""ATS-friendly single-column .docx resume renderer using python-docx."""

from __future__ import annotations

import html
import logging
from pathlib import Path
import re
from typing import Any

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor

from copilot.browser_utils import find_chromium_executable
from copilot.tailor.tailor import TailoredResume

logger = logging.getLogger("copilot.render")


def _slugify(text: str, max_len: int = 40) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return (slug[:max_len].strip("-")) or "item"


def _add_bottom_border(paragraph: object) -> None:
    """Add a subtle bottom rule below section headings without using tables."""
    p_pr = paragraph._p.get_or_add_pPr()  # type: ignore[attr-defined]
    p_bdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "6")
    bottom.set(qn("w:space"), "2")
    bottom.set(qn("w:color"), "334155")
    p_bdr.append(bottom)
    p_pr.append(p_bdr)


def _add_section_heading(doc: Document, title: str) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(8)
    p.paragraph_format.space_after = Pt(3)
    p.paragraph_format.keep_with_next = True
    run = p.add_run(title.upper())
    run.bold = True
    run.font.name = "Calibri"
    run.font.size = Pt(11)
    run.font.color.rgb = RGBColor(0x1E, 0x29, 0x3B)
    _add_bottom_border(p)


def render_resume_docx(resume: TailoredResume, output_path: str | Path) -> Path:
    """Render a TailoredResume into a clean, single-column ATS-compatible .docx file."""
    out_file = Path(output_path)
    out_file.parent.mkdir(parents=True, exist_ok=True)

    doc = Document()
    for section in doc.sections:
        section.top_margin = Inches(0.55)
        section.bottom_margin = Inches(0.55)
        section.left_margin = Inches(0.6)
        section.right_margin = Inches(0.6)

    normal_style = doc.styles["Normal"]
    normal_style.font.name = "Calibri"
    normal_style.font.size = Pt(10)

    # Header block directly in main document body (ATS parsers often skip Word headers/footers)
    name = str(resume.basics.get("name") or "Candidate").strip()
    p_name = doc.add_paragraph()
    p_name.paragraph_format.space_before = Pt(0)
    p_name.paragraph_format.space_after = Pt(2)
    r_name = p_name.add_run(name)
    r_name.bold = True
    r_name.font.name = "Calibri"
    r_name.font.size = Pt(16)
    r_name.font.color.rgb = RGBColor(0x0F, 0x17, 0x2A)

    headline = str(resume.basics.get("headline") or "").strip()
    if headline:
        p_hl = doc.add_paragraph()
        p_hl.paragraph_format.space_before = Pt(0)
        p_hl.paragraph_format.space_after = Pt(2)
        r_hl = p_hl.add_run(headline)
        r_hl.font.name = "Calibri"
        r_hl.font.size = Pt(10.5)
        r_hl.font.color.rgb = RGBColor(0x33, 0x41, 0x55)

    contact_items: list[str] = []
    for key in ("email", "phone", "location"):
        val = str(resume.basics.get(key) or "").strip()
        if val:
            contact_items.append(val)
    links = resume.basics.get("links")
    if isinstance(links, dict):
        for val in links.values():
            s = str(val or "").strip()
            if s:
                contact_items.append(s)
    if contact_items:
        p_contact = doc.add_paragraph()
        p_contact.paragraph_format.space_before = Pt(0)
        p_contact.paragraph_format.space_after = Pt(4)
        r_c = p_contact.add_run(" | ".join(contact_items))
        r_c.font.name = "Calibri"
        r_c.font.size = Pt(9.5)

    if resume.summary:
        _add_section_heading(doc, "Summary")
        p_sum = doc.add_paragraph(resume.summary)
        p_sum.paragraph_format.space_before = Pt(0)
        p_sum.paragraph_format.space_after = Pt(4)

    if any(resume.skills_by_category.values()):
        _add_section_heading(doc, "Technical Skills")
        for cat, items in resume.skills_by_category.items():
            if not items:
                continue
            p_sk = doc.add_paragraph()
            p_sk.paragraph_format.space_before = Pt(0)
            p_sk.paragraph_format.space_after = Pt(2)
            label = cat.replace("_", " ").title()
            r_lbl = p_sk.add_run(f"{label}: ")
            r_lbl.bold = True
            p_sk.add_run(", ".join(items))

    if resume.experience:
        _add_section_heading(doc, "Experience")
        for exp in resume.experience:
            p_exp = doc.add_paragraph()
            p_exp.paragraph_format.space_before = Pt(3)
            p_exp.paragraph_format.space_after = Pt(1)
            p_exp.paragraph_format.keep_with_next = True
            r_role = p_exp.add_run(f"{exp.title} — {exp.company}")
            r_role.bold = True
            meta = " | ".join(
                x for x in (exp.location, f"{exp.start_date} – {exp.end_date}".strip(" –")) if x
            )
            if meta:
                r_meta = p_exp.add_run(f"  ({meta})")
                r_meta.italic = True
                r_meta.font.size = Pt(9.5)
            for bullet in exp.bullets:
                p_b = doc.add_paragraph(bullet, style="List Bullet")
                p_b.paragraph_format.space_before = Pt(0)
                p_b.paragraph_format.space_after = Pt(1)

    if resume.projects:
        _add_section_heading(doc, "Projects")
        for proj in resume.projects:
            p_proj = doc.add_paragraph()
            p_proj.paragraph_format.space_before = Pt(3)
            p_proj.paragraph_format.space_after = Pt(1)
            p_proj.paragraph_format.keep_with_next = True
            r_pname = p_proj.add_run(proj.name)
            r_pname.bold = True
            if proj.tech:
                r_tech = p_proj.add_run(f"  |  {', '.join(proj.tech)}")
                r_tech.italic = True
                r_tech.font.size = Pt(9.5)
            for bullet in proj.bullets:
                p_b = doc.add_paragraph(bullet, style="List Bullet")
                p_b.paragraph_format.space_before = Pt(0)
                p_b.paragraph_format.space_after = Pt(1)

    if resume.education:
        _add_section_heading(doc, "Education")
        for edu in resume.education:
            p_edu = doc.add_paragraph()
            p_edu.paragraph_format.space_before = Pt(1)
            p_edu.paragraph_format.space_after = Pt(2)
            r_deg = p_edu.add_run(f"{edu.degree}")
            r_deg.bold = True
            suffix = f" — {edu.institution}"
            if edu.graduation_year:
                suffix += f" ({edu.graduation_year})"
            p_edu.add_run(suffix)

    if resume.certifications:
        _add_section_heading(doc, "Certifications")
        for cert in resume.certifications:
            p_c = doc.add_paragraph(cert, style="List Bullet")
            p_c.paragraph_format.space_before = Pt(0)
            p_c.paragraph_format.space_after = Pt(1)

    doc.save(str(out_file))
    return out_file


def build_tailored_output_dir(
    base_output_dir: str | Path, job_id: int, company: str, title: str
) -> Path:
    """Create deterministic per-job output directory under `outputs/tailored/`."""
    folder = f"{job_id}_{_slugify(company, 24)}_{_slugify(title, 32)}"
    out_dir = Path(base_output_dir) / "tailored" / folder
    out_dir.mkdir(parents=True, exist_ok=True)
    return out_dir


def render_resume_html(resume: TailoredResume) -> str:
    """Render a TailoredResume into clean single-column ATS HTML suitable for PDF export."""
    e = html.escape
    name = e(str(resume.basics.get("name") or "Candidate").strip())
    headline = str(resume.basics.get("headline") or "").strip()

    contact_items: list[str] = []
    for key in ("email", "phone", "location"):
        val = str(resume.basics.get(key) or "").strip()
        if val:
            contact_items.append(e(val))
    links = resume.basics.get("links")
    if isinstance(links, dict):
        for val in links.values():
            s = str(val or "").strip()
            if s:
                contact_items.append(e(s))

    sections: list[str] = [f"<h1>{name}</h1>"]
    if headline:
        sections.append(f'<p class="headline">{e(headline)}</p>')
    if contact_items:
        sections.append(f'<p class="contact">{" | ".join(contact_items)}</p>')

    if resume.summary:
        sections.append("<h2>Summary</h2>")
        sections.append(f"<p>{e(resume.summary)}</p>")

    if any(resume.skills_by_category.values()):
        sections.append("<h2>Technical Skills</h2>")
        for cat, items in resume.skills_by_category.items():
            if not items:
                continue
            label = e(cat.replace("_", " ").title())
            joined = e(", ".join(items))
            sections.append(f'<p class="skill-line"><strong>{label}:</strong> {joined}</p>')

    if resume.experience:
        sections.append("<h2>Experience</h2>")
        for exp in resume.experience:
            meta = " | ".join(
                x for x in (exp.location, f"{exp.start_date} – {exp.end_date}".strip(" –")) if x
            )
            meta_html = f' <span class="meta">({e(meta)})</span>' if meta else ""
            sections.append(
                f'<p class="item-head"><strong>{e(exp.title)} &mdash; {e(exp.company)}</strong>{meta_html}</p>'
            )
            if exp.bullets:
                lis = "".join(f"<li>{e(b)}</li>" for b in exp.bullets)
                sections.append(f"<ul>{lis}</ul>")

    if resume.projects:
        sections.append("<h2>Projects</h2>")
        for proj in resume.projects:
            tech_html = (
                f' <span class="meta">| {e(", ".join(proj.tech))}</span>' if proj.tech else ""
            )
            sections.append(
                f'<p class="item-head"><strong>{e(proj.name)}</strong>{tech_html}</p>'
            )
            if proj.bullets:
                lis = "".join(f"<li>{e(b)}</li>" for b in proj.bullets)
                sections.append(f"<ul>{lis}</ul>")

    if resume.education:
        sections.append("<h2>Education</h2>")
        for edu in resume.education:
            suffix = f" &mdash; {e(edu.institution)}"
            if edu.graduation_year:
                suffix += f" ({e(str(edu.graduation_year))})"
            sections.append(f"<p><strong>{e(edu.degree)}</strong>{suffix}</p>")

    if resume.certifications:
        sections.append("<h2>Certifications</h2>")
        lis = "".join(f"<li>{e(c)}</li>" for c in resume.certifications)
        sections.append(f"<ul>{lis}</ul>")

    body_html = "\n".join(sections)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<style>
  @page {{ size: A4; margin: 0.55in 0.6in; }}
  body {{
    font-family: Calibri, "Helvetica Neue", Arial, sans-serif;
    font-size: 10pt;
    line-height: 1.32;
    color: #0f172a;
    margin: 0;
  }}
  h1 {{ font-size: 16pt; margin: 0 0 2pt 0; color: #0f172a; }}
  .headline {{ font-size: 10.5pt; color: #334155; margin: 0 0 2pt 0; }}
  .contact {{ font-size: 9.5pt; color: #1e293b; margin: 0 0 6pt 0; }}
  h2 {{
    font-size: 10.5pt;
    text-transform: uppercase;
    letter-spacing: 0.03em;
    color: #1e293b;
    border-bottom: 1px solid #334155;
    padding-bottom: 2pt;
    margin: 9pt 0 4pt 0;
    page-break-after: avoid;
  }}
  p {{ margin: 0 0 3pt 0; }}
  .item-head {{ margin: 4pt 0 1.5pt 0; page-break-after: avoid; }}
  .meta {{ font-style: italic; font-size: 9.2pt; color: #334155; }}
  .skill-line {{ margin: 0 0 2pt 0; }}
  ul {{ margin: 1pt 0 4pt 0; padding-left: 16pt; }}
  li {{ margin: 0 0 1.5pt 0; }}
</style>
</head>
<body>
{body_html}
</body>
</html>
"""


def render_resume_pdf(
    resume: TailoredResume,
    output_path: str | Path,
    *,
    browser_launcher: Any = None,
) -> Path:
    """Render a TailoredResume into a single-column ATS-friendly .pdf via Playwright Chromium."""
    out_file = Path(output_path)
    out_file.parent.mkdir(parents=True, exist_ok=True)
    html_doc = render_resume_html(resume)

    if browser_launcher is not None:
        browser_launcher(html_doc, out_file)
        return out_file

    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        exec_path = find_chromium_executable(p.chromium.executable_path)
        launch_kwargs: dict[str, Any] = {"headless": True}
        if exec_path:
            launch_kwargs["executable_path"] = exec_path
        browser = p.chromium.launch(**launch_kwargs)
        try:
            page = browser.new_page()
            page.set_content(html_doc, wait_until="load")
            page.pdf(
                path=str(out_file),
                format="A4",
                print_background=True,
                margin={"top": "0.55in", "bottom": "0.55in", "left": "0.6in", "right": "0.6in"},
            )
        finally:
            browser.close()
    return out_file

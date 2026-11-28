"""Playwright autofill tests against local mock Greenhouse, Lever, and Ashby HTML forms."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading

from docx import Document

from copilot.autofill import autofill_application
from copilot.config import load_config
from copilot.resume import load_master_resume

_GREENHOUSE_MOCK_HTML = """<!DOCTYPE html>
<html><head><title>Greenhouse Mock</title></head>
<body>
  <form id="application_form" onsubmit="window.__submitted = true; return false;">
    <label for="first_name">First Name</label>
    <input id="first_name" name="job_application[first_name]" type="text">

    <label for="last_name">Last Name</label>
    <input id="last_name" name="job_application[last_name]" type="text">

    <label for="email">Email</label>
    <input id="email" name="job_application[email]" type="email">

    <label for="phone">Phone</label>
    <input id="phone" name="job_application[phone]" type="tel">

    <label for="resume">Resume/CV</label>
    <input id="resume" name="job_application[resume]" type="file">

    <label for="linkedin">LinkedIn Profile</label>
    <input id="linkedin" name="job_application[linkedin]" type="url">

    <label for="auth">Are you legally authorized to work in India?</label>
    <select id="auth" name="job_application[work_auth]">
      <option value="">Select...</option>
      <option value="yes">Yes</option>
      <option value="no">No</option>
    </select>

    <label for="why">Why this company?</label>
    <textarea id="why" name="question_why"></textarea>

    <label for="tricky">What is your favorite childhood book?</label>
    <input id="tricky" name="question_book" type="text">

    <button id="submit_app" type="submit">Submit Application</button>
  </form>
  <script>
    window.__submitted = false;
    function readFormState() {
      const fileInp = document.getElementById('resume');
      return {
        first_name: document.getElementById('first_name').value,
        last_name: document.getElementById('last_name').value,
        email: document.getElementById('email').value,
        phone: document.getElementById('phone').value,
        linkedin: document.getElementById('linkedin').value,
        auth: document.getElementById('auth').value,
        why: document.getElementById('why').value,
        tricky: document.getElementById('tricky').value,
        file_name: fileInp.files.length ? fileInp.files[0].name : '',
        submitted: window.__submitted,
      };
    }
  </script>
</body></html>
"""

_LEVER_MOCK_HTML = """<!DOCTYPE html>
<html><head><title>Lever Mock</title></head>
<body>
  <form class="application-form" onsubmit="window.__submitted = true; return false;">
    <label for="name">Full name</label>
    <input id="name" name="name" type="text">

    <label for="email">Email</label>
    <input id="email" name="email" type="email">

    <label for="li">LinkedIn URL</label>
    <input id="li" name="urls[LinkedIn]" type="url">

    <label for="gh">GitHub URL</label>
    <input id="gh" name="urls[GitHub]" type="url">

    <label for="resume">Resume</label>
    <input id="resume" name="resume" type="file">

    <label for="notice">Notice period</label>
    <input id="notice" name="cards[notice]" type="text">

    <label for="comments">Additional information</label>
    <textarea id="comments" name="comments"></textarea>

    <div class="g-recaptcha" data-sitekey="mock-sitekey"></div>
    <button type="submit">Submit application</button>
  </form>
</body></html>
"""

_ASHBY_MOCK_HTML = """<!DOCTYPE html>
<html><head><title>Ashby Mock</title></head>
<body>
  <form data-ashby-job-posting="true" onsubmit="window.__submitted = true; return false;">
    <label for="sys_name">Name</label>
    <input id="sys_name" name="_systemfield_name" type="text">

    <label for="sys_email">Email</label>
    <input id="sys_email" name="_systemfield_email" type="email">

    <label for="sys_resume">Resume</label>
    <input id="sys_resume" name="_systemfield_resume" type="file">

    <label for="salary">Expected salary</label>
    <input id="salary" name="expected_salary" type="text">

    <button type="submit">Submit</button>
  </form>
</body></html>
"""


def _setup_workspace(tmp_path: Path) -> tuple[Path, Path]:
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        """
profile:
  name: "Priyansh Kumar Paswan"
  email: "priyanshupaswan@gmail.com"
  phone: "+91-8595315996"
  linkedin_url: "https://www.linkedin.com/in/prxyansh"
  github_url: "https://github.com/prxyansh"
  experience_years: 1.0
  skills: ["Python", "TypeScript", "Next.js", "Docker"]
paths:
  db_path: data/jobs.db
  log_path: data/copilot.log
  master_resume_path: master_resume.yaml
  answer_bank_path: answer_bank.yaml
  output_dir: outputs
  browser_profile_dir: .playwright_profile
""",
        encoding="utf-8",
    )
    (tmp_path / "master_resume.yaml").write_text(
        """
basics:
  name: "Priyansh Kumar Paswan"
  email: "priyanshupaswan@gmail.com"
  phone: "+91-8595315996"
  location: "New Delhi, India"
  links:
    linkedin: "https://www.linkedin.com/in/prxyansh"
    github: "https://github.com/prxyansh"
skills:
  languages: ["Python", "TypeScript"]
  tools: ["Next.js", "Docker"]
experience:
  - company: "Carversal Pvt. Ltd."
    title: "Product & Development Intern"
    bullets: ["Built smart listing modules."]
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
  work_authorization_india: "Yes, authorized to work in India."
  notice_period: "Available immediately"
  expected_salary: "30,000+ INR/month"
custom_templates:
  why_this_company: "My background in {domain_hint} fits {company}'s engineering goals."
""",
        encoding="utf-8",
    )
    docx_path = tmp_path / "resume.docx"
    doc = Document()
    doc.add_paragraph("Priyansh Kumar Paswan")
    doc.save(str(docx_path))
    return cfg_file, docx_path


def test_autofill_greenhouse_lever_ashby_mock_forms_stop_before_submit(tmp_path: Path) -> None:
    pages = {
        "/greenhouse": _GREENHOUSE_MOCK_HTML,
        "/lever": _LEVER_MOCK_HTML,
        "/ashby": _ASHBY_MOCK_HTML,
    }

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            body = pages.get(self.path, "<h1>Not Found</h1>").encode("utf-8")
            self.send_response(200 if self.path in pages else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        base_url = f"http://127.0.0.1:{server.server_port}"
        cfg_file, docx_path = _setup_workspace(tmp_path)
        cfg = load_config(cfg_file)
        master = load_master_resume(cfg.paths.master_resume_path)

        # 1. Greenhouse mock form
        gh_job = {
            "id": 1,
            "title": "Software Engineer",
            "company": "AcmeAI",
            "location": "Bengaluru",
            "description": "Requires Python, TypeScript, and Docker.",
            "apply_url": f"{base_url}/greenhouse",
        }
        gh_report = autofill_application(
            job_row=gh_job,
            resume_docx_path=docx_path,
            cover_note="Hi team, applying to AcmeAI.",
            master=master,
            cfg=cfg,
            headless=True,
            wait_for_user=False,
        )
        assert gh_report.portal_type == "greenhouse"
        assert gh_report.uploaded_resume is True
        assert gh_report.stopped_before_submit is True
        assert gh_report.captcha_detected is False
        assert gh_report.filled_count >= 7

        filled_map = {f.field_label: f.value for f in gh_report.fields}
        assert filled_map["First Name"] == "Priyansh"
        assert filled_map["Last Name"] == "Kumar Paswan"
        assert filled_map["Email"] == "priyanshupaswan@gmail.com"
        assert "AcmeAI" in filled_map["Why this company?"]

        flagged_labels = [f.field_label for f in gh_report.flagged_fields]
        assert "What is your favorite childhood book?" in flagged_labels

        # 2. Lever mock form (with cover note + CAPTCHA badge detection)
        lv_job = {**gh_job, "id": 2, "apply_url": f"{base_url}/lever"}
        lv_report = autofill_application(
            job_row=lv_job,
            resume_docx_path=docx_path,
            cover_note="Hi team, excited about AcmeAI.",
            master=master,
            cfg=cfg,
            headless=True,
            wait_for_user=False,
        )
        assert lv_report.portal_type == "lever"
        assert lv_report.uploaded_resume is True
        assert lv_report.captcha_detected is True
        assert lv_report.stopped_before_submit is True
        lv_map = {f.field_label: f.value for f in lv_report.fields}
        assert lv_map["Full name"] == "Priyansh Kumar Paswan"
        assert lv_map["Notice period"] == "Available immediately"
        assert lv_map["Additional information"] == "<cover_note>"

        # 3. Ashby mock form
        ab_job = {**gh_job, "id": 3, "apply_url": f"{base_url}/ashby"}
        ab_report = autofill_application(
            job_row=ab_job,
            resume_docx_path=docx_path,
            cover_note="",
            master=master,
            cfg=cfg,
            headless=True,
            wait_for_user=False,
        )
        assert ab_report.portal_type == "ashby"
        assert ab_report.uploaded_resume is True
        assert ab_report.stopped_before_submit is True
        ab_map = {f.field_label: f.value for f in ab_report.fields}
        assert ab_map["Expected salary"] == "30,000+ INR/month"
    finally:
        server.shutdown()
        server.server_close()


_WORKDAY_COMBOBOX_MOCK_HTML = """<!DOCTYPE html>
<html><head><title>Workday Mock</title></head>
<body>
  <form onsubmit="window.__submitted = true; return false;">
    <div id="step1">
      <div data-automation-id="formField-firstName">
        <label for="wd_first">First Name</label>
        <input id="wd_first" data-automation-id="legalNameSection_firstName" type="text">
      </div>
      <div data-automation-id="formField-lastName">
        <label for="wd_last">Last Name</label>
        <input id="wd_last" data-automation-id="legalNameSection_lastName" type="text">
      </div>
      <div data-automation-id="formField-email">
        <label for="wd_email">Email</label>
        <input id="wd_email" name="email" type="email">
      </div>
      <div class="field">
        <label for="react-select-work-auth">Are you legally authorized to work in India?</label>
        <input id="react-select-work-auth" role="combobox" aria-expanded="false" type="text">
        <div id="auth_menu" role="listbox" style="display:none;">
          <div role="option" data-val="yes">Yes</div>
          <div role="option" data-val="no">No</div>
        </div>
      </div>
      <button id="next_btn" type="button" data-automation-id="pageFooterNextButton" onclick="goStep2()">Save and Continue</button>
    </div>

    <div id="step2" style="display:none;">
      <label for="wd_resume">Resume/CV</label>
      <input id="wd_resume" name="resume" type="file" accept=".pdf,.docx">

      <label for="wd_why">Why this company?</label>
      <textarea id="wd_why" name="why_company"></textarea>

      <label for="wd_shirt">Shirt size</label>
      <input id="wd_shirt" name="shirt_size" type="text">

      <button id="submit_wd" type="submit" data-automation-id="pageFooterSubmitButton">Submit</button>
    </div>
  </form>
  <script>
    window.__submitted = false;
    window.__selectedAuth = '';
    const combo = document.getElementById('react-select-work-auth');
    const menu = document.getElementById('auth_menu');
    combo.addEventListener('click', () => {
      menu.style.display = 'block';
      combo.setAttribute('aria-expanded', 'true');
    });
    for (const opt of menu.querySelectorAll('[role="option"]')) {
      opt.addEventListener('click', () => {
        window.__selectedAuth = opt.textContent.trim();
        combo.value = window.__selectedAuth;
        menu.style.display = 'none';
      });
    }
    function goStep2() {
      document.getElementById('step1').style.display = 'none';
      document.getElementById('step2').style.display = 'block';
    }
  </script>
</body></html>
"""


def test_autofill_workday_multistep_combobox_and_pdf_mock_forms(tmp_path: Path) -> None:
    from copilot.render import render_resume_pdf
    from copilot.tailor.tailor import TailoredResume

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            body = _WORKDAY_COMBOBOX_MOCK_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    cfg_file, docx_path = _setup_workspace(tmp_path)
    cfg = load_config(cfg_file)
    master = load_master_resume(cfg.paths.master_resume_path)

    # Generate a real Chromium PDF resume alongside resume.docx
    sample_resume = TailoredResume(
        basics={**master.basics, "headline": "Software Engineer"},
        summary="Built Python and TypeScript apps.",
        skills_by_category={"languages": ("Python", "TypeScript")},
        experience=tuple(master.experience),
        projects=(),
        education=tuple(master.education),
        certifications=(),
    )
    pdf_path = render_resume_pdf(sample_resume, tmp_path / "resume.pdf")
    assert pdf_path.exists() and pdf_path.read_bytes().startswith(b"%PDF-")

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        base_url = f"http://127.0.0.1:{server.server_port}"
        wd_job = {
            "id": 10,
            "title": "Software Engineer",
            "company": "AcmeAI",
            "location": "Bengaluru, India",
            "description": "Requires Python, TypeScript, and Docker.",
            "apply_url": f"{base_url}/workday/apply",
        }
        report = autofill_application(
            job_row=wd_job,
            resume_docx_path=docx_path,
            resume_pdf_path=pdf_path,
            cover_note="",
            master=master,
            cfg=cfg,
            headless=True,
            wait_for_user=False,
            max_steps=5,
        )
        assert report.portal_type == "workday"
        assert report.steps_completed == 2
        assert report.stopped_before_submit is True
        assert report.uploaded_resume is True

        field_map = {f.field_label: f for f in report.fields}
        assert field_map["First Name"].value == "Priyansh"
        assert field_map["Last Name"].value == "Kumar Paswan"
        assert field_map["Are you legally authorized to work in India?"].value == "Yes"
        assert field_map["Resume/CV"].value == "resume.pdf"
        assert field_map["Resume/CV"].source == "tailored_pdf"
        assert "AcmeAI" in field_map["Why this company?"].value
        assert any(f.field_label == "Shirt size" for f in report.flagged_fields)
    finally:
        server.shutdown()
        server.server_close()

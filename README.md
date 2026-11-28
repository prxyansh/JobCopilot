# Job Copilot — Zero-Cost Personal Job Search Automation

A local-first, zero-cost Python 3.11+ job search assistant that collects postings from public ATS APIs, RSS feeds, company career pages, and read-only IMAP job alerts; filters out bad fits and ghost postings; ranks opportunities with explainable 0–100 scores; tailors ATS-friendly single-column `.docx` resumes with a strict no-fabrication verifier; autofills application forms in a visible browser stopping before Submit; tracks outcomes; drafts 7-day follow-ups; and learns from your results.

---

## Setup in Under 10 Minutes

### 1. Create a virtual environment and install dependencies
```bash
python3.11 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
playwright install chromium      # Needed once for browser autofill
```

### 2. Initialize your personal configuration files
```bash
python -m copilot init
```
This creates three gitignored files in your repo root:
- `config.yaml` — roles, locations, salary floor, built-in multi-company `public_boards` (`remotive`, `arbeitnow`, `remoteok`, `himalayas`, `jobicy`), ATS company slugs, RSS/career pages, IMAP settings, scoring weights, AI mode
- `master_resume.yaml` — your single source of truth (education, internships/jobs, projects, skills, metrics)
- `answer_bank.yaml` — reusable answers (notice period, expected salary, work auth) and writing voice samples

Edit those three YAML files with your details (never commit them; they are listed in `.gitignore`).

### 3. Run your first pipeline
```bash
python -m copilot run
python -m copilot dashboard
```

---

## Setting Up Email Job Alerts (LinkedIn, Naukri, Indeed, Internshala)

Job Copilot **never** scrapes login-walled portals. Instead, subscribe to email job alerts and let it read your inbox **read-only** (`readonly=True`, `BODY.PEEK[]`):

1. Create a Gmail filter matching `from:(jobalerts-noreply@linkedin.com OR alerts@naukri.com OR alert@indeed.com)` and apply a label like `JobAlerts`.
2. Turn on 2-Step Verification on your Google Account and create a **Gmail App Password** (Google Account → Security → App passwords).
3. Export the app password as an environment variable (never paste it into `config.yaml`):
   ```bash
   export COPILOT_IMAP_PASSWORD="xxxx xxxx xxxx xxxx"
   ```
4. In `config.yaml`:
   ```yaml
   collectors:
     email_imap:
       enabled: true
       username: "you@gmail.com"
       folder: "JobAlerts"
       password_env: "COPILOT_IMAP_PASSWORD"
   ```

---

## Optional Free AI Setup (Works Without AI Too)

By default `ai.provider: "none"` uses pure-Python TF-IDF similarity and deterministic tailoring.

### Option A: Free Gemini API Key (Zero Local RAM)
1. Visit Google AI Studio, sign in with a Google account, and generate a free-tier API key.
2. Export it in your shell:
   ```bash
   export GEMINI_API_KEY="your-key"
   ```
3. Set `ai.provider: "gemini"` in `config.yaml`. Every AI-rewritten summary, cover note, or form draft still passes through the deterministic **no-fabrication verifier** and falls back cleanly if anything is hallucinated.

### Option B: Local Ollama (100% Offline)
```bash
ollama pull llama3.2
ollama pull nomic-embed-text
```
Set `ai.provider: "ollama"` in `config.yaml`. If Ollama is not running, scoring automatically falls back to TF-IDF.

---

## Command Reference

| Command | What it does |
| --- | --- |
| `python -m copilot init` | Copy example YAMLs to `config.yaml`, `master_resume.yaml`, `answer_bank.yaml` |
| `python -m copilot run` | Collect → filter/ghost-check → score → write Top-15 digest + follow-up/referral prompts |
| `python -m copilot collect` | Run all enabled collectors with failure isolation and print source health |
| `python -m copilot add-url <URL>` | Add a single job URL (`--title`, `--company`, `--location`, `--description-file` supported) |
| `python -m copilot enrich [--limit 30]` | Fetch full JDs for short email-alert jobs pointing to public ATS/career pages (skips login-walled hosts) |
| `python -m copilot score [--rescore]` | Re-run filters, ghost detection, and 0–100 scoring |
| `python -m copilot digest [--top 15]` | Generate `outputs/digest_YYYY-MM-DD.md` |
| `python -m copilot tailor <job_id>` / `--top 3` | Generate single-column `resume.docx` + `resume.pdf` and voice cover note (`[verifier=PASS]`) |
| `python -m copilot autofill <job_id> [--max-steps 5]` | Open visible Playwright browser, fill form (incl. Workday steps & React comboboxes) + upload `.pdf`/`.docx`, flag uncertain fields, **stop before Submit** |
| `python -m copilot dashboard` | Start local web UI + Chrome Extension API (`http://127.0.0.1:8765`) backed by SQLite (`--export` writes `outputs/dashboard.html`) |
| `python -m copilot status <id> <status>` | Update status (`new`, `prepared`, `applied`, `replied`, `interview`, `offer`, `rejected`) |
| `python -m copilot followup [--mark-sent <id>]` | List 7-day follow-ups due with drafted messages |
| `python -m copilot referral [<id> "<name>"]` | List `"Who do I know at <company>?"` prompts or save a referral contact |
| `python -m copilot answer [--set KEY VAL]` | Inspect or update `answer_bank.yaml` |
| `python -m copilot learn [--apply]` | Reply-rate analytics by role/score/company/source + conservative weight nudges |
| `python -m copilot health` | Collector health report (flags `degraded` / `failing` sources) |

---

## Chrome Extension (Everyday Browser Autofill + Full-JD Capture)

Use the included Manifest V3 extension in `extension/` directly inside your signed-in Chrome browser (for LinkedIn Easy Apply, Workday multi-step wizards, Greenhouse, Lever, Ashby, Naukri, Internshala, or any career portal):

1. Start the local server in Terminal:
   ```bash
   .venv/bin/python -m copilot dashboard --no-browser
   ```
2. Open Chrome → `chrome://extensions` → toggle **Developer mode** ON → click **Load unpacked** → select the `extension/` folder.
3. On any job posting or application form:
   - Click **Save Job & Full JD to Copilot** to capture the complete job description from your active tab (even on login-walled portals like LinkedIn/Naukri/Indeed) into SQLite and immediately score it.
   - Click **Autofill Current Step** to fill grounded profile/answer-bank fields, React/ARIA comboboxes, and tailored `.pdf`/`.docx` resume uploads, while highlighting `[REVIEW]` fields and **always stopping before Submit**.
   - On multi-step portals like Workday (`My Information` → `My Experience` → `Application Questions`), click **Next Step (Safe - Never Submits)** or click *Save & Continue* yourself, then click **Autofill Current Step** again on each screen.

---

## Free Daily Scheduling

### macOS (`launchd` — recommended, runs missed jobs after sleep)
Create `~/Library/LaunchAgents/com.jobcopilot.daily.plist`:
```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.jobcopilot.daily</string>
  <key>ProgramArguments</key>
  <array>
    <string>/Users/YOUR_USER/Desktop/JOB/.venv/bin/python</string>
    <string>-m</string>
    <string>copilot</string>
    <string>run</string>
  </array>
  <key>WorkingDirectory</key><string>/Users/YOUR_USER/Desktop/JOB</string>
  <key>StartCalendarInterval</key><dict><key>Hour</key><integer>9</integer><key>Minute</key><integer>0</integer></dict>
  <key>StandardOutPath</key><string>/Users/YOUR_USER/Desktop/JOB/data/launchd.out.log</string>
  <key>StandardErrorPath</key><string>/Users/YOUR_USER/Desktop/JOB/data/launchd.err.log</string>
</dict></plist>
```
Load it with `launchctl load ~/Library/LaunchAgents/com.jobcopilot.daily.plist`.

### Linux / macOS (`cron`)
```cron
0 9 * * * cd /path/to/JOB && /path/to/JOB/.venv/bin/python -m copilot run >> data/cron.log 2>&1
```

### Windows (Task Scheduler)
Create a Basic Task → Daily at 09:00 → Action: Start a program → Program: `C:\path\to\JOB\.venv\Scripts\python.exe`, Arguments: `-m copilot run`, Start in: `C:\path\to\JOB`.

### GitHub Actions (Digest-Only Caveat)
A scheduled workflow (`.github/workflows/daily.yml` on `schedule: - cron: '0 3 * * *'`) can run `python -m copilot run` for public ATS/RSS sources, **but** note the caveats: GitHub runners cannot open a visible browser for autofill, and your private `config.yaml`, `master_resume.yaml`, and SQLite `data/jobs.db` must never be committed to a public repo. Local scheduling (`launchd` / `cron` / Task Scheduler) is strongly recommended.

---

## Troubleshooting & Known Risks

- **IMAP authentication failed:** Ensure 2FA is enabled and you're using a 16-char Gmail App Password in `COPILOT_IMAP_PASSWORD` (not your regular login password).
- **Greenhouse/Lever/Ashby slug 404:** Some companies migrate boards or use a different slug. Check `python -m copilot health`—failing sources are isolated and never crash the rest of the run.
- **Playwright browser not found / CAPTCHA on live form:** Run `playwright install chromium`. If a live portal shows reCAPTCHA, hCaptcha, or Cloudflare Turnstile, Job Copilot reports it and leaves it for you to complete manually before clicking Submit.
- **Live site DOM drift:** Autofill is verified automatically against local mock HTML forms; live employer career portals change selectors frequently and custom questions vary per company, so always review flagged fields before submitting.
- **No-fabrication rejection:** If `copilot tailor` rejects an output, check `master_resume.yaml` to confirm the flagged skill, number, employer, or degree is legitimately listed there.

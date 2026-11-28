"""Visible Playwright application form autofill (Greenhouse, Lever, Ashby, Workday, generic)."""

from __future__ import annotations

from dataclasses import dataclass, field
import logging
from pathlib import Path
from typing import Any, Callable

from playwright.sync_api import sync_playwright

from copilot.autofill.answer_bank import AnswerBank, load_answer_bank, match_question
from copilot.browser_utils import find_chromium_executable
from copilot.config import AppConfig
from copilot.resume import MasterResume
from copilot.tailor.tailor import _call_ai_provider

logger = logging.getLogger("copilot.autofill")


@dataclass(frozen=True)
class AutofillFieldResult:
    field_label: str
    value: str
    status: str  # "filled" | "uploaded" | "flagged_review" | "skipped"
    selector: str
    source: str = ""
    reason: str = ""


@dataclass(frozen=True)
class AutofillReport:
    job_id: int
    url: str
    portal_type: str
    filled_count: int
    uploaded_resume: bool
    captcha_detected: bool
    stopped_before_submit: bool
    fields: list[AutofillFieldResult] = field(default_factory=list)
    flagged_fields: list[AutofillFieldResult] = field(default_factory=list)
    message: str = ""
    steps_completed: int = 1


def detect_portal_type(url: str, page_html: str = "") -> str:
    low_url = (url or "").lower()
    low_html = (page_html or "").lower()
    if "myworkdayjobs.com" in low_url or "workday.com" in low_url or "data-automation-id" in low_html:
        return "workday"
    if "greenhouse.io" in low_url or "job_application[" in low_html or 'id="application_form"' in low_html:
        return "greenhouse"
    if "lever.co" in low_url or "urls[linkedin]" in low_html or 'class="application-form"' in low_html:
        return "lever"
    if "ashbyhq.com" in low_url or "_systemfield_" in low_html or "data-ashby" in low_html:
        return "ashby"
    if "taleo.net" in low_url or "taleo" in low_html:
        return "taleo"
    if "icims.com" in low_url or "icims" in low_html:
        return "icims"
    if "successfactors" in low_url or "jobs2web" in low_url:
        return "successfactors"
    return "generic"


_INSPECT_FIELDS_JS = """() => {
  for (const oldEl of document.querySelectorAll('[data-copilot-idx]')) {
    oldEl.removeAttribute('data-copilot-idx');
  }
  const hasVisibleChain = (el, allowHiddenSelf) => {
    let cur = allowHiddenSelf ? el.parentElement : el;
    while (cur && cur.nodeType === 1) {
      const st = window.getComputedStyle(cur);
      if (st.display === 'none' || st.visibility === 'hidden') return false;
      cur = cur.parentElement;
    }
    return true;
  };
  const results = [];
  const seen = new Set();
  const candidates = [];

  for (const el of document.querySelectorAll('input, textarea, select')) {
    seen.add(el);
    candidates.push(el);
  }
  for (const el of document.querySelectorAll('[role="combobox"], [aria-haspopup="listbox"]')) {
    if (seen.has(el)) continue;
    const innerInput = el.querySelector('input:not([type="hidden"])');
    if (innerInput && seen.has(innerInput)) continue;
    seen.add(el);
    candidates.push(el);
  }

  let idx = 0;
  for (const el of candidates) {
    const tag = el.tagName.toLowerCase();
    const rawType = (el.getAttribute('type') || '').toLowerCase();
    const role = (el.getAttribute('role') || '').toLowerCase();
    const ariaPopup = (el.getAttribute('aria-haspopup') || '').toLowerCase();
    const ariaAuto = (el.getAttribute('aria-autocomplete') || '').toLowerCase();
    const isCombobox = (
      role === 'combobox' ||
      ariaPopup === 'listbox' ||
      ariaAuto === 'list' ||
      /^react-select-/i.test(el.id || '') ||
      Boolean(tag === 'input' && el.closest('[role="combobox"]'))
    );
    const type = isCombobox
      ? 'combobox'
      : (rawType || (tag === 'select' ? 'select' : tag === 'textarea' ? 'textarea' : 'text'));
    if (['hidden', 'submit', 'button', 'reset', 'image'].includes(type)) continue;
    if (!hasVisibleChain(el, type === 'file')) continue;

    el.setAttribute('data-copilot-idx', String(idx));
    const selector = `[data-copilot-idx="${idx}"]`;
    idx += 1;

    let labelText = '';
    if (el.id) {
      const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (lbl) labelText = lbl.innerText.trim();
    }
    if (!labelText) {
      const labelledBy = (el.getAttribute('aria-labelledby') || '').trim();
      if (labelledBy) {
        const parts = labelledBy
          .split(/\\s+/)
          .map(id => document.getElementById(id))
          .filter(Boolean)
          .map(node => node.innerText.trim())
          .filter(Boolean);
        if (parts.length) labelText = parts.join(' ');
      }
    }
    if (!labelText) {
      const parentLabel = el.closest('label');
      if (parentLabel) labelText = parentLabel.innerText.trim();
    }
    if (!labelText) {
      const container = el.closest('[data-automation-id^="formField"], .field, .application-question, .form-group, .question, fieldset, div');
      if (container) {
        const lblEl = container.querySelector('label, legend, [data-automation-id*="label"], .label, .question-title');
        if (lblEl && !lblEl.contains(el)) labelText = lblEl.innerText.trim();
      }
    }

    const options = tag === 'select'
      ? Array.from(el.options).map(o => ({ value: o.value, text: (o.textContent || '').trim() }))
      : [];

    results.push({
      selector,
      tag,
      type,
      isCombobox,
      name: el.getAttribute('name') || '',
      id: el.id || '',
      placeholder: el.getAttribute('placeholder') || '',
      ariaLabel: el.getAttribute('aria-label') || '',
      dataAutomationId: el.getAttribute('data-automation-id') || '',
      accept: el.getAttribute('accept') || '',
      required: el.hasAttribute('required') || el.getAttribute('aria-required') === 'true',
      labelText,
      options,
    });
  }
  return results;
}"""

_FIND_NEXT_BUTTON_JS = """() => {
  for (const oldEl of document.querySelectorAll('[data-copilot-next]')) {
    oldEl.removeAttribute('data-copilot-next');
  }
  const buttons = document.querySelectorAll('button, input[type="button"], input[type="submit"], [role="button"]');
  for (const el of buttons) {
    if (el.disabled || el.getAttribute('aria-disabled') === 'true') continue;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') continue;
    if (el.offsetParent === null && style.position !== 'fixed') continue;

    const text = (el.innerText || el.value || el.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim();
    const low = text.toLowerCase();
    const autoId = (el.getAttribute('data-automation-id') || '').toLowerCase();

    // STRICT SAFETY GUARD: never click anything that submits, applies, or goes backward.
    if (/\\b(submit|apply|send application|withdraw|back|previous|cancel)\\b/.test(low)) continue;
    if (/submit|apply/.test(autoId)) continue;

    const isNextText = /^(next|continue|save\\s*(?:&|and)\\s*continue|next step)$/.test(low);
    const isNextAuto = (
      autoId === 'pagefooternextbutton' ||
      autoId.includes('nextbutton') ||
      autoId.includes('saveandcontinue')
    );
    if (isNextText || isNextAuto) {
      el.setAttribute('data-copilot-next', '1');
      return { selector: '[data-copilot-next="1"]', text: text || autoId };
    }
  }
  return null;
}"""

_LIST_COMBOBOX_OPTIONS_JS = """() => {
  for (const oldEl of document.querySelectorAll('[data-copilot-opt]')) {
    oldEl.removeAttribute('data-copilot-opt');
  }
  const isShown = (el) => {
    let cur = el;
    while (cur && cur.nodeType === 1) {
      const st = window.getComputedStyle(cur);
      if (st.display === 'none' || st.visibility === 'hidden') return false;
      cur = cur.parentElement;
    }
    return true;
  };
  const opts = [];
  let idx = 0;
  const nodes = document.querySelectorAll(
    '[role="option"], [data-automation-id="promptOption"], [id*="react-select-"][id*="-option-"]'
  );
  for (const el of nodes) {
    if (!isShown(el)) continue;
    const text = (el.innerText || el.textContent || '').trim();
    if (!text) continue;
    el.setAttribute('data-copilot-opt', String(idx));
    opts.push({ value: String(idx), text });
    idx += 1;
  }
  return opts;
}"""

_CAPTCHA_JS = """() => {
  return Boolean(
    document.querySelector('iframe[src*="recaptcha"], iframe[src*="hcaptcha"], iframe[src*="turnstile"], .cf-turnstile, [data-sitekey]')
  );
}"""


def _choose_select_option(answer: str, options: list[dict[str, str]]) -> str | None:
    ans_low = answer.strip().lower()
    if not ans_low:
        return None
    # Exact match first
    for opt in options:
        if not opt["value"] and not opt["text"]:
            continue
        if opt["text"].lower() == ans_low or opt["value"].lower() == ans_low:
            return opt["value"]
    # Yes/No semantic match
    if ans_low.startswith("yes"):
        for opt in options:
            if opt["text"].lower().startswith("yes") or opt["value"].lower() in {"yes", "true", "1"}:
                return opt["value"]
    if ans_low.startswith("no"):
        for opt in options:
            if opt["text"].lower().startswith("no") or opt["value"].lower() in {"no", "false", "0"}:
                return opt["value"]
    # Substring match
    for opt in options:
        if not opt["value"] and not opt["text"]:
            continue
        if ans_low in opt["text"].lower() or opt["text"].lower() in ans_low:
            return opt["value"]
    return None


def _pick_resume_file(
    accept: str, pdf_file: Path | None, docx_file: Path
) -> tuple[Path, str]:
    """Choose .pdf by default unless the file input explicitly restricts to Word (.docx/.doc)."""
    low = (accept or "").lower()
    if pdf_file and pdf_file.exists():
        wants_word_only = (
            ".doc" in low or "wordprocessingml" in low or "msword" in low
        ) and ".pdf" not in low
        if wants_word_only:
            return docx_file, "tailored_docx"
        return pdf_file, "tailored_pdf"
    return docx_file, "tailored_docx"


def _fill_combobox(page: Any, ctrl: dict[str, Any], answer: str) -> tuple[bool, str, str]:
    """Interact with a custom ARIA / React-Select / Workday combobox and select a grounded option."""
    if not answer.strip():
        return False, "", "Combobox option needs manual selection"
    loc = page.locator(ctrl["selector"])
    loc.click()
    page.wait_for_timeout(120)

    options = page.evaluate(_LIST_COMBOBOX_OPTIONS_JS)
    if not options:
        if ctrl["tag"] == "input":
            loc.fill("")
            loc.press_sequentially(answer.strip(), delay=10)
        else:
            page.keyboard.type(answer.strip(), delay=10)
        page.wait_for_timeout(150)
        options = page.evaluate(_LIST_COMBOBOX_OPTIONS_JS)

    if options:
        opt_idx = _choose_select_option(answer, options)
        if opt_idx is not None:
            matched_text = next(
                (o["text"] for o in options if o["value"] == opt_idx), answer
            )
            page.locator(f'[data-copilot-opt="{opt_idx}"]').first.click()
            page.wait_for_timeout(100)
            return True, matched_text, ""

    page.keyboard.press("Escape")
    page.wait_for_timeout(60)
    return False, "", "Combobox option needs manual selection"


def autofill_application(
    *,
    job_row: dict[str, Any],
    resume_docx_path: str | Path,
    cover_note: str,
    master: MasterResume,
    cfg: AppConfig,
    bank: AnswerBank | None = None,
    headless: bool = False,
    wait_for_user: bool = True,
    input_fn: Callable[[str], str] = input,
    ai_fn: Callable[[str], str | None] | None = None,
    resume_pdf_path: str | Path | None = None,
    max_steps: int = 5,
) -> AutofillReport:
    """Open application URL in Playwright, fill multi-step forms/upload resume, and stop before Submit."""
    url = str(job_row.get("apply_url") or "").strip()
    if not url:
        raise ValueError("Job has no apply_url.")
    resume_file = Path(resume_docx_path)
    if not resume_file.exists():
        raise FileNotFoundError(f"Resume .docx not found: {resume_file}")
    pdf_file = Path(resume_pdf_path) if resume_pdf_path else None
    if pdf_file is not None and not pdf_file.exists():
        pdf_file = None

    ans_bank = bank or load_answer_bank(cfg.paths.answer_bank_path)
    profile_dir = cfg.paths.browser_profile_dir
    profile_dir.mkdir(parents=True, exist_ok=True)
    effective_ai = ai_fn or (
        (lambda prompt: _call_ai_provider(prompt, cfg)) if cfg.ai.provider != "none" else None
    )

    fields_log: list[AutofillFieldResult] = []
    flagged: list[AutofillFieldResult] = []
    uploaded_resume = False
    captcha_detected = False
    portal_type = "generic"
    steps_completed = 0

    with sync_playwright() as p:
        exec_path = find_chromium_executable(p.chromium.executable_path)
        launch_kwargs: dict[str, Any] = {
            "user_data_dir": str(profile_dir),
            "headless": headless,
        }
        if exec_path:
            launch_kwargs["executable_path"] = exec_path

        context = p.chromium.launch_persistent_context(**launch_kwargs)
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=30_000)
            page.wait_for_timeout(400)

            html_snapshot = page.content()
            portal_type = detect_portal_type(page.url, html_snapshot)

            prev_signature = ""
            total_steps_budget = max(1, int(max_steps))

            for step in range(total_steps_budget):
                if bool(page.evaluate(_CAPTCHA_JS)):
                    captcha_detected = True

                controls = page.evaluate(_INSPECT_FIELDS_JS)
                signature = "|".join(
                    f"{c['tag']}:{c['type']}:{c['name']}:{c['id']}:{c['labelText']}:{c.get('dataAutomationId', '')}"
                    for c in controls
                )
                if step > 0 and signature == prev_signature:
                    break
                prev_signature = signature
                steps_completed = step + 1

                for ctrl in controls:
                    selector = ctrl["selector"]
                    tag = ctrl["tag"]
                    ftype = ctrl["type"]
                    label = (
                        ctrl["labelText"]
                        or ctrl["ariaLabel"]
                        or ctrl["placeholder"]
                        or ctrl.get("dataAutomationId")
                        or ctrl["name"]
                        or ctrl["id"]
                        or selector
                    )
                    hint_key = " ".join(
                        x
                        for x in (
                            ctrl["labelText"],
                            ctrl["ariaLabel"],
                            ctrl["placeholder"],
                            ctrl.get("dataAutomationId", ""),
                            ctrl["name"],
                            ctrl["id"],
                        )
                        if x
                    ).lower()

                    # 1. File upload (prefer .pdf unless input restricts to .docx)
                    if ftype == "file":
                        if "cover" in hint_key:
                            item = AutofillFieldResult(
                                label, "", "skipped", selector, reason="Optional cover letter file upload"
                            )
                            fields_log.append(item)
                            continue
                        chosen_path, chosen_source = _pick_resume_file(
                            ctrl.get("accept", ""), pdf_file, resume_file
                        )
                        page.locator(selector).set_input_files(str(chosen_path))
                        uploaded_resume = True
                        fields_log.append(
                            AutofillFieldResult(
                                label, chosen_path.name, "uploaded", selector, source=chosen_source
                            )
                        )
                        continue

                    # 2. Cover note / additional comments textarea
                    if tag == "textarea" and any(
                        k in hint_key for k in ("cover letter", "cover note", "additional information", "anything else")
                    ):
                        if cover_note.strip():
                            page.locator(selector).fill(cover_note.strip())
                            fields_log.append(
                                AutofillFieldResult(
                                    label, "<cover_note>", "filled", selector, source="cover_note"
                                )
                            )
                            continue

                    # 3. Grounded question matching (include Workday data-automation-id)
                    question_query = " ".join(
                        x
                        for x in (label, ctrl.get("dataAutomationId", ""), ctrl["name"], ctrl["placeholder"])
                        if x
                    )
                    draft = match_question(
                        question_query,
                        job_row=job_row,
                        master=master,
                        cfg=cfg,
                        bank=ans_bank,
                        ai_fn=effective_ai,
                    )

                    # 4. Custom ARIA / React-Select / Workday combobox
                    if ftype == "combobox" or ctrl.get("isCombobox"):
                        if draft.answer:
                            ok, chosen_text, fail_reason = _fill_combobox(page, ctrl, draft.answer)
                            if ok:
                                status = "filled" if draft.confident else "flagged_review"
                                res = AutofillFieldResult(
                                    label, chosen_text, status, selector, source=draft.source, reason=draft.reason
                                )
                                fields_log.append(res)
                                if status == "flagged_review":
                                    flagged.append(res)
                                continue
                            res = AutofillFieldResult(
                                label,
                                "",
                                "flagged_review",
                                selector,
                                source=draft.source,
                                reason=draft.reason or fail_reason,
                            )
                            fields_log.append(res)
                            flagged.append(res)
                            continue
                        res = AutofillFieldResult(
                            label,
                            "",
                            "flagged_review",
                            selector,
                            source=draft.source,
                            reason=draft.reason or "Combobox option needs manual selection",
                        )
                        fields_log.append(res)
                        flagged.append(res)
                        continue

                    if tag == "select":
                        if draft.answer:
                            opt_val = _choose_select_option(draft.answer, ctrl.get("options") or [])
                            if opt_val is not None:
                                page.locator(selector).select_option(opt_val)
                                status = "filled" if draft.confident else "flagged_review"
                                res = AutofillFieldResult(
                                    label, draft.answer, status, selector, source=draft.source, reason=draft.reason
                                )
                                fields_log.append(res)
                                if status == "flagged_review":
                                    flagged.append(res)
                                continue
                        res = AutofillFieldResult(
                            label,
                            "",
                            "flagged_review",
                            selector,
                            source=draft.source,
                            reason=draft.reason or "Dropdown option needs manual selection",
                        )
                        fields_log.append(res)
                        flagged.append(res)
                        continue

                    if ftype in {"checkbox", "radio"}:
                        res = AutofillFieldResult(
                            label, "", "flagged_review", selector, reason="Checkbox/radio requires manual review"
                        )
                        fields_log.append(res)
                        flagged.append(res)
                        continue

                    if draft.answer and draft.confident:
                        page.locator(selector).fill(draft.answer)
                        fields_log.append(
                            AutofillFieldResult(
                                label, draft.answer, "filled", selector, source=draft.source
                            )
                        )
                    elif draft.answer and not draft.confident:
                        page.locator(selector).fill(draft.answer)
                        res = AutofillFieldResult(
                            label,
                            draft.answer,
                            "flagged_review",
                            selector,
                            source=draft.source,
                            reason=draft.reason or "Please review drafted answer",
                        )
                        fields_log.append(res)
                        flagged.append(res)
                    else:
                        res = AutofillFieldResult(
                            label,
                            "",
                            "flagged_review",
                            selector,
                            source=draft.source,
                            reason=draft.reason or "Uncertain question — left blank for review",
                        )
                        fields_log.append(res)
                        flagged.append(res)

                if step + 1 >= total_steps_budget:
                    break
                next_btn = page.evaluate(_FIND_NEXT_BUTTON_JS)
                if not next_btn:
                    break
                page.locator(next_btn["selector"]).click()
                page.wait_for_timeout(350)
                portal_type = detect_portal_type(page.url, page.content())

            # NEVER click Submit — human approves and clicks Submit manually.
            if wait_for_user and not headless:
                print("\n=== AUTOFILL COMPLETE (STOPPED BEFORE SUBMIT) ===")
                print(
                    f"Portal: {portal_type} | Steps: {steps_completed} | "
                    f"Filled: {sum(1 for f in fields_log if f.status == 'filled')} | "
                    f"Resume uploaded: {uploaded_resume}"
                )
                if captcha_detected:
                    print("CAPTCHA detected on page — please complete it manually in the browser.")
                if flagged:
                    print("Fields flagged for your review:")
                    for fl in flagged:
                        print(f"  - {fl.field_label}: {fl.reason}")
                input_fn("Inspect the browser form, submit manually if ready, then press Enter to close...")
        finally:
            context.close()

    filled_count = sum(1 for f in fields_log if f.status == "filled")
    return AutofillReport(
        job_id=int(job_row.get("id") or 0),
        url=url,
        portal_type=portal_type,
        filled_count=filled_count,
        uploaded_resume=uploaded_resume,
        captcha_detected=captcha_detected,
        stopped_before_submit=True,
        fields=fields_log,
        flagged_fields=flagged,
        message=(
            f"Filled {filled_count} fields across {steps_completed} step(s) on {portal_type} form; "
            f"flagged {len(flagged)} for review; stopped before Submit."
        ),
        steps_completed=steps_completed,
    )

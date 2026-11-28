(() => {
  if (window.__copilotContentInstalled) {
    return;
  }
  window.__copilotContentInstalled = true;

  function setNativeValue(el, value) {
    const proto =
      el.tagName === "TEXTAREA"
        ? window.HTMLTextAreaElement.prototype
        : window.HTMLInputElement.prototype;
    const descriptor = Object.getOwnPropertyDescriptor(proto, "value");
    if (descriptor && descriptor.set) {
      descriptor.set.call(el, value);
    } else {
      el.value = value;
    }
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
    el.dispatchEvent(new Event("blur", { bubbles: true }));
  }

  function resolveLabelText(el) {
    if (el.id) {
      try {
        const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
        if (lbl && lbl.innerText.trim()) return lbl.innerText.trim();
      } catch {
        // Ignore invalid IDs for CSS.escape edge cases
      }
    }
    const labelledBy = (el.getAttribute("aria-labelledby") || "").trim();
    if (labelledBy) {
      const text = labelledBy
        .split(/\s+/)
        .map((id) => document.getElementById(id))
        .filter(Boolean)
        .map((node) => node.innerText.trim())
        .filter(Boolean)
        .join(" ");
      if (text) return text;
    }
    const parentLabel = el.closest("label");
    if (parentLabel && parentLabel.innerText.trim()) {
      return parentLabel.innerText.trim();
    }
    const container = el.closest(
      '[data-automation-id^="formField"], .field, .application-question, .form-group, .question, fieldset, div'
    );
    if (container) {
      const lblEl = container.querySelector(
        'label, legend, [data-automation-id*="label"], .label, .question-title'
      );
      if (lblEl && !lblEl.contains(el) && lblEl.innerText.trim()) {
        return lblEl.innerText.trim();
      }
    }
    return "";
  }

  function isRenderedVisible(el, allowHiddenSelf) {
    let cur = allowHiddenSelf ? el.parentElement : el;
    while (cur && cur.nodeType === 1) {
      const st = window.getComputedStyle(cur);
      if (st.display === "none" || st.visibility === "hidden") {
        return false;
      }
      cur = cur.parentElement;
    }
    return true;
  }

  function collectFormFields() {
    for (const oldEl of document.querySelectorAll("[data-copilot-ext-idx]")) {
      oldEl.removeAttribute("data-copilot-ext-idx");
    }
    const seen = new Set();
    const candidates = [];
    for (const el of document.querySelectorAll("input, textarea, select")) {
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

    const fields = [];
    let idx = 0;
    for (const el of candidates) {
      const tag = el.tagName.toLowerCase();
      const rawType = (el.getAttribute("type") || "").toLowerCase();
      const role = (el.getAttribute("role") || "").toLowerCase();
      const ariaPopup = (el.getAttribute("aria-haspopup") || "").toLowerCase();
      const ariaAuto = (el.getAttribute("aria-autocomplete") || "").toLowerCase();
      const isCombobox =
        role === "combobox" ||
        ariaPopup === "listbox" ||
        ariaAuto === "list" ||
        /^react-select-/i.test(el.id || "") ||
        Boolean(tag === "input" && el.closest('[role="combobox"]'));
      const type = isCombobox
        ? "combobox"
        : rawType || (tag === "select" ? "select" : tag === "textarea" ? "textarea" : "text");

      if (["hidden", "submit", "button", "reset", "image"].includes(type)) continue;
      if (!isRenderedVisible(el, type === "file")) {
        continue;
      }

      el.setAttribute("data-copilot-ext-idx", String(idx));
      const selector = `[data-copilot-ext-idx="${idx}"]`;
      idx += 1;

      const options =
        tag === "select"
          ? Array.from(el.options).map((o) => ({
              value: o.value,
              text: (o.textContent || "").trim(),
            }))
          : [];

      fields.push({
        selector,
        tag,
        type,
        isCombobox,
        name: el.getAttribute("name") || "",
        id: el.id || "",
        placeholder: el.getAttribute("placeholder") || "",
        ariaLabel: el.getAttribute("aria-label") || "",
        dataAutomationId: el.getAttribute("data-automation-id") || "",
        accept: el.getAttribute("accept") || "",
        labelText: resolveLabelText(el),
        options,
      });
    }
    return fields;
  }

  function extractJsonLdJobPosting() {
    const scripts = document.querySelectorAll('script[type="application/ld+json"]');
    for (const script of scripts) {
      try {
        const parsed = JSON.parse(script.textContent || "");
        const stack = Array.isArray(parsed) ? [...parsed] : [parsed];
        while (stack.length > 0) {
          const item = stack.shift();
          if (!item || typeof item !== "object") continue;
          if (Array.isArray(item["@graph"])) {
            stack.push(...item["@graph"]);
          }
          const t = item["@type"];
          if (t === "JobPosting" || (Array.isArray(t) && t.includes("JobPosting"))) {
            return item;
          }
        }
      } catch {
        // Ignore malformed JSON-LD blocks
      }
    }
    return null;
  }

  function firstText(selectors) {
    for (const sel of selectors) {
      const node = document.querySelector(sel);
      if (node && node.innerText && node.innerText.trim()) {
        return node.innerText.trim();
      }
    }
    return "";
  }

  function extractActiveTabJob() {
    const ld = extractJsonLdJobPosting();
    let title = (ld && typeof ld.title === "string" ? ld.title : "").trim();
    let company =
      ld && ld.hiringOrganization && typeof ld.hiringOrganization.name === "string"
        ? ld.hiringOrganization.name.trim()
        : "";
    let location = "";
    if (ld && ld.jobLocation) {
      const locObj = Array.isArray(ld.jobLocation) ? ld.jobLocation[0] : ld.jobLocation;
      const addr = locObj && locObj.address;
      if (addr && typeof addr === "object") {
        location = [addr.addressLocality, addr.addressRegion, addr.addressCountry]
          .filter(Boolean)
          .join(", ");
      }
    }
    let description = "";
    if (ld && typeof ld.description === "string") {
      const tmp = document.createElement("div");
      tmp.innerHTML = ld.description;
      description = (tmp.innerText || tmp.textContent || "").trim();
    }

    if (!title) {
      title = firstText([
        ".job-details-jobs-unified-top-card__job-title h1",
        ".jobs-unified-top-card__job-title",
        ".jd-header-title",
        '[data-automation-id="jobPostingHeader"]',
        "main h1",
        "h1",
      ]);
    }
    if (!company) {
      company = firstText([
        ".job-details-jobs-unified-top-card__company-name a",
        ".job-details-jobs-unified-top-card__company-name",
        ".jd-header-comp-name a",
        ".jd-header-comp-name",
        '[data-automation-id="company"]',
      ]);
      if (!company) {
        const ogSite = document.querySelector('meta[property="og:site_name"]');
        company = ogSite ? String(ogSite.getAttribute("content") || "").trim() : "";
      }
      if (!company) {
        company = window.location.hostname.replace(/^www\./, "");
      }
    }
    if (!location) {
      location = firstText([
        ".job-details-jobs-unified-top-card__primary-description-container",
        ".jobs-unified-top-card__bullet",
        '[class*="location"]',
        '[data-automation-id="locations"]',
      ]);
    }
    if (!description) {
      description = firstText([
        ".jobs-description__content",
        ".jobs-box__html-content",
        ".dang-inner-html",
        '[data-automation-id="jobPostingDescription"]',
        "main article",
        "main",
        "article",
      ]);
    }
    if (!description && document.body) {
      description = (document.body.innerText || "").slice(0, 12000).trim();
    }

    return {
      url: window.location.href,
      title: title || document.title || "Untitled Job",
      company: company || window.location.hostname,
      location: location.slice(0, 200),
      description: description.slice(0, 25000),
    };
  }

  function markForReview(el, reason) {
    el.style.outline = "2px solid #f59e0b";
    el.style.outlineOffset = "2px";
    el.setAttribute("data-copilot-review", reason || "Needs review");
    el.title = `Job Copilot [REVIEW]: ${reason || "Check value before Submit"}`;
  }

  function clearReviewMark(el) {
    if (el.hasAttribute("data-copilot-review")) {
      el.style.outline = "2px solid #16a34a";
      el.style.outlineOffset = "1px";
      el.removeAttribute("data-copilot-review");
    }
  }

  function chooseMatchingOptionText(answer, options) {
    const ansLow = String(answer || "").trim().toLowerCase();
    if (!ansLow) return null;
    for (const opt of options) {
      const txt = opt.text.toLowerCase();
      if (!txt) continue;
      if (txt === ansLow) return opt;
    }
    if (ansLow.startsWith("yes")) {
      const hit = options.find((o) => o.text.toLowerCase().startsWith("yes"));
      if (hit) return hit;
    }
    if (ansLow.startsWith("no")) {
      const hit = options.find((o) => o.text.toLowerCase().startsWith("no"));
      if (hit) return hit;
    }
    for (const opt of options) {
      const txt = opt.text.toLowerCase();
      if (!txt) continue;
      if (ansLow.includes(txt) || txt.includes(ansLow)) return opt;
    }
    return null;
  }

  async function sleep(ms) {
    await new Promise((resolve) => setTimeout(resolve, ms));
  }

  async function fillComboboxElement(el, answer) {
    if (!answer) return false;
    el.focus();
    el.click();
    await sleep(140);

    const gatherVisibleOptions = () => {
      const nodes = document.querySelectorAll(
        '[role="option"], [data-automation-id="promptOption"], [id*="react-select-"][id*="-option-"]'
      );
      const list = [];
      for (const node of nodes) {
        if (!isRenderedVisible(node, false)) continue;
        const text = (node.innerText || node.textContent || "").trim();
        if (text) list.push({ node, text });
      }
      return list;
    };

    let options = gatherVisibleOptions();
    if (options.length === 0 && el.tagName.toLowerCase() === "input") {
      setNativeValue(el, answer);
      await sleep(180);
      options = gatherVisibleOptions();
    }

    const match = chooseMatchingOptionText(answer, options);
    if (match) {
      match.node.click();
      await sleep(100);
      return true;
    }

    el.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    return false;
  }

  function attachBase64File(fileInput, resumeFile) {
    if (!resumeFile || !resumeFile.base64) return false;
    try {
      const bin = atob(resumeFile.base64);
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i += 1) {
        bytes[i] = bin.charCodeAt(i);
      }
      const file = new File([bytes], resumeFile.filename || "resume.pdf", {
        type: resumeFile.mimeType || "application/pdf",
      });
      const dt = new DataTransfer();
      dt.items.add(file);
      fileInput.files = dt.files;
      fileInput.dispatchEvent(new Event("change", { bubbles: true }));
      return fileInput.files && fileInput.files.length > 0;
    } catch {
      return false;
    }
  }

  async function applyAutofillResults(results, resumeFile) {
    let filledCount = 0;
    let uploadedResume = false;
    const flagged = [];

    for (const item of results || []) {
      const el = item.selector ? document.querySelector(item.selector) : null;
      if (!el) continue;

      if (item.action === "skip") continue;

      if (item.action === "upload_resume") {
        if (resumeFile && attachBase64File(el, resumeFile)) {
          uploadedResume = true;
          clearReviewMark(el);
        } else {
          const msg = item.reason || "Attach your tailored resume file manually";
          markForReview(el, msg);
          flagged.push({ label: item.label, reason: msg });
        }
        continue;
      }

      if (item.action === "flag" || !item.answer) {
        markForReview(el, item.reason || "Uncertain field - review manually");
        flagged.push({ label: item.label, reason: item.reason || "Needs manual input" });
        continue;
      }

      const tag = el.tagName.toLowerCase();
      const role = (el.getAttribute("role") || "").toLowerCase();
      const isCombobox =
        role === "combobox" ||
        (el.getAttribute("aria-haspopup") || "").toLowerCase() === "listbox" ||
        /^react-select-/i.test(el.id || "") ||
        Boolean(tag === "input" && el.closest('[role="combobox"]'));

      if (isCombobox) {
        const ok = await fillComboboxElement(el, item.answer);
        if (ok && item.confident) {
          filledCount += 1;
          clearReviewMark(el);
        } else if (ok) {
          markForReview(el, item.reason || "Drafted answer - review before Submit");
          flagged.push({ label: item.label, reason: item.reason || "Review drafted option" });
        } else {
          markForReview(el, "Combobox option needs manual selection");
          flagged.push({ label: item.label, reason: "Combobox option needs manual selection" });
        }
        continue;
      }

      if (tag === "select") {
        if (item.selected_option !== null && item.selected_option !== undefined) {
          el.value = item.selected_option;
          el.dispatchEvent(new Event("change", { bubbles: true }));
          if (item.confident) {
            filledCount += 1;
            clearReviewMark(el);
          } else {
            markForReview(el, item.reason || "Review selected option");
            flagged.push({ label: item.label, reason: item.reason || "Review selected option" });
          }
        } else {
          markForReview(el, item.reason || "Dropdown option needs manual selection");
          flagged.push({ label: item.label, reason: item.reason || "Select manually" });
        }
        continue;
      }

      setNativeValue(el, item.answer);
      if (item.confident) {
        filledCount += 1;
        clearReviewMark(el);
      } else {
        markForReview(el, item.reason || "AI/template draft - verify before Submit");
        flagged.push({ label: item.label, reason: item.reason || "Verify drafted answer" });
      }
    }

    return {
      filledCount,
      uploadedResume,
      flagged,
      stoppedBeforeSubmit: true,
    };
  }

  function clickSafeNextButton() {
    const buttons = document.querySelectorAll(
      'button, input[type="button"], input[type="submit"], [role="button"]'
    );
    for (const el of buttons) {
      if (el.disabled || el.getAttribute("aria-disabled") === "true") continue;
      const st = window.getComputedStyle(el);
      if (st.display === "none" || st.visibility === "hidden") continue;
      if (el.offsetParent === null && st.position !== "fixed") continue;

      const text = (el.innerText || el.value || el.getAttribute("aria-label") || "")
        .replace(/\s+/g, " ")
        .trim();
      const low = text.toLowerCase();
      const autoId = (el.getAttribute("data-automation-id") || "").toLowerCase();

      // NEVER click anything that submits, applies, or goes backward.
      if (/\b(submit|apply|send application|withdraw|back|previous|cancel)\b/.test(low)) continue;
      if (/submit|apply/.test(autoId)) continue;

      const isNextText = /^(next|continue|save\s*(?:&|and)\s*continue|next step)$/.test(low);
      const isNextAuto =
        autoId === "pagefooternextbutton" ||
        autoId.includes("nextbutton") ||
        autoId.includes("saveandcontinue");
      if (isNextText || isNextAuto) {
        el.click();
        return { clicked: true, label: text || autoId };
      }
    }
    return { clicked: false, label: "" };
  }

  chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
    (async () => {
      try {
        if (message.type === "COPILOT_COLLECT_FIELDS") {
          const job = extractActiveTabJob();
          const fields = collectFormFields();
          sendResponse({
            ok: true,
            payload: {
              url: window.location.href,
              title: job.title,
              company: job.company,
              location: job.location,
              description: job.description,
              page_html: document.documentElement
                ? document.documentElement.outerHTML.slice(0, 20000)
                : "",
              fields,
            },
          });
          return;
        }

        if (message.type === "COPILOT_APPLY_AUTOFILL") {
          const summary = await applyAutofillResults(message.results, message.resumeFile);
          sendResponse({ ok: true, summary });
          return;
        }

        if (message.type === "COPILOT_EXTRACT_JOB") {
          const job = extractActiveTabJob();
          sendResponse({ ok: true, job });
          return;
        }

        if (message.type === "COPILOT_NEXT_STEP") {
          const res = clickSafeNextButton();
          sendResponse({ ok: true, ...res });
          return;
        }

        sendResponse({ ok: false, error: `Unknown content message: ${message.type}` });
      } catch (err) {
        sendResponse({ ok: false, error: err instanceof Error ? err.message : String(err) });
      }
    })();
    return true;
  });
})();

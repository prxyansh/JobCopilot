async function sendRuntimeMessage(message) {
  return await chrome.runtime.sendMessage(message);
}

async function getActiveTab() {
  const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
  return tabs[0] || null;
}

async function sendTabMessageWithInject(tabId, message) {
  try {
    return await chrome.tabs.sendMessage(tabId, message);
  } catch {
    await chrome.scripting.executeScript({
      target: { tabId },
      files: ["content.js"],
    });
    return await chrome.tabs.sendMessage(tabId, message);
  }
}

function showResult(text, flaggedItems) {
  const card = document.getElementById("resultCard");
  const summary = document.getElementById("resultSummary");
  const list = document.getElementById("reviewList");
  card.classList.remove("hidden");
  summary.textContent = text;
  list.replaceChildren();
  for (const item of flaggedItems || []) {
    const li = document.createElement("li");
    li.textContent = `[REVIEW] ${item.label}: ${item.reason}`;
    list.appendChild(li);
  }
}

async function refreshStatus() {
  const badge = document.getElementById("connBadge");
  const jobSummary = document.getElementById("jobSummary");
  const serverInput = document.getElementById("serverInput");

  const tab = await getActiveTab();
  const res = await sendRuntimeMessage({
    type: "FETCH_PROFILE",
    tabUrl: tab ? tab.url || "" : "",
  });

  if (!res || !res.ok) {
    badge.textContent = "Offline";
    badge.className = "badge warn";
    jobSummary.textContent =
      "Start the local dashboard first: .venv/bin/python -m copilot dashboard --no-browser";
    return;
  }

  serverInput.value = res.serverUrl || "http://127.0.0.1:8765";
  badge.textContent = "Local Connected";
  badge.className = "badge ok";

  const data = res.data || {};
  const profile = data.profile || {};
  const matched = data.matched_job;
  if (matched) {
    const scoreStr = matched.score !== null && matched.score !== undefined ? `${matched.score}/100` : "unscored";
    const artStr = matched.has_resume_pdf
      ? "Tailored PDF ready"
      : matched.has_resume_docx
        ? "Tailored DOCX ready"
        : "No tailored resume yet (will use profile answers)";
    jobSummary.textContent = `#${matched.id} ${matched.title} @ ${matched.company} (${scoreStr}) - ${artStr}`;
  } else {
    jobSummary.textContent = `Ready as ${profile.name || "Candidate"}. Page not yet in SQLite - you can still autofill or capture JD.`;
  }
}

document.addEventListener("DOMContentLoaded", async () => {
  const autofillBtn = document.getElementById("autofillBtn");
  const nextStepBtn = document.getElementById("nextStepBtn");
  const captureBtn = document.getElementById("captureBtn");
  const serverInput = document.getElementById("serverInput");
  const useAiCheckbox = document.getElementById("useAiCheckbox");

  await refreshStatus();

  serverInput.addEventListener("change", async () => {
    await sendRuntimeMessage({ type: "SET_CONFIG", serverUrl: serverInput.value });
    await refreshStatus();
  });

  autofillBtn.addEventListener("click", async () => {
    autofillBtn.disabled = true;
    try {
      const tab = await getActiveTab();
      if (!tab || !tab.id) {
        showResult("No active browser tab found.", []);
        return;
      }
      const scraped = await sendTabMessageWithInject(tab.id, {
        type: "COPILOT_COLLECT_FIELDS",
      });
      if (!scraped || !scraped.ok) {
        showResult(scraped ? scraped.error : "Could not inspect fields on this page.", []);
        return;
      }
      const payload = {
        ...scraped.payload,
        use_ai: Boolean(useAiCheckbox.checked),
      };
      const matched = await sendRuntimeMessage({
        type: "MATCH_AND_FETCH_RESUME",
        payload,
      });
      if (!matched || !matched.ok) {
        showResult(matched ? matched.error : "Local dashboard unreachable.", []);
        return;
      }
      const applied = await sendTabMessageWithInject(tab.id, {
        type: "COPILOT_APPLY_AUTOFILL",
        results: matched.data.results || [],
        resumeFile: matched.resumeFile || null,
      });
      if (!applied || !applied.ok) {
        showResult(applied ? applied.error : "Failed applying values in page.", []);
        return;
      }
      const s = applied.summary;
      showResult(
        `Portal: ${matched.data.portal_type} | Filled: ${s.filledCount} | Resume attached: ${s.uploadedResume ? "Yes" : "No"} | Flagged: ${(s.flagged || []).length} (stopped before Submit).`,
        s.flagged || []
      );
    } finally {
      autofillBtn.disabled = false;
    }
  });

  nextStepBtn.addEventListener("click", async () => {
    const tab = await getActiveTab();
    if (!tab || !tab.id) return;
    const res = await sendTabMessageWithInject(tab.id, { type: "COPILOT_NEXT_STEP" });
    if (res && res.ok && res.clicked) {
      showResult(`Advanced to next step via "${res.label}". Click Autofill Current Step once the next screen loads.`, []);
    } else {
      showResult("No safe Next/Continue button found (Submit buttons are never auto-clicked).", []);
    }
  });

  captureBtn.addEventListener("click", async () => {
    captureBtn.disabled = true;
    try {
      const tab = await getActiveTab();
      if (!tab || !tab.id) {
        showResult("No active browser tab found.", []);
        return;
      }
      const extracted = await sendTabMessageWithInject(tab.id, {
        type: "COPILOT_EXTRACT_JOB",
      });
      if (!extracted || !extracted.ok) {
        showResult(extracted ? extracted.error : "Could not extract job details from tab.", []);
        return;
      }
      const saved = await sendRuntimeMessage({
        type: "CAPTURE_JOB",
        payload: extracted.job,
      });
      if (!saved || !saved.ok) {
        showResult(saved ? saved.error : "Capture failed.", []);
        return;
      }
      const d = saved.data;
      showResult(
        `${d.action.toUpperCase()} #${d.job_id}: ${d.title} @ ${d.company} | Score: ${d.score}/100 | Passed filters: ${d.filter_passed ? "Yes" : "No"}`,
        []
      );
      await refreshStatus();
    } finally {
      captureBtn.disabled = false;
    }
  });
});

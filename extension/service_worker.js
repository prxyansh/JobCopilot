const DEFAULT_SERVER_URL = "http://127.0.0.1:8765";

function normalizeServerUrl(raw) {
  const trimmed = String(raw || "").trim().replace(/\/+$/, "");
  if (trimmed.startsWith("http://127.0.0.1") || trimmed.startsWith("http://localhost")) {
    return trimmed;
  }
  return DEFAULT_SERVER_URL;
}

async function getServerUrl() {
  const stored = await chrome.storage.local.get({ copilotServerUrl: DEFAULT_SERVER_URL });
  return normalizeServerUrl(stored.copilotServerUrl);
}

async function fetchJson(url, options) {
  const response = await fetch(url, options);
  const text = await response.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    throw new Error(`Invalid server response (${response.status})`);
  }
  if (!response.ok) {
    throw new Error(data.error || `Server error ${response.status}`);
  }
  return data;
}

function arrayBufferToBase64(buffer) {
  const bytes = new Uint8Array(buffer);
  const chunkSize = 0x8000;
  let binary = "";
  for (let i = 0; i < bytes.length; i += chunkSize) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunkSize));
  }
  return btoa(binary);
}

async function fetchResumePayload(serverUrl, jobId, format) {
  const url = `${serverUrl}/api/jobs/${jobId}/resume?format=${encodeURIComponent(format || "pdf")}`;
  const response = await fetch(url);
  if (!response.ok) {
    return null;
  }
  const contentType = response.headers.get("Content-Type") || "application/pdf";
  const disp = response.headers.get("Content-Disposition") || "";
  const match = disp.match(/filename="([^"]+)"/);
  const filename = match ? match[1] : `resume.${format === "docx" ? "docx" : "pdf"}`;
  const buf = await response.arrayBuffer();
  return {
    filename,
    mimeType: contentType.split(";")[0].trim(),
    base64: arrayBufferToBase64(buf),
  };
}

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  (async () => {
    try {
      const serverUrl = await getServerUrl();

      if (message.type === "GET_CONFIG") {
        sendResponse({ ok: true, serverUrl });
        return;
      }

      if (message.type === "SET_CONFIG") {
        const nextUrl = normalizeServerUrl(message.serverUrl);
        await chrome.storage.local.set({ copilotServerUrl: nextUrl });
        sendResponse({ ok: true, serverUrl: nextUrl });
        return;
      }

      if (message.type === "FETCH_PROFILE") {
        const query = encodeURIComponent(message.tabUrl || "");
        const profile = await fetchJson(`${serverUrl}/api/extension/profile?url=${query}`, {
          method: "GET",
        });
        sendResponse({ ok: true, data: profile, serverUrl });
        return;
      }

      if (message.type === "MATCH_AND_FETCH_RESUME") {
        const matched = await fetchJson(`${serverUrl}/api/extension/match-answers`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(message.payload || {}),
        });

        let resumeFile = null;
        if (matched.matched_job_id) {
          const uploadTarget = (matched.results || []).find(
            (r) => r.action === "upload_resume" && r.confident
          );
          if (uploadTarget) {
            resumeFile = await fetchResumePayload(
              serverUrl,
              matched.matched_job_id,
              uploadTarget.recommended_format || "pdf"
            );
          }
        }
        sendResponse({ ok: true, data: matched, resumeFile });
        return;
      }

      if (message.type === "CAPTURE_JOB") {
        const captured = await fetchJson(`${serverUrl}/api/jobs/capture`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(message.payload || {}),
        });
        sendResponse({ ok: true, data: captured });
        return;
      }

      sendResponse({ ok: false, error: `Unknown message type: ${message.type}` });
    } catch (err) {
      sendResponse({ ok: false, error: err instanceof Error ? err.message : String(err) });
    }
  })();
  return true;
});

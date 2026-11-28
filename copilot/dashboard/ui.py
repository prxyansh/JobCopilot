"""Accessible, light/dark responsive local HTML dashboard template (zero untrusted innerHTML sinks)."""

DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="color-scheme" content="light dark">
  <title>Job Copilot — Local Dashboard</title>
  <style>
    :root {
      --bg-light: #f8fafc;
      --bg-dark: #0b1220;
      --surface-light: #ffffff;
      --surface-dark: #111a2e;
      --surface-alt-light: #f1f5f9;
      --surface-alt-dark: #1a253d;
      --text-light: #0f172a;
      --text-dark: #e2e8f0;
      --muted-light: #475569;
      --muted-dark: #94a3b8;
      --border-light: #cbd5e1;
      --border-dark: #2a3958;
      --brand-light: #1d4ed8;
      --brand-dark: #60a5fa;
      --brand-text-light: #ffffff;
      --brand-text-dark: #071327;
      --ok-light: #15803d;
      --ok-dark: #4ade80;
      --warn-light: #b45309;
      --warn-dark: #fbbf24;
      --err-light: #b91c1c;
      --err-dark: #f87171;

      --bg: var(--bg-light);
      --surface: var(--surface-light);
      --surface-alt: var(--surface-alt-light);
      --text: var(--text-light);
      --muted: var(--muted-light);
      --border: var(--border-light);
      --brand: var(--brand-light);
      --brand-text: var(--brand-text-light);
      --ok: var(--ok-light);
      --warn: var(--warn-light);
      --err: var(--err-light);

      @media (prefers-color-scheme: dark) {
        --bg: var(--bg-dark);
        --surface: var(--surface-dark);
        --surface-alt: var(--surface-alt-dark);
        --text: var(--text-dark);
        --muted: var(--muted-dark);
        --border: var(--border-dark);
        --brand: var(--brand-dark);
        --brand-text: var(--brand-text-dark);
        --ok: var(--ok-dark);
        --warn: var(--warn-dark);
        --err: var(--err-dark);
      }

      @supports (color: light-dark(white, black)) {
        --bg: light-dark(var(--bg-light), var(--bg-dark));
        --surface: light-dark(var(--surface-light), var(--surface-dark));
        --surface-alt: light-dark(var(--surface-alt-light), var(--surface-alt-dark));
        --text: light-dark(var(--text-light), var(--text-dark));
        --muted: light-dark(var(--muted-light), var(--muted-dark));
        --border: light-dark(var(--border-light), var(--border-dark));
        --brand: light-dark(var(--brand-light), var(--brand-dark));
        --brand-text: light-dark(var(--brand-text-light), var(--brand-text-dark));
        --ok: light-dark(var(--ok-light), var(--ok-dark));
        --warn: light-dark(var(--warn-light), var(--warn-dark));
        --err: light-dark(var(--err-light), var(--err-dark));
      }

      color-scheme: light dark;
      accent-color: var(--brand);
    }

    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.45;
      padding: 1.25rem;
    }
    .container { max-width: 1320px; margin: 0 auto; display: grid; gap: 1rem; }
    header { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 0.75rem; }
    h1 { margin: 0; font-size: 1.45rem; }
    h2 { margin: 0 0 0.5rem; font-size: 1.05rem; }
    .subtitle { color: var(--muted); font-size: 0.9rem; }
    .cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 0.75rem; }
    .card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 0.85rem 1rem;
    }
    .card .num { font-size: 1.4rem; font-weight: 700; }
    .card .lbl { color: var(--muted); font-size: 0.82rem; }
    .toolbar {
      display: flex; flex-wrap: wrap; gap: 0.75rem; align-items: center;
      background: var(--surface); border: 1px solid var(--border); border-radius: 10px; padding: 0.75rem 1rem;
    }
    input[type="text"], input[type="search"], select, textarea {
      background: var(--surface); color: var(--text);
      border: 1px solid var(--border); border-radius: 6px; padding: 0.35rem 0.55rem; font: inherit;
    }
    button {
      background: var(--brand); color: var(--brand-text); border: none;
      border-radius: 6px; padding: 0.4rem 0.75rem; font: inherit; font-weight: 600; cursor: pointer;
    }
    button.secondary {
      background: var(--surface-alt); color: var(--text); border: 1px solid var(--border);
    }

    .table-wrapper {
      overflow: auto;
      max-inline-size: 100%;
      max-block-size: min(650px, 75vh);
      container-type: inline-size;
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 10px;
    }
    table {
      width: 100%;
      border-collapse: separate;
      border-spacing: 0;
      font-size: 0.9rem;
      --label-1: "Score";
      --label-2: "Company & Location";
      --label-3: "Skills & Reason";
      --label-4: "Status";
      --label-5: "Referral & Notes";
      --label-6: "Actions";
    }
    caption {
      text-align: left;
      padding: 0.75rem 1rem;
      font-weight: 700;
      color: var(--text);
      border-bottom: 1px solid var(--border);
    }
    th, td {
      padding: 0.65rem 0.75rem;
      border-bottom: 1px solid var(--border);
      vertical-align: top;
      text-align: left;
    }
    thead {
      position: sticky;
      inset-block-start: 0;
      z-index: 2;
      background: var(--surface-alt);
    }
    tbody th {
      position: sticky;
      inset-inline-start: 0;
      z-index: 1;
      background: var(--surface);
      min-width: 180px;
      font-weight: 600;
    }
    @container (width < 600px) {
      table, thead, tbody, tr, th, td { display: block; }
      thead { display: none; }
      tr { margin-block-end: 1rem; border: 1px solid var(--border); border-radius: 8px; }
      tbody th { position: sticky; inset-block-start: 0; z-index: 2; background: var(--surface-alt); }
      td:nth-child(2)::before { content: var(--label-1) ": "; font-weight: 600; }
      td:nth-child(3)::before { content: var(--label-2) ": "; font-weight: 600; }
      td:nth-child(4)::before { content: var(--label-3) ": "; font-weight: 600; }
      td:nth-child(5)::before { content: var(--label-4) ": "; font-weight: 600; }
      td:nth-child(6)::before { content: var(--label-5) ": "; font-weight: 600; }
      td:nth-child(7)::before { content: var(--label-6) ": "; font-weight: 600; }
    }

    .grid-2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(340px, 1fr)); gap: 1rem; }
    .panel {
      background: var(--surface); border: 1px solid var(--border); border-radius: 10px; padding: 1rem;
    }
    .badge {
      display: inline-block; padding: 0.15rem 0.45rem; border-radius: 999px;
      font-size: 0.75rem; font-weight: 600; background: var(--surface-alt); border: 1px solid var(--border);
    }
    .badge.ok { color: var(--ok); }
    .badge.warn { color: var(--warn); }
    .badge.err { color: var(--err); }
    .small { font-size: 0.82rem; color: var(--muted); }
    .inline-form { display: flex; flex-wrap: wrap; gap: 0.4rem; margin-top: 0.35rem; }
    pre.draft {
      white-space: pre-wrap; background: var(--surface-alt); padding: 0.65rem;
      border-radius: 6px; font-family: inherit; font-size: 0.85rem; margin: 0.4rem 0;
    }
    a { color: var(--brand); }
  </style>
</head>
<body>
  <div class="container">
    <header>
      <div>
        <h1>Job Copilot Dashboard</h1>
        <div class="subtitle" id="meta-subtitle">Local-first pipeline tracker</div>
      </div>
      <div class="inline-form">
        <button id="refresh-btn" class="secondary" type="button">Refresh</button>
      </div>
    </header>

    <section class="cards" id="stats-cards" aria-label="Status counts"></section>

    <section class="toolbar" aria-label="Filters">
      <label>Search <input id="search-input" type="search" placeholder="Role, company, skill..."></label>
      <label>Status
        <select id="status-filter">
          <option value="all">All active</option>
          <option value="new">new</option>
          <option value="prepared">prepared</option>
          <option value="applied">applied</option>
          <option value="replied">replied</option>
          <option value="interview">interview</option>
          <option value="offer">offer</option>
          <option value="rejected">rejected</option>
        </select>
      </label>
      <label><input id="show-filtered" type="checkbox"> Include filtered/ghost jobs</label>
    </section>

    <div tabindex="0" role="region" aria-labelledby="jobs-table-caption" class="table-wrapper">
      <table>
        <caption id="jobs-table-caption">Tracked Opportunities</caption>
        <thead>
          <tr>
            <th>Role</th>
            <th>Score</th>
            <th>Company &amp; Location</th>
            <th>Skills &amp; Reason</th>
            <th>Status</th>
            <th>Referral &amp; Notes</th>
            <th>Apply &amp; Files</th>
          </tr>
        </thead>
        <tbody id="jobs-tbody"></tbody>
      </table>
    </div>

    <div class="grid-2">
      <section class="panel">
        <h2>7-Day Follow-Ups Due</h2>
        <div id="followups-list"></div>
      </section>
      <section class="panel">
        <h2>Outcome Learning &amp; Weight Insights</h2>
        <div id="learning-box"></div>
      </section>
      <section class="panel">
        <h2>Source Health (7d)</h2>
        <div id="health-box"></div>
      </section>
      <section class="panel">
        <h2>Answer Bank</h2>
        <div id="answer-bank-box"></div>
      </section>
    </div>
  </div>

  <script>
    const STATUSES = ["new", "prepared", "applied", "replied", "interview", "offer", "rejected"];
    let state = { jobs: [], followups: [], learning: null, health: [], answer_bank: {}, status_counts: {}, read_only: false };

    function el(tag, attrs = {}, text = "") {
      const node = document.createElement(tag);
      for (const [k, v] of Object.entries(attrs)) {
        if (k === "class") node.className = v;
        else node.setAttribute(k, v);
      }
      if (text) node.textContent = text;
      return node;
    }

    function safeHttpUrl(url) {
      if (typeof url !== "string") return "";
      const trimmed = url.trim();
      return (trimmed.startsWith("https://") || trimmed.startsWith("http://")) ? trimmed : "";
    }

    async function apiPost(path, payload) {
      const res = await fetch(path, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!res.ok) throw new Error(await res.text());
      return res.json();
    }

    async function loadOverview() {
      if (window.__COPILOT_STATIC_DATA__) {
        state = window.__COPILOT_STATIC_DATA__;
        state.read_only = true;
        render();
        return;
      }
      const includeFiltered = document.getElementById("show-filtered").checked ? "1" : "0";
      const res = await fetch(`/api/overview?include_filtered=${includeFiltered}`);
      state = await res.json();
      render();
    }

    function renderStats() {
      const box = document.getElementById("stats-cards");
      const nodes = STATUSES.map(st => {
        const card = el("div", { class: "card" });
        card.appendChild(el("div", { class: "num" }, String((state.status_counts || {})[st] || 0)));
        card.appendChild(el("div", { class: "lbl" }, st));
        return card;
      });
      box.replaceChildren(...nodes);
    }

    function renderJobs() {
      const tbody = document.getElementById("jobs-tbody");
      const query = (document.getElementById("search-input").value || "").toLowerCase().trim();
      const statusVal = document.getElementById("status-filter").value;

      const filtered = (state.jobs || []).filter(j => {
        if (statusVal !== "all" && j.status !== statusVal) return false;
        if (!query) return true;
        const blob = `${j.title} ${j.company} ${j.location} ${j.score_reason || ""} ${(j.matched_skills || []).join(" ")}`.toLowerCase();
        return blob.includes(query);
      });

      const rows = filtered.map(j => {
        const tr = el("tr");

        const th = el("th");
        th.appendChild(el("div", {}, j.title));
        th.appendChild(el("div", { class: "small" }, `#${j.id} · ${j.source}`));
        if (j.filter_passed === 0) {
          th.appendChild(el("span", { class: "badge warn" }, "Filtered / Ghost"));
        }
        tr.appendChild(th);

        const tdScore = el("td");
        tdScore.appendChild(el("strong", {}, j.score != null ? `${Number(j.score).toFixed(1)}/100` : "--"));
        tr.appendChild(tdScore);

        const tdCo = el("td");
        tdCo.appendChild(el("div", {}, j.company));
        tdCo.appendChild(el("div", { class: "small" }, j.location || j.remote_type || ""));
        tr.appendChild(tdCo);

        const tdSkills = el("td");
        if (j.matched_skills && j.matched_skills.length) {
          tdSkills.appendChild(el("div", { class: "small" }, `Matched: ${j.matched_skills.join(", ")}`));
        }
        if (j.missing_skills && j.missing_skills.length) {
          tdSkills.appendChild(el("div", { class: "small" }, `Missing: ${j.missing_skills.join(", ")}`));
        }
        if (j.score_reason) tdSkills.appendChild(el("div", {}, j.score_reason));
        if (j.filter_reasons && j.filter_reasons.length) {
          tdSkills.appendChild(el("div", { class: "small" }, `Filter: ${j.filter_reasons.join("; ")}`));
        }
        tr.appendChild(tdSkills);

        const tdStatus = el("td");
        if (state.read_only) {
          tdStatus.appendChild(el("span", { class: "badge" }, j.status));
        } else {
          const sel = el("select");
          for (const st of STATUSES) {
            const opt = el("option", { value: st }, st);
            if (st === j.status) opt.selected = true;
            sel.appendChild(opt);
          }
          sel.addEventListener("change", async () => {
            await apiPost(`/api/jobs/${j.id}/status`, { status: sel.value });
            await loadOverview();
          });
          tdStatus.appendChild(sel);
        }
        tr.appendChild(tdStatus);

        const tdRef = el("td");
        tdRef.appendChild(el("div", { class: "small" }, `Who do I know at ${j.company}?`));
        if (!state.read_only) {
          const refWrap = el("div", { class: "inline-form" });
          const inp = el("input", { type: "text", placeholder: "Referral contact...", value: j.referral_contact || "" });
          const btn = el("button", { type: "button", class: "secondary" }, "Save");
          btn.addEventListener("click", async () => {
            await apiPost(`/api/jobs/${j.id}/referral`, { contact: inp.value });
            await loadOverview();
          });
          refWrap.append(inp, btn);
          tdRef.appendChild(refWrap);
        } else if (j.referral_contact) {
          tdRef.appendChild(el("div", {}, j.referral_contact));
        }
        tr.appendChild(tdRef);

        const tdAct = el("td");
        const href = safeHttpUrl(j.apply_url);
        if (href) {
          const a = el("a", { href, target: "_blank", rel: "noopener noreferrer" }, "Open Apply Link");
          tdAct.appendChild(a);
        }
        if (j.resume_docx_path) {
          tdAct.appendChild(el("div", { class: "small" }, `Resume: ${j.resume_docx_path.split("/").slice(-2).join("/")}`));
        }
        tr.appendChild(tdAct);

        return tr;
      });
      tbody.replaceChildren(...rows);
    }

    function renderFollowups() {
      const box = document.getElementById("followups-list");
      const items = state.followups || [];
      if (!items.length) {
        box.replaceChildren(el("p", { class: "small" }, "No 7-day follow-ups due right now."));
        return;
      }
      const nodes = items.map(f => {
        const card = el("div", { class: "card" });
        card.appendChild(el("strong", {}, `#${f.job_id} ${f.title} @ ${f.company}`));
        card.appendChild(el("div", { class: "small" }, `Applied: ${f.applied_at.slice(0, 10)} · Due: ${f.followup_due_at.slice(0, 10)}`));
        card.appendChild(el("pre", { class: "draft" }, f.draft_message));
        if (!state.read_only) {
          const btn = el("button", { type: "button", class: "secondary" }, "Mark Follow-Up Sent");
          btn.addEventListener("click", async () => {
            await apiPost(`/api/jobs/${f.job_id}/followup-sent`, {});
            await loadOverview();
          });
          card.appendChild(btn);
        }
        return card;
      });
      box.replaceChildren(...nodes);
    }

    function renderLearning() {
      const box = document.getElementById("learning-box");
      const lr = state.learning;
      if (!lr || lr.total_outcomes === 0) {
        box.replaceChildren(el("p", { class: "small" }, "Log application outcomes (replied/interview/offer/rejected) to unlock reply-rate & weight insights."));
        return;
      }
      const wrap = el("div");
      wrap.appendChild(el("p", {}, `Tracked: ${lr.total_outcomes} | Positive: ${lr.positive_outcomes} (${(lr.overall_reply_rate * 100).toFixed(1)}%)`));
      if (lr.weight_suggestion) {
        wrap.appendChild(el("p", { class: "small" }, lr.weight_suggestion.rationale));
      }
      box.replaceChildren(wrap);
    }

    function renderHealth() {
      const box = document.getElementById("health-box");
      const rows = state.health || [];
      if (!rows.length) {
        box.replaceChildren(el("p", { class: "small" }, "No collector runs logged yet."));
        return;
      }
      const nodes = rows.map(r => {
        const line = el("div", { class: "small" });
        const cls = r.health === "healthy" ? "ok" : (r.health === "skipped" ? "" : "err");
        line.appendChild(el("span", { class: `badge ${cls}` }, r.health));
        line.appendChild(document.createTextNode(` ${r.source_name} — fetched=${r.last_fetched}, errs=${r.error_count}`));
        return line;
      });
      box.replaceChildren(...nodes);
    }

    function renderAnswerBank() {
      const box = document.getElementById("answer-bank-box");
      const std = (state.answer_bank || {}).standard_answers || {};
      const wrap = el("div");
      for (const [k, v] of Object.entries(std)) {
        const row = el("div", { class: "small" });
        const strong = el("strong", {}, `${k}: `);
        row.append(strong, document.createTextNode(v));
        wrap.appendChild(row);
      }
      if (!state.read_only) {
        const form = el("div", { class: "inline-form" });
        const kInp = el("input", { type: "text", placeholder: "Key (e.g. notice_period)" });
        const vInp = el("input", { type: "text", placeholder: "Approved answer" });
        const btn = el("button", { type: "button", class: "secondary" }, "Save Answer");
        btn.addEventListener("click", async () => {
          if (!kInp.value.trim() || !vInp.value.trim()) return;
          await apiPost("/api/answer-bank", { section: "standard_answers", key: kInp.value, value: vInp.value });
          kInp.value = "";
          vInp.value = "";
          await loadOverview();
        });
        form.append(kInp, vInp, btn);
        wrap.appendChild(form);
      }
      box.replaceChildren(wrap);
    }

    function render() {
      renderStats();
      renderJobs();
      renderFollowups();
      renderLearning();
      renderHealth();
      renderAnswerBank();
    }

    document.getElementById("refresh-btn").addEventListener("click", loadOverview);
    document.getElementById("search-input").addEventListener("input", renderJobs);
    document.getElementById("status-filter").addEventListener("change", renderJobs);
    document.getElementById("show-filtered").addEventListener("change", loadOverview);
    loadOverview();
  </script>
</body>
</html>
"""

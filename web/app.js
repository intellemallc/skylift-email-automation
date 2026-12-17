// Email discovery dashboard. Polls the local API; all text is inserted with
// textContent, never innerHTML, because creator names come from uploaded CSVs.
"use strict";

const $ = (sel) => document.querySelector(sel);
const METHOD_LABEL = { youtube: "YouTube channel", direct_search: "Websites and search", linkedin: "LinkedIn" };
const STATUS_ORDER = ["all", "queued", "running", "paused", "completed", "failed"];
const STATE_LABEL = {
  offline: "No run in progress",
  idle: "Browser open, waiting",
  busy: "Working",
  paused: "Waiting for you",
  error: "Something went wrong",
  setup: "Setup browser open",
};
const KIND_LABEL = {
  captcha: "CAPTCHA to solve",
  auth: "Sign-in needed",
  consent: "Cookie consent needed",
  handoff: "Your turn on LinkedIn",
};
const SOURCE_LABEL = {
  youtube_description: "Channel description",
  youtube_business_email: "YouTube business email",
  direct_search: "Website",
  linkedin_contactout: "LinkedIn via ContactOut",
  linkedin_salesql: "LinkedIn via SalesQL",
  linkedin_extension: "LinkedIn extension",
};
const IDENTITY_LABEL = {
  channel_listed: "Listed by the channel",
  channel_linked_site: "On a site the channel links to",
  site_links_channel: "Site links to the channel",
  channel_linked_profile: "Profile the channel links to",
  profile_links_channel: "Profile links to the channel",
  name_match_unconfirmed: "Name match only, unconfirmed",
  unconfirmed: "Unconfirmed",
};

let status = null;
let filter = "all";
let lastCountsKey = "";
let lastLogCount = "";
let lastTablesRefresh = 0;
let lastTablesKey = "";
let recordsViewChosen = false;

// ------------------------------------------------------------------ api

async function api(path, options = {}) {
  const res = await fetch(path, options);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}

function post(path, body) {
  return api(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? "" : JSON.stringify(body),
  });
}

function toast(message, bad = false) {
  const t = $("#toast");
  t.textContent = message;
  t.classList.toggle("bad", bad);
  t.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => (t.hidden = true), bad ? 7000 : 3500);
}

async function act(button, fn, done) {
  if (button) button.disabled = true;
  try {
    await fn();
    if (done) toast(done);
    await refreshStatus();
  } catch (err) {
    toast(err.message, true);
  } finally {
    if (button) button.disabled = false;
  }
}

// ------------------------------------------------------------------ helpers

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = v;
    else if (k.startsWith("data-")) node.setAttribute(k, v);
    else node[k] = v;
  }
  for (const c of children) if (c != null) node.append(c);
  return node;
}

function ago(iso) {
  if (!iso) return "";
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return new Date(iso).toLocaleDateString();
}

function humanize(s) {
  return (s || "").replace(/_/g, " ");
}

// ------------------------------------------------------------------ lane

function renderSteps(methods, active) {
  const list = $("#steps");
  const key = methods.join(",");
  if (list.dataset.key !== key) {
    list.dataset.key = key;
    list.replaceChildren(...methods.map((m) => el("li", { "data-step": m, text: METHOD_LABEL[m] || humanize(m) })));
    list.style.gridTemplateColumns = `repeat(${Math.max(methods.length, 1)}, 1fr)`;
  }
  const at = methods.indexOf(active);
  list.querySelectorAll("li").forEach((li, i) => {
    li.classList.toggle("done", at > i);
    li.classList.toggle("active", at === i);
  });
}

function renderLane(s) {
  const lane = $("#lane");
  lane.dataset.state = s.state;
  $("#lane-state").textContent = STATE_LABEL[s.state] || s.state;
  $("#profile-chip").textContent = `Profile: ${s.profile_id}`;
  $("#channel-chip").textContent = s.browser_channel === "chrome" ? "Google Chrome"
    : s.browser_channel === "msedge" ? "Microsoft Edge" : "Chromium";

  const cur = s.current;
  const title = $("#lane-title");
  const sub = $("#lane-sub");
  sub.classList.remove("data");
  if (cur) {
    lane.dataset.running = "";
    title.textContent = cur.name;
    sub.textContent = cur.step && cur.step !== "start"
      ? `${METHOD_LABEL[cur.method] || humanize(cur.method)}: ${humanize(cur.step)}`
      : cur.youtube_url;
    sub.classList.add("data");
    renderSteps(s.methods || [], cur.method);
    const secs = Math.floor(Date.now() / 1000 - cur.started);
    $("#lane-timer").textContent = `${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, "0")}`;
  } else {
    delete lane.dataset.running;
    $("#steps").replaceChildren();
    delete $("#steps").dataset.key;
    $("#lane-timer").textContent = "";
    if (s.state === "error") {
      title.textContent = "The browser stopped";
      sub.textContent = s.last_error || "See Activity for details. Start the run again to retry.";
    } else if (s.state === "setup") {
      title.textContent = "Setting up the profile";
      sub.textContent = "Sign in and add extensions in the setup browser window. Close it when you're done, then check the session.";
    } else if (s.run_active) {
      title.textContent = s.stop_requested ? "Stopping" : "Between creators";
      sub.textContent = s.stop_requested ? "Finishing the current step." : "Waiting a few seconds before the next creator.";
    } else if (s.counts.queued + s.counts.paused > 0) {
      title.textContent = `${s.counts.queued + s.counts.paused} creators waiting`;
      sub.textContent = "Start a run to work through them. The browser opens on your screen so you can watch it work.";
    } else {
      title.textContent = "Nothing running";
      sub.textContent = s.counts.total
        ? "Every creator has been processed. Import more, or retry failed ones."
        : "Import creators, then start a run. The browser opens on your screen so you can watch it work.";
    }
  }

  const iv = s.intervention;
  const box = $("#intervention");
  box.hidden = !iv;
  $("#lane-body").hidden = !!iv;
  if (iv) {
    $("#iv-kind").textContent = KIND_LABEL[iv.kind] || "Needs you";
    $("#iv-message").textContent = iv.message;
    $("#iv-hint").textContent = iv.auto_detect
      ? "Do it in the browser window. This is picked up automatically once it's solved."
      : "Do it in the browser window, then choose continue.";
    if (!renderLane.alerted) {
      renderLane.alerted = true;
      document.title = "Waiting for you: Email discovery";
    }
  } else if (renderLane.alerted) {
    renderLane.alerted = false;
    document.title = "Discover | Creator desk";
  }
}

// ------------------------------------------------------------------ rail

function renderRail(s) {
  const setupOpen = s.state === "setup";
  const runBtn = $("#btn-run");
  if (s.run_active) {
    runBtn.textContent = s.stop_requested ? "Stopping…" : "Stop run";
    runBtn.className = "btn btn-stop";
    runBtn.disabled = s.stop_requested;
  } else {
    runBtn.textContent = "Start discovery";
    runBtn.className = "btn btn-go";
    runBtn.disabled = setupOpen || !(s.methods || []).length || !(s.counts.queued + s.counts.paused + (document.querySelector("#include-failed").checked ? s.counts.failed : 0));
  }
  $("#btn-close-browser").disabled = s.run_active || !["idle", "error", "paused"].includes(s.state);

  const methods = (s.methods || []).map((m) => METHOD_LABEL[m] || humanize(m));
  $("#methods-meter").textContent = methods.length
    ? `Methods: ${methods.join(" / ")}.`
    : "Every method is switched off. Choose methods in Setup.";
  const usageCount = (provider, event) => (s.usage || [])
    .find((row) => row.provider === provider && row.event === event)?.count || 0;
  $("#linkedin-usage-meter").textContent = "Extension totals: " +
    [["contactout", "ContactOut"], ["salesql", "SalesQL"]].map(([provider, label]) =>
      `${label}: ${usageCount(provider, "panel_open")} opens, ` +
      `${usageCount(provider, "email_reveal_click")} reveal clicks`).join(". ") + ".";
  const meter = $("#reveal-meter");
  if (s.reveal_mode === "off") {
    meter.textContent = "Hidden business emails are switched off (YT_REVEAL_EMAIL=off).";
  } else {
    const limit = s.reveal_limit == null ? "no local limit" : `of ${s.reveal_limit}`;
    meter.textContent = `Business email reveals today: ${s.reveals_today} ${limit}.`;
    if (s.reveal_mode === "auto") {
      meter.textContent += s.captcha_ready
        ? " Automatic CAPTCHA handling is configured."
        : " Checkbox handling is automatic. Image challenges need a configured solver.";
    }
  }
}

// ------------------------------------------------------------------ tables

function renderFilters(counts) {
  const box = $("#filters");
  box.replaceChildren();
  for (const key of STATUS_ORDER) {
    const n = key === "all" ? counts.total : counts[key] || 0;
    if (key !== "all" && n === 0 && filter !== key) continue;
    const b = el("button", { class: "filter", role: "tab", "data-filter": key },
      key === "all" ? "All" : key[0].toUpperCase() + key.slice(1), el("b", { text: String(n) }));
    b.setAttribute("aria-selected", String(filter === key));
    b.addEventListener("click", () => { filter = key; renderFilters(counts); refreshTables(); });
    box.append(b);
  }
}

async function refreshTables() {
  const [tasks, results] = await Promise.all([api("/api/tasks"), api("/api/results")]).catch(error => {
    $("#records-status").textContent = `Could not load saved emails: ${error.message}. Use Refresh to retry.`;
    $("#records-status").classList.add("bad-text");
    throw error;
  });
  const currentId = status && status.current ? status.current.task_id : null;
  // Reveal existing results on arrival without moving the page or overriding
  // an operator who explicitly chose the queue during this visit.
  if (results.length && !status?.run_active && !recordsViewChosen) $("#results-tab").click();
  const tableKey = JSON.stringify([tasks, results, currentId, filter]);
  lastTablesRefresh = Date.now();
  $("#records-status").classList.remove("bad-text");
  $("#records-status").textContent = `${results.length} saved email${results.length === 1 ? "" : "s"}. Results refresh automatically.`;
  if (tableKey === lastTablesKey) return;

  const tbody = $("#tasks-table tbody");
  tbody.replaceChildren();
  const shown = tasks.filter((t) => filter === "all" || t.status === filter);
  for (const t of shown) {
    const retry = ["failed", "completed", "paused"].includes(t.status)
      ? el("button", { class: "btn btn-quiet btn-small", text: t.status === "completed" ? "Run again" : "Retry" })
      : null;
    if (retry) {
      retry.addEventListener("click", () =>
        act(retry, () => post("/api/tasks/requeue", { task_ids: [t.task_id] }), `${t.name} queued`).then(refreshTables));
    }
    const row = el("tr", { class: t.task_id === currentId ? "is-current" : "" },
      el("td", {}, el("div", { class: "who", text: t.name || t.creator_id }), el("div", { class: "data", text: t.youtube_url })),
      el("td", {}, el("span", { class: `status ${t.status}`, text: t.status })),
      el("td", { text: humanize(t.current_step) }),
      el("td", { class: "num", text: t.attempts }),
      el("td", { class: "num", text: String(t.emails) }),
      el("td", { class: "when", text: ago(t.updated_at), title: t.updated_at }),
      el("td", { class: "note", text: t.error }),
      el("td", {}, retry));
    tbody.append(row);
  }
  $("#tasks-empty").hidden = shown.length > 0;
  $("#tasks-empty").textContent = tasks.length
    ? "No tasks with this status."
    : "No creators yet. Add your first creator above, or import a CSV.";

  const rbody = $("#results-table tbody");
  rbody.replaceChildren();
  for (const r of results) {
    const sources = (r.source || "").split(";").map((x) => SOURCE_LABEL[x] || humanize(x)).join(", ");
    const sourceUrl = (r.source_url || "").split(";")[0];
    const evidence = sourceUrl
      ? el("a", { class: "link", text: sources || "View source", href: sourceUrl, target: "_blank", rel: "noopener noreferrer" })
      : el("span", { text: sources || "Source not recorded" });
    rbody.append(el("tr", {},
      el("td", { class: "who", text: r.name || r.creator_id }),
      el("td", { class: "email", text: r.email }),
      el("td", {}, evidence, r.inferred === "true" ? el("div", { class: "data", text: "inferred" }) : null),
      el("td", { text: IDENTITY_LABEL[r.identity_status] || humanize(r.identity_status) }),
      el("td", { text: humanize(r.verification_status) }),
      el("td", { text: humanize(r.delivery_status) })));
  }
  $("#results-empty").hidden = results.length > 0;
  $("#metric-emails").textContent = results.length;
  $("#results-count").textContent = results.length;
  if (status) renderGuidance(status, results.length);
  lastTablesKey = tableKey;
}

async function refreshLogs() {
  const logs = await api("/api/logs");
  const logKey = logs.at(-1)?.event_id || String(logs.length);
  if (logKey === lastLogCount) return;
  lastLogCount = logKey;
  const box = $("#log-lines");
  const stick = box.scrollTop + box.clientHeight >= box.scrollHeight - 8;
  box.replaceChildren(...logs.map((l) =>
    el("li", { class: l.level }, el("time", { text: l.timestamp ? new Date(l.timestamp).toLocaleTimeString() : l.t }), el("span", { text: l.msg }))));
  if (stick) box.scrollTop = box.scrollHeight;
  const last = logs[logs.length - 1];
  $("#log-last").textContent = last ? last.msg : "";
}

// ------------------------------------------------------------------ polling

async function refreshStatus() {
  status = await api("/api/status");
  renderLane(status);
  renderRail(status);
  renderGuidance(status);
  const key = JSON.stringify(status.counts) + (status.current ? status.current.step + status.current.task_id : "");
  if (key !== lastCountsKey || Date.now() - lastTablesRefresh >= 3000) {
    if (key !== lastCountsKey) renderFilters(status.counts);
    await refreshTables();
    // A failed fetch must not suppress the next poll's attempt to load results.
    lastCountsKey = key;
  }
}

async function tick() {
  try {
    await refreshStatus();
    await refreshLogs();
  } catch (err) {
    $("#lane-state").textContent = `Could not refresh dashboard: ${err.message}`;
    $("#lane").dataset.state = "error";
  }
  setTimeout(tick, status && (status.run_active || status.state === "busy") ? 1000 : 2000);
}

// ------------------------------------------------------------------ import

async function importFile(file) {
  if (!file) return;
  const out = $("#import-result");
  try {
    const text = await file.text();
    const r = await api("/api/import", { method: "POST", headers: { "Content-Type": "text/csv" }, body: text });
    const parts = [`Added ${r.added} creator${r.added === 1 ? "" : "s"}.`];
    if (r.duplicates) parts.push(`Skipped ${r.duplicates} already in the list.`);
    if (r.invalid) parts.push(`${r.invalid} row${r.invalid === 1 ? "" : "s"} need a YouTube channel URL:`);
    out.replaceChildren(parts.join(" "));
    if (r.invalid_rows.length) {
      out.append(el("ul", {}, ...r.invalid_rows.slice(0, 8).map((row) =>
        el("li", { text: `Line ${row.line}: ${row.name || "(no name)"}, ${row.youtube_url || "(empty)"}` }))));
    }
    out.hidden = false;
    lastCountsKey = "";
    await refreshStatus();
  } catch (err) {
    toast(err.message, true);
  } finally {
    $("#file").value = "";
  }
}

// ------------------------------------------------------------------ add one creator

const YT_CHANNEL = /^(https?:\/\/)?((www|m)\.)?youtube\.com\/(@[^/?#]+|channel\/UC[\w-]{10,}|c\/[^/?#]+|user\/[^/?#]+)|^@[\w.-]+$/i;

function showAddError(message, field) {
  const err = $("#add-error");
  err.textContent = message || "";
  err.hidden = !message;
  for (const id of ["#add-name", "#add-url"]) $(id).removeAttribute("aria-invalid");
  if (field) { field.setAttribute("aria-invalid", "true"); field.focus(); }
}

$("#add-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const run = !!(e.submitter && e.submitter.dataset.run);
  const name = $("#add-name").value.trim();
  const url = $("#add-url").value.trim();
  if (!name) return showAddError("Enter the creator's name.", $("#add-name"));
  if (!YT_CHANNEL.test(url)) {
    return showAddError("Paste a YouTube channel link, like https://www.youtube.com/@handle", $("#add-url"));
  }
  showAddError("");
  const buttons = e.currentTarget.querySelectorAll("button");
  buttons.forEach((b) => (b.disabled = true));
  try {
    const r = await post("/api/creators", { name, youtube_url: url, run });
    const what = r.added ? `${r.name} added` : `${r.name} is already in the list`;
    toast(r.message || (r.running ? `${what}. Running now.` : run ? what : `${what} to the queue.`));
    $("#add-name").value = "";
    $("#add-url").value = "";
    lastCountsKey = "";
    await refreshStatus();
  } catch (err) {
    showAddError(err.message);
  } finally {
    buttons.forEach((b) => (b.disabled = false));
  }
});

// ------------------------------------------------------------------ wiring

$("#file").addEventListener("change", (e) => importFile(e.target.files[0]));
const drop = $("#drop");
drop.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.add("over"); });
drop.addEventListener("dragleave", () => drop.classList.remove("over"));
drop.addEventListener("drop", (e) => {
  e.preventDefault();
  drop.classList.remove("over");
  importFile(e.dataTransfer.files[0]);
});

$("#btn-close-browser").addEventListener("click", (e) =>
  act(e.currentTarget, () => post("/api/browser/close"), "Browser closed"));
$("#btn-run").addEventListener("click", (e) => {
  if (status && status.run_active) {
    act(e.currentTarget, () => post("/api/stop"), "Stopping after the current step");
  } else {
    const limit = $("#limit").value.trim();
    act(e.currentTarget, () => post("/api/run", { limit: limit || null, include_failed: $("#include-failed").checked }),
      "Run started");
  }
});
document.querySelectorAll("[data-decide]").forEach((b) =>
  b.addEventListener("click", () => act(b, () => post("/api/decide", { decision: b.dataset.decide }))));

// Configuration is managed once, on Setup.
document.querySelector("#include-failed").addEventListener("change", () => { if (status) renderRail(status); });
for (const id of ["#queue-tab", "#results-tab"]) {
  $(id).addEventListener("click", () => { recordsViewChosen = true; });
  $(id).addEventListener("keydown", event => {
    if (["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) recordsViewChosen = true;
  });
}
$("#btn-view-emails").addEventListener("click", () => {
  $("#results-tab").click();
  $("#results-panel").scrollIntoView({block:"start"});
  $("#results-tab").focus({preventScroll:true});
});
$("#btn-refresh-records").addEventListener("click", event =>
  act(event.currentTarget, () => refreshTables()));
tick();

function renderGuidance(s, emailCount) {
  if (emailCount !== undefined) renderGuidance.emailCount = emailCount;
  const counts = s.counts, waiting = counts.queued + counts.paused;
  for (const [id,value] of [["metric-total",counts.total],["metric-queued",waiting],["metric-completed",counts.completed],["queue-count",counts.total]]) document.getElementById(id).textContent = value || 0;
  let title, description, label, href;
  if (s.run_active) { title="Discovery is running"; description="Watch the current creator below. You can stop after the current step."; label="View activity"; href="/observability"; }
  else if (s.state === "setup") { title="Finish your browser setup"; description="Close the setup browser, then check the session in Setup."; label="Finish setup"; href="/settings#accounts"; }
  else if (!s.session_check) { title="First, check your workspace setup"; description="Choose your profile and check its browser session. You can still add creators below."; label="Check setup"; href="/settings"; }
  else if (!counts.total) { title="Your next step: add a creator"; description="Enter a name and YouTube channel below, or import a CSV."; label="Add first creator"; href="#add-creators"; }
  else if (waiting) { title=`${waiting} creator${waiting===1?" is":"s are"} ready to run`; description="Review your discovery methods, then use Start discovery."; label="Review run settings"; href="#h-run"; }
  else if (counts.failed) { title=`${counts.failed} creator${counts.failed===1?" needs":"s need"} a retry`; description="Open the failed creator's details in the queue. Retry after resolving the issue."; label="Review queue"; href="#queue-panel"; }
  else if (renderGuidance.emailCount) { title="Your results are ready to review"; description="Open Found emails below, or continue to Outreach to review recipients."; label="Continue to outreach"; href="/emails"; }
  else { title="Your queue has finished"; description="No emails were found. Review activity for details or add more creators."; label="Review activity"; href="/observability"; }
  $("#next-title").textContent=title; $("#next-description").textContent=description; $("#next-link").textContent=label; $("#next-link").href=href;
  $("#run-hint").textContent=s.run_active ? "You can stop after the current step." : s.state==="setup" ? "Close the setup browser before starting." : !(s.methods||[]).length ? "Choose at least one discovery method in Setup." : waiting ? "The browser opens on this computer when you start." : counts.failed ? "Retry a creator below, or enable Include failed creators in Run options." : "Add a creator to enable discovery.";
}

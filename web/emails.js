// Emails page: free checks, approval, sending from the connected Gmail, bounce tracking.
// All text goes in with textContent (addresses and names come from user input).
"use strict";

const $ = (sel) => document.querySelector(sel);
const DELIVERY = {
  not_sent: "Not sent",
  no_bounce_yet: "Sent, no bounce yet",
  bounced: "Bounced: address invalid",
  rejected: "Rejected: blocked",
  delayed: "Delayed, retrying",
};
const DOMAIN = {
  mx_ok: "Domain receives mail",
  a_record_only: "Domain may receive mail",
  null_mx: "Domain refuses mail",
  no_mail_server: "No mail server",
  domain_not_found: "Domain doesn't exist",
  dns_error: "DNS lookup failed",
};
const FILTERS = ["all", "not_sent", "no_bounce_yet", "bounced", "rejected", "delayed"];
const BOUNCE_EVERY_MS = 5 * 60 * 1000;      // normal bounce check interval
const BOUNCE_FAST_MS = 60 * 1000;           // right after sending
const FAST_WINDOW_MS = 15 * 60 * 1000;      // how long to keep checking fast
let lastSendActivity = 0;
let wasSending = false;

let rows = [];
let gmail = null;
let filter = "all";
const selected = new Set();
let lastBounceCheck = 0;
let justAdded = new Set();

// ------------------------------------------------------------------ helpers

async function api(path, options = {}) {
  const res = await fetch(path, options);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}
const post = (path, body) => api(path, {
  method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}),
});

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = v;
    else if (k.startsWith("data-") || k.startsWith("aria-")) node.setAttribute(k, v);
    else node[k] = v;
  }
  for (const c of children) if (c != null) node.append(c);
  return node;
}

function toast(message, bad = false) {
  const t = $("#toast");
  t.textContent = message;
  t.classList.toggle("bad", bad);
  t.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => (t.hidden = true), bad ? 7000 : 3500);
}

function showError(id, message) {
  const e = $(id);
  e.textContent = message || "";
  e.hidden = !message;
}

function ago(iso) {
  if (!iso) return "";
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return new Date(iso).toLocaleDateString();
}

// ------------------------------------------------------------------ render

function renderLedger() {
  const sent = rows.filter((r) => r.sent_at);
  const count = (k) => rows.filter((r) => r.delivery_status === k).length;
  const cells = [
    ["Addresses", rows.length, ""],
    ["Sent", sent.length, ""],
    ["No bounce yet", count("no_bounce_yet"), "ok"],
    ["Bounced", count("bounced"), "bad"],
    ["Rejected", count("rejected"), "bad"],
    ["Delayed", count("delayed"), "hold"],
  ];
  $("#ledger").replaceChildren(...cells.map(([label, n, tone]) =>
    el("div", { class: `ledger-cell ${tone}` }, el("span", { class: "ledger-n", text: String(n) }),
      el("span", { class: "ledger-l", text: label }))));
}

function renderFilters() {
  const box = $("#filters");
  box.replaceChildren();
  for (const key of FILTERS) {
    const n = key === "all" ? rows.length : rows.filter((r) => r.delivery_status === key).length;
    if (key !== "all" && n === 0 && filter !== key) continue;
    const b = el("button", { class: "filter", role: "tab" },
      key === "all" ? "All" : DELIVERY[key], el("b", { text: String(n) }));
    b.setAttribute("aria-selected", String(filter === key));
    b.addEventListener("click", () => { filter = key; renderFilters(); renderTable(); });
    box.append(b);
  }
}

function shownRows() {
  return rows.filter((r) => filter === "all" || r.delivery_status === filter);
}

function renderTable() {
  const tbody = $("#emails-table tbody");
  tbody.replaceChildren();
  const shown = shownRows();
  for (const r of shown) {
    const box = el("input", { type: "checkbox", checked: selected.has(r.email), "aria-label": `Select ${r.email}` });
    box.addEventListener("change", () => {
      box.checked ? selected.add(r.email) : selected.delete(r.email);
      renderBulk();
    });
    const approve = el("input", { type: "checkbox", checked: r.approved === "true", "aria-label": `Approve ${r.email}` });
    approve.addEventListener("change", async () => {
      try {
        await post("/api/emails/approve", { emails: [r.email], approved: approve.checked });
        r.approved = approve.checked ? "true" : "false";
      } catch (err) { toast(err.message, true); approve.checked = !approve.checked; }
    });
    const flags = r.flags ? r.flags.split(";").map((f) => f.replace("_", " ")).join(", ") : "";
    const domainText = r.format_ok !== "true" ? "Not a valid address" : (DOMAIN[r.domain_status] || r.domain_status);
    tbody.append(el("tr", { class: justAdded.has(r.email) ? "is-new" : selected.has(r.email) ? "is-current" : "" },
      el("td", {}, box),
      el("td", { class: "email", text: r.email }),
      el("td", { text: r.name || "" }),
      el("td", {}, el("span", { class: `status ${r.verification_status === "invalid" ? "failed" : r.verification_status === "risky" ? "paused" : "queued"}`, text: domainText }),
        flags ? el("div", { class: "data", text: flags }) : null),
      el("td", {}, approve),
      el("td", {}, el("span", { class: `status d-${r.delivery_status}`, text: DELIVERY[r.delivery_status] || r.delivery_status })),
      el("td", { class: "note", text: r.bounce_code ? `${r.bounce_code} ${r.bounce_reason}` : r.bounce_reason }),
      el("td", { class: "when", text: ago(r.sent_at), title: r.sent_at })));
  }
  $("#emails-empty").hidden = shown.length > 0;
  $("#emails-empty").textContent = rows.length
    ? "No addresses with this status."
    : "No addresses yet. Add some on the right, or bring in the ones Discovery found.";
  $("#select-all").checked = shown.length > 0 && shown.every((r) => selected.has(r.email));
  renderBulk();
}

// Selected rows if any; otherwise every approved address not emailed yet.
function sendTargets() {
  if (selected.size) return [...selected];
  const resend = $("#resend").checked;
  const sendable = (r) => r.format_ok === "true" && ["mx_ok", "a_record_only"].includes(r.domain_status);
  return rows.filter((r) => r.approved === "true" && sendable(r) && (resend || !r.sent_at)).map((r) => r.email);
}

function renderBulk() {
  for (const e of [...selected]) if (!rows.some((r) => r.email === e)) selected.delete(e);
  $("#bulk-count").textContent = selected.size ? `${selected.size} selected` : "Nothing selected";
  document.querySelectorAll("[data-bulk]").forEach((b) => (b.disabled = selected.size === 0));
  const targets = sendTargets();
  const connected = !!(gmail && gmail.connected);
  const btn = $("#btn-send");
  btn.disabled = !connected || targets.length === 0;
  btn.textContent = targets.length
    ? `Send ${targets.length} email${targets.length === 1 ? "" : "s"}`
    : "Send";
  $("#send-target").textContent = !connected
    ? "Connect Gmail to send."
    : selected.size
      ? `Goes to the ${selected.size} selected address${selected.size === 1 ? "" : "es"}.`
      : targets.length
        ? `Goes to every approved address not emailed yet (${targets.length}). Select rows to send to fewer.`
        : "Nothing waiting to send. Add addresses, or approve some in the list.";
}

function renderGmail() {
  const g = gmail;
  const state = $("#gmail-state");
  const btn = $("#btn-connect");
  if (!g.client_file) {
    state.textContent = "Add the Google OAuth client file at secrets/gmail_credentials.json, then connect. The README explains how to get it (free).";
  } else if (g.connecting) {
    state.textContent = "Finish signing in in the browser tab that just opened.";
  } else if (g.connected) {
    state.textContent = `Connected as ${g.address}. Emails are sent from this account.`;
  } else {
    state.textContent = "Not connected. Connect the Gmail account you send outreach from.";
  }
  btn.textContent = g.connected ? "Disconnect" : "Connect Gmail";
  btn.disabled = g.connecting || !g.client_file;
  $("#btn-bounces").disabled = !g.connected;
  $("#gmail-meter").textContent = g.error ? g.error : `Sent today: ${g.sent_today} of ${g.daily_limit}. ${g.delay_sec}s pause between emails.`;
  $("#gmail-meter").classList.toggle("bad-text", !!g.error);

  const o = g.outbox;
  $("#btn-stop-send").hidden = !o.running;
  $("#outbox-meter").textContent = o.running
    ? `Sending to ${o.sending || "next address"}… ${o.sent_this_batch} sent, ${o.queued} waiting.`
    : o.last_error ? `Stopped: ${o.last_error}` : o.sent_this_batch ? `Last batch: ${o.sent_this_batch} sent.` : "";
  renderBulk();
}

// ------------------------------------------------------------------ data

async function refresh() {
  [rows, gmail] = await Promise.all([api("/api/emails"), api("/api/gmail/status")]);
  renderLedger();
  renderFilters();
  renderTable();
  renderGmail();
}

async function checkBounces(manual) {
  if (!gmail || !gmail.connected) return;
  const btn = $("#btn-bounces");
  btn.disabled = true;
  try {
    const r = await post("/api/gmail/check-bounces");
    lastBounceCheck = Date.now();
    if (manual) toast(`Checked ${r.bounce_messages} bounce message${r.bounce_messages === 1 ? "" : "s"}. ${r.changed} address${r.changed === 1 ? "" : "es"} changed.`);
    await refresh();
  } catch (err) {
    if (manual) toast(err.message, true);
  } finally {
    btn.disabled = false;
  }
}

async function tick() {
  try {
    await refresh();
    const sending = !!(gmail && gmail.outbox.running);
    if (sending || wasSending) lastSendActivity = Date.now();
    wasSending = sending;
    const anySent = rows.some((r) => r.sent_at);
    const every = Date.now() - lastSendActivity < FAST_WINDOW_MS ? BOUNCE_FAST_MS : BOUNCE_EVERY_MS;
    if (anySent && !sending && Date.now() - lastBounceCheck > every) await checkBounces(false);
  } catch (err) {
    $("#gmail-state").textContent = "Can't reach the app. Is `uv run main.py` still running?";
  }
  setTimeout(tick, gmail && (gmail.outbox.running || gmail.connecting) ? 2000 : 6000);
}

// ------------------------------------------------------------------ actions

$("#add-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const text = $("#add-text").value.trim();
  const ok = $("#add-ok");
  ok.hidden = true;
  if (!text.includes("@")) return showError("#add-error", "Paste at least one email address.");
  showError("#add-error", "");
  const btn = $("#btn-add");
  btn.disabled = true;
  btn.textContent = "Checking…";
  try {
    const before = new Set(rows.map((r) => r.email));
    const r = await post("/api/emails/add", { text, name: $("#add-name").value.trim() });
    let msg = `Added ${r.added} address${r.added === 1 ? "" : "es"} to the list below.`;
    if (r.existing) msg += ` ${r.existing} already in the list.`;
    if (r.unreadable.length) showError("#add-error", `Couldn't read: ${r.unreadable.join(", ")}`);
    ok.textContent = msg;
    ok.hidden = false;
    $("#add-text").value = "";
    await refresh();
    justAdded = new Set(rows.map((x) => x.email).filter((x) => !before.has(x)));
    filter = "all";
    renderFilters();
    renderTable();
    const first = document.querySelector("#emails-table tr.is-new");
    if (first) first.scrollIntoView({ block: "center", behavior: "smooth" });
    setTimeout(() => { justAdded = new Set(); renderTable(); }, 4000);
  } catch (err) {
    showError("#add-error", err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "Add and check";
  }
});

$("#btn-import").addEventListener("click", async () => {
  try {
    const r = await post("/api/emails/import-results");
    toast(r.added ? `Added ${r.added} address${r.added === 1 ? "" : "es"} from Discovery.` : "No new addresses in Discovery results.");
    await refresh();
  } catch (err) { toast(err.message, true); }
});

$("#btn-connect").addEventListener("click", async () => {
  try {
    await post(gmail.connected ? "/api/gmail/disconnect" : "/api/gmail/connect");
    if (!gmail.connected) toast("Sign in to Google in the tab that opens.");
    await refresh();
  } catch (err) { toast(err.message, true); }
});

$("#btn-bounces").addEventListener("click", () => checkBounces(true));

$("#select-all").addEventListener("change", (e) => {
  for (const r of shownRows()) e.target.checked ? selected.add(r.email) : selected.delete(r.email);
  renderTable();
});

document.querySelectorAll("[data-bulk]").forEach((b) => b.addEventListener("click", async () => {
  const emails = [...selected];
  const action = b.dataset.bulk;
  if (action === "remove" && !confirm(`Remove ${emails.length} address${emails.length === 1 ? "" : "es"} from the list?`)) return;
  try {
    if (action === "approve" || action === "unapprove") {
      await post("/api/emails/approve", { emails, approved: action === "approve" });
    } else if (action === "recheck") {
      await post("/api/emails/recheck", { emails });
    } else {
      await post("/api/emails/remove", { emails });
      selected.clear();
    }
    await refresh();
  } catch (err) { toast(err.message, true); }
}));

$("#compose").addEventListener("submit", async (e) => {
  e.preventDefault();
  const subject = $("#subject").value.trim();
  const body = $("#body").value.trim();
  if (!subject || !body) return showError("#compose-error", "Write a subject and a message first.");
  showError("#compose-error", "");
  const allow_resend = $("#resend").checked;
  const emails = sendTargets();
  await saveTemplate();
  try {
    const plan = await post("/api/gmail/plan", { emails, allow_resend });
    const n = plan.send.length;
    $("#confirm-title").textContent = n ? `Send ${n} email${n === 1 ? "" : "s"}?` : "Nothing to send";
    $("#confirm-text").textContent = n
      ? `From ${gmail.address}, one at a time with a ${gmail.delay_sec}s pause. Each address gets its own copy.`
      : "None of the selected addresses can be sent to right now:";
    $("#confirm-skipped").replaceChildren(...plan.skipped.slice(0, 12).map((s) =>
      el("li", { text: `${s.email}: ${s.reason}` })));
    $("#confirm-send").hidden = n === 0;
    const dlg = $("#confirm");
    dlg.returnValue = "";
    dlg.showModal();
    dlg.addEventListener("close", async function onClose() {
      dlg.removeEventListener("close", onClose);
      if (dlg.returnValue !== "send") return;
      try {
        const r = await post("/api/gmail/send", { subject, body, emails, allow_resend });
        toast(`Sending ${r.send.length} email${r.send.length === 1 ? "" : "s"}. Bounces are checked every minute for the next 15 minutes.`);
        lastSendActivity = Date.now();
        await refresh();
      } catch (err) { showError("#compose-error", err.message); }
    });
  } catch (err) { showError("#compose-error", err.message); }
});

// ------------------------------------------------------------------ template

let saveTimer = null;
let template = null;

async function loadTemplate() {
  try {
    template = await api("/api/template");
    $("#subject").value = template.subject;
    $("#body").value = template.body;
    $("#sender").value = template.sender_name || "";
  } catch (err) { /* fields stay empty */ }
}

async function saveTemplate() {
  clearTimeout(saveTimer);
  try {
    await post("/api/template", {
      subject: $("#subject").value, body: $("#body").value, sender_name: $("#sender").value,
    });
  } catch (err) { /* not fatal: the send request carries the text anyway */ }
}

for (const id of ["#subject", "#body", "#sender"]) {
  $(id).addEventListener("input", () => {
    clearTimeout(saveTimer);
    saveTimer = setTimeout(saveTemplate, 800);
  });
}
$("#resend").addEventListener("change", renderBulk);
$("#btn-reset").addEventListener("click", async () => {
  if (!template) return;
  $("#subject").value = template.default_subject;
  $("#body").value = template.default_body;
  await saveTemplate();
  toast("Original email text restored.");
});

$("#btn-stop-send").addEventListener("click", async () => {
  try { await post("/api/gmail/stop"); toast("Sending stopped."); await refresh(); }
  catch (err) { toast(err.message, true); }
});

loadTemplate();
tick();

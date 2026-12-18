"use strict";

const $ = id => document.getElementById(id);
const discoveryMethods = {direct_search: "Direct Search", linkedin: "LinkedIn", youtube: "YouTube", email_guessing: "Guess Emails"};
const methods = {...discoveryMethods, discovery: "Discovery"};
const sourceLabels = {
  youtube_description: "YouTube description", youtube_business_email: "YouTube business contact",
  direct_search: "Website", exa_answer: "Exa Answer", linkedin_contactout: "LinkedIn · ContactOut",
  linkedin_salesql: "LinkedIn · SalesQL", linkedin_extension: "LinkedIn",
  manual_youtube: "YouTube · Manual", manual_linkedin: "LinkedIn · Manual",
  manual_direct_search: "Direct Search · Manual", manual_discovery: "Manual discovery",
  manual_email_guess: "Confirmed email suggestion",
};
const overallLabels = {
  queued: "Pending", paused: "Pending", running: "Running", completed: "Completed",
  partial: "Partially Completed", failed: "Failed",
};
const sourceStates = {pending: "Pending", running: "Running", completed: "Completed", failed: "Failed",
  skipped: "Skipped", disabled: "Off", not_run: "Not run"};
const deliveryStates = {
  no_bounce_yet: ["Sent · No bounce yet", "completed"], bounced: ["Sent · Bounced", "failed"],
  rejected: ["Sent · Rejected", "failed"], delayed: ["Sent · Delayed", "partial"],
};
const outreachStates = {
  queued: ["Queued to send", "running"], sending: ["Sending", "running"],
  skipped: ["Not sent · Skipped", "partial"], failed: ["Not sent · Failed", "failed"],
  interrupted: ["Not sent · Queue stopped", "partial"], uncertain: ["Send status unconfirmed", "partial"],
};
const importTypes = {
  csv: "text/csv", xlsx: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", xls: "application/vnd.ms-excel",
};

let page = 1;
let list;
let listVersion = 0;
let monitor;
let selection = new Set();
let busy = false;
let selectingAll = false;
let importing = false;
let activityOpen = false;
let logRead = false;
let logKey = "";
let executionKey = "";
let renderKey = "";
let detail;
let detailTask;
let detailRequest = 0;
let detailPending = false;
const detailKeys = new Map();
let emailSyncing = false;
let lastEmailSync = 0;
let emailSyncError = "";
let creatorsToDelete = [];
let toastTimer;

function node(tag, props = {}, ...children) {
  const item = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key === "class") item.className = value;
    else if (key.startsWith("aria-")) item.setAttribute(key, value);
    else item[key] = value;
  }
  item.append(...children.filter(child => child != null));
  return item;
}

function button(label, action, className = "btn btn-quiet btn-small") {
  const control = node("button", {type: "button", class: className}, label);
  control.addEventListener("click", action);
  return control;
}

function link(label, href, external = false) {
  return node("a", {class: "link", href, ...(external ? {target: "_blank", rel: "noopener noreferrer"} : {})}, label);
}

function toast(message, error = false) {
  const item = $("toast");
  item.hidden = false;
  item.textContent = message;
  item.classList.toggle("bad", error);
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { item.hidden = true; }, 5500);
}

function profileName(id) {
  return monitor?.discovery.profiles.find(profile => profile.profile_id === id)?.name || id;
}

function reserved(id) {
  return Boolean(monitor?.discovery.reserved[id]);
}

function activeProfileFor(task) {
  return monitor?.discovery.reserved[task.task_id] || task.preferred_profile || task.assigned_profile;
}

function chip(label, state) {
  return node("span", {class: "state-chip " + state}, label);
}

function sourceChip(task, method) {
  const current = monitor?.discovery.profiles.find(profile => profile.current?.task_id === task.task_id)?.current;
  const source = task.sources[method];
  if (current?.method === method && source?.status === "pending") return chip("Running", "running");
  if (!source) return chip(task.status === "queued" ? "Pending" : "—", "pending");
  if (method === "email_guessing") {
    const label = source.status === "completed" ? (source.emails ? `${source.emails} guessed` : "No guesses")
      : source.reason === "no_domain" ? "No business domain" : source.reason === "no_email" ? "No email found" : sourceStates[source.status];
    const pill = chip(label, source.status);
    if (source.message) pill.title = source.message;
    return pill;
  }
  const label = source.status === "completed" && source.emails === 0 ? "No email" : (sourceStates[source.status] || "—");
  return chip(label, source.status);
}

function verificationChip(task) {
  const {passed, flagged, pending} = task.email_checks;
  if (!task.emails) return chip("No emails", "pending");
  let pill;
  if (flagged) pill = chip(`${flagged} to review`, "partial");
  else if (!passed) pill = chip("Pending", "pending");
  else if (pending) pill = chip(`${passed}/${task.emails} checked`, "running");
  else pill = chip("Domain OK", "completed");
  pill.title = `${passed} passed · ${flagged} invalid or risky · ${pending} pending`;
  return pill;
}

function creatorRow(task) {
  const checked = node("input", {type: "checkbox", checked: selection.has(task.task_id), disabled: reserved(task.task_id),
    "aria-label": "Select " + (task.name || task.creator_id)});
  checked.addEventListener("change", () => {
    if (checked.checked) selection.add(task.task_id);
    else selection.delete(task.task_id);
    renderControls();
  });
  const profile = activeProfileFor(task);
  const running = Boolean(monitor?.discovery.profiles.some(item => item.current?.task_id === task.task_id));
  const status = running ? "running" : task.status;
  const name = task.name || task.creator_id;
  return node("tr", {class: task.review_issues.length ? "needs-review" : ""},
    node("td", {}, checked),
    node("td", {class: "creator-name"}, node("strong", {}, name), task.youtube_url ? link("YouTube channel ↗", task.youtube_url, true) : null),
    node("td", {}, profile ? profileName(profile) : "Automatic",
      task.assigned_profile && !task.preferred_profile && !reserved(task.task_id) ? node("small", {class: "data"}, "Last used") : null),
    node("td", {}, chip(overallLabels[status] || "Pending", status)),
    ...Object.keys(discoveryMethods).map(method => node("td", {}, sourceChip(task, method))),
    node("td", {class: "num"}, String(task.emails)),
    node("td", {}, verificationChip(task)),
    node("td", {}, button("View Results", () => showDetails(task.task_id))));
}

function renderTable() {
  if (!list) return;
  const profileContext = monitor?.discovery.profiles.map(({profile_id, name, current}) =>
    [profile_id, name, current?.task_id, current?.method]);
  const key = JSON.stringify([list, profileContext, list.rows.map(task => [reserved(task.task_id), selection.has(task.task_id)])]);
  if (key !== renderKey) {
    renderKey = key;
    $("tasks-table").tBodies[0].replaceChildren(...list.rows.map(creatorRow));
  }
  const start = (list.page - 1) * 5 + 1;
  const end = start + list.rows.length - 1;
  $("records-status").textContent = list.total
    ? "Showing " + start + "–" + end + " of " + list.total + " creators"
    : "Showing 0 of " + list.imported + " creators";
  $("tasks-empty").hidden = Boolean(list.rows.length);
  $("tasks-empty").textContent = list.imported ? "No creators match this view." : "Import a file to get started.";
  $("previous-page").disabled = page <= 1;
  $("next-page").disabled = page >= list.pages;
  renderControls();
}

async function refreshList() {
  const version = ++listVersion;
  const view = $("creator-filter").value;
  try {
    const data = await Desk.api("/api/discovery/creators?" + new URLSearchParams({page, view}));
    if (version !== listVersion) return;
    list = data;
    page = data.page;
    renderTable();
  } catch (error) {
    if (version === listVersion) $("records-status").textContent = error.message;
  }
}

function renderControls() {
  const total = list?.imported || 0;
  const active = Boolean(monitor?.discovery.active);
  const invalid = [...selection].some(reserved);
  $("selection-count").textContent = selection.size + " selected";
  if (!selectingAll) {
    $("select-all-creators").checked = total > 0 && selection.size === total;
    $("select-all-creators").indeterminate = selection.size > 0 && selection.size < total;
  }
  $("select-all-creators").disabled = !total || busy;
  $("run-discovery").disabled = busy || importing || active || !selection.size || invalid;
  $("stop-discovery").hidden = !active;
  $("stop-discovery").disabled = busy || Boolean(monitor?.discovery.stopping);
  $("auto-outreach-note").hidden = !monitor?.automatic_outreach;
  $("assign-profile").disabled = busy || !selection.size || invalid;
  $("delete-creators").disabled = busy || importing || !selection.size || invalid;
}

function populateAssignments(profiles) {
  const picker = $("assign-profile");
  const key = JSON.stringify(profiles.map(profile => [profile.profile_id, profile.name]));
  if (picker.dataset.options === key) return;
  picker.dataset.options = key;
  const placeholder = new Option("Assign profile…", "", true, true);
  placeholder.disabled = true;
  picker.replaceChildren(placeholder, new Option("Automatic assignment", "auto"),
    ...profiles.map(profile => new Option(profile.name, profile.profile_id)));
}

function renderProfiles(discovery) {
  populateAssignments(discovery.profiles);
  $("profile-capacity").textContent = discovery.active
    ? discovery.finished + " of " + discovery.total + " finished · " + discovery.running + " profiles running"
    : "Up to " + discovery.capacity.limit + (discovery.capacity.limit === 1 ? " profile" : " profiles") + " can run at once.";
  $("profile-list").replaceChildren(...discovery.profiles.map(profile => {
    const label = {busy: "Busy", unavailable: "Unavailable", available: "Available"}[profile.status] || "Available";
    return node("article", {class: "profile-tile"},
      node("div", {class: "profile-tile-heading"}, node("strong", {}, profile.name), chip(label, profile.status)),
      node("div", {class: "help"}, profile.assigned + " assigned", profile.active ? " · Active profile" : ""),
      profile.current ? node("p", {class: "profile-current"}, profile.current.name || profile.current.youtube_url) : null);
  }));
}

function renderExecutions() {
  if (!activityOpen || !monitor) return;
  const profiles = monitor.discovery.profiles.filter(profile => profile.progress);
  const key = JSON.stringify([profiles, monitor.discovery.finishing]);
  if (executionKey === key) return;
  executionKey = key;
  const cards = profiles.map(profile => {
    const progress = profile.progress;
    const bar = node("progress", {max: Math.max(1, progress.total), value: progress.finished, "aria-label": profile.name + " progress"});
    const current = profile.current;
    const intervention = profile.intervention;
    return node("section", {class: "execution"},
      node("strong", {}, profile.name),
      node("p", {}, current ? [current.name || "Creator", methods[current.method], (current.step || "").replaceAll("_", " ")].filter(Boolean).join(" · ") : "Preparing discovery"),
      bar, node("small", {}, progress.finished + " of " + progress.total + " finished"),
      intervention ? node("div", {class: "execution-attention"}, node("p", {}, intervention.message),
        node("div", {class: "record-actions"},
          button("Continue", () => decide(profile.profile_id, "resume")),
          button("Skip step", () => decide(profile.profile_id, "skip")))) : null);
  });
  if (monitor.discovery.finishing) cards.push(node("p", {class: "help"}, "Checking recipients before automatic outreach."));
  $("live-executions").replaceChildren(...cards);
}

async function decide(profile_id, decision) {
  try {
    await Desk.api("/api/discovery/decide", {profile_id, decision});
    await Desk.refreshMonitor();
  } catch (error) { toast(error.message, true); }
}

async function refreshLogs() {
  if (!activityOpen || logRead) return;
  logRead = true;
  try {
    const logs = await Desk.api("/api/logs");
    if (!activityOpen) return;
    const key = logs.at(-1)?.event_id || String(logs.length);
    $("logs-status").textContent = logs.length ? "" : "No activity recorded yet.";
    if (key === logKey) return;
    logKey = key;
    const log = $("execution-logs");
    const follow = log.scrollTop + log.clientHeight >= log.scrollHeight - 12;
    log.replaceChildren(...logs.map(entry => node("li", {class: entry.level},
      node("time", {}, entry.timestamp ? new Date(entry.timestamp).toLocaleTimeString() : ""),
      node("div", {}, node("small", {}, (entry.profile_id ? profileName(entry.profile_id) + " · " : "") + entry.level),
        node("p", {}, entry.msg)))));
    if (follow) log.scrollTop = log.scrollHeight;
  } catch (error) {
    $("logs-status").textContent = error.message;
  } finally {
    logRead = false;
  }
}

function setActivity(open) {
  activityOpen = open;
  $("activity").hidden = !open;
  $("activity-toggle").setAttribute("aria-expanded", String(open));
  $("discovery-workspace").classList.toggle("activity-open", open);
  if (open) {
    renderExecutions();
    refreshLogs();
  } else if (location.hash === "#activity") {
    history.replaceState(null, "", location.pathname + location.search);
  }
}

function viewFromUrl() {
  const view = new URLSearchParams(location.search).get("view");
  if (view === "review" || view === "failed") $("creator-filter").value = view;
  if (location.hash === "#activity") setActivity(true);
}

function showImport(message, tone, errors = []) {
  const result = $("import-result");
  result.hidden = false;
  result.dataset.tone = tone;
  $("import-summary").textContent = message;
  $("import-issues").hidden = !errors.length;
  $("import-issues").open = Boolean(errors.length);
  $("import-issues-title").textContent = errors.length + " rows to fix";
  $("import-rows").replaceChildren(...errors.slice(0, 100).map(row =>
    node("li", {}, (row.sheet ? row.sheet + " · " : "") + "Row " + row.line + ". " + row.reason)));
  if (errors.length > 100) $("import-rows").append(node("li", {}, "Showing the first 100 issues. Correct these and upload again."));
}

async function importFile(file) {
  if (!file || importing) return;
  const kind = file.name.split(".").pop().toLowerCase();
  if (!importTypes[kind]) return showImport("Choose a CSV, .xlsx, or .xls file.", "error");
  if (file.size > 10 * 1024 * 1024) return showImport("Upload a file up to 10 MB.", "error");
  importing = true;
  $("file").disabled = true;
  renderControls();
  showImport("Importing " + file.name + "…", "neutral");
  try {
    const result = await Desk.api("/api/import", file, importTypes[kind]);
    const summary = ["Added " + result.added + " creators."];
    if (result.duplicates) summary.push(result.duplicates + " duplicates skipped.");
    if (result.invalid) summary.push(result.invalid + " rows need correction.");
    if (!result.added && !result.duplicates && !result.invalid) summary.push("No creator rows were found.");
    showImport(summary.join(" "), result.invalid ? "warning" : "success", result.invalid_rows);
    $("creator-filter").value = "all";
    page = 1;
    await refreshList();
  } catch (error) {
    showImport(error.message, "error");
  } finally {
    importing = false;
    $("file").value = "";
    $("file").disabled = false;
    renderControls();
  }
}

async function copy(text) {
  try {
    await navigator.clipboard.writeText(text);
    toast("Copied to clipboard.");
  } catch {
    toast("Clipboard unavailable. You can select and copy the address.", true);
  }
}

function manualReview(creator) {
  const grouped = new Map();
  for (const issue of creator.review_issues) {
    if (!grouped.has(issue.method)) grouped.set(issue.method, []);
    grouped.get(issue.method).push(issue);
  }
  return [...grouped].map(([method, issues], index) => {
    const id = "manual-email-" + index;
    const input = node("input", {id, type: "email", required: true});
    const form = node("form", {class: "manual-source-form"});
    const sourceUrl = issues.find(issue => issue.url)?.url;
    const checked = button("Checked, no email", () => resolve(""), "btn btn-quiet btn-small");
    const save = node("button", {type: "submit", class: "btn btn-small"}, "Save email");
    const feedback = node("p", {class: "form-error", role: "alert"});
    async function resolve(email) {
      checked.disabled = save.disabled = true;
      try {
        await Desk.api("/api/discovery/resolve", {task_id: creator.task_id, method, email});
        toast("Source marked checked.");
        await Promise.all([showDetails(creator.task_id, false), refreshList(), Desk.refreshMonitor()]);
      } catch (error) {
        feedback.textContent = error.message;
      } finally {
        checked.disabled = save.disabled = false;
      }
    }
    form.addEventListener("submit", event => {
      event.preventDefault();
      resolve(input.value.trim());
    });
    form.append(node("label", {htmlFor: id}, "Email found manually"), input,
      node("div", {class: "record-actions"}, save, checked), feedback);
    return node("section", {class: "manual-source"},
      node("div", {class: "records-heading"}, node("h3", {}, methods[method] || method),
        sourceUrl && /^https?:\/\//i.test(sourceUrl) ? link(method === "youtube" ? "Open YouTube About ↗" : "Open channel ↗", sourceUrl, true) : null),
      ...issues.map(issue => node("p", {}, issue.message)), form);
  });
}

function groupEmails(rows) {
  const addresses = new Map();
  for (const row of rows) {
    const address = row.email.trim().toLowerCase();
    if (!addresses.has(address)) addresses.set(address, {email: address, sources: new Set(),
      urls: new Set(), verification: row, delivery: row});
    const item = addresses.get(address);
    for (const source of row.source.split(";").filter(Boolean)) item.sources.add(sourceLabels[source] || source);
    if (row.source.split(";").some(source => source && source !== "exa_answer")) {
      for (const url of (row.source_url || "").split(";").filter(url => /^https?:\/\//i.test(url))) item.urls.add(url);
    }
    if (row.verification_status !== "pending") item.verification = row;
    if (row.sent && !item.delivery.sent) item.delivery = row;
  }
  const groups = new Map();
  for (const item of addresses.values()) {
    const label = [...item.sources][0] || "Other";
    if (!groups.has(label)) groups.set(label, []);
    groups.get(label).push(item);
  }
  return {addresses: [...addresses.keys()], groups};
}

function emailStatus(item) {
  const check = item.verification;
  const delivery = item.delivery;
  const verification = {
    unknown: [check.domain_status === "a_record_only" ? "Domain may receive mail" : "Domain OK", "completed"],
    verified: ["Verified", "completed"], invalid: ["Invalid address or domain", "failed"],
    risky: ["Risky address", "partial"], pending: ["Verification pending", "pending"],
  };
  const [label, state] = verification[check.verification_status] || verification.pending;
  const [deliveryLabel, deliveryState] = deliveryStates[delivery.delivery_status]
    || (delivery.sent ? ["Sent", "completed"] : outreachStates[delivery.outreach_state] || ["Not sent", "pending"]);
  const checked = chip(label, state);
  if (check.verification_status === "unknown") checked.title = "The mail domain passed the DNS check. The mailbox is unconfirmed.";
  const sent = chip(deliveryLabel, deliveryState);
  if (delivery.sent_at) sent.title = `Sent ${Desk.date(delivery.sent_at)}`;
  return node("div", {class: "email-status"}, checked, sent,
    delivery.outreach_removed ? chip("Removed from Outreach", "pending") : null);
}

function renderDiscoveredEmails(groups) {
  return [...groups].map(([label, items]) => node("section", {class: "email-source"}, node("h3", {}, label),
    ...items.map(item => node("div", {class: "detail-email"},
      node("div", {}, node("strong", {}, item.email), node("p", {class: "help"}, [...item.sources].join(" · "),
        item.sources.size > 1 ? ` · ${item.sources.size} sources` : ""),
        emailStatus(item),
        item.delivery.bounce_reason ? node("p", {class: "help"}, [item.delivery.bounce_code, item.delivery.bounce_reason].filter(Boolean).join(" ")) : null,
        !item.delivery.sent && item.delivery.outreach_reason ? node("p", {class: "help"}, item.delivery.outreach_reason) : null,
        ...[...item.urls].map((url, index) => link(item.urls.size === 1 ? "View source ↗" : `Source ${index + 1} ↗`, url, true))),
      button("Copy", () => copy(item.email))))));
}

function updateDetailSection(id, data, render) {
  const key = JSON.stringify(data);
  if (detailKeys.get(id) === key) return;
  detailKeys.set(id, key);
  $(id).replaceChildren(...render());
}

function renderGuesses(creator, guesses) {
  if (!guesses.status) return [];
  const items = guesses.emails.map((email, index) => {
    const contact = guesses.contacts[email];
    const id = `guess-source-${index}`;
    const input = node("input", {id, type: "url", required: true, placeholder: "https://…"});
    const save = node("button", {type: "submit", class: "btn btn-small"}, "Save confirmed email");
    const feedback = node("p", {class: "form-error", role: "alert"});
    const form = node("form", {class: "manual-source-form"}, node("label", {htmlFor: id}, "Public page where you found this email"),
      input, node("div", {class: "record-actions"}, save), feedback);
    form.addEventListener("submit", async event => {
      event.preventDefault();
      save.disabled = true;
      feedback.textContent = "";
      try {
        await Desk.api("/api/discovery/confirm-guess", {task_id: creator.task_id, email, source_url: input.value});
        toast("Email confirmed and saved.");
        await Promise.all([showDetails(creator.task_id, false), refreshList()]);
      } catch (error) { feedback.textContent = error.message; }
      finally { save.disabled = false; }
    });
    return node("div", {class: "guess-item"},
      node("div", {class: "detail-email"},
        node("div", {}, node("strong", {}, email), node("p", {class: "help"}, "Guessed"),
          emailStatus({verification: contact, delivery: contact}),
          contact.bounce_reason ? node("p", {class: "help"}, [contact.bounce_code, contact.bounce_reason].filter(Boolean).join(" ")) : null,
          !contact.sent && contact.outreach_reason ? node("p", {class: "help"}, contact.outreach_reason) : null),
        button("Copy", () => copy(email))),
      creator.status === "running" ? null : node("details", {}, node("summary", {}, "Confirm from source"), form));
  });
  const statusMessages = {disabled: "Enable automatic suggestions in Settings → Email guessing.",
    not_run: "Run discovery for this creator to generate suggestions.", pending: "Waiting for the other discovery methods.",
    running: "Generating email suggestions…"};
  const message = guesses.message || statusMessages[guesses.status] || (items.length
    ? "These suggestions are based on addresses found for this creator." : "No additional email addresses to suggest.");
  return [node("section", {class: "email-source"}, node("h3", {}, "Email guesses"),
    node("p", {class: guesses.status === "failed" ? "form-error" : "help"}, message), ...items)];
}

async function showDetails(taskId, open = true) {
  const request = ++detailRequest;
  detailPending = true;
  try {
    const {creator, emails, guesses} = await Desk.api("/api/discovery/details?" + new URLSearchParams({task_id: taskId}));
    if (request !== detailRequest) return;
    if (detailTask !== taskId) detailKeys.clear();
    detailTask = taskId;
    const {addresses, groups} = groupEmails(emails);
    detail = addresses;
    $("detail-title").textContent = creator.name || "Creator results";
    $("detail-status").textContent = overallLabels[creator.status] + " · " + addresses.length + " email" + (addresses.length === 1 ? "" : "s");
    updateDetailSection("detail-review", creator.review_issues, () => manualReview(creator));
    $("copy-all-emails").disabled = !addresses.length;
    updateDetailSection("detail-emails", emails, () => addresses.length
      ? renderDiscoveredEmails(groups) : [node("p", {class: "empty"}, "No emails discovered.")]);
    updateDetailSection("detail-guesses", [guesses, creator.status], () => renderGuesses(creator, guesses));
    if (open && !$("creator-details").open) $("creator-details").showModal();
  } catch (error) { if (request === detailRequest && open) toast(error.message, true); }
  finally { if (request === detailRequest) detailPending = false; }
}

async function syncEmailChecks() {
  if (emailSyncing || Date.now() - lastEmailSync < 4000) return;
  emailSyncing = true;
  lastEmailSync = Date.now();
  try {
    const {added} = await Desk.syncDiscoveredEmails();
    emailSyncError = "";
    if (added) {
      refreshList();
      if (detailTask && !detailPending) showDetails(detailTask, false);
    }
  } catch (error) {
    if (error.message !== emailSyncError) toast(`Could not check discovered emails. ${error.message}`, true);
    emailSyncError = error.message;
  } finally { emailSyncing = false; }
}

async function changeSelection(checked) {
  busy = true;
  selectingAll = true;
  renderControls();
  try {
    selection = checked ? new Set(await Desk.api("/api/discovery/creator-ids")) : new Set();
    renderTable();
  } catch (error) {
    toast(error.message, true);
  } finally {
    selectingAll = false;
    busy = false;
    renderControls();
  }
}

async function runAction(action, body, done) {
  if (busy) return;
  busy = true;
  renderControls();
  try {
    const result = await Desk.api("/api/discovery/" + action, body);
    if (done) done(result);
    await Promise.all([refreshList(), Desk.refreshMonitor()]);
  } catch (error) { toast(error.message, true); }
  finally {
    busy = false;
    renderControls();
  }
}

$("activity-toggle").addEventListener("click", () => setActivity(!activityOpen));
$("close-activity").addEventListener("click", () => { setActivity(false); $("activity-toggle").focus(); });
$("file").addEventListener("change", event => importFile(event.target.files[0]));
$("drop").addEventListener("dragover", event => { event.preventDefault(); $("drop").classList.add("over"); });
$("drop").addEventListener("dragleave", () => $("drop").classList.remove("over"));
$("drop").addEventListener("drop", event => {
  event.preventDefault();
  $("drop").classList.remove("over");
  if (event.dataTransfer.files.length > 1) return showImport("Upload one file at a time.", "error");
  importFile(event.dataTransfer.files[0]);
});
$("add-form").addEventListener("submit", async event => {
  event.preventDefault();
  const form = event.currentTarget;
  const control = event.submitter;
  control.disabled = true;
  $("add-error").hidden = true;
  try {
    const result = await Desk.api("/api/creators", Object.fromEntries(new FormData(form)));
    toast(result.added ? "Creator added." : "That creator is already in the list.");
    form.reset();
    await refreshList();
  } catch (error) {
    $("add-error").textContent = error.message;
    $("add-error").hidden = false;
  } finally { control.disabled = false; }
});
$("previous-page").addEventListener("click", () => { page--; refreshList(); });
$("next-page").addEventListener("click", () => { page++; refreshList(); });
$("creator-filter").addEventListener("change", () => { page = 1; refreshList(); });
$("select-all-creators").addEventListener("change", event => changeSelection(event.target.checked));
$("assign-profile").addEventListener("change", event => {
  const value = event.currentTarget.value;
  event.currentTarget.value = "";
  if (value) runAction("assign", {task_ids: [...selection], profile_id: value === "auto" ? "" : value}, () => toast("Profile assignment saved."));
});
$("delete-creators").addEventListener("click", () => {
  creatorsToDelete = [...selection];
  const count = creatorsToDelete.length;
  $("delete-creators-text").textContent = `Delete ${count} ${count === 1 ? "creator" : "creators"} and their saved Discovery results? Manage saved recipients in Outreach.`;
  const dialog = $("delete-creators-dialog");
  dialog.returnValue = "";
  dialog.showModal();
});
$("delete-creators-dialog").addEventListener("close", event => {
  const ids = creatorsToDelete;
  creatorsToDelete = [];
  if (event.currentTarget.returnValue !== "delete") return;
  runAction("delete", {task_ids: ids}, result => {
    for (const id of ids) selection.delete(id);
    toast(`Deleted ${result.deleted} ${result.deleted === 1 ? "creator" : "creators"}.`);
  });
});
$("run-discovery").addEventListener("click", () => runAction("run", {task_ids: [...selection]}, result => {
  selection.clear();
  toast("Discovery started for " + result.total + " creators.");
  setActivity(true);
}));
$("stop-discovery").addEventListener("click", () => runAction("stop", {}, () => toast("Discovery is stopping.")));
$("copy-all-emails").addEventListener("click", () => copy(detail.join("\n")));
$("creator-details").addEventListener("close", () => { detailRequest++; detailTask = ""; detailPending = false; });
window.addEventListener("hashchange", () => { viewFromUrl(); page = 1; refreshList(); });
document.addEventListener("desk-monitor", event => {
  monitor = event.detail;
  renderProfiles(monitor.discovery);
  renderExecutions();
  renderControls();
  refreshList();
  refreshLogs();
  syncEmailChecks();
  if (detailTask && !detailPending && $("creator-details").open) showDetails(detailTask, false);
});
viewFromUrl();
refreshList();
syncEmailChecks();

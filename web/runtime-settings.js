"use strict";

const runtimeForm = document.getElementById("runtime-form");
const runtimeSave = document.getElementById("save-runtime");
let runtimeToken;
let runtimeFields = [];

function runtimeControl(field) {
  const input = document.createElement(field.choices.length ? "select" : "input");
  input.id = `runtime-${field.key.toLowerCase()}`;
  input.disabled = field.external;
  if (field.choices.length) {
    input.replaceChildren(...field.choices.map(value => new Option(value, value)));
  } else {
    input.type = {secret: "password", boolean: "checkbox", integer: "number",
      number: "number", optional_number: "number"}[field.kind] || "text";
    if (input.type === "number") {
      input.min = field.minimum;
      if (field.maximum !== null) input.max = field.maximum;
      input.step = field.kind === "integer" ? "1" : "any";
    }
    if (field.kind === "secret") {
      input.autocomplete = "new-password";
      input.placeholder = field.configured ? "Key saved" : "Enter API key";
    }
  }
  if (field.kind === "boolean") input.checked = field.value;
  else if (field.kind !== "secret") input.value = field.value;
  return input;
}

function runtimeValue(field) {
  return field.kind === "boolean" ? field.input.checked : field.input.value;
}

function runtimeChanges(credentialsOnly = false) {
  return Object.fromEntries(runtimeFields.flatMap(field => {
    if (field.external || (credentialsOnly && field.kind !== "secret")) return [];
    const value = runtimeValue(field);
    if (field.clear?.checked) return [[field.key, ""]];
    return value === field.initial ? [] : [[field.key, value]];
  }));
}

function updateRuntimeButtons() {
  runtimeSave.disabled = !Object.keys(runtimeChanges()).length;
  const credentialsSave = document.getElementById("save-api-keys");
  if (credentialsSave) credentialsSave.disabled = !Object.keys(runtimeChanges(true)).length;
}

function renderRuntimeSettings(config, pending = {}) {
  runtimeToken = config.write_token;
  const groups = document.getElementById("runtime-groups");
  const open = new Set([...groups.querySelectorAll("details[open]")].map(item => item.firstElementChild.textContent));
  runtimeFields = [];
  groups.replaceChildren(...config.groups.map(({name, fields}) => {
    const group = Desk.node("details", undefined, "runtime-group");
    const credentials = fields.every(field => field.kind === "secret");
    if (credentials) group.id = "credentials";
    if (name === "Email guessing") group.id = "email-guessing";
    if (name === "Gmail outreach") group.id = "gmail-outreach";
    group.open = open.has(name) || (group.id && location.hash === `#${group.id}`);
    const grid = Desk.node("div", undefined, "runtime-fields");
    for (const field of fields) {
      field.input = runtimeControl(field);
      field.initial = runtimeValue(field);
      if (Object.hasOwn(pending, field.key)) {
        if (field.kind === "boolean") field.input.checked = pending[field.key];
        else field.input.value = pending[field.key];
      }
      const cell = Desk.node("div", undefined, "runtime-field");
      const label = Desk.node("label", field.label);
      label.htmlFor = field.input.id;
      cell.append(label, field.input);
      if (field.kind === "boolean") cell.classList.add("runtime-toggle");
      if (field.kind === "secret" && field.configured && !field.external) {
        field.clear = document.createElement("input");
        field.clear.type = "checkbox";
        const clear = Desk.node("label", undefined, "check");
        clear.append(field.clear, "Clear saved key");
        field.clear.addEventListener("change", () => { field.input.disabled = field.clear.checked; });
        cell.append(clear);
      }
      const hint = field.external ? "Managed by the operating environment."
        : [field.help, field.kind === "limit" ? "Enter a number or unlimited." : "",
          field.restart ? "Applies after restart." : ""].filter(Boolean).join(" ");
      if (hint) {
        const help = Desk.node("small", hint, "help");
        help.id = `${field.input.id}-help`;
        field.input.setAttribute("aria-describedby", help.id);
        cell.append(help);
      }
      grid.append(cell);
      runtimeFields.push(field);
    }
    group.append(Desk.node("summary", name), grid);
    if (credentials) {
      const actions = Desk.node("div", undefined, "actions");
      const save = Desk.node("button", "Save API keys", "btn");
      save.id = "save-api-keys";
      save.type = "button";
      save.addEventListener("click", () => saveRuntimeSettings(true));
      const status = Desk.node("p", "", "console-status");
      status.id = "credentials-status";
      status.setAttribute("role", "status");
      actions.append(save);
      group.append(actions, status);
    }
    return group;
  }));
  updateRuntimeButtons();
}

runtimeForm.addEventListener("input", updateRuntimeButtons);
function openRuntimeSection() {
  const section = document.getElementById(location.hash.slice(1));
  if (section?.classList.contains("runtime-group")) {
    section.open = true;
    section.scrollIntoView();
  }
}
window.addEventListener("hashchange", openRuntimeSection);
async function saveRuntimeSettings(credentialsOnly = false) {
  const statusId = credentialsOnly ? "credentials-status" : "runtime-status";
  const values = runtimeChanges(credentialsOnly);
  if (!Object.keys(values).length) return;
  const pending = Object.fromEntries(Object.entries(runtimeChanges()).filter(([key]) => !Object.hasOwn(values, key)));
  runtimeSave.disabled = true;
  const groups = document.getElementById("runtime-groups");
  groups.inert = true;
  try {
    Desk.status(statusId, credentialsOnly ? "Saving API keys…" : "Saving runtime settings…");
    const data = await Desk.api("/api/runtime-settings", {write_token: runtimeToken, values});
    renderRuntimeSettings(data, pending);
    Desk.status(statusId, credentialsOnly ? "API keys saved. Saved keys appear as ‘Key saved’." : data.restart_required
      ? "Settings saved. Restart Creator Desk to apply startup changes."
      : "Runtime settings saved.");
    document.dispatchEvent(new Event("runtime-settings-saved"));
  } catch (error) {
    Desk.status(statusId, error.message, true);
  } finally {
    groups.inert = false;
    updateRuntimeButtons();
  }
}
runtimeForm.addEventListener("submit", event => {
  event.preventDefault();
  saveRuntimeSettings();
});
window.addEventListener("beforeunload", event => {
  if (Object.keys(runtimeChanges()).length) {
    event.preventDefault();
    event.returnValue = "";
  }
});
Desk.api("/api/runtime-settings").then(data => {
  renderRuntimeSettings(data);
  openRuntimeSection();
  Desk.status("runtime-status", data.restart_required ? "Restart Creator Desk to apply saved startup changes." : "");
}).catch(error => Desk.status("runtime-status", error.message, true));

"use strict";

const HostedModel = (() => {
  const endpoint = "/api/model/hosted";
  const address = document.getElementById("model-url");
  const status = document.getElementById("hosted-model-state");
  const buttons = {
    start: document.getElementById("model-start"),
    stop: document.getElementById("model-stop"),
  };
  const labels = {
    running: "Running", stopped: "Stopped", starting: "Starting…", stopping: "Stopping…",
    restarting: "Restarting…", error: "The model host reported an error.", unknown: "Current status unknown.",
  };
  let config;
  let version = 0;
  let reading = false;
  let commanding = false;

  function ready() {
    return config?.api_key_set && /^https:\/\//i.test(config.base_url);
  }

  function targetChanged() {
    return config && address.value.trim().replace(/\/+$/, "") !== config.base_url.replace(/\/+$/, "");
  }

  function updateControls() {
    const enabled = ready() && !targetChanged();
    for (const button of Object.values(buttons)) button.disabled = !enabled || commanding;
    if (targetChanged()) status.textContent = "Save the model URL before using these controls.";
    else if (config && !ready()) status.textContent = "Save an HTTPS model URL and API key to enable these controls.";
    return enabled;
  }

  async function refresh() {
    if (!updateControls() || reading || commanding || document.hidden) return;
    reading = true;
    const requestVersion = version;
    try {
      const data = await Desk.api(`${endpoint}/status`);
      if (version === requestVersion && !commanding && !targetChanged()) {
        status.textContent = labels[data.state] || labels.unknown;
      }
    } catch (error) {
      if (version === requestVersion && !commanding && !targetChanged()) status.textContent = error.message;
    } finally {
      reading = false;
    }
  }

  function configure(model) {
    config = model;
    version++;
    refresh();
  }

  for (const [command, button] of Object.entries(buttons)) {
    button.addEventListener("click", async () => {
      if (commanding || !updateControls()) return;
      commanding = true;
      version++;
      updateControls();
      const action = command === "start" ? "Start" : "Stop";
      Desk.status("hosted-model-feedback", `Sending ${action.toLowerCase()} request…`);
      try {
        const data = await Desk.api(`${endpoint}/${command}`, {});
        status.textContent = labels[data.state] || labels.unknown;
        Desk.status("hosted-model-feedback", `${action} requested.`);
      } catch (error) {
        Desk.status("hosted-model-feedback", error.message, true);
      } finally {
        commanding = false;
        refresh();
      }
    });
  }
  address.addEventListener("input", refresh);
  document.addEventListener("visibilitychange", refresh);
  document.addEventListener("runtime-settings-saved", async () => {
    try {
      const data = await Desk.api("/api/settings");
      configure(data.model);
    } catch (error) {
      Desk.status("hosted-model-feedback", error.message, true);
    }
  });
  setInterval(refresh, 5000);
  return {configure};
})();

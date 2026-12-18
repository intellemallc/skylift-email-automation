"use strict";
const Desk = {
  async api(path, body, contentType = "application/json") {
    const options = body === undefined ? {} : {
      method: "POST",
      headers: { "Content-Type": contentType },
      body: contentType === "application/json" ? JSON.stringify(body) : body,
    };
    const response = await fetch(path, options);
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `Request failed (${response.status})`);
    return data;
  },
  syncDiscoveredEmails() {
    return this.api("/api/emails/import-results", {});
  },
  node(tag, text, className) {
    const element = document.createElement(tag);
    if (text !== undefined) element.textContent = text;
    if (className) element.className = className;
    return element;
  },
  time(ms) {
    const value = Number(ms);
    return value < 1000 ? `${value.toFixed(0)} ms` : `${(value / 1000).toFixed(2)} s`;
  },
  date(value) { return value ? new Date(value).toLocaleString() : "—"; },
  browserStatus(state) {
    return {
      offline: "Browser closed",
      idle: "Browser ready",
      busy: "Running",
      paused: "Needs your attention",
      error: "Needs review",
      setup: "Setup browser open",
    }[state] || state;
  },
  status(id, text, error=false) {
    const element=document.getElementById(id); element.textContent=text; element.classList.toggle("error",error);
  },
  async action(button, operation, statusId="page-status") {
    button.disabled=true;
    try { await operation(); } catch(error) { Desk.status(statusId,error.message,true); }
    finally {button.disabled=false;}
  }
};

// Every page uses the same shell, labels and navigation order.
function mountConsole() {
  const host = document.getElementById("app-header");
  if (!host) return;
  host.className = "app-sidebar";
  const skip = Desk.node("a", "Skip to content", "skip-link");
  skip.href = "#main"; document.body.prepend(skip);
  const brand = Desk.node("a", undefined, "app-brand"); brand.href = "/";
  const mark = Desk.node("span", "\u2197", "app-mark"); mark.setAttribute("aria-hidden", "true");
  brand.append(mark, Desk.node("span", "Creator Desk"));
  host.append(brand, Desk.node("p", "Discovery & outreach", "app-caption"));
  const nav = document.createElement("nav"); nav.setAttribute("aria-label", "Main navigation");
  const groups = [
    ["Workspace", [["/", "Discover", "⌕"], ["/emails", "Outreach", "✉"], ["/settings", "Settings", "⚙"]]],
    ["Run details", [["/observability", "Activity & timing", "\u25f7"], ["/captures", "Capture review", "\u25a7"]]],
  ];
  const path = location.pathname.replace(/\/$/, "") || "/";
  for (const [label, links] of groups) {
    nav.append(Desk.node("p", label, "nav-group-label"));
    const group = Desk.node("div", undefined, "app-nav");
    for (const [href, title, index] of links) {
      const link = Desk.node("a"); link.href = href;
      if (path === href) link.setAttribute("aria-current", "page");
      const icon = Desk.node("span", index, /^\d$/.test(index) ? "nav-index" : "nav-symbol");
      icon.setAttribute("aria-hidden", "true"); link.append(icon, Desk.node("span", title)); group.append(link);
    }
    nav.append(group);
  }
  const footer = document.createElement("footer");
  footer.append(Desk.node("strong", "Local workspace"), Desk.node("p", "Browser sessions and records stay on this computer."));
  host.append(nav, footer);
}

// Small, keyboard-accessible tabs shared by import, results and diagnostics.
function mountConsoleTabs() {
  document.querySelectorAll("[data-tabs]").forEach(group => {
    const tabs = [...group.querySelectorAll('[role="tab"]')];
    function select(tab, focus = false) {
      for (const item of tabs) {
        const active = item === tab;
        item.setAttribute("aria-selected", String(active)); item.tabIndex = active ? 0 : -1;
        document.getElementById(item.getAttribute("aria-controls")).hidden = !active;
      }
      if (focus) tab.focus();
    }
    for (const tab of tabs) {
      tab.addEventListener("click", () => select(tab));
      tab.addEventListener("keydown", event => {
        let index = tabs.indexOf(tab);
        if (event.key === "ArrowRight") index = (index + 1) % tabs.length;
        else if (event.key === "ArrowLeft") index = (index + tabs.length - 1) % tabs.length;
        else if (event.key === "Home") index = 0;
        else if (event.key === "End") index = tabs.length - 1;
        else return;
        event.preventDefault(); select(tabs[index], true);
      });
    }
    select(tabs.find(tab => tab.getAttribute("aria-selected") === "true") || tabs[0]);
  });
}
mountConsole();
mountConsoleTabs();

function mountMonitor() {
  const main = document.getElementById("main");
  const path = location.pathname.replace(/\/$/, "") || "/";
  if (!main || !["/", "/emails", "/settings"].includes(path)) return;
  const bar = Desk.node("section", undefined, "monitor-bar");
  bar.setAttribute("aria-label", "System status");
  main.prepend(bar);
  let request;
  let running = false;

  function item(text, href, tone = "") {
    const link = Desk.node("a", text, "monitor-item " + tone);
    link.href = href;
    return link;
  }

  function render(data) {
    const items = [];
    const discovery = data.discovery;
    if (discovery.active) {
      const busy = discovery.profiles.filter(profile => profile.progress);
      const names = busy.map(profile => profile.current ? `${profile.name} · ${profile.current.name || "Creator"}` : profile.name);
      const label = discovery.finishing ? "Preparing outreach"
        : busy.length ? `${busy.length} running · ${names.slice(0, 2).join(" / ")}` : "Discovery starting";
      const activity = item(label, "/#activity", "live");
      if (names.length > 2) activity.title = names.join(" / ");
      items.push(activity);
    }
    if (data.review) items.push(item(`${data.review} need review`, "/?view=review#records", "alert"));
    if (data.failed) items.push(item(`${data.failed} failed`, "/?view=failed#records", "alert"));
    if (data.bounces) items.push(item(`${data.bounces} bounced`, "/emails?delivery=bounced#emails-table", "alert"));
    if (data.alerts.length) {
      const alert = item("System alert", "/#activity", "alert");
      alert.title = data.alerts.at(-1);
      items.push(alert);
    }
    const key = JSON.stringify(items.map(link => [link.textContent, link.href, link.title]));
    if (bar.dataset.items !== key) {
      bar.dataset.items = key;
      bar.replaceChildren(...(items.length ? items : [Desk.node("span", "No items need attention")]));
    }
  }

  Desk.refreshMonitor = () => {
    if (!request) request = Desk.api("/api/monitor").then(data => {
      running = data.discovery.active;
      render(data);
      document.dispatchEvent(new CustomEvent("desk-monitor", {detail: data}));
    }).catch(() => {
      delete bar.dataset.items;
      bar.replaceChildren(Desk.node("span", "Live status unavailable"));
    }).finally(() => { request = null; });
    return request;
  };

  async function poll() {
    if (!document.hidden) await Desk.refreshMonitor();
    setTimeout(poll, running ? 1500 : 4000);
  }
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) Desk.refreshMonitor();
  });
  poll();
}
mountMonitor();

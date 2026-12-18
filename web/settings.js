"use strict";
const byId = id => document.getElementById(id);
let configurationDirty = false;
function setDirty(value) { configurationDirty=value; byId("save-hint").textContent=value?"You have unsaved changes. Save before starting discovery.":"Configuration saved. You can continue to discovery."; }
async function saveWorkflow() {
  if (!byId("workflow-form").reportValidity()) throw new Error("Complete the highlighted settings first.");
  const methods=[...document.querySelectorAll('[name="methods"]:checked')].map(box=>box.value);
  const data=await Desk.api("/api/settings",{methods,search_engine:byId("search-engine").value,model_base_url:byId("model-url").value,model_name:byId("model-name").value,model_prompt:byId("model-prompt").value});
  HostedModel.configure(data.model);
  setDirty(false); Desk.status("page-status","Configuration saved. Continue to discovery when ready.");
}
byId("workflow-form").addEventListener("input",()=>setDirty(true));
window.addEventListener("beforeunload",event=>{if(configurationDirty){event.preventDefault();event.returnValue="";}});
function renderSetupTarget() {
  const profile = byId("profile-select").selectedOptions[0];
  byId("setup-target").textContent = profile ? `Setup profile: ${profile.textContent}` : "Choose a profile above.";
}

async function loadProfiles(selected) {
  const data=await Desk.api("/api/profiles");
  byId("profile-select").replaceChildren(...data.profiles.map(profile => new Option(`${profile.name} (${profile.profile_id})`,profile.profile_id)));
  byId("profile-select").value=selected || data.active;
  const active = data.profiles.find(profile => profile.profile_id === data.active);
  byId("active-profile").textContent="Active profile: "+(active?.name || data.active);
  renderSetupTarget();
}
byId("profile-select").addEventListener("change",renderSetupTarget);
async function loadConfiguration() {
  const data=await Desk.api("/api/settings");
  byId("model-url").value=data.model.base_url; byId("model-name").value=data.model.model;
  HostedModel.configure(data.model);
  byId("model-prompt").value=data.model_prompt; byId("search-engine").value=data.search_engine;
  document.querySelectorAll('[name="methods"]').forEach(box=>box.checked=data.methods.includes(box.value));
  byId("storage-dir").textContent=data.data_dir;
  byId("csv-links").replaceChildren(...data.csv_files.map(name=>{
    const link=Desk.node("a",`${name}.csv`,"link");link.href=`/download/${name}.csv`;return link;
  }));
  Desk.status("page-status","Settings loaded. Save changes before starting a run.");
}
async function sessionStatus() {
  try {
    const data=await Desk.api("/api/status");
    const session=data.session_check;
    byId("session-status").textContent=`${data.profile_name || data.profile_id} · ${Desk.browserStatus(data.state)}`+(session?`\nYouTube: ${session.youtube_signed_in===true?"signed in":session.youtube_signed_in===false?"signed out":"unknown"} · Extensions: ${(session.extensions||[]).filter(e=>e.running).length} running · Checked ${Desk.date(session.checked_at)}`: " · Session check pending.");
    document.querySelector('#workflow-form button[type="submit"]').disabled=data.run_active || data.discovery_active;
    const setupOpen=data.state==="setup", busy=data.run_active || !data.worker_idle;
    byId("setup-browser").hidden=setupOpen; byId("setup-browser").disabled=busy;
    byId("close-setup").hidden=!setupOpen;
    byId("check-session").disabled=busy||setupOpen;
    byId("close-browser").hidden=setupOpen||data.state==="offline";
    byId("close-browser").disabled=busy;
    byId("profile-select").disabled = busy || setupOpen;
    byId("select-profile").disabled = busy || setupOpen || data.state === "idle" || data.profile_locked;
    byId("model-check").disabled=data.run_active || data.discovery_active;
    byId("active-profile").textContent="Active profile: "+(data.profile_name || data.profile_id);
  } catch(error) { Desk.status("page-status",error.message,true); }
  setTimeout(sessionStatus,3000);
}
byId("workflow-form").addEventListener("submit",event=>{
  event.preventDefault();Desk.action(event.submitter,saveWorkflow);
});
byId("select-profile").addEventListener("click",event=>Desk.action(event.currentTarget,async()=>{
  await Desk.api("/api/profiles/select",{profile_id:byId("profile-select").value});
  Desk.status("page-status","Profile selected. Open setup browser to configure its accounts.");
}));
byId("create-profile").addEventListener("submit",event=>{
  event.preventDefault();Desk.action(event.submitter,async()=>{
    const profile=await Desk.api("/api/profiles/create",{profile_id:byId("profile-id").value.trim(),name:byId("profile-name").value.trim()});
    await loadProfiles(profile.profile_id);
    byId("create-profile").reset();
    Desk.status("page-status",`${profile.name} created. Open the setup browser to sign into this profile.`);
  });
});
byId("setup-browser").addEventListener("click", event => Desk.action(event.currentTarget, async () => {
  const profile = await Desk.api("/api/setup-browser/open", {profile_id: byId("profile-select").value});
  byId("active-profile").textContent = `Active profile: ${profile.profile_name}`;
  Desk.status("page-status", `Setup browser opened for ${profile.profile_name}.`);
}));
for(const [id,path] of [["close-setup","/api/setup-browser/close"],["check-session","/api/session-check"],["close-browser","/api/browser/close"]]){
  byId(id).addEventListener("click",event=>Desk.action(event.currentTarget,async()=>{await Desk.api(path,{});Desk.status("page-status","Browser command accepted. Watch session status for completion.");}));
}
byId("model-check").addEventListener("click",event=>Desk.action(event.currentTarget,async()=>{
  Desk.status("model-health","Saving model settings…");
  await saveWorkflow();
  Desk.status("model-health","Settings saved. Checking the endpoint…");
  try {
    const data=await Desk.api("/api/model/check",{});
    Desk.status("model-health",`Endpoint reachable in ${Desk.time(data.duration_ms)}. Model ${data.configured_model_found?"found":"not listed"}. Available: ${data.models.join(", ") || "none"}.`);
  } catch(error) {Desk.status("model-health",`Settings saved. ${error.message}`,true);}
},"model-health"));
Promise.all([loadConfiguration(),loadProfiles()]).then(sessionStatus).catch(error=>Desk.status("page-status",error.message,true));

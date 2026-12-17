"use strict";
const byId = id => document.getElementById(id);
let configurationDirty = false;
function setDirty(value) { configurationDirty=value; byId("save-hint").textContent=value?"You have unsaved changes. Save before starting discovery.":"Configuration saved. You can continue to discovery."; }
async function saveWorkflow() {
  if (!byId("workflow-form").reportValidity()) throw new Error("Complete the highlighted settings first.");
  const methods=[...document.querySelectorAll('[name="methods"]:checked')].map(box=>box.value);
  await Desk.api("/api/settings",{methods,search_engine:byId("search-engine").value,model_base_url:byId("model-url").value,model_name:byId("model-name").value,model_prompt:byId("model-prompt").value});
  setDirty(false); Desk.status("page-status","Configuration saved. Continue to discovery when ready.");
}
byId("workflow-form").addEventListener("input",()=>setDirty(true));
window.addEventListener("beforeunload",event=>{if(configurationDirty){event.preventDefault();event.returnValue="";}});
async function loadProfiles() {
  const data=await Desk.api("/api/profiles");
  byId("profile-select").replaceChildren(...data.profiles.map(profile => new Option(`${profile.name} (${profile.profile_id})`,profile.profile_id)));
  byId("profile-select").value=data.active;
  byId("active-profile").textContent="Active profile: "+data.active;
}
async function loadConfiguration() {
  const data=await Desk.api("/api/settings");
  byId("model-url").value=data.model.base_url; byId("model-name").value=data.model.model;
  byId("model-prompt").value=data.model_prompt; byId("search-engine").value=data.search_engine;
  document.querySelectorAll('[name="methods"]').forEach(box=>box.checked=data.methods.includes(box.value));
  byId("limits").textContent=`YouTube reveals / day: ${data.limits.youtube ?? "unlimited"}\nLinkedIn views / day: ${data.limits.linkedin ?? "unlimited"}\nGmail sends / day: ${data.limits.gmail}\nYouTube step delays: ${data.delays.youtube.join("–")} s\nLinkedIn step delays: ${data.delays.linkedin.join("–")} s\nGmail send delay: ${data.delays.gmail} s\nImage provider: ${data.captcha_provider}`;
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
    byId("session-status").textContent=`Profile: ${data.profile_id} · Browser: ${data.state}`+(session?`\nYouTube: ${session.youtube_signed_in===true?"signed in":session.youtube_signed_in===false?"signed out":"unknown"} · Extensions: ${(session.extensions||[]).filter(e=>e.running).length} running · Checked ${Desk.date(session.checked_at)}`: " · Session has not been checked for this profile.");
    document.querySelector('#workflow-form button[type="submit"]').disabled=data.run_active;
    const setupOpen=data.state==="setup", busy=!!data.run_active||data.state==="busy"||data.state==="paused";
    byId("setup-browser").hidden=setupOpen; byId("setup-browser").disabled=busy;
    byId("close-setup").hidden=!setupOpen;
    byId("check-session").disabled=busy||setupOpen;
    byId("close-browser").hidden=setupOpen||data.state==="offline";
    byId("close-browser").disabled=busy;
    for(const id of ["select-profile","profile-select"])byId(id).disabled=busy||setupOpen;
    byId("model-check").disabled=!!data.run_active;
    byId("active-profile").textContent="Active profile: "+data.profile_id;
  } catch(error) { Desk.status("page-status",error.message,true); }
  setTimeout(sessionStatus,3000);
}
byId("workflow-form").addEventListener("submit",event=>{
  event.preventDefault();Desk.action(event.submitter,saveWorkflow);
});
byId("restore-defaults").addEventListener("click",event=>Desk.action(event.currentTarget,async()=>{
  await Desk.api("/api/settings/reset",{});await loadConfiguration();setDirty(false);Desk.status("page-status","Workflow defaults restored from the current .env configuration.");
}));
byId("select-profile").addEventListener("click",event=>Desk.action(event.currentTarget,async()=>{
  await Desk.api("/api/profiles/select",{profile_id:byId("profile-select").value});
  Desk.status("page-status","Profile selected. Open setup browser to configure its accounts.");
}));
byId("create-profile").addEventListener("submit",event=>{
  event.preventDefault();Desk.action(event.submitter,async()=>{
    await Desk.api("/api/profiles/create",{profile_id:byId("profile-id").value.trim(),name:byId("profile-name").value.trim()});
    await loadProfiles();byId("profile-select").value=byId("profile-id").value.trim();
    Desk.status("page-status","Profile created. Click Use selected profile to activate it.");
  });
});
for(const [id,path] of [["setup-browser","/api/setup-browser/open"],["close-setup","/api/setup-browser/close"],["check-session","/api/session-check"],["close-browser","/api/browser/close"]]){
  byId(id).addEventListener("click",event=>Desk.action(event.currentTarget,async()=>{await Desk.api(path,{});Desk.status("page-status","Browser command accepted. Watch session status for completion.");}));
}
byId("model-check").addEventListener("click",event=>Desk.action(event.currentTarget,async()=>{
  Desk.status("model-health","Saving and checking the endpoint…");
  try {
    await saveWorkflow();
    const data=await Desk.api("/api/model/check",{});
    Desk.status("model-health",`Endpoint reachable in ${Desk.time(data.duration_ms)}. Model ${data.configured_model_found?"found":"not listed"}. Available: ${data.models.join(", ") || "none"}.`);
  } catch(error) {Desk.status("model-health",error.message,true);}
}));
Promise.all([loadConfiguration(),loadProfiles()]).then(sessionStatus).catch(error=>Desk.status("page-status",error.message,true));

"use strict";
const captureId = id => document.getElementById(id);
let modelConfig = null, selectedCapture = null, sendingRequest = false, previewVersion = 0;
const imageMode = () => captureId("image-tab").getAttribute("aria-selected") === "true";
function captureStatus(message, error = false) { captureId("status").textContent = message; captureId("status").classList.toggle("bad-text", error); }
function updateSend() {
  captureId("send").disabled = sendingRequest || !modelConfig || (imageMode() && !selectedCapture);
  captureId("send").textContent = sendingRequest ? "Waiting for response..." : imageMode() ? "Send image + prompt" : "Send text request";
}
async function loadPreview() {
  const version = ++previewVersion; selectedCapture = null; captureId("preview").hidden = true; updateSend();
  if (!captureId("capture").value) return;
  try {
    const data = await Desk.api("/api/capture/preview?file=" + encodeURIComponent(captureId("capture").value));
    if (version !== previewVersion) return;
    selectedCapture = data; captureId("image").src = data.image_url;
    for (const [id, value] of [["filename",data.file],["object",data.object],["instructions",data.instructions],["prompt",data.prompt]]) captureId(id).textContent = value;
    captureId("preview").hidden = false; captureId("capture-status").textContent = "Preview the image and prompt below before sending.";
  } catch (error) { if (version === previewVersion) captureStatus(error.message,true); }
  updateSend();
}
async function loadCaptures() {
  captureId("refresh").disabled = true;
  try {
    const previous = captureId("capture").value, files = await Desk.api("/api/captures");
    captureId("capture").replaceChildren(...files.map(file => new Option(file,file)));
    if (files.includes(previous)) captureId("capture").value = previous;
    captureId("capture-status").textContent = files.length ? "Choose a saved image." : "No captures yet. Image testing needs a saved _grid.png and matching _instructions.txt file in data/captcha/youtube/. Text testing is available now.";
    await loadPreview();
  } catch (error) { captureStatus(error.message,true); }
  finally { captureId("refresh").disabled = false; }
}
captureId("capture").addEventListener("change",loadPreview);
captureId("refresh").addEventListener("click",loadCaptures);
// The shared tab controller changes aria-selected synchronously.
for (const id of ["text-tab","image-tab"]) {
  captureId(id).addEventListener("click",updateSend);
  captureId(id).addEventListener("keydown",() => queueMicrotask(updateSend));
}
captureId("transport").addEventListener("change", () => {
  const direct = captureId("transport").value === "browser";
  captureId("browser-key-field").hidden = !direct;
  captureId("stream-field").hidden = captureId("transport").value !== "openai";
  captureId("transport-note").textContent = direct
    ? "This browser connects directly to the API. Paste the API key above if required. The model server must allow this page's origin (CORS)."
    : captureId("transport").value === "openai"
      ? "Uses OpenAI chat.completions.create with the saved endpoint and API key, the configured timeout, and max_tokens=1024."
      : captureId("transport").value === "python"
      ? "Uses Python HTTP and the API key from .env. Connection failures may involve a proxy, tunnel, or TLS connection."
      : "Playwright sends HTTP requests without opening an automation browser. The API key comes from .env.";
});

async function directBrowserRequest(body, capture) {
  const key = captureId("browser-key").value.trim();
  if (modelConfig.api_key_set && !key) throw new Error("Paste the API key in Connection options for a direct browser request, or select Backend - OpenAI Python SDK.");
  const endpoint = new URL(modelConfig.base_url);
  endpoint.pathname = endpoint.pathname.replace(/\/+$/, "");
  if (!endpoint.pathname.endsWith("/chat/completions")) endpoint.pathname += "/chat/completions";
  const headers = {"Content-Type":"application/json"};
  if (key && key !== "not-needed") headers.Authorization = "Bearer " + key;
  if (/\.ngrok-free\.(dev|app)$/.test(endpoint.hostname)) headers["ngrok-skip-browser-warning"] = "true";
  const content = body.mode === "image" ? [
    {type:"text",text:capture.prompt},
    {type:"image_url",image_url:{url:capture.image_url}},
  ] : body.prompt;
  const payload = {model:modelConfig.model,messages:[{role:"user",content}],max_tokens:1024};
  const started = performance.now(), controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), modelConfig.timeout_sec * 1000);
  let result = null, failure = "", responseText = "";
  try {
    const response = await fetch(endpoint.href,{method:"POST",headers,body:JSON.stringify(payload),
      signal:controller.signal,credentials:"omit",referrerPolicy:"no-referrer"});
    if (!response.ok) throw new Error(`Model API returned HTTP ${response.status}: ${(await response.text()).slice(0,300)}`);
    let data;
    try { data = await response.json(); } catch { throw new Error("The endpoint returned non-JSON data. Check the tunnel URL and forwarded model port."); }
    const message = data.choices?.[0]?.message;
    if (!message || !("content" in message) || (message.content !== null && typeof message.content !== "string")) throw new Error("Model API did not return choices[0].message.content as text.");
    responseText = message.content || "";
    result = {response:responseText,model:modelConfig.model,file:body.file||"",prompt:body.mode==="image"?capture.prompt:body.prompt};
  } catch (error) {
    failure = error.name === "AbortError" ? `Request timed out after ${modelConfig.timeout_sec} seconds.`
      : error instanceof TypeError ? `The browser could not reach the API. Check the tunnel and model server; allow ${location.origin} in the model server's CORS settings, or use the backend connection.` : error.message;
    if (key) failure = failure.split(key).join("[redacted]");
  } finally { clearTimeout(timeout); }
  const duration = performance.now()-started;
  let requestId = "", recordError = "";
  try {
    const logged = await Desk.api("/api/model/record",{file:body.file||"",endpoint:endpoint.href,
      model:modelConfig.model,prompt:body.mode==="image"?capture.prompt:body.prompt,response:responseText,
      status:failure?"failed":"completed",error:failure,duration_ms:duration});
    requestId = logged.request_id;
  } catch { recordError = "Response received, but saving request history failed."; }
  if (failure) throw new Error(failure);
  return {...result,request_id:requestId,elapsed_seconds:(duration/1000).toFixed(2),record_error:recordError};
}
captureId("form").addEventListener("submit",async event => {
  event.preventDefault(); if (sendingRequest || !modelConfig) return;
  const withImage = imageMode(); if (withImage && !selectedCapture) return;
  const body = withImage ? {mode:"image",file:selectedCapture.file} : {mode:"text",prompt:captureId("test-prompt").value.trim()};
  const transport = captureId("transport").value;
  if (transport !== "browser") body.transport = transport;
  if (transport === "openai") body.stream = captureId("sdk-stream").checked;
  if (!withImage && !body.prompt) { captureStatus("Enter a text prompt first.",true); return; }
  sendingRequest = true; updateSend();
  const controls = [...captureId("form").querySelectorAll("input,select,textarea,button")]; controls.forEach(control => control.disabled = true);
  captureId("response").textContent = "Waiting for the model..."; captureId("response-meta").textContent = "";
  captureStatus("Request in progress. Slow models may take several minutes.");
  const started = performance.now();
  const timer = setInterval(() => captureStatus(`Waiting for response: ${Math.floor((performance.now()-started)/1000)} seconds elapsed.`),1000);
  try {
    if (withImage) {
      // Reload preview just before sending so the shown prompt matches the saved template.
      selectedCapture = await Desk.api("/api/capture/preview?file="+encodeURIComponent(body.file));
      captureId("prompt").textContent = selectedCapture.prompt;
    }
    const result = transport === "browser" ? await directBrowserRequest(body,selectedCapture)
      : await Desk.api("/api/model/analyze",body);
    if (withImage) captureId("prompt").textContent = result.prompt;
    captureId("response").textContent = result.response || "(empty response)";
    captureId("response-meta").textContent = `${result.model} | ${result.elapsed_seconds} s | ${withImage ? result.file : "Text only"} | ${result.request_id}`;
    captureStatus(result.record_error || "Response received. The request is saved in Activity & timing.",!!result.record_error);
  } catch (error) { captureId("response").textContent = "Request failed: " + error.message; captureStatus(error.message,true); }
  finally { clearInterval(timer); sendingRequest = false; controls.forEach(control => control.disabled = false); updateSend(); }
});
async function loadConnectionDiagnostics() {
  try {
    const data = await Desk.api("/api/model/diagnostics");
    const proxyInfo = data.proxies.length ? data.proxies.map(proxy => `${proxy.name}: ${proxy.server}`).join("\n") : "No proxy environment variables configured.";
    captureId("connection-info").textContent = `Endpoint: ${data.endpoint}\nModel: ${data.model}\nAPI key: ${data.api_key_set ? "configured" : "not configured"}\nTimeout: ${data.timeout_sec}s\nSDK streaming default: ${data.stream ? "on" : "off"}\n${proxyInfo}\nNO_PROXY: ${data.no_proxy_set ? "configured" : "not set"}`;
  } catch (error) { captureId("connection-info").textContent = error.message; }
}
captureId("connection-check").addEventListener("click", async event => {
  const button = event.currentTarget; button.disabled = true;
  const result = captureId("connection-result"); result.hidden = false; result.textContent = "Checking /models...";
  try {
    const data = await Desk.api("/api/model/check",{});
    result.textContent = `Model list received in ${Desk.time(data.duration_ms)}.\nConfigured model ${data.configured_model_found ? "is listed" : "was not listed"}.\nModels: ${data.models.join(", ") || "none"}`;
    result.classList.remove("bad-text");
  } catch (error) { result.textContent = error.message; result.classList.add("bad-text"); }
  finally { button.disabled = false; await loadConnectionDiagnostics(); }
});
async function initializeCaptureReview() {
  try {
    const data = await Desk.api("/api/settings"); modelConfig = data.model;
    captureId("sdk-stream").checked = modelConfig.stream;
    await loadConnectionDiagnostics();
    captureId("endpoint-label").textContent = modelConfig.base_url; captureId("model-label").textContent = modelConfig.model;
    captureId("auth-status").textContent = modelConfig.api_key_set ? "API key configured" : "No API key configured";
    captureId("timeout-label").textContent = `Request timeout: ${modelConfig.timeout_sec} seconds. Change credentials and timeout in .env, then restart.`;
    captureStatus("Ready. Send a text request to check the connection first."); updateSend();
  } catch (error) { captureStatus(error.message,true); }
  await loadCaptures();
}
initializeCaptureReview();

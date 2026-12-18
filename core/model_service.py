"""Shared model configuration, capture previews and auditable inference requests."""
from __future__ import annotations

import base64
from contextlib import nullcontext
import json
import os
from pathlib import Path
import time
from playwright.sync_api import sync_playwright
from urllib.request import Request, urlopen
from urllib.parse import urlparse
from uuid import uuid4

from config import ROOT_DIR, settings
from core import csv_storage as store, observability as obs, ui_settings

DIRECTORY = settings.data_dir / "captcha" / "youtube"
PROMPT_FILE = ROOT_DIR / "prompts" / "image-grid.txt"
MODEL = settings.model_name
DEFAULT_ENDPOINT = settings.model_base_url


class ModelExchangeError(RuntimeError):
    """Protocol/connection failure with any incomplete response for inspection."""
    def __init__(self, message: str, partial_response: str = ""):
        super().__init__(message)
        self.partial_response = partial_response


def _exception_details(exc: Exception) -> str:
    parts, current = [], exc
    for _ in range(6):
        if current is None:
            break
        message = str(current)
        status = getattr(current, "status_code", None)
        if status is not None:
            message = f"HTTP {status}: {message}"
        if message and message not in parts:
            parts.append(message)
        current = current.__cause__
    return obs.redact(" | ".join(parts))


def connection_diagnostics() -> dict:
    """Report effective connection configuration without exposing credentials."""
    config = ui_settings.model_config()
    proxies = []
    for name in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy", "all_proxy"):
        value = os.environ.get(name)
        if not value:
            continue
        try:
            parsed = urlparse(value if "://" in value else "http://" + value)
            host = parsed.hostname or "(unrecognized host)"
            if ":" in host:
                host = f"[{host}]"
            server = f"{parsed.scheme}://{host}" + (f":{parsed.port}" if parsed.port else "")
        except ValueError:
            server = "(invalid proxy URL)"
        if not any(row["name"].lower() == name.lower() and row["server"] == server for row in proxies):
            proxies.append({"name": name, "server": server})
    return {"endpoint": completion_url(config["base_url"]), "model": config["model"],
            "timeout_sec": config["timeout_sec"], "stream": config["stream"],
            "api_key_set": config["api_key_set"], "proxies": proxies,
            "no_proxy_set": bool(os.environ.get("NO_PROXY") or os.environ.get("no_proxy"))}


def prompt_template() -> str:
    return ui_settings.load().get("model_prompt") or PROMPT_FILE.read_text(encoding="utf-8-sig").strip()


def completion_url(base_url: str) -> str:
    endpoint = ui_settings.validate_endpoint(base_url)
    return endpoint if endpoint.endswith("/chat/completions") else endpoint + "/chat/completions"


def preview(filename: str) -> dict:
    if not isinstance(filename, str) or "/" in filename or "\\" in filename or not filename.endswith("_grid.png"):
        raise ValueError("Choose a cropped _grid.png capture.")
    image = DIRECTORY / filename
    if image.resolve().parent != DIRECTORY.resolve():
        raise ValueError("Capture must be inside the YouTube screenshot folder.")
    text_path = image.with_name(filename.removesuffix("_grid.png") + "_instructions.txt")
    lines = text_path.read_text(encoding="utf-8-sig").splitlines()
    if len(lines) < 2 or not lines[1].strip():
        raise ValueError("The instructions file must contain the object on its second line.")
    object_name = lines[1].strip()
    return {"file": filename, "text_file": text_path.name, "object": object_name,
            "instructions": "\n".join(lines), "prompt": prompt_template().replace("{object}", object_name),
            "image_url": "data:image/png;base64," + base64.b64encode(image.read_bytes()).decode("ascii"),
            "model": ui_settings.model_config()["model"],
            "original_url": "/artifacts/captcha/youtube/" + filename.removesuffix("_grid.png") + ".png"}


def captures() -> list[str]:
    return [p.name for p in sorted(DIRECTORY.glob("*_grid.png"), reverse=True)
            if p.with_name(p.name.removesuffix("_grid.png") + "_instructions.txt").is_file()]


def record(capture: dict, response: str, duration_ms: float, *, status="completed", error="", endpoint="", model="") -> str:
    request_id = "model_" + uuid4().hex[:12]
    store.append_row("model_requests", {**obs.context(), "request_id": request_id, "timestamp": obs.timestamp(),
        "image_file": capture["file"], "object": capture["object"], "model": model or capture["model"],
        "endpoint": endpoint, "prompt": capture["prompt"], "response": response,
        "status": status, "duration_ms": round(duration_ms, 2), "error": obs.redact(error)})
    obs.event(f"Model request {request_id}: {status}, {duration_ms:.0f} ms, image {capture['file']}",
              "error" if status == "failed" else "info", method="model", step="inference")
    return request_id


def _playwright_json(endpoint: str, payload: dict | None, headers: dict, timeout: float,
                     *, method="POST") -> dict:
    """Use Playwright's HTTP client without opening the automation browser."""
    with sync_playwright() as playwright:
        client = playwright.request.new_context(timeout=max(1, int(timeout * 1000)))
        try:
            response = (client.get(endpoint, headers=headers) if method == "GET"
                        else client.post(endpoint, data=payload, headers=headers))
            try:
                if not response.ok:
                    raise RuntimeError(f"Model API returned HTTP {response.status}: {response.text()[:400]}")
                return response.json()
            finally:
                response.dispose()
        finally:
            client.dispose()


def _openai_client(endpoint: str, key: str, headers: dict, timeout: float):
    try:
        from openai import OpenAI
    except ImportError:
        raise RuntimeError("OpenAI SDK is not installed. Run uv sync, then restart the app.") from None
    # The SDK appends /chat/completions itself; accept either saved URL format.
    base_url = endpoint.rstrip("/").removesuffix("/chat/completions")
    return OpenAI(base_url=base_url, api_key=key or "not-needed", timeout=timeout,
                  max_retries=0, default_headers={name: value for name, value in headers.items()
                                                if name.lower() != "authorization"})


def structured_text(base_url: str, key: str, model: str, messages: list[dict], schema: dict) -> dict:
    with _openai_client(base_url, key, {}, 20) as client:
        reply = client.chat.completions.create(
            model=model, messages=messages, max_completion_tokens=1200,
            response_format={"type": "json_schema", "json_schema": schema},
        )
    if not reply.choices or reply.choices[0].finish_reason != "stop":
        raise ValueError("The model returned an incomplete response.")
    return json.loads(reply.choices[0].message.content or "")


def _openai_completion(endpoint: str, payload: dict, headers: dict, key: str, timeout: float) -> dict:
    phase = "creating SDK client"
    parts, chunks, finish_reason = [], 0, None
    started = time.perf_counter()
    deadline = time.monotonic() + timeout
    try:
        with _openai_client(endpoint, key, headers, timeout) as client:
            phase = "waiting for response headers"
            obs.event(f"Model: sending SDK request (stream={payload['stream']}, max_tokens={payload['max_tokens']})",
                      method="model", step="request_connect")
            reply = client.chat.completions.create(model=payload["model"], messages=payload["messages"],
                                                   max_tokens=payload["max_tokens"], stream=payload["stream"])
            if not payload["stream"]:
                obs.event("Model: complete HTTP response received", method="model", step="response_received")
                return reply.model_dump()
            phase = "reading response stream"
            obs.event("Model: response headers received; reading stream", method="model", step="response_headers")
            # Consume one request. A failed stream is never automatically resent.
            try:
                for chunk in reply:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Streaming request exceeded its {timeout:g}s time budget.")
                    chunks += 1
                    if chunks == 1:
                        obs.timing("model", "first_stream_chunk", started)
                        obs.event("Model: first stream chunk received", method="model", step="first_stream_chunk")
                    for choice in chunk.choices or []:
                        if choice.index != 0:
                            continue
                        text = choice.delta.content
                        if text is not None:
                            if not isinstance(text, str):
                                raise ValueError("Model stream content must be text.")
                            parts.append(text)
                        if choice.finish_reason is not None:
                            finish_reason = choice.finish_reason
            finally:
                reply.close()
            if finish_reason is None:
                raise ValueError("Stream ended without a completion finish marker; incomplete output was not accepted.")
            obs.event(f"Model: stream completed ({chunks} chunks; finish_reason={finish_reason})",
                      method="model", step="response_complete")
            return {"choices": [{"message": {"content": "".join(parts)}, "finish_reason": finish_reason}]}
    except Exception as exc:
        raise ModelExchangeError(f"SDK request failed while {phase} ({chunks} stream chunks received). "
                                 "No completed answer was accepted.",
                                 "".join(parts)) from exc


def analyze(data: dict, *, request_client=None, timeout_sec=None) -> dict:
    config = ui_settings.model_config()
    transport = data.get("transport", "openai")
    if transport not in ("openai", "python", "playwright"):
        raise ValueError("Choose the OpenAI SDK, Python or Playwright backend connection.")
    mode = data.get("mode", "image")
    if mode not in ("image", "text"):
        raise ValueError("Choose an image or text request.")
    stream = data.get("stream", config["stream"]) if transport == "openai" else False
    if not isinstance(stream, bool):
        raise ValueError("Streaming must be enabled or disabled.")
    if mode == "text":
        prompt = str(data.get("prompt", "")).strip()
        if not prompt:
            raise ValueError("Enter a text prompt.")
        capture = {"file": "", "object": "", "model": config["model"], "prompt": prompt}
        content = prompt
    else:
        capture = preview(data.get("file", ""))
        content = [{"type": "image_url", "image_url": {"url": capture["image_url"]}},
                   {"type": "text", "text": capture["prompt"]}]
    endpoint = completion_url(data.get("endpoint") or config["base_url"])
    model = data.get("model") or config["model"]
    key = data.get("api_key", settings.model_api_key)
    headers = {"Content-Type": "application/json"}
    if ".ngrok-free.dev" in endpoint or ".ngrok-free.app" in endpoint:
        headers["ngrok-skip-browser-warning"] = "true"
    if key and key != "not-needed":
        headers["Authorization"] = f"Bearer {key}"
    payload = {"model": model, "messages": [{"role": "user", "content": content}], "max_tokens": 1024}
    if transport == "openai":
        payload["stream"] = stream
    started = time.perf_counter()
    content, error, state = "", "", "completed"
    timeout = min(config["timeout_sec"], timeout_sec or config["timeout_sec"])
    try:
        with obs.span("model", "inference", kind="operation", detail=model):
            if transport == "openai":
                result = _openai_completion(endpoint, payload, headers, key, timeout)
            elif request_client is not None:
                response = request_client.post(endpoint, data=payload, headers=headers, timeout=max(1, int(timeout * 1000)))
                try:
                    if not response.ok:
                        raise RuntimeError(f"Model API returned HTTP {response.status}")
                    result = response.json()
                finally:
                    response.dispose()
            elif transport == "playwright":
                result = _playwright_json(endpoint, payload, headers, timeout)
            else:
                request = Request(endpoint, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
                with urlopen(request, timeout=timeout) as response:
                    result = json.load(response)
            content = result["choices"][0]["message"]["content"]
            if content is None:
                content = ""
            if not isinstance(content, str):
                raise ValueError("Model response content must be text.")
    except Exception as exc:
        state, error = "failed", _exception_details(exc)
        content = getattr(exc, "partial_response", "")
        if key and key != "not-needed":
            error = error.replace(key, "[redacted]")
        if "10054" in error or "ECONNRESET" in error or "Connection reset" in error:
            elapsed = time.perf_counter() - started
            error = (f"Connection reset after {elapsed:.1f}s using "
                     f"{'automation HTTP client' if request_client is not None and transport != 'openai' else transport}. "
                     "The connection closed before a complete model response arrived. "
                     "Try another connection in Capture review; check the tunnel and model server logs. "
                     f"Details: {error}")
        raise RuntimeError(f"Model request failed: {error}") from exc
    finally:
        duration = (time.perf_counter() - started) * 1000
        request_id = record(capture, content, duration, status=state, error=error, endpoint=endpoint, model=model)
    return {"request_id": request_id, "response": content, "model": model, "file": capture["file"],
            "object": capture["object"], "prompt": capture["prompt"],
            "elapsed_seconds": round(duration / 1000, 3)}


def check_connection(*, record_timing=True) -> dict:
    config = ui_settings.model_config()
    base = config["base_url"].rstrip("/").removesuffix("/chat/completions")
    url = ui_settings.validate_endpoint(base) + "/models"
    headers = {"ngrok-skip-browser-warning": "true"} if ".ngrok-free." in url else {}
    if settings.model_api_key and settings.model_api_key != "not-needed":
        headers["Authorization"] = "Bearer " + settings.model_api_key
    started = time.perf_counter()
    with obs.span("model", "health_check") if record_timing else nullcontext():
        try:
            with _openai_client(base, settings.model_api_key, headers, 10) as client:
                names = [model.id for model in client.models.list().data]
        except Exception as exc:
            raise RuntimeError("GET /models failed: " + _exception_details(exc)) from None
    return {"reachable": True, "models": names, "configured_model_found": config["model"] in names,
            "duration_ms": round((time.perf_counter() - started) * 1000, 2)}

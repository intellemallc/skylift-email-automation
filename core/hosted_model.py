"""Power controls for the hosted model configured in Settings."""
from __future__ import annotations

import json
from http.client import HTTPException
from threading import Lock
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from config import settings
from core import ui_settings

COMMANDS = {"start": "start-model", "stop": "stop-model", "restart": "restart-model"}
_STATES = {
    "running": "running", "ready": "running", "online": "running", "started": "running",
    "stopped": "stopped", "offline": "stopped", "not_running": "stopped",
    "starting": "starting", "loading": "starting", "stopping": "stopping", "restarting": "restarting",
    "failed": "error", "error": "error",
}
_command_lock = Lock()


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _model_state(payload) -> str:
    if isinstance(payload, dict):
        for field in ("state", "status", "model_status"):
            value = payload.get(field)
            if isinstance(value, str):
                state = _model_state(value)
                if state != "unknown":
                    return state
        for field in ("running", "is_running", "model_running"):
            running = payload.get(field)
            if isinstance(running, bool):
                return "running" if running else "stopped"
    if isinstance(payload, str):
        return _STATES.get(payload.strip().lower().replace("-", "_").replace(" ", "_"), "unknown")
    return "unknown"


def _request(action: str) -> str:
    config = ui_settings.model_config()
    target = urlsplit(ui_settings.validate_endpoint(config["base_url"]))
    key = settings.model_api_key
    if target.scheme != "https" or not key or key == "not-needed":
        raise ValueError("Save an HTTPS model URL and a model API key in Settings.")

    suffix = "model-status" if action == "status" else COMMANDS[action]
    url = urlunsplit((target.scheme, target.netloc, f"/v1/{suffix}", urlencode({"key": key}), ""))
    request = Request(url, headers={"Accept": "application/json", "Cache-Control": "no-store",
                                    "ngrok-skip-browser-warning": "true"})
    timeout = min(config["timeout_sec"], 10) if action == "status" else config["timeout_sec"]
    try:
        with build_opener(_NoRedirect()).open(request, timeout=timeout) as response:
            body = response.read(65537)
    except HTTPError as exc:
        status = exc.code
        exc.close()
        if status in (401, 403):
            raise RuntimeError("The hosted model rejected the saved API key.") from None
        if status == 502:
            raise RuntimeError("Model host returned 502 Bad Gateway. Check that the control service is reachable through ngrok.") from None
        if 300 <= status < 400:
            raise RuntimeError("The hosted model redirected the request. Check the saved model URL.") from None
        raise RuntimeError(f"Hosted model control returned HTTP {status}.") from None
    except (URLError, OSError, HTTPException):
        raise RuntimeError("The hosted model did not respond. Check its status before retrying.") from None

    if len(body) > 65536 or body.lstrip().startswith(b"<"):
        raise RuntimeError("The hosted model returned an unexpected control response.")
    try:
        payload = json.loads(body)
    except (UnicodeError, ValueError):
        payload = body.decode("utf-8", errors="replace")
    if isinstance(payload, dict) and (payload.get("ok") is False or payload.get("success") is False or payload.get("error")):
        raise RuntimeError("The hosted model reported that the request failed.")
    state = _model_state(payload)
    if action != "status" and state == "error":
        raise RuntimeError("The hosted model reported that the request failed.")
    return state


def status() -> dict:
    return {"state": _request("status")}


def send_command(action: str) -> dict:
    if not _command_lock.acquire(blocking=False):
        raise RuntimeError("A hosted model command is already in progress.")
    try:
        return {"state": _request(action)}
    finally:
        _command_lock.release()

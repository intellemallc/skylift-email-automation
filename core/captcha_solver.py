"""2Captcha image-grid API. Sends challenge images, never browser cookies.

One task per image round, with no automatic createTask retries (duplicate tasks
can incur duplicate charges). Callers own the overall deadline and cancellation.
"""
from __future__ import annotations

import base64
import json
import re
import time
from urllib.error import URLError
from urllib.request import Request, urlopen


class SolverError(Exception):
    """A safe status code, without API keys, provider response bodies or images."""


def _post(method: str, payload: dict, deadline: float) -> dict:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise SolverError("timeout")
    request = Request(
        f"https://api.2captcha.com/{method}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=min(15, remaining)) as response:
            result = json.load(response)
    except (URLError, OSError, ValueError):
        raise SolverError("network_or_response_error") from None
    if not isinstance(result, dict):
        raise SolverError("invalid_response")
    if result.get("errorId"):
        code = str(result.get("errorCode", "provider_error"))
        # Do not echo arbitrary provider descriptions (they can contain secrets).
        if not re.fullmatch(r"ERROR_[A-Z0-9_]{1,60}", code):
            code = "provider_error"
        raise SolverError(code.lower())
    return result


def grid_clicks(image: bytes, instructions: str, rows: int, columns: int,
                api_key: str, deadline: float, wait, note_task) -> list[int]:
    """Return zero-based tile positions. `wait` pumps Playwright and checks Stop."""
    if not api_key:
        raise SolverError("key_missing")
    if len(image) > 600_000:
        raise SolverError("image_too_large")
    task = {
        "type": "GridTask",
        "body": base64.b64encode(image).decode("ascii"),
        "comment": instructions + "\nSelect only matching tiles that are not already selected.",
        "rows": rows,
        "columns": columns,
        "canNoAnswer": 1,
    }
    created = _post("createTask", {"clientKey": api_key, "task": task}, deadline)
    task_id = created.get("taskId")
    if not task_id:
        raise SolverError("task_missing")
    note_task("grid_task_created", "")
    while time.monotonic() < deadline:
        remaining = deadline - time.monotonic()
        if remaining < 5:
            raise SolverError("timeout")
        wait(5)
        result = _post("getTaskResult", {"clientKey": api_key, "taskId": task_id}, deadline)
        if result.get("status") == "processing":
            continue
        if result.get("status") != "ready":
            raise SolverError("invalid_status")
        note_task("grid_task_ready", str(result.get("cost", "")))
        solution = result.get("solution")
        if not isinstance(solution, dict):
            raise SolverError("invalid_solution")
        clicks = solution.get("click")
        if clicks == "No_matching_images" or solution.get("text") == "No_matching_images":
            return []
        if not isinstance(clicks, list) or any(
            type(i) is not int or not 1 <= i <= rows * columns for i in clicks
        ):
            raise SolverError("invalid_clicks")
        return list(dict.fromkeys(i - 1 for i in clicks))
    raise SolverError("timeout")

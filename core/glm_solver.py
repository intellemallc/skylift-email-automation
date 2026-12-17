"""Request grid selections from GLM and validate its one-based tile numbers."""
from __future__ import annotations

from pathlib import Path
import re
import time

from playwright.sync_api import Error as PlaywrightError

from core.captcha_solver import SolverError


def parse_tile_numbers(response: str, tile_count: int) -> list[int]:
    """Read final tile numbers after removing complete GLM thinking sections."""
    if not isinstance(response, str):
        raise SolverError("invalid_glm_response")
    text = response.strip()
    answer = re.sub(r"<think>.*?</think>", "", text, flags=re.S | re.I).strip()
    if (text and not answer) or re.search(r"</?think>", answer, re.I):
        raise SolverError("invalid_glm_response")
    text = answer
    # Match the final box so earlier prose or intermediate numbers are excluded.
    boxed = re.search(r"<\|begin_of_box\|>([^<>]*)<\|end_of_box\|>\s*\Z", text, re.S)
    if boxed:
        text = boxed.group(1).strip()
    if text in ("", "0"):
        return []
    if not re.fullmatch(r"\d+(?:\s*,\s*\d+)*", text):
        raise SolverError("invalid_glm_response")
    numbers = {int(number.strip()) for number in text.split(",")}
    if any(number < 1 or number > tile_count for number in numbers):
        raise SolverError("invalid_glm_tile_numbers")
    return [number - 1 for number in sorted(numbers)]


def grid_clicks(page, capture_path: str, rows: int, columns: int, deadline: float, hooks) -> list[int]:
    # Share the exact image, OCR substitution and saved prompt used by the UI.
    # The UI server does not need to be running for automatic requests.
    import captcha_ui

    grid_name = Path(capture_path).stem + "_grid.png"
    try:
        capture = captcha_ui.preview(grid_name)
    except (OSError, ValueError) as exc:
        hooks.log(f"CAPTCHA: cropped image or OCR text unavailable ({exc})")
        raise SolverError("glm_capture_unavailable") from None
    hooks.check_stop()
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise SolverError("timeout")
    payload = {"model": captcha_ui.MODEL, "messages": [{"role": "user", "content": [
        {"type": "text", "text": capture["prompt"]},
        {"type": "image_url", "image_url": {"url": capture["image_url"]}},
    ]}]}
    endpoint = captcha_ui.DEFAULT_ENDPOINT.rstrip("/") + "/chat/completions"
    hooks.log(f"CAPTCHA: sending {grid_name} to {captcha_ui.MODEL} (object: {capture['object']})")
    try:
        response = page.request.post(endpoint, data=payload, timeout=min(120000, max(1, int(remaining * 1000))))
        try:
            if not response.ok:
                hooks.log(f"CAPTCHA: GLM API returned HTTP {response.status}")
                raise SolverError("glm_api_error")
            content = response.json()["choices"][0]["message"]["content"]
        finally:
            response.dispose()
    except PlaywrightError as exc:
        hooks.check_stop()
        hooks.log(f"CAPTCHA: GLM request failed ({str(exc).splitlines()[0]})")
        raise SolverError("glm_request_failed") from None
    except (KeyError, IndexError, TypeError, ValueError):
        raise SolverError("invalid_glm_response") from None
    hooks.check_stop()
    clicks = parse_tile_numbers(content, rows * columns)
    hooks.log("CAPTCHA: GLM selected tiles " + (", ".join(str(index + 1) for index in clicks) or "none"))
    hooks.note_captcha("glm_response", "")
    return clicks

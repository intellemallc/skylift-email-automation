"""Request grid selections from GLM and validate its one-based tile numbers."""
from __future__ import annotations

from pathlib import Path
import re
import time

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
    from core import model_service

    hooks.check_stop()
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise SolverError("timeout")
    grid_name = Path(capture_path).stem + "_grid.png"
    hooks.log(f"CAPTCHA: sending {grid_name} to the configured model")
    try:
        result = model_service.analyze({"file": grid_name}, request_client=page.request, timeout_sec=remaining)
    except (OSError, ValueError, RuntimeError) as exc:
        hooks.check_stop()
        hooks.log(f"CAPTCHA: model request failed ({exc})")
        raise SolverError("glm_request_failed") from None
    hooks.check_stop()
    clicks = parse_tile_numbers(result["response"], rows * columns)
    hooks.log("CAPTCHA: GLM selected tiles " + (", ".join(str(index + 1) for index in clicks) or "none"))
    hooks.note_captcha("glm_response", "")
    return clicks

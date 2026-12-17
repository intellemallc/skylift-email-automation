"""Operate reCAPTCHA v2 in the existing browser session, with bounded attempts.

Checkbox-only verification needs no service. Image rounds use the configured
GLM or 2Captcha integration.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import random
import re
import time
from uuid import uuid4
from playwright.sync_api import Error as PlaywrightError

from config import settings
from core import observability as obs
from core.captcha_solver import SolverError, grid_clicks
from core.capture_processing import process_capture
from core import glm_solver


def _frame(page, endpoint: str):
    for frame in page.frames:
        if "/recaptcha/" in frame.url and f"/{endpoint}" in frame.url:
            try:
                if frame.frame_element().is_visible():
                    return frame
            except Exception:
                continue
    return None


def _checked(page) -> bool:
    anchor = _frame(page, "anchor")
    try:
        return bool(anchor and anchor.locator('#recaptcha-anchor[aria-checked="true"]').count())
    except PlaywrightError:
        return False  # the iframe can be replaced while the widget initializes


def widget_present(page) -> bool:
    return _frame(page, "anchor") is not None


def capture_image_challenge(page, hooks, seen: set[str]) -> str | None:
    """Save each loaded image challenge once, cropped to its visible iframe."""
    hooks.check_stop()
    try:
        challenge = _frame(page, "bframe")
        if challenge is None:
            return None
        table = challenge.locator("#rc-imageselect-target table").first
        if not table.count() or not _images_ready(table):
            return None
        # Ignore selection highlights: save again when the image content or
        # instructions change, rather than on every polling pass or tile click.
        content = table.evaluate("""el => JSON.stringify([...el.querySelectorAll('img')].map(i =>
            [i.currentSrc || i.src, i.getAttribute('style')]))""")
        instructions = challenge.locator(".rc-imageselect-desc-wrapper").inner_text(timeout=1000)
        signature = hashlib.sha256(f"{content}\n{instructions}".encode("utf-8")).hexdigest()
        if signature in seen:
            return None
        frame_element = challenge.frame_element()
        frame_box = frame_element.bounding_box()
        grid_box = table.bounding_box()
        with obs.span("capture", "screenshot"):
            image = frame_element.screenshot(type="png", timeout=5000)
        directory = settings.data_dir / "captcha" / "youtube"
        directory.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
        task_id = getattr(hooks, "task_id", "")
        task_id = re.sub(r"[^a-zA-Z0-9_-]", "_", task_id)[:80] if isinstance(task_id, str) else ""
        path = directory / f"{timestamp}_{task_id + '_' if task_id else ''}{uuid4().hex[:12]}.png"
        path.write_bytes(image)
        seen.add(signature)
    except Exception as exc:
        hooks.log(f"CAPTCHA: could not save challenge screenshot ({type(exc).__name__})")
        return None
    hooks.log(f"CAPTCHA: screenshot saved to {path}")
    hooks.check_stop()
    try:
        files = process_capture(path, frame_box, grid_box)
    except Exception as exc:
        hooks.log(f"CAPTCHA: screenshot processing failed ({exc})")
    else:
        hooks.log(f"CAPTCHA: grid saved to {files['grid']}")
        hooks.log(f"CAPTCHA: OCR text saved to {files['instructions']}")
    return str(path)


def _images_ready(table) -> bool:
    return bool(table.evaluate("""el => {
        const images = [...el.querySelectorAll('img')];
        return images.length > 0 && images.every(i => i.complete && i.naturalWidth > 0)
            && !el.querySelector('.rc-imageselect-dynamic-selected');
    }"""))


def solve(page, hooks) -> str:
    """Return `solved` or a specific failure reason; never ask for manual input."""
    deadline = time.monotonic() + max(1, settings.captcha_timeout_sec)

    def wait(seconds: float):
        end = min(deadline, time.monotonic() + seconds)
        while time.monotonic() < end:
            hooks.check_stop()
            page.wait_for_timeout(min(250, max(1, (end - time.monotonic()) * 1000)))
        hooks.check_stop()

    hooks.check_stop()
    if _checked(page):
        return "solved"
    # The iframe is inserted before its document has loaded. Reacquire it while
    # polling because reCAPTCHA can replace the frame during initialization.
    hooks.log("CAPTCHA: waiting for the checkbox to finish loading")
    wait_until = min(deadline, time.monotonic() + 15)
    checkbox = None
    anchor = None
    while time.monotonic() < wait_until:
        hooks.check_stop()
        anchor = _frame(page, "anchor")
        if anchor:
            candidate = anchor.locator("#recaptcha-anchor")
            try:
                if candidate.count() and candidate.is_visible():
                    checkbox = candidate
                    break
            except PlaywrightError:
                pass  # retry against the replacement frame on the next poll
        wait(0.25)
    if checkbox is None:
        return "checkbox_missing" if anchor else "widget_missing"
    hooks.log("CAPTCHA: clicking the checkbox automatically")
    checkbox.click(timeout=5000)
    wait_until = min(deadline, time.monotonic() + 12)
    challenge = None
    captured: set[str] = set()
    capture_path = None
    images_loaded = False
    hooks.log("CAPTCHA: waiting for verification or a loaded image challenge")
    while time.monotonic() < wait_until:
        if _checked(page):
            return "solved"
        challenge = _frame(page, "bframe")
        try:
            if challenge and challenge.locator("#rc-imageselect-target table").count():
                images_loaded = _images_ready(challenge.locator("#rc-imageselect-target table").first)
                if images_loaded:
                    # A frame may detach during its first capture. Retry within
                    # this bounded wait before ending a run without a screenshot.
                    capture_path = capture_image_challenge(page, hooks, captured)
                    if capture_path:
                        break
        except PlaywrightError:
            images_loaded = False
        wait(0.25)
    if not challenge or not challenge.locator("#rc-imageselect-target table").count():
        return "checkbox_rejected"
    if not images_loaded:
        return "images_not_loaded"
    if not capture_path:
        return "screenshot_failed"
    if settings.captcha_provider == "none":
        return "solver_not_configured"
    if settings.captcha_provider not in ("2captcha", "glm"):
        return "unsupported_provider"
    if settings.captcha_provider == "2captcha" and not settings.captcha_api_key:
        return "solver_key_missing"
    capture_signature = _signature(challenge.locator("#rc-imageselect-target table").first)

    for round_number in range(1, max(1, settings.captcha_max_rounds) + 1):
        hooks.check_stop()
        if time.monotonic() >= deadline:
            return "timeout"
        if _checked(page):
            return "solved"
        challenge = _frame(page, "bframe")
        if not challenge:
            return "challenge_closed"
        table = challenge.locator("#rc-imageselect-target table").first
        if not table.count():
            return "unsupported_challenge"
        rows = table.locator("tr").count()
        columns = table.locator("tr").first.locator("td").count()
        if rows not in (3, 4) or columns != rows:
            return "unsupported_grid"
        instructions = challenge.locator(".rc-imageselect-desc-wrapper").inner_text(timeout=5000)
        dynamic = "none left" in instructions.lower() or "fade" in instructions.lower()
        # Wait for replacement tiles before capturing another paid image round.
        stable = False
        for _ in range(40):
            hooks.check_stop()
            if _images_ready(table):
                stable = True
                break
            wait(0.25)
        if not stable:
            return "images_not_loaded"
        signature = _signature(table)
        new_capture = capture_image_challenge(page, hooks, captured)
        if new_capture:
            capture_path = new_capture
            capture_signature = signature
        elif settings.captcha_provider == "glm" and signature != capture_signature:
            return "screenshot_failed"
        hooks.log(f"CAPTCHA: solving image round {round_number}/{settings.captcha_max_rounds}")
        try:
            if settings.captcha_provider == "glm":
                clicks = glm_solver.grid_clicks(page, capture_path, rows, columns, deadline, hooks)
            else:
                image = table.screenshot(type="jpeg", quality=85, scale="css", timeout=5000)
                clicks = grid_clicks(image, instructions, rows, columns,
                                     settings.captcha_api_key, deadline, wait, hooks.note_captcha)
        except SolverError as exc:
            return str(exc)
        hooks.check_stop()
        if _checked(page):
            return "solved"
        if time.monotonic() >= deadline:
            return "timeout"
        if _signature(table) != signature:
            hooks.log("CAPTCHA: images changed while the solver was working; reading the new grid")
            continue
        cells = table.locator("td")
        for index in clicks:
            hooks.check_stop()
            cell = cells.nth(index)
            if "rc-imageselect-tileselected" not in (cell.get_attribute("class") or ""):
                pause = random.uniform(1.0, 2.0)
                hooks.log(f"CAPTCHA: waiting {pause:.1f}s before clicking tile {index + 1}")
                with obs.span("youtube", "tile_delay", kind="wait"):
                    wait(pause)
                if time.monotonic() >= deadline:
                    return "timeout"
                cell.click(timeout=5000)
        wait(1)
        # Dynamic grids replace selected tiles. Classify replacements until none
        # match, then Verify; static grids can be verified immediately.
        if dynamic and clicks:
            continue
        verify = challenge.locator("#recaptcha-verify-button")
        if not verify.count() or not verify.is_enabled():
            return "verify_unavailable"
        pause = random.uniform(1.0, 2.0)
        hooks.log(f"CAPTCHA: waiting {pause:.1f}s before Verify")
        with obs.span("youtube", "verify_delay", kind="wait"):
            wait(pause)
        if time.monotonic() >= deadline:
            return "timeout"
        verify.click(timeout=5000)
        end = min(deadline, time.monotonic() + 5)
        while time.monotonic() < end:
            if _checked(page):
                return "solved"
            wait(0.25)
    return "round_limit"


def _signature(table) -> str:
    return table.evaluate("""el => JSON.stringify([...el.querySelectorAll('td')].map(td =>
        [td.className, [...td.querySelectorAll('img')].map(i => i.currentSrc)]))""")

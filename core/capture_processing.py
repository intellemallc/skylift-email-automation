"""Derive a grid image and OCR instruction text from a saved screenshot."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

from core import observability as obs


def process_capture(path: Path, frame_box: dict, grid_box: dict) -> dict[str, str]:
    if os.name != "nt":
        raise RuntimeError("Screenshot OCR requires Windows English OCR")
    script = Path(__file__).with_name("process_capture.ps1")
    coordinates = {
        "GridLeft": grid_box["x"] - frame_box["x"],
        "GridTop": grid_box["y"] - frame_box["y"],
        "GridWidth": grid_box["width"],
        "GridHeight": grid_box["height"],
        "FrameWidth": frame_box["width"],
        "FrameHeight": frame_box["height"],
    }
    command = ["powershell.exe", "-NoProfile", "-NonInteractive", "-File", str(script),
               "-ImagePath", str(path.resolve())]
    for name, value in coordinates.items():
        command.extend([f"-{name}", str(value)])
    with obs.span("capture", "crop_and_ocr"):
        completed = subprocess.run(command, capture_output=True, text=True, timeout=20,
                                   creationflags=subprocess.CREATE_NO_WINDOW)
    if completed.returncode:
        raise RuntimeError(completed.stderr.strip() or "Screenshot processing failed")
    return json.loads(completed.stdout)

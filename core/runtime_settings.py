"""Validated dashboard controls for the application's local environment file."""
from __future__ import annotations

import math
import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from secrets import token_urlsafe

from config import ENV_FILE, INHERITED_ENV, settings


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    kind: str = "text"
    choices: tuple[str, ...] = ()
    minimum: float = 0
    maximum: float | None = None
    restart: bool = False
    help: str = ""


GROUPS = (
    ("Credentials", (
        Field("MODEL_API_KEY", "Model API key", "secret"),
        Field("EXA_API_KEY", "Exa API key", "secret"),
        Field("CAPTCHA_API_KEY", "Verification provider API key", "secret"),
    )),
    ("Model and verification", (
        Field("MODEL_TIMEOUT_SEC", "Model request timeout (seconds)", "number", minimum=1),
        Field("MODEL_STREAM", "Stream model responses", "boolean"),
        Field("CAPTCHA_PROVIDER", "Verification provider", choices=("none", "glm", "2captcha")),
        Field("CAPTCHA_TIMEOUT_SEC", "Verification timeout (seconds)", "integer", minimum=1),
        Field("CAPTCHA_MAX_ROUNDS", "Maximum verification rounds", "integer", minimum=1),
    )),
    ("Email guessing", (
        Field("EMAIL_GUESSING_ENABLED", "Suggest emails automatically", "boolean",
              help="Sends creator details and discovered emails to Groq after all enabled sources finish. "
                   "Suggestions require confirmation before outreach."),
        Field("EMAIL_GUESS_COUNT", "Maximum guesses per creator", "integer", minimum=1, maximum=10,
              help="Groq may return fewer suggestions when there is limited evidence."),
        Field("GROQ_API_KEY", "Groq API key", "secret"),
    )),
    ("Discovery limits and pacing", (
        Field("DISCOVERY_CONCURRENCY", "Maximum simultaneous profiles", "integer", minimum=1,
              help="Starts at one. Available CPU and memory can lower the number used."),
        Field("STOP_WHEN_FOUND", "Stop looking once an email is confirmed", "boolean",
              help="Email guessing runs all enabled sources to collect evidence first."),
        Field("MAX_ATTEMPTS", "Automatic retry limit per creator", "integer", minimum=1),
        Field("DELAY_BETWEEN_TASKS_SEC", "Delay between creators (seconds)", "number"),
        Field("PAGE_TIMEOUT_MS", "Browser page timeout (milliseconds)", "integer", minimum=1),
        Field("INTERVENTION_TIMEOUT_SEC", "Time to wait for your response (seconds)", "integer",
              help="Use 0 to wait until you respond."),
        Field("SEARCH_RESULTS_PER_QUERY", "Links per search query", "integer", minimum=1),
        Field("DIRECT_SEARCH_MAX_PAGES", "Website pages per creator", "integer", minimum=1),
        Field("EXA_DAILY_SEARCH_LIMIT", "Exa requests per profile per day", "limit"),
        Field("EXA_DAILY_BUDGET_USD", "Exa daily budget per profile (USD)", "optional_number",
              help="Leave blank for no budget cap."),
        Field("OPERATOR_EMAILS", "Email addresses to exclude", help="Separate addresses with commas."),
    )),
    ("YouTube and LinkedIn", (
        Field("YT_REVEAL_EMAIL", "YouTube business email mode", choices=("auto", "assist", "manual", "off")),
        Field("YT_REVEAL_DAILY_LIMIT", "YouTube reveals per profile per day", "limit"),
        Field("YT_STEP_DELAY_MIN", "Minimum YouTube step delay (seconds)", "number"),
        Field("YT_STEP_DELAY_MAX", "Maximum YouTube step delay (seconds)", "number"),
        Field("LINKEDIN_REVEAL", "LinkedIn email mode", choices=("auto", "handoff", "off")),
        Field("LINKEDIN_EXTENSION_TIMEOUT_SEC", "LinkedIn extension timeout (seconds)", "number", minimum=1),
        Field("LINKEDIN_REQUIRE_CONFIRMED", "Only reveal confirmed LinkedIn profiles", "boolean"),
        Field("LINKEDIN_DAILY_PROFILE_LIMIT", "LinkedIn visits per profile per day", "limit"),
        Field("LINKEDIN_STEP_DELAY_MIN", "Minimum LinkedIn step delay (seconds)", "number"),
        Field("LINKEDIN_STEP_DELAY_MAX", "Maximum LinkedIn step delay (seconds)", "number"),
    )),
    ("Gmail outreach", (
        Field("AUTO_OUTREACH_ENABLED", "Send automatically after discovery", "boolean",
              help="Uses the saved Outreach message for eligible discovered addresses and new guesses from the finished run."),
        Field("GMAIL_DAILY_SEND_LIMIT", "Daily send limit", "integer", minimum=1),
        Field("GMAIL_SEND_DELAY_SEC", "Delay between messages (seconds)", "number"),
        Field("OUTREACH_SENDER_NAME", "Sender name in templates"),
    )),
    ("Browser and startup", (
        Field("BROWSER_CHANNEL", "Browser", choices=("chrome", "msedge", "chromium"), restart=True),
        Field("BROWSER_PATH", "Custom browser executable", restart=True, help="Leave blank to use the installed browser."),
        Field("HEADLESS", "Hide the automation browser window", "boolean", restart=True),
        Field("DASHBOARD_HOST", "Local dashboard address", choices=("127.0.0.1", "localhost"), restart=True),
        Field("DASHBOARD_PORT", "Dashboard port", "integer", minimum=1, maximum=65535, restart=True),
        Field("DATA_DIR", "Data folder", "path", restart=True, help="The application reads CSV files from this folder."),
        Field("PROFILES_DIR", "Browser profiles folder", "path", restart=True),
        Field("PROFILE_ID", "Default profile ID", "profile", restart=True,
              help="Used when a workspace has no saved active profile."),
    )),
)
FIELDS = {field.key: field for _, fields in GROUPS for field in fields}
_STARTUP_VALUES = {key: os.environ.get(key) for key, field in FIELDS.items() if field.restart}
_STARTUP_SETTINGS = {key: getattr(settings, key.lower()) for key in _STARTUP_VALUES}
WRITE_TOKEN = token_urlsafe(32)


def _read_lines() -> list[str]:
    try:
        return ENV_FILE.read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        return []


def _assignment(line: str) -> tuple[str, str]:
    key, separator, value = line.strip().partition("=")
    if not separator or key.startswith("#"):
        return "", ""
    return key.strip().upper(), value.strip().strip('"').strip("'")


def view() -> dict:
    saved = dict(_assignment(line) for line in _read_lines())
    groups = []
    for name, fields in GROUPS:
        items = []
        for field in fields:
            key = field.key
            attr = key.lower()
            value = getattr(settings, attr)
            item = {**asdict(field), "external": key in INHERITED_ENV}
            if field.kind == "secret":
                item["configured"] = bool(value and value != "not-needed")
            else:
                if field.restart and not item["external"]:
                    value = saved.get(key, _STARTUP_SETTINGS[key])
                if field.kind == "boolean" and isinstance(value, str):
                    value = value.lower() in {"1", "true", "yes", "on"}
                if value is None:
                    value = "unlimited" if field.kind == "limit" else ""
                item["value"] = str(value) if isinstance(value, Path) else value
            items.append(item)
        groups.append({"name": name, "fields": items})
    pending = any(key not in INHERITED_ENV and key in saved and saved[key] != original
                  for key, original in _STARTUP_VALUES.items())
    return {"groups": groups, "restart_required": pending, "write_token": WRITE_TOKEN}


def _parse(field: Field, raw):
    if field.kind == "boolean":
        if not isinstance(raw, bool):
            raise ValueError(f"{field.label} must be on or off.")
        return "true" if raw else "false", raw
    if not isinstance(raw, str) or any(char in raw for char in "\r\n\0"):
        raise ValueError(f"{field.label} must fit on one line.")
    value = raw.strip()
    if field.choices and value not in field.choices:
        raise ValueError(f"Choose an available value for {field.label}.")
    if field.kind == "limit" and value.lower() == "unlimited":
        return "unlimited", None
    if field.kind == "optional_number" and not value:
        return "", None
    if field.kind in {"number", "integer", "limit", "optional_number"}:
        try:
            number = int(value) if field.kind in {"integer", "limit"} else float(value)
        except ValueError:
            raise ValueError(f"{field.label} requires a number.") from None
        if not math.isfinite(number) or number < field.minimum or field.maximum is not None and number > field.maximum:
            raise ValueError(f"{field.label} is outside its allowed range.")
        return str(number), number
    if field.kind == "path" and not value:
        raise ValueError(f"Enter a folder for {field.label}.")
    if field.kind == "profile":
        from core.profiles import validate
        validate(value)
    if field.key == "BROWSER_PATH" and value:
        path = Path(value)
        if not path.is_absolute() or path.name.lower() not in {
            "chrome.exe", "msedge.exe", "chromium.exe", "chrome", "chromium", "google-chrome", "microsoft edge"
        } or not path.is_file():
            raise ValueError("Choose the full path to a Chrome, Edge, or Chromium executable.")
    return value, value


def _write(changes: dict[str, str]) -> None:
    lines = []
    written = set()
    for line in _read_lines():
        key, _ = _assignment(line)
        if key not in changes:
            lines.append(line)
        elif key not in written:
            lines.append(f"{key}={changes[key]}")
            written.add(key)
    lines.extend(f"{key}={value}" for key, value in changes.items() if key not in written)
    handle, temporary = tempfile.mkstemp(prefix=".env-", dir=ENV_FILE.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as file:
            file.write("\n".join(lines) + "\n")
        os.replace(temporary, ENV_FILE)
    finally:
        Path(temporary).unlink(missing_ok=True)


def update(values: dict) -> None:
    if not isinstance(values, dict) or any(key not in FIELDS for key in values):
        raise ValueError("One or more settings are not supported.")
    if values.keys() & INHERITED_ENV:
        raise ValueError("Settings supplied by the operating environment are read-only.")
    changes, active = {}, {}
    for key, raw in values.items():
        field = FIELDS[key]
        changes[key], value = _parse(field, raw)
        if not field.restart:
            active[key.lower()] = value
    if (active.keys() & {"email_guessing_enabled", "groq_api_key"}
            and active.get("email_guessing_enabled", settings.email_guessing_enabled)
            and not active.get("groq_api_key", settings.groq_api_key)):
        raise ValueError("Enter a Groq API key to enable automatic email guessing.")
    for provider in ("yt", "linkedin"):
        low, high = (f"{provider}_step_delay_{bound}" for bound in ("min", "max"))
        if (low in active or high in active) and active.get(low, getattr(settings, low)) > active.get(high, getattr(settings, high)):
            raise ValueError("Minimum step delay must be at most the maximum step delay.")
    if changes:
        _write(changes)
    for attr, value in active.items():
        object.__setattr__(settings, attr, value)

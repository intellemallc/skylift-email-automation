"""Central configuration.

Values come from environment variables, optionally loaded from a local `.env`
file (see `.env.example`). Secrets never go into CSV files or source code.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
ENV_FILE = ROOT_DIR / ".env"
INHERITED_ENV = frozenset(key.upper() for key in os.environ)


def _load_dotenv(path: Path) -> None:
    """Minimal .env loader: KEY=VALUE lines, '#' comments. Real env vars win."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


_load_dotenv(ENV_FILE)


def _str(name: str, default: str) -> str:
    return os.environ.get(name, default).strip() or default


def _int(name: str, default: int | None) -> int | None:
    value = os.environ.get(name, "").strip()
    if value == "":
        return default
    return int(value)


def _daily_limit(name: str, default: int) -> int | None:
    return None if os.environ.get(name, "").strip().lower() == "unlimited" else _int(name, default)


def _float(name: str, default: float) -> float:
    value = os.environ.get(name, "").strip()
    return float(value) if value else default


def _bool(name: str, default: bool) -> bool:
    value = os.environ.get(name, "").strip().lower()
    if value == "":
        return default
    return value in ("1", "true", "yes", "on")


def _path(name: str, default: str) -> Path:
    p = Path(_str(name, default))
    return p if p.is_absolute() else ROOT_DIR / p


@dataclass(frozen=True)
class Settings:
    data_dir: Path = _path("DATA_DIR", "data")
    profiles_dir: Path = _path("PROFILES_DIR", "profiles")
    profile_id: str = _str("PROFILE_ID", "test")

    # chrome = installed Google Chrome (recommended: Google sign-in works),
    # chromium = Playwright's bundled browser, msedge = Microsoft Edge.
    browser_channel: str = _str("BROWSER_CHANNEL", "chrome")
    browser_path: str = os.environ.get("BROWSER_PATH", "").strip()  # optional override
    headless: bool = _bool("HEADLESS", False)  # keep False for real runs

    dashboard_host: str = _str("DASHBOARD_HOST", "127.0.0.1")
    dashboard_port: int = _int("DASHBOARD_PORT", 8765) or 8765
    model_base_url: str = _str("MODEL_BASE_URL", "http://127.0.0.1:8000/v1")
    model_name: str = _str("MODEL_NAME", "GLM-4.6V-Flash")
    model_api_key: str = field(default=os.environ.get("MODEL_API_KEY", "not-needed").strip(), repr=False)
    model_timeout_sec: float = _float("MODEL_TIMEOUT_SEC", 120)
    model_stream: bool = _bool("MODEL_STREAM", True)

    page_timeout_ms: int = _int("PAGE_TIMEOUT_MS", 30000) or 30000
    delay_between_tasks_sec: float = _float("DELAY_BETWEEN_TASKS_SEC", 5.0)
    discovery_concurrency: int = max(1, _int("DISCOVERY_CONCURRENCY", 1) or 1)
    max_attempts: int = _int("MAX_ATTEMPTS", 3) or 3
    # How long to wait for the operator during CAPTCHA / sign-in pauses. 0 = forever.
    intervention_timeout_sec: int = _int("INTERVENTION_TIMEOUT_SEC", 900) or 0

    # YouTube hidden business email ("View email address"):
    #   auto   = handle checkbox/challenges and Submit without operator pauses
    #   assist = click the button, the operator solves the CAPTCHA
    #   manual = pause and let the operator do everything
    #   off    = never touch it
    yt_reveal_email: str = _str("YT_REVEAL_EMAIL", "auto").lower()
    # Reveals per profile per day. Use "unlimited" to remove the local cap.
    yt_reveal_daily_limit: int | None = _daily_limit("YT_REVEAL_DAILY_LIMIT", 10)
    # Random pause (seconds) before YouTube navigation, reading and reveal actions.
    yt_step_delay_min: float = _float("YT_STEP_DELAY_MIN", 3.0)
    yt_step_delay_max: float = _float("YT_STEP_DELAY_MAX", 5.0)

    # none = capture only; glm = configured RunPod model; 2captcha = paid grid API.
    captcha_provider: str = _str("CAPTCHA_PROVIDER", "none").lower()
    captcha_api_key: str = field(default=os.environ.get("CAPTCHA_API_KEY", "").strip(), repr=False)
    captcha_timeout_sec: int = _int("CAPTCHA_TIMEOUT_SEC", 180) or 180
    captcha_max_rounds: int = _int("CAPTCHA_MAX_ROUNDS", 6) or 6

    # Discovery methods, run cheapest first: youtube -> direct_search -> linkedin.
    method_youtube: bool = _bool("METHOD_YOUTUBE", True)
    method_direct_search: bool = _bool("METHOD_DIRECT_SEARCH", True)
    method_linkedin: bool = _bool("METHOD_LINKEDIN", True)
    # Skip the remaining methods once an email with confirmed identity is found.
    stop_when_found: bool = _bool("STOP_WHEN_FOUND", True)
    email_guessing_enabled: bool = _bool("EMAIL_GUESSING_ENABLED", False)
    email_guess_count: int = min(10, max(1, _int("EMAIL_GUESS_COUNT", 5)))
    groq_api_key: str = field(default=os.environ.get("GROQ_API_KEY", "").strip(), repr=False)

    # Web search for direct search and LinkedIn lookup, as a priority list:
    # google | exa | google,exa | exa,google | off
    search_engine: str = _str("SEARCH_ENGINE", "google").lower()
    exa_api_key: str = field(default=os.environ.get("EXA_API_KEY", "").strip(), repr=False)
    exa_daily_search_limit: int | None = _daily_limit("EXA_DAILY_SEARCH_LIMIT", 100)
    exa_daily_budget_usd: float | None = (float(os.environ["EXA_DAILY_BUDGET_USD"])
                                          if os.environ.get("EXA_DAILY_BUDGET_USD", "").strip() else None)
    search_results_per_query: int = _int("SEARCH_RESULTS_PER_QUERY", 5) or 5
    # Pages opened per creator by direct search (channel links + search results + contact pages).
    direct_search_max_pages: int = _int("DIRECT_SEARCH_MAX_PAGES", 8) or 8

    # auto = ContactOut then SalesQL; handoff = operator reveals; off = profile only.
    linkedin_reveal: str = _str("LINKEDIN_REVEAL", "auto").lower()
    linkedin_extension_timeout_sec: float = _float("LINKEDIN_EXTENSION_TIMEOUT_SEC", 15.0)
    # Only reveal profiles linked to/from the channel (protects paid credits).
    linkedin_require_confirmed: bool = _bool("LINKEDIN_REQUIRE_CONFIRMED", False)
    linkedin_daily_profile_limit: int | None = _daily_limit("LINKEDIN_DAILY_PROFILE_LIMIT", 30)
    # Random pause (seconds) before LinkedIn navigation and extension actions.
    linkedin_step_delay_min: float = _float("LINKEDIN_STEP_DELAY_MIN", 3.0)
    linkedin_step_delay_max: float = _float("LINKEDIN_STEP_DELAY_MAX", 5.0)
    # Your own addresses, never saved as results (extension panels may show them).
    operator_emails: str = os.environ.get("OPERATOR_EMAILS", "").strip()

    # Gmail outreach (Emails page)
    auto_outreach_enabled: bool = _bool("AUTO_OUTREACH_ENABLED", False)
    gmail_daily_send_limit: int = _int("GMAIL_DAILY_SEND_LIMIT", 50) or 50
    gmail_send_delay_sec: float = _float("GMAIL_SEND_DELAY_SEC", 30.0)
    # Your name for {sender_name} in the email template
    outreach_sender_name: str = os.environ.get("OUTREACH_SENDER_NAME", "").strip()

    @property
    def enabled_methods(self) -> list[str]:
        order = [("youtube", self.method_youtube), ("direct_search", self.method_direct_search),
                 ("linkedin", self.method_linkedin)]
        return [name for name, on in order if on]

    @property
    def profile_dir(self) -> Path:
        return self.profiles_dir / self.profile_id

    @property
    def raw_dir(self) -> Path:
        """Per-creator extraction evidence (JSON), reused instead of re-scraping."""
        return self.data_dir / "raw"


settings = Settings()

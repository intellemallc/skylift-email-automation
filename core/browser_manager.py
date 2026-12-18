"""Browser profile handling.

Two ways to open the same persistent profile directory:

* Setup browser - a plain, non-automated browser process. The operator signs in
  to Google/YouTube and installs extensions here, exactly as in a normal browser.
* Automation browser - a headed Playwright persistent context on the same
  directory, used by the runner. Cookies, logins and installed extensions are
  read from the profile, so they survive restarts.

Only one of the two can use the profile at a time (the browser locks it).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from config import settings

_setup_proc: subprocess.Popen | None = None

_CHANNEL_PATHS = {
    "chrome": [
        r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
        r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
        r"%LocalAppData%\Google\Chrome\Application\chrome.exe",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/usr/bin/google-chrome",
    ],
    "msedge": [
        r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
        r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        "/usr/bin/microsoft-edge",
    ],
}


def profile_dir(profile_id: str | None = None) -> Path:
    d = settings.profiles_dir / profile_id if profile_id else settings.profile_dir
    d.mkdir(parents=True, exist_ok=True)
    return d


def executable_path() -> str:
    """Browser binary for the setup browser (must match the automation channel)."""
    if settings.browser_path:
        return settings.browser_path
    for candidate in _CHANNEL_PATHS.get(settings.browser_channel, []):
        p = os.path.expandvars(candidate)
        if os.path.exists(p):
            return p
    if settings.browser_channel == "chromium":
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            return p.chromium.executable_path
    found = shutil.which("chrome") or shutil.which("google-chrome")
    if found:
        return found
    raise FileNotFoundError(
        f"No browser found for BROWSER_CHANNEL={settings.browser_channel}. "
        "Install Google Chrome, or set BROWSER_PATH / BROWSER_CHANNEL=chromium in .env.")


# ---------------------------------------------------------------- setup browser

def setup_browser_running() -> bool:
    return _setup_proc is not None and _setup_proc.poll() is None


def open_setup_browser() -> None:
    """Open the profile in a normal (non-automated) browser window."""
    global _setup_proc
    if setup_browser_running():
        return
    if profile_locked():
        raise RuntimeError(
            f"Chrome is still running with the '{settings.profile_id}' profile, maybe in the background "
            "with no window. Run `uv run main.py close` (or use Close setup browser) and try again.")
    _setup_proc = subprocess.Popen([
        executable_path(),
        f"--user-data-dir={profile_dir()}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-mode",  # quit when the last window closes; don't hold the profile
        "https://accounts.google.com/",
        "https://www.youtube.com/",
        "https://chromewebstore.google.com/",
    ])


def close_setup_browser() -> int:
    """Close the setup browser, including one left running by an earlier command.

    Only browser processes started with this project's profile folder are closed;
    the operator's normal Chrome is never touched. Returns how many were closed.
    """
    global _setup_proc
    closed = 0
    if setup_browser_running():
        _setup_proc.terminate()
        try:
            _setup_proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            _setup_proc.kill()
        closed += 1
    _setup_proc = None
    for pid in _profile_browser_pids():
        _kill_tree(pid)
        closed += 1
    return closed


def _profile_browser_pids() -> list[int]:
    """Main browser processes whose --user-data-dir is this profile folder."""
    target = str(settings.profile_dir.resolve()).lower().rstrip("\\/")
    pids = []
    if os.name == "nt":
        script = ("Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*--user-data-dir*' "
                  "-and $_.CommandLine -notlike '*--type=*' } | ForEach-Object { \"$($_.ProcessId)`t$($_.CommandLine)\" }")
        out = subprocess.run(["powershell", "-NoProfile", "-Command", script],
                             capture_output=True, text=True, timeout=30).stdout
    else:
        out = subprocess.run(["ps", "-eo", "pid=,args="], capture_output=True, text=True, timeout=30).stdout
        out = "\n".join("\t".join(line.strip().split(None, 1)) for line in out.splitlines() if line.strip())
    for line in out.splitlines():
        pid, _, cmd = line.partition("\t")
        if "--type=" in cmd:
            continue
        m = re.search(r'--user-data-dir="?([^"]+?)"?(?:\s+--|\s+https?:|\s*$)', cmd)
        if m and m.group(1).lower().rstrip("\\/") == target and pid.strip().isdigit():
            pids.append(int(pid))
    return pids


def _kill_tree(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=30)
    else:
        try:
            os.kill(pid, 15)
        except OSError:
            pass


def profile_locked(profile_id: str | None = None) -> bool:
    """True when any browser process currently has this profile open."""
    d = settings.profiles_dir / profile_id if profile_id else settings.profile_dir
    lock = d / "lockfile"  # Windows: held open exclusively by the running browser
    if lock.exists():
        try:
            with open(lock, "a"):
                pass
        except PermissionError:
            return True
    return (d / "SingletonLock").is_symlink()  # macOS / Linux


# ---------------------------------------------------------------- automation

def launch_automation(playwright, profile_id: str | None = None):
    """Headed Playwright persistent context on the profile directory."""
    selected = profile_id or settings.profile_id
    if (selected == settings.profile_id and setup_browser_running()) or profile_locked(selected):
        raise RuntimeError(
            f"Chrome is already open with the '{selected}' profile. Close that window first, "
            "then try again.")
    kwargs = dict(
        user_data_dir=str(profile_dir(selected)),
        headless=settings.headless,
        no_viewport=True,
        # Playwright disables extensions by default; keep the operator's installed ones.
        ignore_default_args=["--disable-extensions"],
        args=["--start-maximized", "--no-first-run"],
    )
    if settings.browser_path:
        kwargs["executable_path"] = settings.browser_path
    elif settings.browser_channel != "chromium":
        kwargs["channel"] = settings.browser_channel
    context = playwright.chromium.launch_persistent_context(**kwargs)
    context.set_default_timeout(settings.page_timeout_ms)
    return context


def extensions_on_disk(profile_id: str | None = None) -> list[dict]:
    """Extensions installed in the profile (read from their manifest files)."""
    root = settings.profiles_dir / (profile_id or settings.profile_id) / "Default" / "Extensions"
    found = []
    if not root.exists():
        return found
    for ext_dir in sorted(root.iterdir()):
        versions = sorted((v for v in ext_dir.iterdir() if v.is_dir()), reverse=True) if ext_dir.is_dir() else []
        if not versions:
            continue
        manifest_path = versions[0] / "manifest.json"
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        name = _resolve_msg(manifest.get("name", ext_dir.name), versions[0], manifest)
        found.append({"id": ext_dir.name, "name": name, "version": manifest.get("version", "")})
    return found


def _resolve_msg(value: str, ext_root: Path, manifest: dict) -> str:
    if not (value.startswith("__MSG_") and value.endswith("__")):
        return value
    key = value[6:-2].lower()
    for locale in (manifest.get("default_locale", "en"), "en", "en_US"):
        p = ext_root / "_locales" / locale / "messages.json"
        try:
            messages = {k.lower(): v for k, v in json.loads(p.read_text(encoding="utf-8-sig")).items()}
            if key in messages:
                return messages[key].get("message", value)
        except (OSError, ValueError):
            continue
    return value


def loaded_extension_ids(context) -> list[str]:
    """Extension ids whose background worker/page is running in the automation browser."""
    ids = set()
    for item in list(context.service_workers) + list(context.background_pages):
        url = item.url
        if url.startswith("chrome-extension://"):
            ids.add(url.split("/")[2])
    return sorted(ids)


def youtube_signed_in(page) -> bool | None:
    """True/False when the YouTube top bar shows the avatar / the Sign in button."""
    page.goto("https://www.youtube.com/?hl=en", wait_until="domcontentloaded")
    try:
        page.wait_for_selector("#avatar-btn, a[href*='accounts.google.com/ServiceLogin']",
                               state="attached", timeout=15000)
    except Exception:
        return None
    if page.locator("#avatar-btn").count() > 0:
        return True
    return False

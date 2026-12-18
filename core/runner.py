"""The single browser worker.

One background thread owns Playwright and the headed browser (Playwright's sync
API must stay on one thread). The dashboard talks to it through `Runner`
methods, which only queue commands or set flags; they never touch the browser.
"""
from __future__ import annotations

import json
import os
import queue
import threading
import time
from collections import deque
from datetime import datetime
from playwright.sync_api import Error as PlaywrightError

from config import settings
from core import browser_manager as bm
from core import task_manager as tm
from core import usage_tracker as usage
from core import observability as obs, profiles, ui_settings
from discovery import common
from discovery import direct_search, email_guessing, linkedin
from discovery import youtube as yt

# Identity statuses that tie an email to this creator (used by STOP_WHEN_FOUND)
CONFIRMED_IDENTITIES = {"channel_listed", "channel_linked_site", "site_links_channel",
                        "channel_linked_profile", "profile_links_channel"}

# Worker states shown in the dashboard
OFFLINE, IDLE, BUSY, PAUSED, ERROR, SETUP = "offline", "idle", "busy", "paused", "error", "setup"
_console_lock = threading.Lock()


class BrowserUnavailable(RuntimeError):
    """The task lost its browser or working tab and cannot continue safely."""


def _target_closed(exc: Exception) -> bool:
    message = str(exc).lower()
    return isinstance(exc, BrowserUnavailable) or (
        isinstance(exc, PlaywrightError) and
        (type(exc).__name__ == "TargetClosedError" or
         "target page, context or browser has been closed" in message or
         "browser has been closed" in message or "browser disconnected" in message))


def _run_needs_browser(methods: list[str]) -> bool:
    return methods != ["direct_search"] or common.search_engines() != ["exa"]


class Runner:
    def __init__(self, profile_id: str | None = None) -> None:
        self._fixed_profile_id = profile_id
        self._commands: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self._decision = threading.Event()
        self._decision_value = ""
        self._stop_requested = False
        self._run_active = False
        self._run_ready = False
        self._reveal_blocked_reason = ""
        self.state = OFFLINE
        self.current: dict | None = None
        self.intervention: dict | None = None
        self.last_error = ""
        self.session_check: dict | None = profiles.load_session(profile_id) if profile_id else _load_session_check()
        self.logs: deque[dict] = deque(maxlen=300)
        self.run_id = ""
        self._run_profile_id = ""
        self._run_started = 0.0
        self._run_tasks: list[str] = []
        self._processed_tasks: list[str] = []
        self._finished_count = 0
        self._run_halted = False
        self._source_status = {}
        self._context = None
        self._page = None
        self._pw = None
        self._thread = threading.Thread(target=self._loop, name="browser-worker", daemon=True)
        self._thread.start()

    @property
    def profile_id(self) -> str:
        return getattr(self, "_fixed_profile_id", None) or settings.profile_id

    # ------------------------------------------------------------ public API (any thread)

    def execution_snapshot(self) -> dict:
        with self._lock:
            current = self.current
            return {"current": dict(current) if current else None,
                    "intervention": self.intervention, "run_id": self.run_id,
                    "progress": {"total": len(self._run_tasks), "finished": self._finished_count}}

    def snapshot(self) -> dict:
        with self._lock:
            external = self._context is None and bm.profile_locked(self.profile_id)
            setup = self.profile_id == settings.profile_id and bm.setup_browser_running()
            state = SETUP if setup or external else self.state
            methods = ui_settings.enabled_methods()
            current = self.current
            return {
                "state": state,
                "profile_id": self.profile_id,
                "browser_channel": settings.browser_channel,
                "run_active": self._run_active,
                "worker_idle": self.is_idle(),
                "stop_requested": self._stop_requested,
                "current": dict(current) if current else None,
                "intervention": self.intervention,
                "last_error": self.last_error,
                "session_check": self.session_check,
                "methods": methods,
                "browser_required": _run_needs_browser(methods),
                "run_id": self.run_id,
                "run_profile_id": self._run_profile_id,
                "run_progress": {"total": len(self._run_tasks), "finished": self._finished_count},
                "reveal_mode": settings.yt_reveal_email,
                "captcha_provider": settings.captcha_provider,
                "captcha_ready": (settings.captcha_provider == "glm" or
                                  settings.captcha_provider == "2captcha" and bool(settings.captcha_api_key)),
                "reveal_limit": settings.yt_reveal_daily_limit,
                "reveals_today": usage.count_today("youtube", "email_reveal", self.profile_id),
            }

    def start_run(self, limit: int | None = None, include_failed: bool = False,
                  task_ids: list[str] | None = None, *, profile_id: str | None = None,
                  expected_count: int | None = None) -> dict:
        with self._lock:
            if not self.is_idle():
                raise RuntimeError("The browser worker is busy. Wait for the current command to finish.")
            if self._run_active:
                raise RuntimeError("A run is already in progress.")
            if ((self.profile_id == settings.profile_id and bm.setup_browser_running())
                    or (self._context is None and bm.profile_locked(self.profile_id))):
                raise RuntimeError("Close the setup browser window before starting a run.")
            selected = profiles.require_known(profile_id) if profile_id is not None else self.profile_id
            if getattr(self, "_fixed_profile_id", None) and selected != self.profile_id:
                raise ValueError("A discovery worker can only use its own browser profile.")
            if selected != self.profile_id and bm.profile_locked(selected):
                raise RuntimeError("Close the browser window using the selected profile and try again.")
            if task_ids is None:
                tm.recover_interrupted()
                task_ids = tm.runnable_task_ids(include_failed=include_failed, limit=limit)
            if expected_count is not None and len(task_ids) != expected_count:
                raise RuntimeError("The available creators changed. Check the updated batch size and start again.")
            if not task_ids:
                raise RuntimeError("Add creators before starting discovery.")
            self._run_active = True
            self._run_ready = False
            self.run_id = ""
            self._run_profile_id = selected
            self._run_tasks = task_ids
            self._finished_count = 0
            self._stop_requested = False
            self._commands.put(("run", {"limit": limit, "include_failed": include_failed, "task_ids": task_ids,
                                        "profile_id": selected}))
            return {"ok": True, "profile_id": selected, "total": len(task_ids)}

    def configure(self, operation):
        with self._lock:
            if self._run_active or not self.is_idle():
                raise RuntimeError("Wait for discovery or browser setup to finish before saving settings.")
            return operation()

    def check_session(self) -> None:
        with self._lock:
            if not self.is_idle():
                raise RuntimeError("The browser worker is busy. Wait for the current command to finish.")
            if self._run_active:
                raise RuntimeError("Wait for the run to finish before checking the session.")
            if bm.setup_browser_running() or (self._context is None and bm.profile_locked()):
                raise RuntimeError("Close the setup browser window first, so the automation browser can open the profile.")
            self._commands.put(("check_session", {}))

    def select_profile(self, profile_id: str) -> None:
        with self._lock:
            if self._run_active or not self.is_idle() or self._context is not None or bm.setup_browser_running() or bm.profile_locked():
                raise RuntimeError("Close the setup/automation browser and wait for the worker to become idle before switching profiles.")
            self._activate_profile(profile_id)
        self.log(f"Selected browser profile {profile_id}")

    def _activate_profile(self, profile_id: str) -> None:
        profiles.activate(profile_id)
        self.session_check = profiles.load_session()

    def close_browser(self) -> None:
        with self._lock:
            if self._run_active:
                raise RuntimeError("Stop the run before closing the browser.")
            self._commands.put(("close", {}))

    def open_setup_browser(self, profile_id: str | None = None) -> str:
        with self._lock:
            if self._run_active:
                raise RuntimeError("Stop the run before opening the setup browser.")
            if not self.is_idle():
                raise RuntimeError("Wait for the current browser command to finish.")
            selected = profiles.require_known(profile_id) if profile_id is not None else settings.profile_id
            switching = selected != settings.profile_id
            if switching and bm.setup_browser_running():
                raise RuntimeError("Close the current setup browser before opening a different profile.")
            if switching and bm.profile_locked(selected):
                raise RuntimeError("Close the browser already using the selected profile and try again.")
            if self._context is not None:
                self._commands.put(("close", {}))
                for _ in range(50):  # wait for the automation browser to release the profile
                    if self._context is None:
                        break
                    time.sleep(0.2)
                if self._context is not None:
                    raise RuntimeError("The automation browser is still closing. Try again in a moment.")
            if switching:
                self._activate_profile(selected)
            bm.open_setup_browser()
            self.log(f"Setup browser opened for {selected}. Sign in and install extensions, then close that window.")
            return selected

    def request_stop(self) -> None:
        if self._run_active:
            self._stop_requested = True
            self.log("Stop requested: the run will stop after the current step.")
            if self.intervention:
                self.decide("stop")

    def shutdown(self) -> None:
        self.request_stop()
        self._commands.put(("shutdown", {}))
        self._thread.join(timeout=settings.model_timeout_sec + settings.page_timeout_ms / 1000 + 15)

    def decide(self, decision: str) -> None:
        """Operator's answer to an intervention: resume | skip | stop."""
        if decision not in ("resume", "skip", "stop"):
            raise ValueError("decision must be resume, skip or stop")
        self._decision_value = decision
        self._decision.set()

    def is_idle(self) -> bool:
        """True when no command is queued or being processed."""
        return self._commands.unfinished_tasks == 0

    def log(self, message: str, level: str = "info") -> None:
        current = self.current or {}
        saved = obs.event(message, level, profile_id=self.profile_id, run_id=self.run_id, task_id=current.get("task_id", ""),
                          creator_id=current.get("creator_id", ""), method=current.get("method", ""), step=current.get("step", ""))
        entry = {"t": datetime.now().strftime("%H:%M:%S"), "level": level, "msg": saved["message"],
                 "event_id": saved["event_id"], "run_id": self.run_id, "task_id": current.get("task_id", "")}
        self.logs.append(entry)
        with _console_lock:
            print(f"[{entry['t']}] {level.upper():5} {entry['msg']}", flush=True)

    # ------------------------------------------------------------ worker thread

    def _loop(self) -> None:
        while True:
            cmd, args = self._commands.get()
            try:
                if cmd == "run":
                    self._run(**args)
                elif cmd == "check_session":
                    self._check_session()
                elif cmd == "close":
                    self._close()
                elif cmd == "shutdown":
                    self._close(quiet=True)
                    return
            except Exception as exc:  # keep the worker alive whatever happens
                self.last_error = str(exc)
                self.state = ERROR
                self.log(f"{cmd} failed: {exc}", "error")
                self._close(quiet=True)
            finally:
                try:
                    if cmd == "run":
                        self._finish_run()
                finally:
                    self._commands.task_done()

    def _finish_run(self):
        try:
            if self.run_id:
                obs.finish_run(self.run_id, self._run_started, self._processed_tasks,
                               stopped=self._stop_requested or self._run_halted, error=self.state == ERROR)
        except OSError as exc:
            self.state = ERROR
            self.last_error = f"Could not save run history: {exc}"
        finally:
            obs.bind(run_id="", task_id="", creator_id="", method="", step="", attempt="")
            self._run_active = False
            self._stop_requested = False
            self.current = None
            self.intervention = None
            if self.state != ERROR:
                self.state = IDLE if self._context is not None else OFFLINE

    def _ensure_browser(self):
        if self._context is not None:
            try:
                if self._page is None or self._page.is_closed():
                    self._page = next((page for page in self._context.pages if not page.is_closed()
                                       and not page.url.startswith("chrome-extension://")), None)
                    if self._page is None:
                        self._page = self._context.new_page()
                # is_closed() is cached. This protocol round trip detects a browser
                # that disconnected before Playwright delivered its close event.
                self._assert_browser(self._page, probe=True)
                return self._page
            except (PlaywrightError, BrowserUnavailable):
                self.log("Previous automation page is unavailable; reopening the browser before starting work", "warn")
                self._close(quiet=True)
        if self._pw is not None:  # the operator closed the window; start Playwright afresh
            try:
                self._pw.stop()
            except Exception:
                pass
            self._pw = None
        from playwright.sync_api import sync_playwright
        self.log(f"Launching {settings.browser_channel} with profile '{self.profile_id}'")
        with obs.span("browser", "launch"):
            self._pw = sync_playwright().start()
            self._context = bm.launch_automation(self._pw, self.profile_id)
        context = self._context
        context.on("close", lambda _: self._on_browser_closed(context))
        self._page = next((page for page in context.pages if not page.is_closed()
                           and not page.url.startswith("chrome-extension://")), None)
        if self._page is None:
            self._page = context.new_page()
        self._assert_browser(self._page, probe=True)
        self.state = IDLE
        self.last_error = ""
        return self._page

    def _on_browser_closed(self, context) -> None:
        # A delayed event from a discarded context must not clear a replacement.
        if self._context is not context:
            return
        self._context = None
        self._page = None
        if not self._run_active:
            self.state = OFFLINE

    def _assert_browser(self, page, *, probe=False) -> None:
        if self._context is None or page is None or page.is_closed():
            raise BrowserUnavailable("The automation browser or working tab is closed.")
        if probe:
            try:
                page.wait_for_timeout(1)
            except PlaywrightError as exc:
                if _target_closed(exc):
                    raise BrowserUnavailable("The automation browser or working tab disconnected.") from exc
                raise
            if self._context is None or page.is_closed():
                raise BrowserUnavailable("The automation browser or working tab closed during the browser check.")

    def _close(self, quiet: bool = False) -> None:
        try:
            if self._context is not None:
                self._context.close()
        except Exception:
            pass
        try:
            if self._pw is not None:
                self._pw.stop()
        except Exception:
            pass
        self._context = self._page = self._pw = None
        if self.state != ERROR:
            self.state = OFFLINE
        if not quiet:
            self.log("Automation browser closed")

    def _check_session(self) -> None:
        page = self._ensure_browser()
        self.state = BUSY
        self.log("Checking session: YouTube sign-in and extensions")
        page.wait_for_timeout(2500)  # give extension service workers time to start
        signed_in = bm.youtube_signed_in(page)
        on_disk = bm.extensions_on_disk()
        loaded = set(bm.loaded_extension_ids(self._context))
        result = {
            "checked_at": tm.now_iso(),
            "youtube_signed_in": signed_in,
            "extensions": [dict(e, running=e["id"] in loaded) for e in on_disk],
            "running_extension_ids": sorted(loaded),
        }
        self.session_check = result
        _save_session_check(result)
        names = ", ".join(e["name"] for e in on_disk) or "none"
        self.log(f"Session check: YouTube signed in = {signed_in}; extensions installed: {names}; "
                 f"running: {len(loaded)}")
        self.state = IDLE

    def _run(self, limit: int | None, include_failed: bool, task_ids: list[str] | None = None,
             profile_id: str | None = None) -> None:
        if not task_ids:
            task_ids = tm.runnable_task_ids(include_failed=include_failed, limit=limit)
        if not task_ids:
            self.log("Nothing to run: no queued or paused tasks.")
            return
        if self._stop_requested:
            return
        if profile_id is not None and profile_id != self.profile_id:
            self._close(quiet=True)
            if bm.profile_locked(profile_id):
                raise RuntimeError("The selected profile is open in another browser window.")
            self._activate_profile(profile_id)
        obs.bind(profile_id=self.profile_id)
        self._run_tasks = task_ids
        self._finished_count = 0
        self._processed_tasks = []
        self._run_halted = False
        self._run_started = time.perf_counter()
        self.run_id = obs.begin_run(task_ids)
        self.log(f"Run started: {len(task_ids)} task(s)")
        methods = ui_settings.enabled_methods()
        self.log("Enabled discovery order: " + " -> ".join(methods) +
                 f"; configured web-search provider: {ui_settings.search_engine()}")
        self._reveal_blocked_reason = ""
        browser_required = _run_needs_browser(methods)
        self.last_error = ""
        page = self._ensure_browser() if browser_required else None
        self._run_ready = True
        for i, task_id in enumerate(task_ids):
            if self._stop_requested:
                break
            if i > 0 and settings.delay_between_tasks_sec > 0:
                with obs.span("workflow", "between_creators", kind="wait"):
                    self._sleep(settings.delay_between_tasks_sec, page)
                if self._stop_requested:
                    break
            if browser_required:
                if self._context is None:
                    raise RuntimeError("The automation browser was closed during the run.")
                page = self._ensure_browser()
            self._processed_tasks.append(task_id)
            if not self._process(page, task_id):
                self._run_halted = True
                break
            self._finished_count += 1
        self.log(f"Run finished: {self._finished_count} task(s) processed" + (" (stopped by operator)" if self._stop_requested else ""))

    def _process(self, page, task_id: str) -> bool:
        """Run one task. Returns False when the whole run must stop."""
        task = tm.get_task(task_id)
        creator = tm.get_creator(task["creator_id"]) if task else None
        if not task or not creator:
            self.log(f"{task_id}: creator record missing, skipped", "warn")
            return True
        attempts = int(task["attempts"] or 0) + 1
        enabled = ui_settings.enabled_methods()
        self._source_status = {method: {"status": "pending" if method in enabled else "disabled", "emails": 0}
                               for method in tm.METHODS}
        self._source_status[email_guessing.METHOD] = {
            "status": "pending" if settings.email_guessing_enabled else "disabled", "emails": 0,
        }
        obs.bind(task_id=task_id, creator_id=creator["creator_id"], attempt=attempts, method="", step="start")
        tm.update_task(task_id, status=tm.RUNNING, assigned_profile=self.profile_id,
                       current_step="start", attempts=attempts, error="", source_status=json.dumps(self._source_status))
        self.current = {"task_id": task_id, "creator_id": creator["creator_id"], "name": creator["name"],
                        "youtube_url": creator["youtube_url"], "step": "start", "started": time.time()}
        self.state = BUSY
        self.log(f"{creator['name']}: started (attempt {attempts})")
        try:
            prior_issues = [] if task.get("reviewed_at") else tm.review_issues(task)
            found, notes, issues, _ = self._run_methods(page, task_id, creator, prior_issues=prior_issues)
            useful = found or any(source["status"] == "completed" for source in self._source_status.values())
            if settings.email_guessing_enabled:
                self._guess_emails(task_id, creator)
            status = (tm.PARTIAL if useful else tm.FAILED) if issues else tm.COMPLETED
            self._record_outcome(task_id, status, issues, notes=() if found else notes)
            if issues:
                self.log(f"{creator['name']}: manual review needed, {found} email(s) saved", "warn")
            else:
                self.log(f"{creator['name']}: completed, {found} email(s)")
            return True
        except yt.StopRun as exc:
            tm.update_task(task_id, status=tm.PAUSED, error=str(exc), source_status=json.dumps(self._source_status))
            self.log(f"{creator['name']}: paused - {exc}", "warn")
            return False
        except yt.SkipTask as exc:
            self._record_outcome(task_id, tm.FAILED,
                                 [{"method": self.current.get("method", "discovery"), "message": str(exc)}])
            self.log(f"{creator['name']}: {exc}", "warn")
            return True
        except yt.ChannelNotFound as exc:
            self._record_outcome(task_id, tm.FAILED, [{"method": "youtube", "message": str(exc)}],
                                 attempts=settings.max_attempts)
            self.log(f"{creator['name']}: {exc}", "error")
            return True
        except Exception as exc:
            if page is not None and (_target_closed(exc) or self._context is None or page.is_closed()):
                message = "Browser lost during task; remaining methods were not run. Reopen the browser and retry this creator."
                self._record_outcome(task_id, tm.FAILED, [{"method": "discovery", "message": message}])
                self.last_error = message
                self.state = ERROR
                self._run_halted = True
                self.log(f"{creator['name']}: failed - {message}", "error")
                raise BrowserUnavailable(message) from exc
            message = (str(exc).splitlines() or [type(exc).__name__])[0][:300]
            self._record_outcome(task_id, tm.FAILED,
                                 [{"method": self.current.get("method", "discovery"), "message": message}])
            self.log(f"{creator['name']}: failed - {message}", "error")
            return True
        finally:
            obs.bind(task_id="", creator_id="", attempt="", method="", step="")
            self.current = None
            self.intervention = None
            if self.state != ERROR:
                self.state = BUSY

    def _record_outcome(self, task_id: str, status: str, issues: list[dict], *, notes=(), **fields) -> None:
        guessing = self._source_status[email_guessing.METHOD]
        if guessing["status"] == "pending":
            guessing.update(status="skipped", message="Discovery ended before email guessing could run.")
        for issue in issues:
            method = issue["method"]
            if method in self._source_status:
                self._source_status[method]["status"] = "failed"
        if status == tm.FAILED:
            for method, source in self._source_status.items():
                if source["status"] == "pending":
                    source["status"] = "failed"
                    issues.append({"method": method, "message": "Discovery ended before checking this source."})
        summary = [f"{issue['method']}: {issue['message']}" for issue in issues]
        tm.update_task(task_id, status=status, current_step="done", error="; ".join([*summary, *notes])[:500],
                       review_issues=json.dumps(issues), reviewed_at="", source_status=json.dumps(self._source_status), **fields)

    def _run_methods(self, page, task_id: str, creator: dict, *,
                     prior_issues=()) -> tuple[int, list[str], list[dict], int]:
        """Run the enabled methods. Returns saved email count, notes, review issues, and method count."""
        cid = creator["creator_id"]
        methods = ui_settings.enabled_methods()
        if not methods:
            raise RuntimeError("Every discovery method is switched off (METHOD_* in .env).")
        yt_ev = common.load_evidence(cid, "youtube")
        found, ran, notes = 0, 0, []
        retry_methods = {issue["method"] for issue in prior_issues}
        issues = [issue for issue in prior_issues if issue["method"] not in methods and issue["method"] != "discovery"]
        uses_browser = page is not None
        stop_when_found = settings.stop_when_found and not settings.email_guessing_enabled
        for method in methods:
            if method not in retry_methods and stop_when_found and self._has_confirmed(cid):
                self._source_status[method] = {"status": "skipped", "emails": 0}
                self.log(f"{creator['name']}: confirmed email already found, skipping {method}")
                notes.append(f"{method}: skipped, email already found")
                continue
            hooks = _Hooks(self, task_id, method, uses_browser=uses_browser)
            obs.bind(method=method, step="start")
            method_started = time.perf_counter()
            method_state = "completed"
            observed = 0
            problems = hooks.review_messages
            if self.current:
                self.current.update(method=method, step="start")
            ran += 1
            try:
                if uses_browser:
                    self._assert_browser(page, probe=True)
                if method == "youtube":
                    usage.record("youtube", "channel_visit", task_id, self.profile_id, searches=1)
                    yt_ev = yt.discover(page, creator, hooks)
                    yt.save_evidence(yt_ev)
                    if yt_ev["business_email_status"] == "hidden_youtube_limit":
                        self._reveal_blocked_reason = "youtube_limit"
                        self.log("YouTube reports a reveal limit; no more reveals this run", "warn")
                    n = self._save_results(creator, yt_ev)
                    observed = len(set(yt_ev.get("description_emails", [])) | ({yt_ev["business_email"]} if yt_ev.get("business_email") else set()))
                    business_status = yt_ev["business_email_status"]
                    if problem := yt.business_email_review(business_status):
                        problems.append(problem)
                    notes.append(f"youtube: business email {business_status}")
                elif method == "direct_search":
                    ev = direct_search.discover(page, creator, hooks, yt_ev)
                    common.save_evidence(cid, "direct_search", ev)
                    n = self._save_found(cid, ev["found"], direct_search.SOURCE)
                    observed = len({item["email"] for item in ev["found"]})
                    problems.extend(item["error"] for item in ev.get("searches", []) if item.get("error"))
                    page_errors = sum(bool(item.get("error")) for item in ev.get("pages", []))
                    if page_errors:
                        problems.append(f"Website discovery could not open {page_errors} page(s).")
                    notes.append(f"direct search: {n} email(s)")
                else:
                    prev = common.load_evidence(cid, "linkedin")
                    if prev and prev.get("found"):
                        ev = prev  # revealed before: reuse instead of spending credits again
                        self.log(f"{creator['name']}: LinkedIn contact revealed earlier, reusing it")
                    else:
                        ev = linkedin.discover(page, creator, hooks, yt_ev)
                        common.save_evidence(cid, "linkedin", ev)
                    n = self._save_found(cid, ev["found"], "linkedin_extension")
                    observed = len({item["email"] for item in ev["found"]})
                    notes.append(f"linkedin: {ev['status']}")
                # Some extraction fallbacks catch Playwright errors internally.
                # Check again before accepting an empty or successful result.
                if uses_browser:
                    self._assert_browser(page, probe=True)
                found += n
                if problems:
                    method_state = "completed_with_errors"
                    for problem in problems:
                        self.log(f"{creator['name']}: {method} needs review - {problem}", "warn")
                self.log(f"{creator['name']}: {method} found {n} email(s)")
            except (yt.StopRun, yt.ChannelNotFound, yt.AboutPanelError) as exc:
                method_state = "cancelled" if isinstance(exc, yt.StopRun) else "failed"
                raise
            except yt.SkipTask as exc:
                if uses_browser:
                    self._assert_browser(page, probe=True)
                method_state = "skipped"
                problems.append(str(exc))
                self.log(f"{creator['name']}: {method} skipped - {exc}", "warn")
            except Exception as exc:
                method_state = "failed"
                if uses_browser:
                    if _target_closed(exc) or self._context is None or page.is_closed():
                        raise BrowserUnavailable(f"Browser lost during {method}; stopping this run.") from exc
                    self._assert_browser(page, probe=True)
                message = (str(exc).splitlines() or [type(exc).__name__])[0][:300]
                problems.append(message)
                self.log(f"{creator['name']}: {method}: {message}", "error")
            finally:
                state = "pending" if method_state == "cancelled" else "failed" if problems or method_state == "failed" else method_state
                self._source_status[method] = {"status": state, "emails": observed}
                tm.update_task(task_id, source_status=json.dumps(self._source_status))
                issues.extend({"method": method, "message": problem} for problem in dict.fromkeys(problems))
                hooks.finish(method_state)
                obs.timing(method, "total", method_started, kind="method", status=method_state)
        return found, notes, issues, ran

    def _guess_emails(self, task_id: str, creator: dict) -> None:
        hooks = _Hooks(self, task_id, email_guessing.METHOD, uses_browser=False)
        source = self._source_status[email_guessing.METHOD]
        source["status"] = "running"
        status = "failed"
        try:
            hooks.step("prepare_evidence")
            tm.update_task(task_id, source_status=json.dumps(self._source_status))
            result = email_guessing.suggest(creator, hooks)
            status = result["status"]
            source.update(email_guessing.source_summary(result))
            message = result["message"] or f"{len(result['emails'])} suggestion(s) saved for review."
            self.log(f"{creator['name']}: Email guessing: {message}", "warn" if status == "failed" else "info")
        except yt.StopRun:
            status = "cancelled"
            source.update(status="pending", message="Email guessing was stopped before it finished.")
            raise
        except Exception as exc:
            source.update(status="failed", message="Email guessing could not finish. See Activity & logs.")
            self.log(f"{creator['name']}: Email guessing could not finish ({type(exc).__name__}).", "warn")
        finally:
            hooks.finish(status)

    def _has_confirmed(self, creator_id: str) -> bool:
        from core import csv_storage as store
        return any(r["creator_id"] == creator_id and r["identity_status"] in CONFIRMED_IDENTITIES
                   for r in store.read_rows("results"))

    def _save_found(self, creator_id: str, items: list[dict], default_source: str) -> int:
        new = 0
        for item in items:
            note = f"found via {item['origin']}" if item.get("origin") else ""
            if tm.upsert_result(creator_id, item["email"], item.get("source", default_source), item["url"],
                                item["identity"], notes=note):
                new += 1
        return new

    def _save_results(self, creator: dict, ev: dict) -> int:
        count = 0
        for email in ev["description_emails"]:
            tm.upsert_result(creator["creator_id"], email, yt.SOURCE_DESCRIPTION, ev["about_url"],
                             yt.IDENTITY_CHANNEL_LISTED, notes="listed in channel description")
            count += 1
        if ev["business_email"]:
            tm.upsert_result(creator["creator_id"], ev["business_email"], yt.SOURCE_BUSINESS, ev["about_url"],
                             yt.IDENTITY_CHANNEL_LISTED, notes="YouTube 'View email address'")
            if ev["business_email"] not in ev["description_emails"]:
                count += 1
        return count

    def _sleep(self, seconds: float, page) -> None:
        end = time.time() + seconds
        while time.time() < end and not self._stop_requested:
            if page is not None:
                page.wait_for_timeout(250)
            else:
                time.sleep(0.25)

    # ------------------------------------------------------------ intervention

    def _intervene(self, task_id: str, kind: str, message: str, resolved=None) -> str:
        """Pause until the operator decides, or `resolved()` turns true."""
        intervention_started = time.perf_counter()
        self._decision.clear()
        self._decision_value = ""
        url = self._page.url if self._page else ""
        self.intervention = {"kind": kind, "message": message, "url": url, "since": tm.now_iso(),
                             "task_id": task_id, "auto_detect": resolved is not None}
        self.state = PAUSED
        tm.update_task(task_id, status=tm.PAUSED, error=f"waiting for operator: {kind}")
        self.log(f"Needs you: {message}", "warn")
        deadline = time.time() + settings.intervention_timeout_sec if settings.intervention_timeout_sec else None
        decision = "timeout"
        while True:
            if self._decision.is_set():
                decision = self._decision_value
                break
            if self._context is None:
                decision = "stop"
                break
            if resolved is not None:
                try:
                    if resolved():
                        decision = "resolved"
                        break
                except Exception:
                    pass
            if deadline and time.time() > deadline:
                self.log("No answer from the operator in time", "warn")
                break
            try:
                self._page.wait_for_timeout(1000)
            except Exception:
                time.sleep(1)
        if decision == "stop":
            self._stop_requested = True
        self.intervention = None
        self.state = BUSY
        if decision != "stop":
            tm.update_task(task_id, status=tm.RUNNING, error="")
        self.log(f"Intervention ended: {decision}")
        obs.timing("workflow", kind, intervention_started, kind="operator_wait", status=decision)
        return decision


class _Hooks:
    """What the discovery module may ask of the runner, for one task."""

    def __init__(self, runner: Runner, task_id: str, method: str, *, uses_browser: bool) -> None:
        self.r, self.task_id, self.method = runner, task_id, method
        self.uses_browser = uses_browser
        self.review_messages: list[str] = []
        self._step = ""
        self._step_started = 0.0

    def step(self, name: str) -> None:
        self.check_stop()
        self.finish()
        self._step, self._step_started = name, time.perf_counter()
        obs.bind(method=self.method, step=name)
        if self.r.current:
            self.r.current.update(method=self.method, step=name, step_started=time.time())
        tm.update_task(self.task_id, current_step=f"{self.method}: {name}")
        self.log(f"Step started: {self.method} / {name}")

    def finish(self, status="completed") -> None:
        if self._step:
            obs.timing(self.method, self._step, self._step_started, kind="step", status=status)
            self._step = ""

    def record_usage(self, provider: str, event: str, cost_usd="") -> None:
        usage.record(provider, event, self.task_id, self.r.profile_id, searches=1, cost_usd=cost_usd)

    def linkedin_allowed(self) -> tuple[bool, str]:
        limit = settings.linkedin_daily_profile_limit
        if limit is not None and usage.count_today("linkedin", "profile_view", self.r.profile_id) >= limit:
            self.r.log(f"Daily LinkedIn profile limit ({limit}) reached; skipping LinkedIn", "warn")
            return False, "daily_profile_limit"
        return True, ""

    def log(self, message: str) -> None:
        self.r.log(message)

    def review(self, message: str) -> None:
        self.review_messages.append(message)

    def intervene(self, kind: str, message: str, resolved=None) -> str:
        return self.r._intervene(self.task_id, kind, message, resolved)

    def reveal_allowed(self) -> tuple[bool, str]:
        if self.r._reveal_blocked_reason:
            return False, self.r._reveal_blocked_reason
        limit = settings.yt_reveal_daily_limit
        if limit is not None and usage.count_today("youtube", "email_reveal", self.r.profile_id) >= limit:
            self.r._reveal_blocked_reason = "daily_reveal_limit"
            self.r.log(f"Daily reveal limit ({limit}) reached for this profile; skipping reveals", "warn")
            return False, "daily_reveal_limit"
        return True, ""

    def note_reveal(self) -> None:
        usage.record("youtube", "email_reveal", self.task_id, self.r.profile_id, searches=1)

    def check_stop(self) -> None:
        if self.r._stop_requested:
            raise yt.StopRun("Stopped by operator")
        if self.uses_browser:
            self.r._assert_browser(self.r._page)

    def note_captcha(self, event: str, cost: str) -> None:
        usage.record(settings.captcha_provider, event, self.task_id, self.r.profile_id,
                     searches=1 if event == "grid_task_created" else "", cost_usd=cost)


def _session_file():
    return settings.data_dir / "session_check.json"


def _load_session_check() -> dict | None:
    saved = profiles.load_session()
    if saved:
        return saved
    if settings.profile_id != os.environ.get("PROFILE_ID", "test"):
        return None
    try:
        return json.loads(_session_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _save_session_check(result: dict) -> None:
    profiles.save_session(result)

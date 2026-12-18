"""Local operator dashboard: a stdlib HTTP server for the HTML/JS/CSS UI in web/.

Binds to 127.0.0.1 only. The JSON API never touches the browser directly; it
hands commands to the single browser worker (core.runner.Runner).
"""
from __future__ import annotations

import json
import mimetypes
import os
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse, unquote

from config import ROOT_DIR, settings
from core import browser_manager as bm
from core import csv_storage as store
from core import task_manager as tm
from core import usage_tracker as usage
from core import ui_settings
from core import hosted_model, model_service, profiles, observability as obs, runtime_settings
from discovery import common, youtube
from core.runner import Runner
from core.discovery_pool import pool
from core.application import single_instance
from verification import email_verifier as verifier
from verification import gmail_monitor as gmail

WEB_DIR = ROOT_DIR / "web"
SAMPLE_CSV = ROOT_DIR / "samples" / "input_sample.csv"
runner: Runner | None = None


def _settings_view() -> dict:
    return {"search_engine": ui_settings.search_engine(), "search_choices": ui_settings.SEARCH_CHOICES,
            "exa_key_set": bool(settings.exa_api_key), "methods": ui_settings.enabled_methods(),
            "model": ui_settings.model_config(), "model_prompt": model_service.prompt_template(),
            "profile_id": settings.profile_id, "browser_channel": settings.browser_channel,
            "csv_files": list(store.SCHEMAS), "data_dir": str(settings.data_dir),
            "limits": {"youtube": settings.yt_reveal_daily_limit, "linkedin": settings.linkedin_daily_profile_limit,
                       "gmail": settings.gmail_daily_send_limit},
            "delays": {"youtube": [settings.yt_step_delay_min, settings.yt_step_delay_max],
                       "linkedin": [settings.linkedin_step_delay_min, settings.linkedin_step_delay_max],
                       "gmail": settings.gmail_send_delay_sec}, "captcha_provider": settings.captcha_provider}


def _tasks_view(task_rows=None) -> list[dict]:
    creators = {c["creator_id"]: c for c in store.read_rows("input")}
    found: dict[str, int] = {}
    for r in store.read_rows("results"):
        found[r["creator_id"]] = found.get(r["creator_id"], 0) + 1
    rows = []
    for t in task_rows if task_rows is not None else store.read_rows("tasks"):
        c = creators.get(t["creator_id"], {})
        channel_url = tm.normalize_youtube_url(c.get("youtube_url", ""))
        issues = [{**issue, "url": youtube.about_url(channel_url) if channel_url and issue["method"] == "youtube" else channel_url}
                  for issue in tm.pending_review(t)]
        status = "partial" if t["status"] == tm.COMPLETED and issues else t["status"]
        sources = tm.source_status(t)
        for issue in issues:
            sources.setdefault(issue["method"], {"status": "failed", "emails": 0})
        rows.append({**t, "name": c.get("name", ""), "youtube_url": channel_url or "",
                     "review_issues": issues, "sources": sources, "status": status,
                     "emails": found.get(t["creator_id"], 0)})
    return rows


def _results_view() -> list[dict]:
    creators = {c["creator_id"]: c for c in store.read_rows("input")}
    return [{**r, "name": creators.get(r["creator_id"], {}).get("name", "")}
            for r in store.read_rows("results")]


def _selected_ids(data) -> set[str]:
    ids = data.get("task_ids")
    if not isinstance(ids, list) or not ids or any(not isinstance(key, str) for key in ids):
        raise ValueError("Select one or more creators.")
    return set(ids)


def _monitor() -> dict:
    tasks = store.read_rows("tasks")
    discovery = pool.snapshot(runner, tasks)
    outbox = gmail.outbox.snapshot()
    return {"discovery": discovery, "review": sum(bool(tm.pending_review(row)) for row in tasks),
            "failed": sum(row["status"] == tm.FAILED and not row["reviewed_at"] for row in tasks),
            "bounces": sum(row["delivery_status"] == "bounced" for row in store.read_rows("emails")),
            "alerts": [*discovery["alerts"], *([obs.redact(outbox["last_error"])] if outbox["last_error"] else [])]}


class Handler(BaseHTTPRequestHandler):
    server_version = "EmailAuto/0.1"

    def handle_one_request(self):
        self._response_started = False
        self._client_disconnected = False
        try:
            super().handle_one_request()
        except ConnectionError:
            # A tab refresh/close or local connection abort ends this request.
            self._client_disconnected = True
            self.close_connection = True

    def finish(self):
        try:
            super().finish()
        except ConnectionError:
            self.close_connection = True

    def log_message(self, fmt, *args):  # keep the console for runner logs
        pass

    # ---------------------------------------------------------------- helpers

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost", settings.dashboard_host)

    def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None):
        if getattr(self, "_client_disconnected", False) or getattr(self, "_response_started", False):
            self.close_connection = True
            return
        self._response_started = True
        try:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)
        except ConnectionError:
            # Never try to send an HTTP 500 down a socket that already failed.
            self._client_disconnected = True
            self.close_connection = True

    def _json(self, data, status: int = 200):
        self._send(status, json.dumps(data).encode("utf-8"), "application/json; charset=utf-8")

    def _error(self, message: str, status: int = 400):
        self._json({"error": message}, status)

    def _body(self) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        if length > 10 * 1024 * 1024:
            raise ValueError("Upload is larger than 10 MB.")
        return self.rfile.read(length) if length else b""

    def _json_body(self) -> dict:
        raw = self._body()
        return json.loads(raw) if raw else {}

    # ---------------------------------------------------------------- GET

    def do_GET(self):
        if not self._host_ok():
            return self._error("Forbidden host", 403)
        url = urlparse(self.path)
        path = url.path
        try:
            if path == "/api/status":
                snapshot = runner.snapshot()
                if pool.uses_profile(snapshot["profile_id"]):
                    snapshot.update(state="busy", worker_idle=False)
                return self._json({**snapshot, "profile_name": profiles.display_name(snapshot["profile_id"]),
                                   "run_profile_name": profiles.display_name(snapshot["run_profile_id"])
                                   if snapshot.get("run_profile_id") else "",
                                   "counts": tm.counts(), "usage": usage.summary(),
                                   "profile_locked": bm.profile_locked(), "discovery_active": pool.active()})
            if path == "/api/emails":
                return self._json(store.read_rows("emails"))
            if path == "/api/template":
                return self._json(gmail.load_template())
            if path == "/api/gmail/status":
                return self._json(gmail.status())
            if path == "/api/settings":
                return self._json(_settings_view())
            if path == "/api/runtime-settings":
                return self._json(runtime_settings.view())
            if path == "/api/profiles":
                return self._json({"active": settings.profile_id, "profiles": profiles.list_profiles()})
            if path == "/api/observability":
                query = parse_qs(url.query)
                return self._json(obs.report(query.get("run_id", [""])[0], query.get("task_id", [""])[0]))
            if path == "/api/captures":
                return self._json(model_service.captures())
            if path == "/api/capture/preview":
                return self._json(model_service.preview(parse_qs(url.query).get("file", [""])[0]))
            if path == "/api/model/prompt":
                return self._json({"template": model_service.prompt_template()})
            if path == "/api/model/diagnostics":
                return self._json(model_service.connection_diagnostics())
            if path == "/api/model/hosted/status":
                return self._json(hosted_model.status())
            if path in ("/settings", "/observability", "/captures"):
                return self._static(path + ".html")
            if path.startswith("/artifacts/"):
                relative = unquote(path.removeprefix("/artifacts/"))
                target = (settings.data_dir / relative).resolve()
                allowed = (settings.data_dir / "captcha" / "youtube").resolve()
                if allowed not in target.parents or target.suffix.lower() not in (".png", ".jpg", ".jpeg", ".txt") or not target.is_file():
                    return self._error("Artifact not found", 404)
                return self._send(200, target.read_bytes(), mimetypes.guess_type(target.name)[0] or "application/octet-stream")
            if path == "/emails":
                return self._static("/emails.html")
            if path == "/api/tasks":
                return self._json(_tasks_view())
            if path == "/api/monitor":
                return self._json(_monitor())
            if path == "/api/discovery/creators":
                query = parse_qs(url.query)
                rows = store.read_rows("tasks")
                total = len(rows)
                view = query.get("view", ["all"])[0]
                if view == "review":
                    rows = [row for row in rows if tm.pending_review(row)]
                elif view == "failed":
                    rows = [row for row in rows if row["status"] == tm.FAILED]
                page_count = max(1, (len(rows) + 4) // 5)
                page = max(1, min(page_count, int(query.get("page", ["1"])[0])))
                offset = (page - 1) * 5
                return self._json({"rows": _tasks_view(rows[offset:offset + 5]), "page": page, "pages": page_count,
                                   "total": len(rows), "imported": total})
            if path == "/api/discovery/creator-ids":
                return self._json([row["task_id"] for row in store.read_rows("tasks")])
            if path == "/api/discovery/details":
                task_id = parse_qs(url.query).get("task_id", [""])[0]
                record = tm.get_task(task_id)
                if record is None:
                    return self._error("Creator not found.", 404)
                task = _tasks_view([record])[0]
                verified = {row["email"]: row["verification_status"] for row in store.read_rows("emails")}
                emails = [{**row, "verification_status": verified.get(row["email"], row["verification_status"])}
                          for row in store.read_rows("results") if row["creator_id"] == task["creator_id"]]
                return self._json({"creator": task, "emails": emails})
            if path == "/api/results":
                return self._json(_results_view())
            if path == "/api/logs":
                return self._json([{"t": r["timestamp"], "timestamp": r["timestamp"], "level": r["level"],
                                    "msg": r["message"], "event_id": r["event_id"], "run_id": r["run_id"],
                                    "task_id": r["task_id"], "profile_id": r["profile_id"], "step": r["step"]}
                                   for r in store.read_rows("events")[-300:]])
            if path == "/api/evidence":
                cid = parse_qs(url.query).get("creator_id", [""])[0]
                if not cid.replace("_", "").isalnum():
                    return self._error("No evidence saved for this creator yet.", 404)
                return self._json({method: common.load_evidence(cid, method) for method in ("youtube", "direct_search", "linkedin")})
            if path.startswith("/download/"):
                name = path.removeprefix("/download/").removesuffix(".csv")
                if name not in store.SCHEMAS:
                    return self._error("Unknown file", 404)
                return self._send(200, store.to_csv_text(name).encode("utf-8"), "text/csv; charset=utf-8",
                                  {"Content-Disposition": f'attachment; filename="{name}.csv"'})
            if path == "/sample.csv":
                return self._send(200, SAMPLE_CSV.read_bytes(), "text/csv; charset=utf-8",
                                  {"Content-Disposition": 'attachment; filename="input_sample.csv"'})
            return self._static(path)
        except ValueError as exc:
            return self._error(str(exc))
        except Exception as exc:
            return self._error(str(exc), 500)

    def _static(self, path: str):
        if path in ("", "/"):
            path = "/index.html"
        target = (WEB_DIR / path.lstrip("/")).resolve()
        if WEB_DIR.resolve() not in target.parents or not target.is_file():
            return self._error("Not found", 404)
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype.endswith("javascript"):
            ctype += "; charset=utf-8"
        self._send(200, target.read_bytes(), ctype)

    # ---------------------------------------------------------------- POST

    def do_POST(self):
        if not self._host_ok():
            return self._error("Forbidden host", 403)
        origin = self.headers.get("Origin")
        if origin and urlparse(origin).hostname not in ("127.0.0.1", "localhost", settings.dashboard_host):
            return self._error("Forbidden origin", 403)
        path = urlparse(self.path).path
        try:
            if path == "/api/import":
                content = self._body()
                content_type = self.headers.get_content_type()
                if content_type == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet":
                    return self._json(tm.import_excel(content))
                if content_type == "application/vnd.ms-excel":
                    return self._json(tm.import_excel(content, legacy=True))
                try:
                    csv = content.decode("utf-8-sig")
                except UnicodeDecodeError:
                    csv = content.decode("cp1252", errors="replace")
                return self._json(tm.import_csv_text(csv))
            if path == "/api/discovery/run":
                return self._json(pool.start(list(_selected_ids(self._json_body())), admin=runner))
            if path == "/api/discovery/stop":
                pool.stop()
                return self._json({"ok": True})
            if path == "/api/discovery/decide":
                data = self._json_body()
                pool.decide(data.get("profile_id"), data.get("decision"))
                return self._json({"ok": True})
            if path == "/api/discovery/assign":
                data = self._json_body()
                ids = _selected_ids(data)
                profile_id = data.get("profile_id", "")
                if profile_id:
                    profiles.require_known(profile_id)
                with pool.edit_creators(ids):
                    tm.assign_profile(ids, profile_id)
                return self._json({"ok": True})
            if path == "/api/discovery/resolve":
                data = self._json_body()
                task_id, method = data.get("task_id"), data.get("method")
                if not isinstance(task_id, str) or method not in {*tm.METHODS, "discovery"} or not isinstance(data.get("email"), str):
                    raise ValueError("Choose a source and enter an email or mark it checked.")
                email = data["email"].strip().lower()
                checked = None
                if email:
                    if not verifier.EMAIL_FORMAT.fullmatch(email):
                        raise ValueError("Enter one valid email address.")
                    checked = verifier.check(email)
                    if checked["verification_status"] == "invalid":
                        raise ValueError("This address has a domain that cannot receive email.")
                with pool.edit_creators([task_id]):
                    task = tm.get_task(task_id)
                    creator = tm.get_creator(task["creator_id"]) if task else None
                    channel = tm.normalize_youtube_url(creator["youtube_url"]) if creator else None
                    url = youtube.about_url(channel) if channel and method == "youtube" else channel
                    tm.resolve_source(task_id, method, email=email, verification=checked, url=url or "")
                return self._json({"ok": True})
            if path == "/api/settings":
                data = self._json_body()
                with pool.exclusive():
                    runner.configure(lambda: ui_settings.update_workflow(data))
                obs.event("Workflow settings updated", step="settings")
                return self._json(_settings_view())
            if path == "/api/runtime-settings":
                data = self._json_body()
                if data.get("write_token") != runtime_settings.WRITE_TOKEN:
                    return self._error("Refresh Settings before saving.", 403)
                if gmail.outbox.snapshot()["running"]:
                    raise RuntimeError("Wait for the current Gmail batch to finish before saving settings.")
                with pool.exclusive():
                    runner.configure(lambda: runtime_settings.update(data.get("values")))
                obs.event("Runtime settings updated", step="settings")
                return self._json(runtime_settings.view())
            if path == "/api/settings/reset":
                with pool.exclusive():
                    runner.configure(lambda: ui_settings.update_workflow({"methods": settings.enabled_methods,
                        "search_engine": settings.search_engine,
                        "model_base_url": settings.model_base_url, "model_name": settings.model_name,
                        "model_prompt": model_service.PROMPT_FILE.read_text(encoding="utf-8-sig").strip()}))
                return self._json(_settings_view())
            if path == "/api/profiles/create":
                data = self._json_body()
                return self._json(profiles.create(data.get("profile_id", ""), data.get("name", "")))
            if path == "/api/profiles/select":
                profile_id = self._json_body().get("profile_id", "")
                with pool.setup_profile(profile_id):
                    runner.select_profile(profile_id)
                return self._json({"profile_id": settings.profile_id})
            if path == "/api/model/check":
                return self._json(model_service.check_connection())
            if path.startswith("/api/model/hosted/"):
                command = path.removeprefix("/api/model/hosted/")
                if command not in hosted_model.COMMANDS:
                    return self._error("Not found", 404)
                if self.headers.get_content_type() != "application/json":
                    return self._error("Hosted model commands require a JSON request.", 415)
                return self._json(hosted_model.send_command(command))
            if path == "/api/model/analyze":
                return self._json(model_service.analyze(self._json_body()))
            if path == "/api/model/record":
                data = self._json_body()
                capture = model_service.preview(data["file"]) if data.get("file") else {
                    "file": "", "object": "", "prompt": "", "model": ui_settings.model_config()["model"]}
                capture["prompt"] = str(data.get("prompt", capture["prompt"]))
                request_id = model_service.record(capture, str(data.get("response", "")),
                    max(0, float(data.get("duration_ms", 0))), endpoint=str(data.get("endpoint", "")),
                    model=str(data.get("model", capture["model"])),
                    status="failed" if data.get("status") == "failed" else "completed",
                    error=str(data.get("error", "")))
                obs.timing("model", "manual_inference", time.perf_counter() - max(0, float(data.get("duration_ms", 0))) / 1000,
                           status="failed" if data.get("status") == "failed" else "completed")
                return self._json({"request_id": request_id})
            if path == "/api/emails/add":
                data = self._json_body()
                return self._json(verifier.add_emails(data.get("text", ""), name=data.get("name", "")))
            if path == "/api/template":
                data = self._json_body()
                return self._json(gmail.save_template(data.get("subject", ""), data.get("body", ""),
                                                      data.get("sender_name")))
            if path == "/api/emails/import-results":
                return self._json(verifier.import_from_results())
            if path == "/api/emails/recheck":
                return self._json({"checked": verifier.recheck(self._json_body().get("emails") or None)})
            if path == "/api/emails/remove":
                return self._json({"removed": verifier.remove(self._json_body().get("emails", []))})
            if path == "/api/gmail/connect":
                gmail.connect()
                return self._json({"ok": True})
            if path == "/api/gmail/disconnect":
                gmail.disconnect()
                return self._json({"ok": True})
            if path == "/api/gmail/plan":
                data = self._json_body()
                return self._json(gmail.outbox.plan(data.get("emails", []), bool(data.get("allow_resend"))))
            if path == "/api/gmail/send":
                data = self._json_body()
                return self._json(gmail.outbox.enqueue(data.get("subject", ""), data.get("body", ""),
                                                       data.get("emails", []), bool(data.get("allow_resend"))))
            if path == "/api/gmail/stop":
                gmail.outbox.stop()
                return self._json({"ok": True})
            if path == "/api/gmail/check-bounces":
                return self._json(gmail.check_bounces())
            if path == "/api/creators":
                data = self._json_body()
                info = tm.add_creator(data.get("name", ""), data.get("youtube_url", ""))
                info["running"] = False
                if data.get("run"):
                    if info["status"] in (tm.COMPLETED, tm.PARTIAL, tm.FAILED):
                        tm.requeue(task_ids=[info["task_id"]])  # operator asked to run it again
                    if runner.snapshot()["run_active"]:
                        info["message"] = "Added. A run is already going, so this one waits for the next run."
                    else:
                        with pool.exclusive():
                            runner.start_run(task_ids=[info["task_id"]])
                        info["running"] = True
                return self._json(info)
            if path == "/api/run":
                data = self._json_body()
                raw_limit = data.get("limit")
                limit = int(raw_limit) if raw_limit not in (None, "") else None
                if limit is not None and limit < 1:
                    raise ValueError("Maximum creators must be at least 1.")
                expected = data.get("expected_count")
                if expected is not None and (type(expected) is not int or expected < 1):
                    raise ValueError("Choose a batch with at least one creator.")
                with pool.exclusive():
                    return self._json(runner.start_run(limit=limit, include_failed=bool(data.get("include_failed")),
                                                       profile_id=data.get("profile_id"), expected_count=expected))
            if path == "/api/stop":
                runner.request_stop()
                return self._json({"ok": True})
            if path == "/api/decide":
                runner.decide(self._json_body().get("decision", ""))
                return self._json({"ok": True})
            if path == "/api/setup-browser/open":
                selected = self._json_body().get("profile_id") or settings.profile_id
                with pool.setup_profile(selected):
                    profile_id = runner.open_setup_browser(selected)
                return self._json({"ok": True, "profile_id": profile_id, "profile_name": profiles.display_name(profile_id)})
            if path == "/api/setup-browser/close":
                with pool.setup_profile(settings.profile_id):
                    bm.close_setup_browser()
                return self._json({"ok": True})
            if path == "/api/session-check":
                with pool.setup_profile(settings.profile_id):
                    runner.check_session()
                return self._json({"ok": True})
            if path == "/api/browser/close":
                runner.close_browser()
                return self._json({"ok": True})
            if path == "/api/tasks/requeue":
                data = self._json_body()
                with pool.exclusive():
                    n = tm.requeue(task_ids=data.get("task_ids"), statuses=set(data.get("statuses") or []))
                return self._json({"requeued": n})
            if path == "/api/tasks/reviewed":
                data = self._json_body()
                with pool.edit_creators([data.get("task_id", "")]):
                    tm.mark_reviewed(data.get("task_id", ""), data.get("updated_at", ""))
                return self._json({"ok": True})
            return self._error("Not found", 404)
        except (ValueError, RuntimeError, FileNotFoundError, PermissionError) as exc:
            return self._error(str(exc), HTTPStatus.CONFLICT)
        except Exception as exc:
            return self._error(f"{type(exc).__name__}: {exc}", 500)


class _Server(ThreadingHTTPServer):
    # On Windows SO_REUSEADDR lets a second server share a busy port; never do that.
    allow_reuse_address = os.name != "nt"
    daemon_threads = True


def _bind(host: str, port: int, tries: int = 20) -> tuple[_Server, int]:
    """Bind to `port`, or the next free one if it's taken or reserved by Windows."""
    last_error: OSError | None = None
    for candidate in range(port, port + tries):
        try:
            return _Server((host, candidate), Handler), candidate
        except OSError as exc:  # in use (10048) or forbidden/reserved (10013)
            last_error = exc
    raise OSError(f"No free port between {port} and {port + tries - 1} on {host}. "
                  f"Set DASHBOARD_PORT in .env to a free port.") from last_error


def serve(open_browser: bool = True) -> None:
    with single_instance():
        _serve(open_browser)


def _serve(open_browser: bool = True) -> None:
    global runner
    if settings.dashboard_host not in ("127.0.0.1", "localhost"):
        raise ValueError("This local dashboard requires DASHBOARD_HOST=127.0.0.1 or localhost.")
    store.ensure_files()
    obs.recover()
    active = ui_settings.load().get("active_profile")
    if active:
        profiles.activate(active)
    recovered = tm.recover_interrupted()
    runner = Runner()
    if recovered:
        runner.log(f"Recovered {recovered} task(s) left running by a previous session")
    httpd, port = _bind(settings.dashboard_host, settings.dashboard_port)
    if port != settings.dashboard_port:
        runner.log(f"Port {settings.dashboard_port} is used by another program; using {port} instead "
                   f"(set DASHBOARD_PORT in .env to choose one)", "warn")
    url = f"http://{settings.dashboard_host}:{port}/"
    runner.log(f"Dashboard running at {url}  (Ctrl+C to quit)")
    if open_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        gmail.outbox.stop()
        pool.shutdown()
        runner.shutdown()
        bm.close_setup_browser()

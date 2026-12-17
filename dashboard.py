"""Local operator dashboard: a stdlib HTTP server for the HTML/JS/CSS UI in web/.

Binds to 127.0.0.1 only. The JSON API never touches the browser directly; it
hands commands to the single browser worker (core.runner.Runner).
"""
from __future__ import annotations

import json
import mimetypes
import os
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from config import ROOT_DIR, settings
from core import browser_manager as bm
from core import csv_storage as store
from core import task_manager as tm
from core import usage_tracker as usage
from core import ui_settings
from core.runner import Runner
from verification import email_verifier as verifier
from verification import gmail_monitor as gmail

WEB_DIR = ROOT_DIR / "web"
SAMPLE_CSV = ROOT_DIR / "samples" / "input_sample.csv"
runner: Runner | None = None


def _tasks_view() -> list[dict]:
    creators = {c["creator_id"]: c for c in store.read_rows("input")}
    found: dict[str, int] = {}
    for r in store.read_rows("results"):
        found[r["creator_id"]] = found.get(r["creator_id"], 0) + 1
    rows = []
    for t in store.read_rows("tasks"):
        c = creators.get(t["creator_id"], {})
        rows.append({**t, "name": c.get("name", ""), "youtube_url": c.get("youtube_url", ""),
                     "emails": found.get(t["creator_id"], 0)})
    return rows


def _results_view() -> list[dict]:
    creators = {c["creator_id"]: c for c in store.read_rows("input")}
    return [{**r, "name": creators.get(r["creator_id"], {}).get("name", "")}
            for r in store.read_rows("results")]


class Handler(BaseHTTPRequestHandler):
    server_version = "EmailAuto/0.1"

    def log_message(self, fmt, *args):  # keep the console for runner logs
        pass

    # ---------------------------------------------------------------- helpers

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost", settings.dashboard_host)

    def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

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
                return self._json({**runner.snapshot(), "counts": tm.counts(), "usage": usage.summary(),
                                   "profile_locked": bm.profile_locked()})
            if path == "/api/emails":
                return self._json(store.read_rows("emails"))
            if path == "/api/template":
                return self._json(gmail.load_template())
            if path == "/api/gmail/status":
                return self._json(gmail.status())
            if path == "/api/settings":
                return self._json({"search_engine": ui_settings.search_engine(),
                                   "search_choices": ui_settings.SEARCH_CHOICES,
                                   "exa_key_set": bool(settings.exa_api_key)})
            if path == "/emails":
                return self._static("/emails.html")
            if path == "/api/tasks":
                return self._json(_tasks_view())
            if path == "/api/results":
                return self._json(_results_view())
            if path == "/api/logs":
                return self._json(list(runner.logs))
            if path == "/api/evidence":
                cid = parse_qs(url.query).get("creator_id", [""])[0]
                p = settings.raw_dir / f"{cid}.json"
                if not cid.replace("_", "").isalnum() or not p.exists():
                    return self._error("No evidence saved for this creator yet.", 404)
                return self._send(200, p.read_bytes(), "application/json; charset=utf-8")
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
                text = self._body().decode("utf-8-sig", errors="replace")
                return self._json(tm.import_csv_text(text))
            if path == "/api/settings":
                data = self._json_body()
                return self._json({"search_engine": ui_settings.set_search_engine(data.get("search_engine", ""))})
            if path == "/api/emails/add":
                data = self._json_body()
                return self._json(verifier.add_emails(data.get("text", ""), name=data.get("name", ""), approved=True))
            if path == "/api/template":
                data = self._json_body()
                return self._json(gmail.save_template(data.get("subject", ""), data.get("body", ""),
                                                      data.get("sender_name")))
            if path == "/api/emails/import-results":
                return self._json(verifier.import_from_results())
            if path == "/api/emails/recheck":
                return self._json({"checked": verifier.recheck(self._json_body().get("emails") or None)})
            if path == "/api/emails/approve":
                data = self._json_body()
                return self._json({"updated": verifier.set_approved(data.get("emails", []), bool(data.get("approved")))})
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
                    if info["status"] in (tm.COMPLETED, tm.FAILED):
                        tm.requeue(task_ids=[info["task_id"]])  # operator asked to run it again
                    if runner.snapshot()["run_active"]:
                        info["message"] = "Added. A run is already going, so this one waits for the next run."
                    else:
                        runner.start_run(task_ids=[info["task_id"]])
                        info["running"] = True
                return self._json(info)
            if path == "/api/run":
                data = self._json_body()
                limit = int(data["limit"]) if data.get("limit") else None
                runner.start_run(limit=limit, include_failed=bool(data.get("include_failed")))
                return self._json({"ok": True})
            if path == "/api/stop":
                runner.request_stop()
                return self._json({"ok": True})
            if path == "/api/decide":
                runner.decide(self._json_body().get("decision", ""))
                return self._json({"ok": True})
            if path == "/api/setup-browser/open":
                runner.open_setup_browser()
                return self._json({"ok": True})
            if path == "/api/setup-browser/close":
                bm.close_setup_browser()
                return self._json({"ok": True})
            if path == "/api/session-check":
                runner.check_session()
                return self._json({"ok": True})
            if path == "/api/browser/close":
                runner.close_browser()
                return self._json({"ok": True})
            if path == "/api/tasks/requeue":
                data = self._json_body()
                n = tm.requeue(task_ids=data.get("task_ids"), statuses=set(data.get("statuses") or []))
                return self._json({"requeued": n})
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
    global runner
    store.ensure_files()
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
        bm.close_setup_browser()

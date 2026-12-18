"""Entry point.

    uv run main.py                     start the dashboard (default)
    uv run main.py setup               open the profile in a normal browser to sign in / add extensions
    uv run main.py close               close a setup browser left running (even without a window)
    uv run main.py check               launch the automation browser and report session + extensions
    uv run main.py import FILE.csv     add creators from a CSV
    uv run main.py add "Name" URL [--run]   add one creator (and process it now)
    uv run main.py run [--limit N]     process queued tasks without the dashboard
    uv run main.py status              print task counts
"""
from __future__ import annotations

import argparse
from pathlib import Path
import sys
import time

from config import settings
from core import browser_manager as bm
from core.application import single_instance
from core import csv_storage as store
from core import task_manager as tm


def _wait_runner(runner) -> None:
    """Block until the worker finishes, relaying interventions to the terminal."""
    asked = None
    while True:
        time.sleep(0.5)
        snap = runner.snapshot()
        iv = snap["intervention"]
        if iv and iv["since"] != asked:
            asked = iv["since"]
            print(f"\n>>> NEEDS YOU ({iv['kind']}): {iv['message']}")
            print(">>> It is detected automatically when solved. Or type r=resume, s=skip, q=stop and Enter.")
            import threading

            def ask():
                answer = sys.stdin.readline().strip().lower()[:1]
                runner.decide({"r": "resume", "s": "skip", "q": "stop"}.get(answer, "resume"))
            threading.Thread(target=ask, daemon=True).start()
        if runner.is_idle():
            return


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Email discovery automation (Phase 1)")
    sub = parser.add_subparsers(dest="cmd")
    p_dash = sub.add_parser("dashboard", help="start the web dashboard (default)")
    p_dash.add_argument("--no-open", action="store_true", help="do not open a browser tab")
    sub.add_parser("setup", help="open the profile in a normal browser for manual sign-in")
    sub.add_parser("close", help="close any browser still using the profile (e.g. running in background)")
    sub.add_parser("check", help="check YouTube sign-in and extensions in the automation browser")
    p_imp = sub.add_parser("import", help="import creators from a CSV or Excel file")
    p_imp.add_argument("file")
    p_add = sub.add_parser("add", help="add one creator by name and YouTube link")
    p_add.add_argument("name")
    p_add.add_argument("youtube_url")
    p_add.add_argument("--run", action="store_true", help="process this creator right away")
    p_run = sub.add_parser("run", help="process queued tasks in the terminal")
    p_run.add_argument("--limit", type=int, default=None)
    p_run.add_argument("--include-failed", action="store_true")
    sub.add_parser("status", help="print task counts")
    sub.add_parser("model-check", help="print safe connection settings and check /models without generation")
    args = parser.parse_args(argv)

    cmd = args.cmd or "dashboard"
    if cmd == "model-check":
        import json
        from core import model_service
        report = model_service.connection_diagnostics()
        try:
            report["check"] = model_service.check_connection(record_timing=False)
        except RuntimeError as exc:
            report["check"] = {"reachable": False, "error": str(exc)}
        print(json.dumps(report, indent=2))
        return 0 if report["check"]["reachable"] else 1

    if cmd == "dashboard":
        import dashboard
        dashboard.serve(open_browser=not getattr(args, "no_open", False))
        return 0

    if cmd in {"status", "close"}:
        return _command(cmd, args)
    try:
        with single_instance():
            store.ensure_files()
            return _command(cmd, args)
    except (RuntimeError, ValueError, OSError) as exc:
        print(exc, file=sys.stderr)
        return 1


def _command(cmd, args) -> int:
    if cmd == "setup":
        try:
            bm.open_setup_browser()
        except RuntimeError as exc:
            print(exc)
            return 1
        print(f"Opened profile '{settings.profile_id}' at {settings.profile_dir}")
        print("Sign in to Google/YouTube and install extensions, then close the browser window.")
        bm._setup_proc.wait()
        print("Setup browser closed. Run `uv run main.py check` to confirm the session persisted.")
        return 0

    if cmd == "close":
        n = bm.close_setup_browser()
        print(f"Closed {n} browser process(es) using profile '{settings.profile_id}'." if n
              else f"No browser is using profile '{settings.profile_id}'.")
        return 0

    if cmd == "import":
        path = Path(args.file)
        if path.suffix.lower() in {".xlsx", ".xls"}:
            summary = tm.import_excel(path.read_bytes(), legacy=path.suffix.lower() == ".xls")
        else:
            summary = tm.import_csv_text(path.read_text(encoding="utf-8-sig"))
        print(f"Added {summary['added']}, duplicates {summary['duplicates']}, invalid {summary['invalid']}")
        for row in summary["invalid_rows"]:
            print(f"  line {row['line']}: {row['youtube_url']!r} - {row['reason']}")
        return 0

    if cmd == "add":
        try:
            info = tm.add_creator(args.name, args.youtube_url)
        except ValueError as exc:
            print(exc)
            return 1
        print(("Added " if info["added"] else "Already in the list: ") + f"{info['name']} ({info['task_id']})")
        if not args.run:
            return 0
        if info["status"] in (tm.COMPLETED, tm.PARTIAL, tm.FAILED):
            tm.requeue(task_ids=[info["task_id"]])
        cmd = "run-one"
        run_ids = [info["task_id"]]
    else:
        run_ids = None

    if cmd == "status":
        print(tm.counts())
        return 0

    from core.runner import Runner
    runner = Runner()
    if cmd == "check":
        try:
            runner.check_session()
        except RuntimeError as exc:
            print(exc)
            return 1
        _wait_runner(runner)
        print(runner.session_check)
        runner.close_browser()
        _wait_runner(runner)
        return 0
    if cmd in ("run", "run-one"):
        try:
            if run_ids:
                runner.start_run(task_ids=run_ids)
            else:
                runner.start_run(limit=args.limit, include_failed=args.include_failed)
        except RuntimeError as exc:
            print(exc)
            return 1
        try:
            _wait_runner(runner)
        except KeyboardInterrupt:
            runner.request_stop()
            _wait_runner(runner)
        print(tm.counts())
        runner.close_browser()
        _wait_runner(runner)
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())

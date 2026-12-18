"""Schedule selected creators on independent, profile-bound browser workers."""
from __future__ import annotations

import ctypes
import os
import threading
import time
from collections import defaultdict
from contextlib import contextmanager

from config import settings
from core import browser_manager as browser, csv_storage as store, observability as obs, profiles, task_manager as tasks
from core.runner import Runner
from verification import automatic_outreach, gmail_monitor as gmail


def _memory_mb() -> tuple[int, int] | None:
    if os.name == "nt":
        class MemoryStatus(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                (name, ctypes.c_ulonglong) for name in
                ("total", "available", "page_total", "page_free", "virtual_total", "virtual_free", "extended")
            ]
        memory = MemoryStatus()
        memory.length = ctypes.sizeof(memory)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory)):
            return memory.total // 1048576, memory.available // 1048576
    elif hasattr(os, "sysconf"):
        try:
            size = os.sysconf("SC_PAGE_SIZE")
            return (os.sysconf("SC_PHYS_PAGES") * size // 1048576,
                    os.sysconf("SC_AVPHYS_PAGES") * size // 1048576)
        except (OSError, ValueError):
            pass
    return None


def capacity() -> dict:
    cpu = os.cpu_count() or 1
    limit = min(settings.discovery_concurrency, cpu)
    memory = _memory_mb()
    free = memory[1] if memory else None
    reserve = max(768, memory[0] // 10) if memory else None
    if memory and free < reserve:
        limit = 1
    return {"configured": settings.discovery_concurrency, "limit": limit, "cpu": cpu,
            "free_ram_mb": free, "reserve_ram_mb": reserve}


class DiscoveryPool:
    def __init__(self):
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._thread = None
        self._workers: dict[str, Runner] = {}
        self._waiting: dict[str, list[str]] = {}
        self._reserved: dict[str, str] = {}
        self._stopping = False
        self._finishing = False
        self._finished = 0
        self._total = 0
        self._alerts: list[str] = []

    def active(self) -> bool:
        with self._lock:
            return bool(self._waiting or self._workers or self._finishing)

    def uses_profile(self, profile_id: str) -> bool:
        with self._lock:
            return profile_id in self._workers or profile_id in self._waiting

    @contextmanager
    def exclusive(self):
        with self._lock:
            if self.active():
                raise RuntimeError("Wait for discovery to finish before changing these settings.")
            yield

    def _profile_rows(self, admin=None) -> list[dict]:
        seen = set()
        report = []
        primary = settings.profile_id
        admin_busy = admin and (admin._context is not None or not admin.is_idle() or browser.setup_browser_running())
        for row in sorted(profiles.list_profiles(), key=lambda row: row["profile_id"] != primary):
            key = row["profile_id"]
            path = (settings.profiles_dir / key).resolve()
            identity = os.path.normcase(str(path))
            unavailable = identity in seen or (admin_busy and key == primary)
            seen.add(identity)
            worker = self._workers.get(key)
            status = "busy" if worker else "unavailable" if unavailable or browser.profile_locked(key) else "available"
            report.append({"profile_id": key, "name": row["name"] or key,
                           "active": key == primary, "status": status})
        return report

    def snapshot(self, admin=None, rows=None) -> dict:
        with self._lock:
            assigned = defaultdict(int)
            for task in rows if rows is not None else store.read_rows("tasks"):
                profile_id = self._reserved.get(task["task_id"]) or task.get("preferred_profile") or task["assigned_profile"]
                if profile_id:
                    assigned[profile_id] += 1
            profile_rows = self._profile_rows(admin)
            for profile in profile_rows:
                key = profile["profile_id"]
                profile["assigned"] = assigned[key]
                profile["waiting"] = len(self._waiting.get(key, ()))
                worker = self._workers.get(key)
                if worker:
                    profile.update(worker.execution_snapshot())
            return {"active": self.active(), "stopping": self._stopping and self.active(), "finishing": self._finishing,
                    "profiles": profile_rows, "reserved": dict(self._reserved), "running": len(self._workers),
                    "total": self._total, "finished": self._finished + sum(w._finished_count for w in self._workers.values()),
                    "alerts": self._alerts[-5:], "capacity": capacity()}

    @contextmanager
    def edit_creators(self, task_ids):
        with self._lock:
            if any(task_id in self._reserved for task_id in task_ids):
                raise RuntimeError("One or more selected creators are already scheduled for discovery.")
            yield

    @contextmanager
    def setup_profile(self, profile_id):
        with self._lock:
            if self.uses_profile(profile_id):
                raise RuntimeError("This profile is being used for discovery.")
            yield

    def start(self, task_ids, *, all_creators=False, admin=None) -> dict:
        from core import ui_settings
        if not isinstance(task_ids, list) or any(not isinstance(value, str) for value in task_ids):
            raise ValueError("Choose creators to run.")
        with self._lock:
            if self.active() or (admin and admin._run_active):
                raise RuntimeError("Discovery is already running.")
            if not ui_settings.enabled_methods():
                raise ValueError("Enable a discovery source in Settings first.")
            rows = store.read_rows("tasks")
            selected = set(task_ids)
            known = {row["task_id"] for row in rows}
            if not all_creators and not selected.issubset(known):
                raise ValueError("The creator list changed. Refresh your selection.")
            rows = [row for row in rows if (all_creators or row["task_id"] in selected) and row["status"] != tasks.RUNNING]
            if not rows:
                raise ValueError("Choose at least one creator to run.")

            # Playwright contexts stay with their owning thread. Release an idle
            # session check browser before giving its profile to a discovery worker.
            if admin and admin.is_idle() and admin._context is not None:
                admin.close_browser()
                deadline = time.monotonic() + 5
                while not admin.is_idle() and time.monotonic() < deadline:
                    time.sleep(0.05)
            available = [row["profile_id"] for row in self._profile_rows(admin) if row["status"] == "available"]
            if not available:
                raise RuntimeError("No browser profiles are available. Close any setup browsers and try again.")
            assignments: dict[str, list[str]] = defaultdict(list)
            automatic = []
            blocked = set()
            for row in rows:
                preferred = row.get("preferred_profile")
                if not preferred:
                    automatic.append(row["task_id"])
                elif preferred in available:
                    assignments[preferred].append(row["task_id"])
                else:
                    blocked.add(preferred)
            if blocked:
                names = ", ".join(profiles.display_name(key) for key in sorted(blocked))
                raise RuntimeError(f"These assigned profiles are unavailable: {names}. Reassign their creators or close their setup browsers.")
            limit = capacity()["limit"]
            automatic_profiles = list(dict.fromkeys([*assignments, *available]))[:limit]
            for task_id in automatic:
                profile_id = min(automatic_profiles, key=lambda key: len(assignments[key]))
                assignments[profile_id].append(task_id)
            self._waiting = {key: ids for key, ids in assignments.items() if ids}
            self._reserved = {task_id: key for key, ids in self._waiting.items() for task_id in ids}
            self._total = len(self._reserved)
            self._finished = 0
            self._alerts = []
            self._stopping = False
            self._thread = threading.Thread(target=self._schedule, name="discovery-scheduler", daemon=True)
            self._thread.start()
            return {"total": self._total, "profiles": {key: len(ids) for key, ids in self._waiting.items()}}

    def _schedule(self):
        processed = {}
        while True:
            with self._lock:
                for profile_id, worker in list(self._workers.items()):
                    if not worker.is_idle():
                        continue
                    worker.shutdown()
                    self._finished += worker._finished_count
                    processed.update((task_id, profile_id) for task_id
                                     in worker._processed_tasks[:worker._finished_count])
                    if worker.last_error:
                        self._alerts.append(f"{profiles.display_name(profile_id)}: {obs.redact(worker.last_error)}")
                    self._workers.pop(profile_id)
                    self._reserved = {task: key for task, key in self._reserved.items() if key != profile_id}
                limit = capacity()["limit"]
                # Sample headroom again after each browser has initialized.
                if (self._waiting and not self._stopping and len(self._workers) < limit
                        and all(worker._run_ready for worker in self._workers.values())):
                    profile_id = next(iter(self._waiting))
                    task_ids = self._waiting.pop(profile_id)
                    worker = None
                    try:
                        worker = Runner(profile_id)
                        worker.start_run(task_ids=task_ids)
                        self._workers[profile_id] = worker
                    except (RuntimeError, ValueError, OSError) as exc:
                        if worker:
                            worker.shutdown()
                        message = f"{profiles.display_name(profile_id)}: {obs.redact(exc)}"
                        self._alerts.append(message)
                        obs.event(message, "error", profile_id=profile_id, step="launch")
                        for task_id in task_ids:
                            self._reserved.pop(task_id, None)
                if not self.active():
                    if not settings.auto_outreach_enabled or self._stopping or not processed:
                        return
                    self._finishing = True
                    self._reserved = processed
                    break
            self._wake.wait(0.2)
            self._wake.clear()

        try:
            automatic_outreach.send_for_tasks(set(processed), self._enqueue_outreach)
        except Exception as exc:
            message = f"Automatic outreach could not finish: {obs.redact(exc)}"
            with self._lock:
                self._alerts.append(message)
            obs.event(message, "warn", method="gmail", step="auto_outreach")
        finally:
            with self._lock:
                self._reserved = {}
                self._finishing = False

    def _enqueue_outreach(self, subject: str, body: str, recipients: list[str]) -> dict:
        with self._lock:
            if self._stopping:
                raise RuntimeError("Discovery was stopped before automatic outreach was queued.")
            return gmail.outbox.enqueue(subject, body, recipients, False, automatic=True)

    def stop(self):
        with self._lock:
            self._stopping = True
            for ids in self._waiting.values():
                for task_id in ids:
                    self._reserved.pop(task_id, None)
            self._waiting.clear()
            for worker in self._workers.values():
                worker.request_stop()
            self._wake.set()

    def decide(self, profile_id, decision):
        with self._lock:
            worker = self._workers.get(profile_id)
            if not worker or not worker.intervention:
                raise ValueError("This profile is no longer waiting for a response.")
            worker.decide(decision)

    def shutdown(self):
        self.stop()
        if self._thread:
            self._thread.join(timeout=settings.model_timeout_sec + settings.page_timeout_ms / 1000 + 15)


pool = DiscoveryPool()

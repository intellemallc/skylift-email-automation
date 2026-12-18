"""Regression coverage for durable CSV records. Run manually with the test suite."""
from dataclasses import replace
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch
from uuid import uuid4

from core import csv_storage as store, observability as obs, ui_settings


class CsvObservabilityTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).resolve().parents[1] / "data"
        self.directory = self.root / f"test-observability-{uuid4().hex}"
        self.directory.mkdir(parents=True)
        self.addCleanup(self.cleanup)
        for module in (store, obs, ui_settings):
            patcher = patch.object(module, "settings", replace(module.settings, data_dir=self.directory))
            patcher.start()
            self.addCleanup(patcher.stop)
        obs.bind(run_id="", task_id="", creator_id="", attempt="", method="", step="")

    def cleanup(self):
        target = self.directory.resolve()
        if target.parent != self.root.resolve() or not target.name.startswith("test-observability-"):
            raise ValueError("Unexpected test cleanup directory")
        shutil.rmtree(target)

    def test_model_prompt_and_response_preserve_multiline_csv_values(self):
        prompt = 'Find "cars", including partial objects.\nReturn numbers.'
        store.append_row("model_requests", {"request_id": "r1", "prompt": prompt, "response": "<think>text</think>\n5,6,8"})
        row = store.read_rows("model_requests")[0]
        self.assertEqual(row["prompt"], prompt)
        self.assertEqual(row["response"], "<think>text</think>\n5,6,8")

    def test_timing_comparison_keeps_wait_and_method_groups_distinct(self):
        obs.bind(run_id="run_a", task_id="task_a", creator_id="creator_a", attempt=2)
        with patch.object(obs.time, "perf_counter", return_value=12):
            obs.timing("youtube", "total", 10, kind="method")
            obs.timing("youtube", "pacing", 11, kind="wait")
        obs.event("A measured operation")
        report = obs.report("run_a", "task_a")
        self.assertEqual(len(report["summary"]), 2)
        groups = {row["kind"]: row for row in report["summary"]}
        self.assertEqual(groups["method"]["avg_ms"], 2000)
        self.assertEqual(groups["wait"]["p95_ms"], 1000)
        self.assertEqual(report["events"][0]["attempt"], "2")
        self.assertFalse(obs.report("different_run")["timings"])

    def test_settings_write_csv_and_restore_discovery_order(self):
        ui_settings.update_workflow({"methods": ["linkedin", "youtube"], "model_base_url": "http://localhost:8000/v1"})
        self.assertEqual(ui_settings.enabled_methods(), ["youtube", "linkedin"])
        self.assertTrue((self.directory / "settings.csv").is_file())
        self.assertFalse((self.directory / "ui_settings.json").exists())

    def test_unfinished_run_is_marked_interrupted(self):
        store.append_row("runs", {"run_id": "old", "status": "running"})
        obs.recover()
        self.assertEqual(store.read_rows("runs")[0]["status"], "interrupted")


if __name__ == "__main__":
    unittest.main()

from dataclasses import replace
from pathlib import Path
import shutil
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from discovery import recaptcha


class RecaptchaTests(unittest.TestCase):
    def setUp(self):
        from core import observability, model_service
        for patcher in (patch.object(observability, "timing"), patch.object(model_service, "record", return_value="model_test")):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.clock = 0.0
        self.page, self.hooks, self.anchor, self.challenge = Mock(), Mock(), Mock(), Mock()
        sdk = patch.object(model_service, "_openai_completion",
                           side_effect=lambda *args: self.page.request.post.return_value.json())
        sdk.start()
        self.addCleanup(sdk.stop)
        self.page.wait_for_timeout.side_effect = self.advance
        self.table, self.verify = Mock(), Mock()
        self.tables = Mock()
        self.tables.count.return_value = 1
        self.tables.first = self.table
        self.rows = Mock()
        self.rows.count.return_value = 3
        self.rows.first.locator.return_value.count.return_value = 3
        self.table.locator.side_effect = lambda s: self.rows if s == "tr" else self.cells
        self.table.evaluate.return_value = True
        self.table.screenshot.return_value = b"challenge-image"
        self.cells = Mock()
        self.tiles = [Mock() for _ in range(9)]
        for tile in self.tiles:
            tile.get_attribute.return_value = "rc-imageselect-tile"
        self.cells.nth.side_effect = self.tiles.__getitem__
        self.instructions = Mock()
        self.instructions.inner_text.return_value = "Select all images with cars"
        self.challenge.locator.side_effect = {
            "#rc-imageselect-target table": self.tables,
            ".rc-imageselect-desc-wrapper": self.instructions,
            "#recaptcha-verify-button": self.verify,
        }.__getitem__
        for patcher in (
            patch.object(recaptcha.time, "monotonic", side_effect=lambda: self.clock),
            patch.object(recaptcha, "_frame", side_effect=lambda p, e: self.anchor if e == "anchor" else self.challenge),
            patch.object(recaptcha, "_checked", side_effect=lambda p: self.verify.click.called),
            patch.object(recaptcha, "_signature", return_value="unchanged"),
            patch.object(recaptcha, "capture_image_challenge"),
            patch.object(recaptcha, "settings", replace(recaptcha.settings,
                         captcha_provider="2captcha", captcha_api_key="test-key")),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def advance(self, milliseconds):
        self.clock += milliseconds / 1000

    def test_checkbox_only_success_does_not_call_service(self):
        with patch.object(recaptcha, "_checked", side_effect=[False, True]), \
                patch.object(recaptcha, "grid_clicks") as grid:
            self.assertEqual(recaptcha.solve(self.page, self.hooks), "solved")
        grid.assert_not_called()
        self.anchor.locator.return_value.click.assert_called_once()

    def test_missing_provider_never_requests_manual_help_or_paid_task(self):
        with patch.object(recaptcha, "settings", replace(recaptcha.settings, captcha_provider="none")), \
                patch.object(recaptcha, "grid_clicks") as grid, \
                patch.object(recaptcha, "capture_image_challenge") as capture:
            self.assertEqual(recaptcha.solve(self.page, self.hooks), "solver_not_configured")
        grid.assert_not_called()
        capture.assert_called_once_with(self.page, self.hooks, set())
        self.hooks.intervene.assert_not_called()

    def test_waits_for_checkbox_document_before_clicking_and_capturing(self):
        checkbox = self.anchor.locator.return_value
        checkbox.count.side_effect = [0, 0, 1]
        with patch.object(recaptcha, "settings", replace(recaptcha.settings, captcha_provider="none")), \
                patch.object(recaptcha, "capture_image_challenge", return_value="capture.png") as capture:
            self.assertEqual(recaptcha.solve(self.page, self.hooks), "solver_not_configured")
        checkbox.click.assert_called_once_with(timeout=5000)
        self.assertGreaterEqual(self.clock, 0.5)
        capture.assert_called_once()

    def test_waits_for_checkbox_visibility(self):
        checkbox = self.anchor.locator.return_value
        checkbox.is_visible.side_effect = [False, False, True]
        with patch.object(recaptcha, "settings", replace(recaptcha.settings, captcha_provider="none")):
            self.assertEqual(recaptcha.solve(self.page, self.hooks), "solver_not_configured")
        checkbox.click.assert_called_once()
        self.assertGreaterEqual(self.clock, 0.5)

    def test_reacquires_checkbox_after_frame_detaches(self):
        checkbox = self.anchor.locator.return_value
        checkbox.count.side_effect = [recaptcha.PlaywrightError("Frame detached"), 1]
        with patch.object(recaptcha, "settings", replace(recaptcha.settings, captcha_provider="none")):
            self.assertEqual(recaptcha.solve(self.page, self.hooks), "solver_not_configured")
        checkbox.click.assert_called_once()
        self.assertGreaterEqual(self.clock, 0.25)

    def test_checkbox_loading_timeout_is_bounded(self):
        self.anchor.locator.return_value.count.return_value = 0
        with patch.object(recaptcha, "capture_image_challenge") as capture:
            self.assertEqual(recaptcha.solve(self.page, self.hooks), "checkbox_missing")
        self.assertGreaterEqual(self.clock, 15)
        self.anchor.locator.return_value.click.assert_not_called()
        capture.assert_not_called()

    def test_retries_a_transient_screenshot_failure_before_returning(self):
        with patch.object(recaptcha, "settings", replace(recaptcha.settings, captcha_provider="none")), \
                patch.object(recaptcha, "capture_image_challenge", side_effect=[None, "capture.png"]) as capture:
            self.assertEqual(recaptcha.solve(self.page, self.hooks), "solver_not_configured")
        self.assertEqual(capture.call_count, 2)

    def test_reports_screenshot_failure_instead_of_solver_configuration(self):
        with patch.object(recaptcha, "settings", replace(recaptcha.settings, captcha_provider="none")), \
                patch.object(recaptcha, "capture_image_challenge", return_value=None):
            self.assertEqual(recaptcha.solve(self.page, self.hooks), "screenshot_failed")
        self.assertGreaterEqual(self.clock, 12)

    def test_static_grid_clicks_selected_positions_and_verifies(self):
        with patch.object(recaptcha, "grid_clicks", return_value=[0, 8]) as grid:
            self.assertEqual(recaptcha.solve(self.page, self.hooks), "solved")
        self.assertEqual(grid.call_count, 1)
        self.tiles[0].click.assert_called_once()
        self.tiles[8].click.assert_called_once()
        self.tiles[1].click.assert_not_called()
        self.verify.click.assert_called_once()

    def test_glm_response_clicks_tiles_6_7_9_with_delays_then_verify(self):
        from core import model_service as captcha_ui
        events = []
        for index, tile in enumerate(self.tiles):
            tile.click.side_effect = lambda index=index, **kwargs: events.append((index + 1, self.clock))
        self.verify.click.side_effect = lambda **kwargs: events.append(("verify", self.clock))
        response = self.page.request.post.return_value
        response.ok = True
        response.json.return_value = {"choices": [{"message": {"content": "<|begin_of_box|>6,7,9<|end_of_box|>"}}]}
        with patch.object(recaptcha, "settings", replace(recaptcha.settings, captcha_provider="glm")), \
                patch.object(recaptcha, "capture_image_challenge", return_value="capture.png"), \
                patch.object(recaptcha.random, "uniform", return_value=1.5) as pause, \
                patch.object(captcha_ui, "preview", return_value={
                    "prompt": "Find cars", "file": "capture_grid.png", "image_url": "data:image/png;base64,grid", "object": "cars"}):
            self.assertEqual(recaptcha.solve(self.page, self.hooks), "solved")
        self.assertEqual(events, [(6, 1.5), (7, 3.0), (9, 4.5), ("verify", 7.0)])
        self.assertEqual(pause.call_count, 4)
        self.assertTrue(all(call.args == (1.0, 2.0) for call in pause.call_args_list))

    def test_glm_invalid_response_does_not_click_or_verify(self):
        with patch.object(recaptcha, "settings", replace(recaptcha.settings, captcha_provider="glm")), \
                patch.object(recaptcha.glm_solver, "grid_clicks", side_effect=recaptcha.SolverError("invalid_glm_response")):
            self.assertEqual(recaptcha.solve(self.page, self.hooks), "invalid_glm_response")
        for tile in self.tiles:
            tile.click.assert_not_called()
        self.verify.click.assert_not_called()

    def test_glm_thinking_then_final_box_clicks_5_6_8_and_verifies(self):
        from core import model_service as captcha_ui
        events = []
        for index, tile in enumerate(self.tiles):
            tile.click.side_effect = lambda index=index, **kwargs: events.append(index + 1)
        self.verify.click.side_effect = lambda **kwargs: events.append("verify")
        response = self.page.request.post.return_value
        response.ok = True
        response.json.return_value = {"choices": [{"message": {"content":
            "<think>Check blocks 1,2,3,4,5,6,7,8,9. Bicycles occur in 5,6,8.</think>\n"
            "<|begin_of_box|>5,6,8<|end_of_box|>"}}]}
        with patch.object(recaptcha, "settings", replace(recaptcha.settings, captcha_provider="glm")), \
                patch.object(recaptcha, "capture_image_challenge", return_value="capture.png"), \
                patch.object(recaptcha.random, "uniform", return_value=1.5), \
                patch.object(captcha_ui, "preview", return_value={
                    "prompt": "Find bicycles", "file": "capture_grid.png", "image_url": "data:image/png;base64,grid", "object": "bicycles"}):
            self.assertEqual(recaptcha.solve(self.page, self.hooks), "solved")
        self.assertEqual(events, [5, 6, 8, "verify"])

    def test_dynamic_grid_waits_for_no_matching_tiles_before_verify(self):
        self.instructions.inner_text.return_value = "Select cars. Click verify once there are none left."

        def classify(*args):
            self.assertFalse(self.verify.click.called)
            return [0] if classify.calls == 0 else []

        classify.calls = 0

        def answer(*args):
            clicks = classify(*args)
            classify.calls += 1
            return clicks

        with patch.object(recaptcha, "grid_clicks", side_effect=answer) as grid:
            self.assertEqual(recaptcha.solve(self.page, self.hooks), "solved")
        self.assertEqual(grid.call_count, 2)
        self.verify.click.assert_called_once()

    def test_round_limit_stops_paid_requests(self):
        self.instructions.inner_text.return_value = "Click verify once there are none left."
        with patch.object(recaptcha, "settings", replace(recaptcha.settings, captcha_max_rounds=2)), \
                patch.object(recaptcha, "grid_clicks", return_value=[0]) as grid:
            self.assertEqual(recaptcha.solve(self.page, self.hooks), "round_limit")
        self.assertEqual(grid.call_count, 2)
        self.verify.click.assert_not_called()


class ChallengeScreenshotTests(unittest.TestCase):
    def setUp(self):
        workspace_data = Path(__file__).resolve().parents[1] / "data"
        self.directory = workspace_data / f"test-captcha-{uuid4().hex}"
        self.directory.mkdir(parents=True)

        def cleanup():
            target = self.directory.resolve()
            if target.parent != workspace_data.resolve() or not target.name.startswith("test-captcha-"):
                raise ValueError("Screenshot test cleanup target is outside the test directory")
            shutil.rmtree(target)

        self.addCleanup(cleanup)
        self.page, self.hooks, self.challenge, self.table = Mock(), Mock(), Mock(), Mock()
        self.hooks.task_id = "task_123"
        self.challenge.locator.return_value.first = self.table
        self.challenge.locator.return_value.inner_text.return_value = "Select all images with cars"
        self.table.count.return_value = 1
        self.table.evaluate.return_value = '["image-1"]'
        self.png = b"\x89PNG\r\n\x1a\nfixture-image"
        self.challenge.frame_element.return_value.screenshot.return_value = self.png
        self.frame_box = {"x": 100, "y": 20, "width": 400, "height": 580}
        self.grid_box = {"x": 107, "y": 147, "width": 386, "height": 386}
        self.challenge.frame_element.return_value.bounding_box.return_value = self.frame_box
        self.table.bounding_box.return_value = self.grid_box
        self.process = Mock(return_value={"grid": "test_grid.png", "instructions": "test_instructions.txt"})
        for patcher in (
            patch.object(recaptcha, "settings", replace(recaptcha.settings, data_dir=self.directory)),
            patch.object(recaptcha, "_frame", return_value=self.challenge),
            patch.object(recaptcha, "_images_ready", return_value=True),
            patch.object(recaptcha, "process_capture", self.process),
            patch.object(recaptcha.obs, "timing"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_saves_only_challenge_iframe_and_logs_unique_task_path(self):
        saved = recaptcha.capture_image_challenge(self.page, self.hooks, set())
        path = Path(saved)
        self.assertEqual(path.parent, self.directory / "captcha" / "youtube")
        self.assertIn("task_123", path.name)
        self.assertEqual(path.suffix, ".png")
        self.assertEqual(path.read_bytes(), self.png)
        self.challenge.frame_element.return_value.screenshot.assert_called_once_with(type="png", timeout=5000)
        self.page.screenshot.assert_not_called()
        self.hooks.log.assert_any_call(f"CAPTCHA: screenshot saved to {path}")
        self.process.assert_called_once_with(path, self.frame_box, self.grid_box)
        self.hooks.log.assert_any_call("CAPTCHA: grid saved to test_grid.png")
        self.hooks.log.assert_any_call("CAPTCHA: OCR text saved to test_instructions.txt")

    def test_same_grid_is_not_saved_again_but_replacement_grid_is(self):
        seen = set()
        first = recaptcha.capture_image_challenge(self.page, self.hooks, seen)
        duplicate = recaptcha.capture_image_challenge(self.page, self.hooks, seen)
        self.table.evaluate.return_value = '["replacement-image"]'
        second = recaptcha.capture_image_challenge(self.page, self.hooks, seen)
        self.assertIsNone(duplicate)
        self.assertNotEqual(first, second)
        self.assertEqual(len(list(self.directory.rglob("*.png"))), 2)

    def test_no_capture_for_checkbox_only_or_unloaded_images(self):
        with patch.object(recaptcha, "_frame", return_value=None):
            self.assertIsNone(recaptcha.capture_image_challenge(self.page, self.hooks, set()))
        with patch.object(recaptcha, "_images_ready", return_value=False):
            self.assertIsNone(recaptcha.capture_image_challenge(self.page, self.hooks, set()))
        self.challenge.frame_element.return_value.screenshot.assert_not_called()
        self.assertFalse(list(self.directory.rglob("*.png")))

    def test_capture_failure_is_logged_and_does_not_mark_grid_as_saved(self):
        self.challenge.frame_element.return_value.screenshot.side_effect = RuntimeError("detached frame")
        seen = set()
        self.assertIsNone(recaptcha.capture_image_challenge(self.page, self.hooks, seen))
        self.assertFalse(seen)
        self.hooks.log.assert_called_once_with("CAPTCHA: could not save challenge screenshot (RuntimeError)")

    def test_processing_failure_keeps_original_capture(self):
        self.process.side_effect = RuntimeError("OCR unavailable")
        seen = set()
        saved = recaptcha.capture_image_challenge(self.page, self.hooks, seen)
        self.assertEqual(Path(saved).read_bytes(), self.png)
        self.assertEqual(len(seen), 1)
        self.hooks.log.assert_any_call("CAPTCHA: screenshot processing failed (OCR unavailable)")

    def test_stop_is_not_swallowed(self):
        from discovery.youtube import StopRun
        self.hooks.check_stop.side_effect = StopRun("Stopped")
        with self.assertRaises(StopRun):
            recaptcha.capture_image_challenge(self.page, self.hooks, set())
        self.challenge.frame_element.return_value.screenshot.assert_not_called()


if __name__ == "__main__":
    unittest.main()

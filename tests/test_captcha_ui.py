import base64
import io
import json
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch
from uuid import uuid4
from urllib.error import URLError

import captcha_ui as ui


class CaptureUiTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).resolve().parents[1] / "data"
        self.directory = self.root / f"test-capture-ui-{uuid4().hex}"
        self.directory.mkdir()
        self.addCleanup(self.cleanup)
        patcher = patch.object(ui, "DIRECTORY", self.directory)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.image = b"cropped-png-fixture"
        (self.directory / "capture_grid.png").write_bytes(self.image)
        (self.directory / "capture_instructions.txt").write_text(
            "Select all images with\nbicycles\nClick verify once there are none left", encoding="utf-8")

    def cleanup(self):
        target = self.directory.resolve()
        if target.parent != self.root.resolve() or not target.name.startswith("test-capture-ui-"):
            raise ValueError("Unexpected test cleanup directory")
        shutil.rmtree(target)

    def test_preview_uses_second_line_and_the_cropped_png(self):
        result = ui.preview("capture_grid.png")
        self.assertEqual(result["object"], "bicycles")
        self.assertEqual(result["prompt"], ui.PROMPT.replace("{object}", "bicycles"))
        self.assertEqual(base64.b64decode(result["image_url"].split(",", 1)[1]), self.image)
        self.assertTrue(result["image_url"].startswith("data:image/png;base64,"))

    def test_saved_prompt_changes_are_loaded_without_restarting(self):
        source = self.directory / "captcha_ui.py"
        source.write_text('PROMPT = "First prompt for {object}"', encoding="utf-8")
        with patch.object(ui, "__file__", str(source)):
            self.assertEqual(ui.preview("capture_grid.png")["prompt"], "First prompt for bicycles")
            source.write_text('PROMPT = "Updated prompt for {object}"', encoding="utf-8")
            self.assertEqual(ui.preview("capture_grid.png")["prompt"], "Updated prompt for bicycles")

    def test_sends_displayed_prompt_image_model_and_bearer_key(self):
        response = io.BytesIO(json.dumps({"choices": [{"message": {"content": "2, 4, 7"}}]}).encode())
        with patch.object(ui, "urlopen", return_value=response) as call:
            result = ui.analyze({"file": "capture_grid.png", "endpoint": "http://localhost:8080/v1/",
                                 "api_key": "test-key"})
        request = call.call_args.args[0]
        self.assertEqual(request.full_url, "http://localhost:8080/v1/chat/completions")
        self.assertEqual(request.get_header("Authorization"), "Bearer test-key")
        payload = json.loads(request.data)
        self.assertEqual(payload["model"], "GLM-4.6V-Flash")
        self.assertEqual(payload["messages"][0]["content"][0]["text"], ui.preview("capture_grid.png")["prompt"])
        self.assertEqual(payload["messages"][0]["content"][1]["image_url"]["url"], ui.preview("capture_grid.png")["image_url"])
        self.assertEqual(result["response"], "2, 4, 7")
        self.assertNotIn("api_key", result)

    def test_empty_response_and_full_endpoint_are_preserved(self):
        response = io.BytesIO(b'{"choices":[{"message":{"content":""}}]}')
        with patch.object(ui, "urlopen", return_value=response) as call:
            result = ui.analyze({"file": "capture_grid.png", "endpoint": "http://localhost:8080/api/chat/completions"})
        self.assertEqual(result["response"], "")
        self.assertEqual(call.call_args.args[0].full_url, "http://localhost:8080/api/chat/completions")

    def test_defaults_to_runpod_endpoint(self):
        response = io.BytesIO(b'{"choices":[{"message":{"content":""}}]}')
        with patch.object(ui, "urlopen", return_value=response) as call:
            ui.analyze({"file": "capture_grid.png"})
        self.assertEqual(call.call_args.args[0].full_url, ui.DEFAULT_ENDPOINT + "/chat/completions")

    def test_connection_error_identifies_proxy_without_exposing_key(self):
        with patch.object(ui, "urlopen", side_effect=URLError("connection refused test-key")), \
                patch.object(ui, "getproxies", return_value={"https": "http://127.0.0.1:9"}):
            with self.assertRaises(RuntimeError) as error:
                ui.analyze({"file": "capture_grid.png", "api_key": "test-key"})
        self.assertIn("127.0.0.1:9", str(error.exception))
        self.assertIn("connection refused", str(error.exception))
        self.assertNotIn("test-key", str(error.exception))

    def test_rejects_missing_object_and_directory_traversal(self):
        for filename in ("../capture_grid.png", "..\\capture_grid.png", "capture.png"):
            with self.assertRaises(ValueError):
                ui.preview(filename)
        (self.directory / "capture_instructions.txt").write_text("Select images\n\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "second line"):
            ui.preview("capture_grid.png")


if __name__ == "__main__":
    unittest.main()

import base64
import io
import json
from pathlib import Path
import shutil
import unittest
from unittest.mock import MagicMock, Mock, patch
import sys
from types import SimpleNamespace
from uuid import uuid4
from urllib.error import URLError

from core import model_service as ui
from core import csv_storage as store, ui_settings
from dataclasses import replace


class CaptureUiTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).resolve().parents[1] / "data"
        self.directory = self.root / f"test-capture-ui-{uuid4().hex}"
        self.directory.mkdir()
        self.addCleanup(self.cleanup)
        from core import observability
        for settings_module in (store, ui_settings, ui, observability):
            isolate = patch.object(settings_module, "settings", replace(
                settings_module.settings, data_dir=self.directory,
                model_base_url="http://localhost:8080/v1", model_name="fixture-model",
                model_api_key="test-key", model_timeout_sec=120))
            isolate.start()
            self.addCleanup(isolate.stop)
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
        self.assertEqual(result["prompt"], ui.prompt_template().replace("{object}", "bicycles"))
        self.assertEqual(base64.b64decode(result["image_url"].split(",", 1)[1]), self.image)
        self.assertTrue(result["image_url"].startswith("data:image/png;base64,"))

    def test_saved_prompt_changes_are_loaded_without_restarting(self):
        source = self.directory / "prompt.txt"
        source.write_text('First prompt for {object}', encoding="utf-8")
        with patch.object(ui, "PROMPT_FILE", source):
            self.assertEqual(ui.preview("capture_grid.png")["prompt"], "First prompt for bicycles")
            source.write_text('Updated prompt for {object}', encoding="utf-8")
            self.assertEqual(ui.preview("capture_grid.png")["prompt"], "Updated prompt for bicycles")

    def test_sends_displayed_prompt_image_model_and_bearer_key(self):
        response = io.BytesIO(json.dumps({"choices": [{"message": {"content": "2, 4, 7"}}]}).encode())
        with patch.object(ui, "urlopen", return_value=response) as call:
            result = ui.analyze({"transport": "python", "file": "capture_grid.png", "endpoint": "http://localhost:8080/v1/",
                                 "api_key": "test-key"})
        request = call.call_args.args[0]
        self.assertEqual(request.full_url, "http://localhost:8080/v1/chat/completions")
        self.assertEqual(request.get_header("Authorization"), "Bearer test-key")
        payload = json.loads(request.data)
        self.assertEqual(payload["model"], "fixture-model")
        self.assertEqual(payload["messages"][0]["content"][1]["text"], ui.preview("capture_grid.png")["prompt"])
        self.assertEqual(payload["messages"][0]["content"][0]["image_url"]["url"], ui.preview("capture_grid.png")["image_url"])
        self.assertEqual(result["response"], "2, 4, 7")
        self.assertNotIn("api_key", result)

    def test_empty_response_and_full_endpoint_are_preserved(self):
        response = io.BytesIO(b'{"choices":[{"message":{"content":""}}]}')
        with patch.object(ui, "urlopen", return_value=response) as call:
            result = ui.analyze({"transport": "python", "file": "capture_grid.png", "endpoint": "http://localhost:8080/api/chat/completions"})
        self.assertEqual(result["response"], "")
        self.assertEqual(call.call_args.args[0].full_url, "http://localhost:8080/api/chat/completions")

    def test_defaults_to_configured_endpoint(self):
        response = io.BytesIO(b'{"choices":[{"message":{"content":""}}]}')
        with patch.object(ui, "urlopen", return_value=response) as call:
            ui.analyze({"transport": "python", "file": "capture_grid.png"})
        self.assertEqual(call.call_args.args[0].full_url,
                         "http://localhost:8080/v1/chat/completions")

    def test_text_request_uses_saved_key_without_requiring_a_capture(self):
        response = io.BytesIO(b'{"choices":[{"message":{"content":"Hello!"}}]}')
        with patch.object(ui, "urlopen", return_value=response) as call, \
                patch.object(ui, "preview") as preview:
            result = ui.analyze({"transport": "python", "mode": "text", "prompt": "Hello! Reply briefly."})
        preview.assert_not_called()
        request = call.call_args.args[0]
        self.assertEqual(request.get_header("Authorization"), "Bearer test-key")
        self.assertEqual(json.loads(request.data)["messages"],
                         [{"role": "user", "content": "Hello! Reply briefly."}])
        self.assertEqual(result["response"], "Hello!")
        self.assertEqual(result["file"], "")
        self.assertNotIn("test-key", json.dumps(result))

    def test_empty_text_is_rejected_before_network_request(self):
        with patch.object(ui, "urlopen") as call:
            with self.assertRaisesRegex(ValueError, "Enter a text prompt"):
                ui.analyze({"transport": "python", "mode": "text", "prompt": " "})
        call.assert_not_called()

    def test_sdk_default_sends_image_then_prompt_with_token_limit(self):
        client = MagicMock()
        reply = MagicMock()
        reply.__iter__.return_value = iter([
            SimpleNamespace(choices=[SimpleNamespace(index=0, delta=SimpleNamespace(content="2, "), finish_reason=None)]),
            SimpleNamespace(choices=[SimpleNamespace(index=0, delta=SimpleNamespace(content="4"), finish_reason="stop")]),
        ])
        client.chat.completions.create.return_value = reply
        context = MagicMock()
        context.__enter__.return_value = client
        with patch.object(ui, "_openai_client", return_value=context) as factory, \
                patch.object(ui, "urlopen") as legacy_http:
            result = ui.analyze({"file": "capture_grid.png"}, request_client=Mock())
        legacy_http.assert_not_called()
        self.assertEqual(result["response"], "2, 4")
        self.assertEqual(factory.call_args.args[3], 120)
        kwargs = client.chat.completions.create.call_args.kwargs
        self.assertEqual(kwargs["model"], "fixture-model")
        self.assertEqual(kwargs["max_tokens"], 1024)
        self.assertTrue(kwargs["stream"])
        content = kwargs["messages"][0]["content"]
        self.assertEqual(content[0], {"type": "image_url", "image_url": {
            "url": ui.preview("capture_grid.png")["image_url"]}})
        self.assertEqual(content[1], {"type": "text", "text": result["prompt"]})
        context.__exit__.assert_called_once()
        reply.close.assert_called_once()

    def test_interrupted_stream_is_recorded_as_failed_with_partial_output(self):
        reply, client, context = MagicMock(), MagicMock(), MagicMock()
        def chunks():
            yield SimpleNamespace(choices=[SimpleNamespace(index=0, delta=SimpleNamespace(content="Partial"), finish_reason=None)])
            raise ConnectionResetError(10054, "Connection reset test-key")
        reply.__iter__.side_effect = chunks
        client.chat.completions.create.return_value = reply
        context.__enter__.return_value = client
        with patch.object(ui, "_openai_client", return_value=context), \
                patch.object(ui, "record", return_value="failed_request") as record:
            with self.assertRaises(RuntimeError) as error:
                ui.analyze({"mode": "text", "prompt": "Hello", "stream": True})
        self.assertIn("reading response stream", str(error.exception))
        self.assertNotIn("test-key", str(error.exception))
        self.assertEqual(record.call_args.args[1], "Partial")
        self.assertEqual(record.call_args.kwargs["status"], "failed")
        client.chat.completions.create.assert_called_once()
        reply.close.assert_called_once()

    def test_stream_without_finish_marker_is_not_accepted(self):
        reply, client, context = MagicMock(), MagicMock(), MagicMock()
        reply.__iter__.return_value = iter([
            SimpleNamespace(choices=[SimpleNamespace(index=0, delta=SimpleNamespace(content="Partial"), finish_reason=None)])])
        client.chat.completions.create.return_value = reply
        context.__enter__.return_value = client
        with patch.object(ui, "_openai_client", return_value=context):
            with self.assertRaisesRegex(RuntimeError, "without a completion finish marker"):
                ui.analyze({"mode": "text", "prompt": "Hello", "stream": True})
        reply.close.assert_called_once()

    def test_non_streaming_option_is_preserved(self):
        client, context = MagicMock(), MagicMock()
        client.chat.completions.create.return_value.model_dump.return_value = {
            "choices": [{"message": {"content": "Hello"}}]}
        context.__enter__.return_value = client
        with patch.object(ui, "_openai_client", return_value=context):
            result = ui.analyze({"mode": "text", "prompt": "Hello", "stream": False})
        self.assertFalse(client.chat.completions.create.call_args.kwargs["stream"])
        self.assertEqual(result["response"], "Hello")

    def test_proxy_diagnostics_never_include_proxy_credentials(self):
        with patch.dict(ui.os.environ, {"HTTPS_PROXY": "http://user:private-password@proxy.example:8080"}, clear=True):
            data = ui.connection_diagnostics()
        self.assertEqual(data["proxies"], [{"name": "HTTPS_PROXY", "server": "http://proxy.example:8080"}])
        self.assertNotIn("private-password", json.dumps(data))

    def test_sdk_accepts_full_url_and_disables_automatic_retries(self):
        constructor = Mock()
        with patch.dict(sys.modules, {"openai": SimpleNamespace(OpenAI=constructor)}):
            ui._openai_client("https://example.ngrok-free.dev/v1/chat/completions", "test-key",
                              {"Authorization": "Bearer test-key", "ngrok-skip-browser-warning": "true"}, 600)
        constructor.assert_called_once_with(
            base_url="https://example.ngrok-free.dev/v1", api_key="test-key", timeout=600,
            max_retries=0, default_headers={"ngrok-skip-browser-warning": "true"})

    def test_playwright_transport_sends_image_and_saved_authentication(self):
        response = {"choices": [{"message": {"content": "2, 4"}}]}
        with patch.object(ui, "_playwright_json", return_value=response) as call, \
                patch.object(ui, "urlopen") as python_http:
            result = ui.analyze({"file": "capture_grid.png", "transport": "playwright"})
        python_http.assert_not_called()
        endpoint, payload, headers, timeout = call.call_args.args
        self.assertEqual(endpoint, "http://localhost:8080/v1/chat/completions")
        self.assertEqual(headers["Authorization"], "Bearer test-key")
        self.assertEqual(timeout, 120)
        content = payload["messages"][0]["content"]
        self.assertEqual(content[0]["image_url"]["url"], ui.preview("capture_grid.png")["image_url"])
        self.assertEqual(result["response"], "2, 4")

    def test_connection_reset_explains_transport_and_redacts_key(self):
        with patch.object(ui, "_playwright_json", side_effect=RuntimeError("ECONNRESET test-key")):
            with self.assertRaises(RuntimeError) as error:
                ui.analyze({"mode": "text", "prompt": "Hello", "transport": "playwright"})
        self.assertIn("Connection reset after", str(error.exception))
        self.assertIn("using playwright", str(error.exception))
        self.assertNotIn("test-key", str(error.exception))

    def test_connection_error_identifies_proxy_without_exposing_key(self):
        with patch.object(ui, "urlopen", side_effect=URLError("connection refused test-key")):
            with self.assertRaises(RuntimeError) as error:
                ui.analyze({"transport": "python", "file": "capture_grid.png", "api_key": "test-key"})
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

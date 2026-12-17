import io
import json
import time
import unittest
from unittest.mock import Mock, patch
from urllib.error import URLError

from core import captcha_solver as solver
from discovery.youtube import StopRun


class SolverTests(unittest.TestCase):
    def solve(self, responses, **kwargs):
        self.wait = Mock()
        self.note = Mock()
        with patch.object(solver, "_post", side_effect=responses) as post:
            result = solver.grid_clicks(b"test-image", "Select cars", 3, 3, "test-key",
                                        time.monotonic() + 60, self.wait, self.note, **kwargs)
        return result, post

    def test_polling_converts_provider_indexes_and_tracks_cost(self):
        result, post = self.solve([
            {"taskId": 123}, {"status": "processing"},
            {"status": "ready", "solution": {"click": [1, 9, 1]}, "cost": "0.0012"},
        ])
        self.assertEqual(result, [0, 8])
        self.assertEqual([c.args[0] for c in post.call_args_list],
                         ["createTask", "getTaskResult", "getTaskResult"])
        task = post.call_args_list[0].args[1]["task"]
        self.assertEqual(task["type"], "GridTask")
        self.assertNotIn("cookies", task)
        self.assertNotIn("imgType", task)  # screenshots use generic GridTask
        self.assertEqual(self.wait.call_count, 2)
        self.note.assert_any_call("grid_task_ready", "0.0012")

    def test_no_matching_images(self):
        result, _ = self.solve([{"taskId": 123},
                               {"status": "ready", "solution": {"click": "No_matching_images"}}])
        self.assertEqual(result, [])

    def test_invalid_tile_numbers_are_never_clicked(self):
        for clicks in ([0], [10], [True], ["1"], None):
            with self.subTest(clicks=clicks), self.assertRaisesRegex(solver.SolverError, "invalid_clicks"):
                self.solve([{"taskId": 123}, {"status": "ready", "solution": {"click": clicks}}])

    def test_creation_failure_is_not_retried(self):
        with patch.object(solver, "_post", side_effect=solver.SolverError("network_or_response_error")) as post:
            with self.assertRaises(solver.SolverError):
                solver.grid_clicks(b"image", "cars", 3, 3, "key", time.monotonic() + 60, Mock(), Mock())
        self.assertEqual(post.call_count, 1)

    def test_stop_propagates_during_polling(self):
        with patch.object(solver, "_post", return_value={"taskId": 123}) as post:
            with self.assertRaises(StopRun):
                solver.grid_clicks(b"image", "cars", 3, 3, "key", time.monotonic() + 60,
                                   Mock(side_effect=StopRun("stopped")), Mock())
        self.assertEqual(post.call_count, 1)

    def test_missing_key_and_oversized_image_do_not_create_paid_task(self):
        for key, image in (("", b"image"), ("key", b"x" * 600_001)):
            with patch.object(solver, "_post") as post, self.assertRaises(solver.SolverError):
                solver.grid_clicks(image, "cars", 3, 3, key, time.monotonic() + 60, Mock(), Mock())
            post.assert_not_called()

    def test_expired_deadline_does_not_make_http_request(self):
        with patch.object(solver, "urlopen") as request, self.assertRaisesRegex(solver.SolverError, "timeout"):
            solver._post("createTask", {}, time.monotonic() - 1)
        request.assert_not_called()

    def test_provider_error_does_not_echo_key_or_description(self):
        response = io.BytesIO(json.dumps({"errorId": 1, "errorCode": "ERROR_KEY_DOES_NOT_EXIST",
                                         "errorDescription": "secret-key-value"}).encode())
        with patch.object(solver, "urlopen", return_value=response):
            with self.assertRaises(solver.SolverError) as error:
                solver._post("createTask", {"clientKey": "secret-key-value"}, time.monotonic() + 60)
        self.assertEqual(str(error.exception), "error_key_does_not_exist")
        self.assertNotIn("secret", str(error.exception))

    def test_network_error_is_sanitized(self):
        with patch.object(solver, "urlopen", side_effect=URLError("secret-key-value")):
            with self.assertRaisesRegex(solver.SolverError, "^network_or_response_error$"):
                solver._post("createTask", {}, time.monotonic() + 60)


if __name__ == "__main__":
    unittest.main()

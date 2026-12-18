import unittest
from unittest.mock import Mock, patch

from core import model_service as captcha_ui
from core import glm_solver
from core.captcha_solver import SolverError


class GlmSolverTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(captcha_ui, "record", return_value="model_test")
        patcher.start()
        self.addCleanup(patcher.stop)
        from core import observability
        timer = patch.object(observability, "timing")
        timer.start()
        self.addCleanup(timer.stop)

    def test_boxed_numbers_are_sorted_deduplicated_and_converted_to_tile_indexes(self):
        self.assertEqual(glm_solver.parse_tile_numbers("<|begin_of_box|>6,7,9<|end_of_box|>", 9), [5, 6, 8])
        self.assertEqual(glm_solver.parse_tile_numbers("9, 6, 6, 7", 9), [5, 6, 8])
        self.assertEqual(glm_solver.parse_tile_numbers("1,16", 16), [0, 15])

    def test_empty_or_zero_means_no_selected_tiles(self):
        for value in ("", "0", "<|begin_of_box|>0<|end_of_box|>"):
            self.assertEqual(glm_solver.parse_tile_numbers(value, 9), [])

    def test_thinking_section_is_ignored_and_final_box_is_used(self):
        response = """<think>Number the grid 1,2,3,4,5,6,7,8,9.
Block 1: traffic light. Block 5: bicycles. Block 6: bicycle.
Block 8: bicycle. The answer is 5,6,8.</think>
<|begin_of_box|>5,6,8<|end_of_box|>"""
        self.assertEqual(glm_solver.parse_tile_numbers(response, 9), [4, 5, 7])

    def test_thinking_with_plain_answer_and_multiple_boxes(self):
        self.assertEqual(glm_solver.parse_tile_numbers("<think>Consider 1,2,3.</think>\n5,6,8", 9), [4, 5, 7])
        response = "Earlier <|begin_of_box|>1,2<|end_of_box|>\nFinal <|begin_of_box|>5,6,8<|end_of_box|>"
        self.assertEqual(glm_solver.parse_tile_numbers(response, 9), [4, 5, 7])

    def test_incomplete_thinking_and_invalid_final_numbers_are_rejected(self):
        for response in ("<think>5,6,8</think>", "<think>still thinking <|begin_of_box|>5,6,8<|end_of_box|>",
                         "<think>5,6,8</think><|begin_of_box|>10<|end_of_box|>"):
            with self.subTest(response=response), self.assertRaises(SolverError):
                glm_solver.parse_tile_numbers(response, 9)

    def test_malformed_or_out_of_range_answers_are_rejected(self):
        for value in ("0,6", "10", "-1", "Click 6,7,9", "6.7", "<|begin_of_box|>6", None):
            with self.subTest(value=value), self.assertRaises(SolverError):
                glm_solver.parse_tile_numbers(value, 9)

    def test_request_uses_same_cropped_image_and_live_prompt_as_ui(self):
        page, hooks = Mock(), Mock()
        response = {"choices": [{"message": {"content": "<|begin_of_box|>6,7,9<|end_of_box|>"}}]}
        preview = {"model": "GLM-4.6V-Flash", "object": "cars", "prompt": "Saved prompt for cars",
                   "file": "capture_grid.png", "image_url": "data:image/png;base64,aW1hZ2U="}
        with patch.object(captcha_ui, "preview", return_value=preview) as prepare, \
                patch.object(captcha_ui, "_openai_completion", return_value=response) as sdk, \
                patch.object(glm_solver.time, "monotonic", return_value=10):
            clicks = glm_solver.grid_clicks(page, "capture.png", 3, 3, 100, hooks)
        self.assertEqual(clicks, [5, 6, 8])
        prepare.assert_called_once_with("capture_grid.png")
        call = sdk.call_args
        self.assertEqual(call.args[0], captcha_ui.DEFAULT_ENDPOINT + "/chat/completions")
        content = call.args[1]["messages"][0]["content"]
        self.assertEqual(content[0]["image_url"]["url"], preview["image_url"])
        self.assertEqual(content[1]["text"], preview["prompt"])
        self.assertEqual(call.args[1]["max_tokens"], 1024)
        page.request.post.assert_not_called()

    def test_http_failure_never_produces_clicks(self):
        page, hooks = Mock(), Mock()
        with patch.object(captcha_ui, "preview", return_value={"prompt": "Prompt", "file": "capture_grid.png", "image_url": "image", "object": "cars"}), \
                patch.object(captcha_ui, "_openai_completion", side_effect=RuntimeError("HTTP 503")), \
                patch.object(glm_solver.time, "monotonic", return_value=10):
            with self.assertRaisesRegex(SolverError, "glm_request_failed"):
                glm_solver.grid_clicks(page, "capture.png", 3, 3, 100, hooks)
        page.request.post.assert_not_called()


if __name__ == "__main__":
    unittest.main()

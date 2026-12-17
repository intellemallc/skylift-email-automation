from dataclasses import replace
import unittest
from unittest.mock import Mock, patch

from discovery import youtube as yt


class AutomaticRevealTests(unittest.TestCase):
    def setUp(self):
        self.settings_patch = patch.object(yt, "settings", replace(
            yt.settings, yt_reveal_email="auto", yt_step_delay_min=0, yt_step_delay_max=0))
        self.settings_patch.start()
        self.addCleanup(self.settings_patch.stop)
        self.page = Mock()
        self.about = Mock()
        self.about.inner_text.return_value = "Business inquiries"
        self.page.locator.return_value.first = self.about
        self.hooks = Mock()
        self.hooks.intervene.side_effect = AssertionError("auto mode must not request manual help")

    def test_verified_checkbox_automatically_submits_and_extracts_email(self):
        revealed = Mock(side_effect=["", "", "contact@example.test"])
        with patch.object(yt.recaptcha, "widget_present", return_value=True), \
                patch.object(yt.recaptcha, "solve", return_value="solved"):
            self.assertEqual(yt._automatic_reveal(self.page, self.hooks, revealed),
                             ("revealed", "contact@example.test"))
        self.about.get_by_role.return_value.first.click.assert_called_once()
        self.hooks.intervene.assert_not_called()

    def test_solver_missing_records_failure_without_manual_pause(self):
        with patch.object(yt.recaptcha, "widget_present", return_value=True), \
                patch.object(yt.recaptcha, "solve", return_value="solver_not_configured"):
            self.assertEqual(yt._automatic_reveal(self.page, self.hooks, lambda: ""),
                             ("hidden_captcha_solver_not_configured", ""))
        self.hooks.intervene.assert_not_called()
        self.about.get_by_role.assert_not_called()

    def test_limit_detected_before_solver_or_pause(self):
        self.about.inner_text.return_value = "Too many requests. Try again later."
        with patch.object(yt.recaptcha, "solve") as solve:
            self.assertEqual(yt._automatic_reveal(self.page, self.hooks, lambda: ""),
                             ("hidden_youtube_limit", ""))
        solve.assert_not_called()
        self.hooks.intervene.assert_not_called()

    def test_already_revealed_does_not_submit(self):
        self.assertEqual(yt._automatic_reveal(self.page, self.hooks, lambda: "contact@example.test"),
                         ("revealed", "contact@example.test"))
        self.about.get_by_role.assert_not_called()

    def test_stop_is_not_swallowed(self):
        self.hooks.check_stop.side_effect = yt.StopRun("Stopped")
        with self.assertRaises(yt.StopRun):
            yt._automatic_reveal(self.page, self.hooks, lambda: "")

    def test_sign_in_does_not_pause_automatic_run(self):
        container = self.about.locator.return_value
        container.count.return_value = 1
        container.inner_text.return_value = "Sign in to see email address"
        # The separate, already-revealed email locator must be empty.
        self.about.locator.side_effect = lambda selector: container if selector == "#view-email-button-container" else Mock(count=lambda: 0)
        self.assertEqual(yt._business_email(self.page, self.hooks, set()),
                         ("hidden_sign_in_required", ""))
        self.hooks.intervene.assert_not_called()

    def test_whole_page_block_does_not_pause_automatic_run(self):
        with patch.object(yt, "detect_block", return_value=("captcha", "traffic block")):
            with self.assertRaises(yt.SkipTask):
                yt._wait_out_blocks(self.page, self.hooks, "https://www.youtube.com/@test/about")
        self.hooks.intervene.assert_not_called()

    def test_manual_and_assisted_reveal_poll_for_challenge_screenshots(self):
        for mode in ("assist", "manual"):
            with self.subTest(mode=mode):
                page, hooks, about, container, absent = Mock(), Mock(), Mock(), Mock(), Mock()
                page.locator.return_value.first = about
                absent.count.return_value = 0
                container.count.return_value = 1
                container.inner_text.return_value = "View email address"
                about.inner_text.return_value = "Business inquiries"
                about.locator.side_effect = lambda s: container if s == "#view-email-button-container" else absent
                hooks.reveal_allowed.return_value = (True, "")
                hooks.intervene.side_effect = lambda kind, message, resolved: "resolved" if resolved() else "skip"
                with patch.object(yt, "settings", replace(yt.settings, yt_reveal_email=mode)), \
                        patch.object(yt, "_about_emails", side_effect=[set()] + [{"contact@creator.test"}] * 3), \
                        patch.object(yt.recaptcha, "capture_image_challenge") as capture:
                    self.assertEqual(yt._business_email(page, hooks, set()), ("revealed", "contact@creator.test"))
                self.assertGreaterEqual(capture.call_count, 2)
                self.assertTrue(all(c.args[0] is page and c.args[1] is hooks for c in capture.call_args_list))


class YouTubePacingTests(unittest.TestCase):
    def test_random_delay_uses_range_and_short_interruptible_waits(self):
        page, hooks = Mock(), Mock()
        with patch.object(yt, "settings", replace(yt.settings, yt_step_delay_min=0.5, yt_step_delay_max=0.25)), \
                patch.object(yt.random, "uniform", return_value=0.5) as uniform, \
                patch.object(yt.time, "monotonic", side_effect=[0, 0, 0.25, 0.5]):
            yt._pace(page, hooks, "opening the channel")
        uniform.assert_called_once_with(0.25, 0.5)
        self.assertEqual([c.args[0] for c in page.wait_for_timeout.call_args_list], [250, 250])
        hooks.log.assert_called_once_with("YouTube: waiting 0.5s before opening the channel")

    def test_stop_during_delay_prevents_further_waits(self):
        page, hooks = Mock(), Mock()
        hooks.check_stop.side_effect = [None, None, yt.StopRun("Stopped")]
        with patch.object(yt, "settings", replace(yt.settings, yt_step_delay_min=3, yt_step_delay_max=5)), \
                patch.object(yt.time, "monotonic", return_value=0):
            with self.assertRaises(yt.StopRun):
                yt._pace(page, hooks, "opening the channel")
        page.wait_for_timeout.assert_called_once_with(250)

    def test_disabled_delay_does_not_wait(self):
        page, hooks = Mock(), Mock()
        with patch.object(yt, "settings", replace(yt.settings, yt_step_delay_min=-1, yt_step_delay_max=0)):
            yt._pace(page, hooks, "reading the About panel")
        page.wait_for_timeout.assert_not_called()
        hooks.check_stop.assert_called_once()

    def test_stop_during_about_fallback_is_not_swallowed(self):
        page, hooks = Mock(), Mock()
        page.wait_for_selector.side_effect = RuntimeError("About panel is closed")
        with patch.object(yt, "_pace", side_effect=[None, yt.StopRun("Stopped")]):
            with self.assertRaises(yt.StopRun):
                yt._open_about_panel(page, hooks)
        page.locator.return_value.first.click.assert_not_called()


if __name__ == "__main__":
    unittest.main()

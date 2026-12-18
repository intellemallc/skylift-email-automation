from dataclasses import replace
import os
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

    def test_current_dialog_button_works_without_legacy_container_id(self):
        absent, matches, button = Mock(), Mock(), Mock()
        absent.count.return_value = 0
        self.about.locator.return_value = absent
        matches.count.return_value = 1
        matches.first = button
        button.count.return_value = 1
        self.about.get_by_role.return_value = matches
        self.about.inner_text.return_value = "Sign in to our shop. More info. View email address"
        self.hooks.reveal_allowed.return_value = (True, "")
        with patch.object(yt, "_automatic_reveal", return_value=("revealed", "business@example.test")):
            result = yt._business_email(self.page, self.hooks, set())
        self.assertEqual(result, ("revealed", "business@example.test"))
        button.click.assert_called_once()
        self.hooks.note_reveal.assert_called_once()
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
    def setUp(self):
        from core import observability
        patcher = patch.object(observability, "timing")
        patcher.start()
        self.addCleanup(patcher.stop)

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
        page.locator.return_value.first.is_visible.return_value = False
        controls = Mock()
        controls.count.return_value = 1
        controls.nth.return_value.is_visible.return_value = True
        with patch.object(yt, "_wait_for_about", return_value=False), \
                patch.object(yt, "_about_controls", return_value=(("description", controls),)), \
                patch.object(yt, "_pace", side_effect=[None, yt.StopRun("Stopped")]):
            with self.assertRaises(yt.StopRun):
                yt._open_about_panel(page, hooks)
        controls.nth.return_value.click.assert_not_called()


class YouTubeAboutPanelTests(unittest.TestCase):
    def setUp(self):
        self.page, self.hooks = Mock(), Mock()
        self.page.locator.return_value.first.is_visible.return_value = False
        self.hidden, self.visible = Mock(), Mock()
        self.hidden.is_visible.return_value = False
        self.visible.is_visible.return_value = True
        self.matches = Mock()
        self.matches.count.return_value = 2
        self.matches.nth.side_effect = [self.hidden, self.visible]
        self._original_wait = yt._wait_for_about
        for name in ("_pace", "_wait_for_about", "_about_controls", "_record_about_failure"):
            patcher = patch.object(yt, name)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)
        self._about_controls.return_value = (("channel description", self.matches),)

    def test_uses_visible_match_after_hidden_first_match(self):
        self._wait_for_about.side_effect = [False, True]
        self.assertTrue(yt._open_about_panel(self.page, self.hooks))
        self.hidden.click.assert_not_called()
        self.visible.click.assert_called_once_with(timeout=2000)
        self._record_about_failure.assert_not_called()

    def test_waits_for_header_controls_that_arrive_late(self):
        self._wait_for_about.side_effect = [False, True]
        self._about_controls.side_effect = [(), (("channel description", self.matches),)]
        self.assertTrue(yt._open_about_panel(self.page, self.hooks))
        self.page.wait_for_timeout.assert_called_once_with(250)
        self.visible.click.assert_called_once()

    def test_failed_click_tries_another_control(self):
        blocked = Mock()
        blocked.is_visible.return_value = True
        blocked.click.side_effect = yt.PlaywrightError("Element is covered")
        self.matches.nth.side_effect = [blocked, self.visible]
        self._wait_for_about.side_effect = [False, True]
        self.assertTrue(yt._open_about_panel(self.page, self.hooks))
        self.visible.click.assert_called_once()

    def test_already_open_panel_needs_no_click(self):
        self._wait_for_about.return_value = True
        self.assertTrue(yt._open_about_panel(self.page, self.hooks))
        self._about_controls.assert_not_called()

    def test_missing_controls_times_out_and_records_failure(self):
        self._wait_for_about.return_value = False
        self._about_controls.return_value = ()
        with patch.object(yt.time, "monotonic", side_effect=[0, 0, 21]):
            self.assertFalse(yt._open_about_panel(self.page, self.hooks))
        self._record_about_failure.assert_called_once_with(self.page, self.hooks, 0, {})

    def test_stop_interrupts_panel_wait(self):
        self.page.wait_for_selector.side_effect = yt.PlaywrightTimeoutError("Panel is not loaded")
        self.hooks.check_stop.side_effect = [None, yt.StopRun("Stopped")]
        with self.assertRaises(yt.StopRun):
            self._original_wait(self.page, self.hooks, 4000)
        self.page.wait_for_selector.assert_called_once()


@unittest.skipUnless(os.environ.get("RUN_BROWSER_TESTS") == "1", "Set RUN_BROWSER_TESTS=1 for local browser fixtures")
class AboutDialogBrowserFixtures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        from core.browser_manager import executable_path
        browser_path = executable_path()
        cls.playwright = sync_playwright().start()
        cls.addClassCleanup(cls.playwright.stop)
        cls.browser = cls.playwright.chromium.launch(executable_path=browser_path, headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page = self.browser.new_page()
        self.addCleanup(self.page.close)
        self.hooks = Mock()
        self.hooks.reveal_allowed.return_value = (True, "")
        patcher = patch.object(yt, "settings", replace(
            yt.settings, yt_reveal_email="auto", yt_step_delay_min=0, yt_step_delay_max=0))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_open_dialog_with_view_email_is_used_without_header_clicks(self):
        self.page.set_content("""
            <ytd-about-channel-renderer style="display:none"></ytd-about-channel-renderer>
            <yt-description-preview-view-model><button id="header" onclick="this.dataset.clicked='yes'">more</button></yt-description-preview-view-model>
            <div role="dialog" style="display:block;padding:20px">
              <h2>Mark Rober</h2><p>Channel description</p><h3>More info</h3>
              <button id="contact" onclick="this.dataset.clicked='yes'">View email address</button>
              <p>Joined Oct 20, 2011</p>
            </div>""")
        self.assertTrue(yt._open_about_panel(self.page, self.hooks))
        self.assertIsNone(self.page.locator("#header").get_attribute("data-clicked"))
        with patch.object(yt, "_automatic_reveal", return_value=("revealed", "business@example.test")):
            self.assertEqual(yt._business_email(self.page, self.hooks, set()),
                             ("revealed", "business@example.test"))
        self.assertEqual(self.page.locator("#contact").get_attribute("data-clicked"), "yes")

    def test_visible_contact_in_display_contents_renderer_is_recognized(self):
        self.page.set_content("""<div role="dialog" style="padding:20px">
          <ytd-about-channel-renderer style="display:contents">
            <button>View email address</button><p>More info</p><p>Joined 2011</p>
          </ytd-about-channel-renderer></div>""")
        self.assertTrue(yt._open_about_panel(self.page, self.hooks))
        self.assertTrue(yt._about(self.page).get_by_role("button", name="View email address").is_visible())

    def test_new_view_model_without_business_email_is_still_an_about_panel(self):
        self.page.set_content("""<yt-about-channel-view-model style="display:block">
          <p>A channel without business contacts</p><p>Joined 2020</p>
          </yt-about-channel-view-model>""")
        self.assertTrue(yt._open_about_panel(self.page, self.hooks))
        self.assertEqual(yt._business_email(self.page, self.hooks, set()), ("not_listed", ""))


if __name__ == "__main__":
    unittest.main()

"""Worker lifecycle regression tests. Browser and storage calls are mocked."""
import json
import unittest
from dataclasses import replace
from queue import Queue
from threading import Lock
from unittest.mock import Mock, patch

from playwright.sync_api import Error as PlaywrightError

from core import runner as worker


class RunnerBrowserLifecycleTests(unittest.TestCase):
    def setUp(self):
        # Do not start Runner's worker thread or any browser in these fixtures.
        self.runner = worker.Runner.__new__(worker.Runner)
        self.page = Mock()
        self.page.is_closed.return_value = False
        self.page.url = "https://www.youtube.com/@creator"
        self.context = Mock()
        self.context.pages = [self.page]
        self.runner._page = self.page
        self.runner._context = self.context
        self.runner._commands = Queue()
        self.runner._lock = Lock()
        self.runner._pw = None
        self.runner._run_active = False
        self.runner._stop_requested = False
        self.runner._run_halted = False
        self.runner._source_status = {}
        self.runner.state = worker.IDLE
        self.runner.current = None
        self.runner.intervention = None
        self.runner.last_error = ""
        self.runner.log = Mock()
        self.runner._has_confirmed = Mock(return_value=False)
        self.runner._save_results = Mock(return_value=0)
        self.creator = {"creator_id": "cr_test", "name": "Test Creator",
                        "youtube_url": "https://www.youtube.com/@creator"}
        self.task = {"task_id": "t_test", "creator_id": "cr_test", "attempts": "0"}
        patchers = {
            "update": patch.object(worker.tm, "update_task"),
            "get_task": patch.object(worker.tm, "get_task", return_value=self.task),
            "get_creator": patch.object(worker.tm, "get_creator", return_value=self.creator),
            "methods": patch.object(worker.ui_settings, "enabled_methods", return_value=["youtube", "direct_search", "linkedin"]),
            "evidence": patch.object(worker.common, "load_evidence", return_value=None),
            "save_evidence": patch.object(worker.yt, "save_evidence"),
            "usage": patch.object(worker.usage, "record"),
            "bind": patch.object(worker.obs, "bind"),
            "timing": patch.object(worker.obs, "timing"),
        }
        for name, patcher in patchers.items():
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)

    def test_closed_tab_is_replaced_before_work_starts(self):
        self.page.is_closed.return_value = True
        fresh = Mock()
        fresh.is_closed.return_value = False
        self.context.new_page.return_value = fresh
        self.assertIs(self.runner._ensure_browser(), fresh)
        self.context.new_page.assert_called_once()
        fresh.wait_for_timeout.assert_called_once_with(1)

    def test_cached_open_page_is_probed_before_reuse(self):
        self.page.wait_for_timeout.side_effect = PlaywrightError(
            "Target page, context or browser has been closed")
        with self.assertRaises(worker.BrowserUnavailable):
            self.runner._assert_browser(self.page, probe=True)

    def test_stale_context_is_relaunched_before_new_task(self):
        self.page.wait_for_timeout.side_effect = PlaywrightError(
            "Target page, context or browser has been closed")
        old_pw = Mock()
        self.runner._pw = old_pw
        fresh_page, fresh_context, fresh_pw = Mock(), Mock(), Mock()
        fresh_page.is_closed.return_value = False
        fresh_page.url = "about:blank"
        fresh_context.pages = [fresh_page]
        with patch("playwright.sync_api.sync_playwright") as start, \
                patch.object(worker.bm, "launch_automation", return_value=fresh_context):
            start.return_value.start.return_value = fresh_pw
            result = self.runner._ensure_browser()
        self.assertIs(result, fresh_page)
        self.assertIs(self.runner._context, fresh_context)
        self.context.close.assert_called_once()
        old_pw.stop.assert_called_once()

    def test_setup_browser_activates_the_selected_profile_before_launch(self):
        self.runner._context = None
        calls = Mock()
        with patch.object(worker, "settings", replace(worker.settings, profile_id="existing-team")), \
                patch.object(worker.profiles, "require_known", return_value="new-team"), \
                patch.object(worker.profiles, "activate", calls.activate), \
                patch.object(worker.profiles, "load_session", return_value=None), \
                patch.object(worker.bm, "setup_browser_running", return_value=False), \
                patch.object(worker.bm, "profile_locked", return_value=False), \
                patch.object(worker.bm, "open_setup_browser", calls.open_browser):
            self.assertEqual(self.runner.open_setup_browser("new-team"), "new-team")
        self.assertEqual([call[0] for call in calls.mock_calls], ["activate", "open_browser"])
        calls.activate.assert_called_once_with("new-team")
        self.assertIsNone(self.runner.session_check)

    def test_late_close_event_does_not_clear_replacement_context(self):
        self.runner._on_browser_closed(Mock())
        self.assertIs(self.runner._context, self.context)
        self.assertIs(self.runner._page, self.page)
        self.runner._on_browser_closed(self.context)
        self.assertIsNone(self.runner._context)
        self.assertIsNone(self.runner._page)

    def test_target_closed_stops_before_other_discovery_methods(self):
        with patch.object(worker.yt, "discover", side_effect=PlaywrightError(
                "Target page, context or browser has been closed")), \
                patch.object(worker.direct_search, "discover") as direct, \
                patch.object(worker.linkedin, "discover") as linkedin:
            with self.assertRaises(worker.BrowserUnavailable):
                self.runner._run_methods(self.page, "t_test", self.creator)
        direct.assert_not_called()
        linkedin.assert_not_called()

    def test_about_panel_failure_does_not_fall_through_to_search(self):
        with patch.object(worker.yt, "discover", side_effect=worker.yt.AboutPanelError("Dialog not detected")), \
                patch.object(worker.direct_search, "discover") as direct, \
                patch.object(worker.linkedin, "discover") as linkedin:
            self.assertTrue(self.runner._process(self.page, "t_test"))
        self.assertEqual(self.update.call_args.kwargs["status"], worker.tm.FAILED)
        direct.assert_not_called()
        linkedin.assert_not_called()

    def test_closed_page_is_detected_even_when_method_returns_empty_result(self):
        def swallowed_failure(*args):
            self.page.is_closed.return_value = True
            return {"business_email_status": "not_listed"}
        with patch.object(worker.yt, "discover", side_effect=swallowed_failure), \
                patch.object(worker.direct_search, "discover") as direct:
            with self.assertRaises(worker.BrowserUnavailable):
                self.runner._run_methods(self.page, "t_test", self.creator)
        direct.assert_not_called()

    def test_browser_loss_marks_task_failed_and_halts_run(self):
        with patch.object(self.runner, "_run_methods", side_effect=worker.BrowserUnavailable("Browser lost")):
            with self.assertRaises(worker.BrowserUnavailable):
                self.runner._process(self.page, "t_test")
        self.assertEqual(self.update.call_args.kwargs["status"], worker.tm.FAILED)
        self.assertEqual(self.runner.state, worker.ERROR)
        self.assertTrue(self.runner._run_halted)
        self.assertFalse(any("completed," in call.args[0] for call in self.runner.log.call_args_list))

    def test_run_does_not_process_next_creator_after_browser_loss(self):
        with patch.object(worker.tm, "recover_interrupted", return_value=0), \
                patch.object(worker.obs, "begin_run", return_value="run_test"), \
                patch.object(self.runner, "_ensure_browser", return_value=self.page), \
                patch.object(self.runner, "_process", side_effect=worker.BrowserUnavailable("Browser lost")) as process:
            with self.assertRaises(worker.BrowserUnavailable):
                self.runner._run(None, False, ["t_test", "t_later"])
        process.assert_called_once_with(self.page, "t_test")
        self.assertEqual(self.runner._processed_tasks, ["t_test"])

    def test_partial_method_errors_with_no_emails_fail_task(self):
        issues = [{"method": "youtube", "message": "Verification failed."}]
        with patch.object(self.runner, "_run_methods", return_value=(0, ["search: 0 emails"], issues, 3)):
            self.assertTrue(self.runner._process(self.page, "t_test"))
        self.assertEqual(self.update.call_args.kwargs["status"], worker.tm.FAILED)
        self.assertEqual(json.loads(self.update.call_args.kwargs["review_issues"]), issues)

    def test_failed_youtube_verification_keeps_other_results_and_flags_review(self):
        self.methods.return_value = ["youtube", "direct_search"]
        youtube_evidence = {"business_email_status": "hidden_captcha_glm_request_failed"}
        website_evidence = {"found": [{"email": "work@studionorth.studio"}], "pages": [], "searches": []}
        with patch.object(worker.yt, "discover", return_value=youtube_evidence), \
                patch.object(worker.direct_search, "discover", return_value=website_evidence) as websites, \
                patch.object(worker.common, "save_evidence"), \
                patch.object(self.runner, "_save_found", return_value=1) as save:
            self.assertTrue(self.runner._process(self.page, "t_test"))
        websites.assert_called_once()
        save.assert_called_once_with("cr_test", website_evidence["found"], worker.direct_search.SOURCE)
        outcome = self.update.call_args.kwargs
        self.assertEqual(outcome["status"], worker.tm.PARTIAL)
        [issue] = json.loads(outcome["review_issues"])
        self.assertEqual(issue["method"], "youtube")
        self.assertIn("verification did not complete", issue["message"])

    def test_exa_only_run_saves_contact_without_a_browser(self):
        self.runner._context = None
        self.runner._page = None
        contact = {"email": "bookings@studionorth.studio", "url": "https://studionorth.studio/contact",
                   "identity": "unconfirmed", "source": "exa_answer", "origin": "Exa Answer"}
        answer = {"answer": {"email": contact["email"]},
                  "citations": [{"url": contact["url"], "text": contact["email"]}]}
        with patch.object(worker.tm, "recover_interrupted", return_value=0), \
                patch.object(worker.ui_settings, "enabled_methods", return_value=["direct_search"]), \
                patch.object(worker.common, "search_engines", return_value=["exa"]), \
                patch.object(worker.obs, "begin_run", return_value="run_test"), \
                patch.object(worker.common, "save_evidence"), \
                patch.object(worker.common, "exa_request", return_value=answer) as lookup, \
                patch.object(self.runner, "_save_found", return_value=1) as save, \
                patch.object(self.runner, "_ensure_browser") as browser:
            self.runner._run(None, False, ["t_test"])
        browser.assert_not_called()
        self.assertEqual(lookup.call_args.args[0], "answer")
        save.assert_called_once_with("cr_test", [contact], worker.direct_search.SOURCE)
        self.assertEqual(self.update.call_args.kwargs["status"], worker.tm.COMPLETED)

    def test_successful_zero_email_search_can_complete(self):
        with patch.object(self.runner, "_run_methods", return_value=(0, ["search: 0 emails"], [], 3)):
            self.assertTrue(self.runner._process(self.page, "t_test"))
        self.assertEqual(self.update.call_args.kwargs["status"], worker.tm.COMPLETED)

    def test_operator_stop_remains_paused(self):
        with patch.object(self.runner, "_run_methods", side_effect=worker.yt.StopRun("Stopped by operator")):
            self.assertFalse(self.runner._process(self.page, "t_test"))
        self.assertEqual(self.update.call_args.kwargs["status"], worker.tm.PAUSED)


if __name__ == "__main__":
    unittest.main()

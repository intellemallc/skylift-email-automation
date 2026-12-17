from dataclasses import replace
import os
import unittest
from unittest.mock import Mock, call, patch

from discovery import linkedin as li


class LinkedInTests(unittest.TestCase):
    def setUp(self):
        from core import observability
        patcher = patch.object(observability, "timing")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_https_contactout_frame_is_attributed(self):
        self.assertEqual(li._source_for("https://contactout.com/extension/app/?source=sidebar", {}),
                         "linkedin_contactout")
        self.assertEqual(li._source_for("https://contactout.com.evil.test/extension/app", {}),
                         "linkedin_extension")

    def test_missing_contactout_continues_to_salesql_without_clicking_repeatedly(self):
        hooks, page = Mock(), Mock()
        launcher = Mock()
        launcher.bounding_box.return_value = {"width": 45, "height": 90}
        waits = [None, launcher, True, ["person@creator.test"]]
        with patch.object(li, "_pace"), patch.object(li, "_minimize_contactout"), \
                patch.object(li, "_wait_extension", side_effect=waits):
            emails, attempts = li._automatic_extensions(page, hooks, {})
        self.assertEqual(emails, {"person@creator.test": "linkedin_salesql"})
        self.assertEqual(attempts[0]["status"], "launcher_not_found")
        self.assertEqual(attempts[1]["opens"], 1)
        launcher.click.assert_called_once()
        hooks.record_usage.assert_has_calls([
            call("salesql", "panel_open_click"), call("salesql", "panel_open"),
            call("salesql", "email_collected")])
        hooks.intervene.assert_not_called()

    def test_already_open_cached_contacts_do_not_click_or_reveal(self):
        hooks = Mock()
        with patch.object(li, "_pace"), patch.object(li, "_minimize_contactout"), \
                patch.object(li, "_wait_extension", side_effect=[
                    "open", ["same@creator.test"], "open", ["same@creator.test", "other@creator.test"]]):
            emails, attempts = li._automatic_extensions(Mock(), hooks, {})
        self.assertEqual(emails["same@creator.test"], "linkedin_contactout")
        self.assertEqual(emails["other@creator.test"], "linkedin_salesql")
        self.assertTrue(all(a["opens"] == 0 and a["reveal_clicks"] == 0 for a in attempts))
        self.assertFalse(any("click" in args[1] for args, _ in hooks.record_usage.call_args_list))

    def test_one_reveal_click_per_provider_and_no_retry_when_email_missing(self):
        hooks, reveal_co, reveal_sql = Mock(), Mock(), Mock()
        with patch.object(li, "_pace"), patch.object(li, "_minimize_contactout"), \
                patch.object(li, "_panel_emails", return_value=[]), \
                patch.object(li, "_wait_extension", side_effect=[
                    "open", reveal_co, None, "open", reveal_sql, ["sales@creator.test"]]):
            found, attempts = li._automatic_extensions(Mock(), hooks, {})
        reveal_co.click.assert_called_once()
        reveal_sql.click.assert_called_once()
        self.assertEqual(found, {"sales@creator.test": "linkedin_salesql"})
        self.assertEqual([a["reveal_clicks"] for a in attempts], [1, 1])
        self.assertEqual(attempts[0]["status"], "no_email_visible")

    def test_cached_response_during_delay_avoids_paid_reveal_click(self):
        hooks, reveal = Mock(), Mock()
        with patch.object(li, "_pace"), patch.object(li, "_minimize_contactout"), \
                patch.object(li, "_panel_emails", return_value=["cached@creator.test"]), \
                patch.object(li, "_wait_extension", side_effect=["open", reveal, None]):
            found, attempts = li._automatic_extensions(Mock(), hooks, {})
        reveal.click.assert_not_called()
        self.assertEqual(found, {"cached@creator.test": "linkedin_contactout"})
        self.assertEqual(attempts[0]["reveal_clicks"], 0)

    def test_failed_panel_open_does_not_count_as_confirmed_open(self):
        hooks, launcher = Mock(), Mock()
        with patch.object(li, "_pace"), patch.object(li, "_minimize_contactout"), \
                patch.object(li, "_wait_extension", side_effect=[launcher, None, None]):
            found, attempts = li._automatic_extensions(Mock(), hooks, {})
        self.assertFalse(found)
        self.assertEqual(attempts[0]["opens"], 0)
        self.assertEqual(attempts[0]["status"], "panel_not_opened")
        hooks.record_usage.assert_called_once_with("contactout", "panel_open_click")

    def test_reveal_labels_exclude_upgrade_export_and_bulk_actions(self):
        for label in ["Show email", "Reveal Info & Add", "Reveal & Add", "Get work email", "Unlock contact details"]:
            self.assertIsNotNone(li._REVEAL_LABEL.fullmatch(label), label)
        for label in ["Upgrade plan", "Reveal & Update", "Export contacts", "Reveal all selected profiles", "Show phone"]:
            self.assertIsNone(li._REVEAL_LABEL.fullmatch(label), label)

    def test_off_and_confirmed_identity_guard_do_not_open_extensions(self):
        for mode, require_confirmed, origin in [("off", False, "channel"), ("auto", True, "search")]:
            page, hooks = Mock(), Mock()
            page.url = "https://www.linkedin.com/in/creator"
            hooks.linkedin_allowed.return_value = (True, "")
            with patch.object(li, "settings", replace(li.settings, linkedin_reveal=mode,
                                                       linkedin_require_confirmed=require_confirmed)), \
                    patch.object(li, "_pace"), patch.object(li, "_extension_names", return_value={}), \
                    patch.object(li.c, "scan_page", return_value={"html": "", "emails": []}), \
                    patch.object(li.c, "search_enabled", return_value=True), \
                    patch.object(li.c, "web_search", return_value=[page.url]), \
                    patch.object(li, "_automatic_extensions") as automatic:
                evidence = {"links": [{"url": page.url}]} if origin == "channel" else None
                result = li.discover(page, {"creator_id": "creator", "name": "Creator",
                                           "youtube_url": "https://youtube.com/@creator"}, hooks, evidence)
            automatic.assert_not_called()
            self.assertFalse(result["found"])

    def test_stop_during_extension_wait_propagates(self):
        hooks = Mock()
        hooks.check_stop.side_effect = li.c.StopRun("Stopped")
        with self.assertRaises(li.c.StopRun):
            li._wait_extension(Mock(), hooks, lambda: False)

    def test_pacing_draws_from_configured_range_and_checks_stop(self):
        with patch.object(li, "settings", replace(li.settings, linkedin_step_delay_min=5,
                                                  linkedin_step_delay_max=3)), \
                patch.object(li.random, "uniform", return_value=4) as uniform, \
                patch.object(li.time, "time", side_effect=[0, 1, 1, 5]):
            hooks, page = Mock(), Mock()
            li._pace(page, hooks, "opening ContactOut")
        uniform.assert_called_once_with(3, 5)
        hooks.check_stop.assert_called_once()
        page.wait_for_timeout.assert_called_once_with(250)

    def test_discover_uses_auto_and_saves_extension_evidence(self):
        page, hooks = Mock(), Mock()
        page.url = "https://www.linkedin.com/in/creator"
        hooks.linkedin_allowed.return_value = (True, "")
        found = {"person@creator.test": "linkedin_contactout"}
        attempts = [{"provider": "contactout", "opens": 1}]
        with patch.object(li, "settings", replace(li.settings, linkedin_reveal="auto")), \
                patch.object(li, "_pace"), patch.object(li, "_extension_names", return_value={}), \
                patch.object(li.c, "scan_page", return_value={"html": "", "emails": []}), \
                patch.object(li, "_automatic_extensions", return_value=(found, attempts)) as automatic:
            result = li.discover(page, {"creator_id": "creator", "youtube_url": "https://youtube.com/@creator"},
                                 hooks, {"links": [{"url": page.url}]})
        automatic.assert_called_once()
        self.assertEqual(result["profiles"][0]["extensions"], attempts)
        self.assertEqual(result["found"][0]["source"], "linkedin_contactout")
        hooks.intervene.assert_not_called()


@unittest.skipUnless(os.environ.get("RUN_BROWSER_TESTS") == "1", "Set RUN_BROWSER_TESTS=1 for local browser fixtures")
class ExtensionPanelBrowserTests(unittest.TestCase):
    """Local browser fixtures: no provider requests, accounts, or credit usage."""

    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        from core import browser_manager as bm
        cls.playwright = sync_playwright().start()
        try:
            cls.browser = cls.playwright.chromium.launch(executable_path=bm.executable_path(), headless=True)
        except Exception:
            cls.playwright.stop()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        self.context = self.browser.new_context(viewport={"width": 1280, "height": 900})
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.settings_patch = patch.object(li, "settings", replace(
            li.settings, linkedin_reveal="auto", linkedin_step_delay_min=0, linkedin_step_delay_max=0,
            linkedin_extension_timeout_sec=0.3))
        self.settings_patch.start()
        self.addCleanup(self.settings_patch.stop)
        self.context.route("https://contactout.com/extension/**", self.contactout_route)
        self.page.set_content('''
          <p>page-unrelated@creator.test</p>
          <script>
            window.actions = [];
            addEventListener('message', e => {
              if (e.data === 'openCO') {
                document.querySelector('#co').style.right = '15px'; actions.push('open_contactout');
              }
              if (e.data === 'closeCO') document.querySelector('#co').style.right = '-350px';
              if (e.data === 'revealCO') actions.push('reveal_contactout');
            });
          </script>
          <iframe id="co" src="https://contactout.com/extension/app/"
            style="position:fixed;right:-350px;top:50px;width:320px;height:640px"></iframe>
          <iframe src="https://contactout.com/extension/action_button/497"
            style="position:fixed;right:0;top:380px;width:32px;height:84px;z-index:10"></iframe>
          <div id="sales-root">
            <div style="position:fixed;right:0;top:180px;width:45px;height:100px;z-index:10"
              onclick="document.querySelector('#sql-panel').style.right='15px'; actions.push('open_salesql')">
              <div><div data-v-step="0" style="width:45px;height:100px"><img alt="SalesQL"></div></div>
            </div>
            <div id="sql-panel" style="position:fixed;right:-350px;top:50px;width:320px;height:640px;background:white">
              <button class="sql-button" onclick="actions.push('reveal_salesql');
                document.querySelector('#sql-result').innerHTML='sales@creator.test'">Reveal Info &amp; Add</button>
              <p id="sql-result"></p>
              <p style="display:none">hidden@creator.test</p>
              <button class="sql-button">Upgrade plan</button>
            </div>
          </div>
        ''')
        self.page.locator("#co").content_frame.locator("button").first.wait_for()

    @staticmethod
    def contactout_route(route):
        if "action_button" in route.request.url:
            html = '<body style="margin:0" onclick="parent.postMessage(\'openCO\', \'*\')">ContactOut</body>'
        else:
            html = '''<body>
              <button onclick="parent.postMessage('closeCO', '*')" aria-label="Minimize">_</button>
              <button onclick="parent.postMessage('revealCO', '*');
                document.querySelector('#result').innerHTML='contact@creator.test'">Show email</button>
              <p id="result"></p><p style="display:none">hidden@creator.test</p>
            </body>'''
        route.fulfill(status=200, content_type="text/html", body=html)

    def test_opens_contactout_then_salesql_and_scopes_email_sources(self):
        hooks = Mock()
        found, attempts = li._automatic_extensions(self.page, hooks, {})
        self.assertEqual(found, {"contact@creator.test": "linkedin_contactout",
                                 "sales@creator.test": "linkedin_salesql"})
        self.assertEqual(self.page.evaluate("actions"), ["open_contactout", "reveal_contactout",
                                                        "open_salesql", "reveal_salesql"])
        self.assertEqual([(a["opens"], a["reveal_clicks"]) for a in attempts], [(1, 1), (1, 1)])
        self.assertEqual(hooks.record_usage.call_args_list.count(call("contactout", "panel_open")), 1)
        self.assertEqual(hooks.record_usage.call_args_list.count(call("salesql", "panel_open")), 1)
        hooks.intervene.assert_not_called()

    def test_open_panel_cached_emails_are_collected_without_reveal(self):
        self.page.locator("#co").evaluate("el => el.style.right = '15px'")
        self.page.locator("#co").content_frame.locator("#result").evaluate(
            "el => el.innerHTML = '<a href=\"mailto:cached@creator.test\">Email</a>'")
        self.assertEqual(li._panel_emails(self.page, "contactout", {}), ["cached@creator.test"])
        self.assertTrue(li._panel_open(self.page, "contactout", {}))
        self.assertFalse(li._panel_open(self.page, "salesql", {}))

    def test_failed_reveal_is_clicked_once_then_salesql_is_tried(self):
        self.page.locator("#co").content_frame.get_by_text("Show email", exact=True).evaluate(
            "el => el.onclick = () => parent.postMessage('revealCO', '*')")
        found, attempts = li._automatic_extensions(self.page, Mock(), {})
        self.assertEqual(found, {"sales@creator.test": "linkedin_salesql"})
        self.assertEqual(attempts[0]["status"], "no_email_visible")
        self.assertEqual(self.page.evaluate("actions.filter(a => a === 'reveal_contactout').length"), 1)


if __name__ == "__main__":
    unittest.main()

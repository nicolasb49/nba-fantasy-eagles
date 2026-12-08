"""Regression tests for the local web app's refresh and chat forms."""
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from analyst.chat import Finding, Turn
from analyst.provider import Provider
from app import create_app


class DashboardWebTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.app = create_app(folder.name, secret_key="dashboard-test")
        self.app.testing = True
        self.client = self.app.test_client()

    def token(self):
        with self.client.session_transaction() as browser:
            return browser["token"]

    def test_missing_database_and_refresh_form(self):
        page = self.client.get("/")
        self.assertIn(b"Sync the league to begin", page.data)
        self.assertEqual(self.client.get("/does-not-exist").status_code, 404)
        with patch("web.services.Refreshes.start", return_value="job-1") as refresh:
            self.assertEqual(self.client.post("/refresh", data={"mode": "local"}).status_code, 403)
            refresh.assert_not_called()
            for mode, local in (("local", True), ("full", False)):
                response = self.client.post("/refresh", data={"csrf": self.token(), "mode": mode, "page": "matchup"})
                self.assertEqual(response.status_code, 303)
                self.assertEqual(response.location, "/matchup?refresh=job-1")
                refresh.assert_called_with(local)

    def test_external_chat_requires_consent_and_displays_only_escaped_evidence(self):
        provider = Provider("external", "fixture", "https://provider.test/v1")
        data = {"snapshot": {"id": 7, "observed_at": "2026-12-08T11:00:00+00:00", "period": 50}}
        evidence = Finding("Fixture", ("<script>evidence</script>",), "Test source")

        def respond(question, conversation, active_provider, active_data, folder):
            self.assertIs(active_provider, provider)
            self.assertIs(active_data, data)
            conversation.turns.append(Turn(question, (evidence,)))

        with (patch("app.analyst_settings", return_value=(provider, "fixture", "provider.test")),
              patch("app.load_data", return_value=data),
              patch("app.ask", side_effect=respond) as ask):
            self.assertIn(b"selected league evidence", self.client.get("/analyst").data)
            form = {"csrf": self.token(), "provider": "fixture", "question": "What about <Team>?"}
            self.assertEqual(self.client.post("/analyst", data=form).status_code, 303)
            ask.assert_not_called()
            self.assertEqual(self.client.post("/analyst", data={**form, "consent": "yes"}).status_code, 303)
            ask.assert_called_once()
            html = self.client.get("/analyst").data
            self.assertIn(b"What about &lt;Team&gt;?", html)
            self.assertIn(b"&lt;script&gt;evidence&lt;/script&gt;", html)
            self.assertNotIn(b"&lt;Team&gt;", self.app.test_client().get("/analyst").data)
            self.client.post("/analyst", data={**form, "action": "clear"})
            self.assertNotIn(b"&lt;Team&gt;", self.client.get("/analyst").data)

    def test_weekly_limit_form_checks_scope_and_range_before_starting_refresh(self):
        self.client.get("/")
        data = {"matchup": {"current": {"matchup": 8}}}
        form = {"csrf": self.token(), "matchup": "8", "limit": "2", "page": "streaming"}
        with (patch("app.load_data", return_value=data),
              patch("web.services.Refreshes.start", return_value="budget-job") as refresh):
            self.assertEqual(self.client.post("/planning-budget", data={**form, "limit": "5"}).status_code, 400)
            self.assertEqual(self.client.post("/planning-budget", data={**form, "matchup": "7"}).status_code, 303)
            refresh.assert_not_called()
            for limit in (2, 3, 4):
                response = self.client.post("/planning-budget", data={**form, "limit": str(limit)})
                self.assertEqual(response.location, "/streaming?refresh=budget-job")
                refresh.assert_called_with(False, budget=(8, limit))

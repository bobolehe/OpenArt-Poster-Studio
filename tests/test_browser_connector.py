from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from poster_hub.browser_connector import BrowserConnectorManager


class BrowserConnectorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.manager = BrowserConnectorManager(Path(self.temp.name), "http://127.0.0.1:3456")

    def tearDown(self):
        self.temp.cleanup()

    def test_status_reports_connected_browser(self):
        health = {"status": "ok", "connected": True, "browser": {"id": "chrome", "label": "Chrome"}}
        with patch.object(self.manager, "_request", return_value=health):
            result = self.manager.status()
        self.assertEqual(result["state"], "connected")
        self.assertTrue(result["browser_connected"])
        self.assertEqual(result["browser"], "Chrome")

    def test_ensure_starts_browser_and_connector_when_both_are_down(self):
        down = {"state": "service_not_running", "proxy_running": False, "browser_connected": False}
        connected = {"state": "connected", "proxy_running": True, "browser_connected": True}
        with patch.object(self.manager, "status", side_effect=[down, connected]), \
             patch.object(self.manager, "_start_browser", return_value=True) as start_browser, \
             patch.object(self.manager, "_start_proxy", return_value=True) as start_proxy, \
             patch("poster_hub.browser_connector.time.sleep", return_value=None):
            result = self.manager.ensure(wait_seconds=0.1)
        start_browser.assert_called_once_with()
        start_proxy.assert_called_once_with(3456)
        self.assertEqual(result["actions"], ["started_chrome", "started_connector"])

    def test_external_connector_address_is_not_started_locally(self):
        manager = BrowserConnectorManager(Path(self.temp.name), "https://connector.example.test")
        down = {"state": "service_not_running", "proxy_running": False, "browser_connected": False}
        with patch.object(manager, "status", return_value=down), \
             patch.object(manager, "_start_proxy") as start_proxy:
            result = manager.ensure()
        start_proxy.assert_not_called()
        self.assertEqual(result["actions"], [])


if __name__ == "__main__":
    unittest.main()

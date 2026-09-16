from __future__ import annotations

import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import MagicMock, patch

from scripts import start_web


class StartWebLanTests(unittest.TestCase):
    def test_uvicorn_listens_on_all_interfaces(self) -> None:
        fake_uvicorn = MagicMock()
        with (
            patch.dict("sys.modules", {"uvicorn": fake_uvicorn}),
            patch.object(start_web, "check_project", return_value=True),
            patch.object(start_web, "log_ai_provider_mode"),
            patch.object(start_web, "check_port", return_value=True),
            patch.object(start_web, "log_access_urls"),
            patch.object(start_web.sys, "argv", ["start_web.py", "--no-browser"]),
            redirect_stdout(StringIO()),
        ):
            exit_code = start_web.main()

        self.assertEqual(exit_code, 0)
        fake_uvicorn.run.assert_called_once_with(
            "app.main:app", host="0.0.0.0", port=8001, reload=False
        )

    def test_local_browser_and_health_urls_remain_loopback(self) -> None:
        self.assertEqual(start_web.HEALTH_URL, "http://127.0.0.1:8001/api/health")
        self.assertEqual(start_web.PAGE_URL, "http://127.0.0.1:8001/#home")

    def test_access_log_uses_detected_lan_ip(self) -> None:
        output = StringIO()
        with (
            patch.object(start_web, "detect_lan_ipv4", return_value="192.168.1.23"),
            redirect_stdout(output),
        ):
            start_web.log_access_urls()

        logged = output.getvalue()
        self.assertIn("Local access: http://127.0.0.1:8001", logged)
        self.assertIn("LAN access: http://192.168.1.23:8001", logged)

    def test_access_log_falls_back_to_ipconfig_when_ip_is_ambiguous(self) -> None:
        output = StringIO()
        with (
            patch.object(start_web, "detect_lan_ipv4", return_value=None),
            redirect_stdout(output),
        ):
            start_web.log_access_urls()

        self.assertIn("run ipconfig", output.getvalue())


if __name__ == "__main__":
    unittest.main()

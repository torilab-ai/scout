"""An idle bridge on older Scout code is restarted before the next run; a busy one is left alone and reported."""
import unittest
from unittest import mock

from scout_mobile.core import code_version
from scout_mobile.jobs import dashboard_runtime as runtime
from scout_mobile.core.config import ROOT


def health(**extra):
    return {"status": "ready", "root": str(ROOT), "code": code_version.fingerprint(), "pid": 4242,
            "run_lock_held": False, "sessions_running": 0, **extra}


class BridgeRestartTest(unittest.TestCase):
    def test_current_bridge_is_kept(self):
        with mock.patch("os.kill") as kill:
            self.assertFalse(runtime._restart_outdated_bridge(health()))
        kill.assert_not_called()

    def test_idle_outdated_bridge_is_stopped(self):
        with mock.patch("os.kill") as kill, mock.patch.object(runtime, "_port_available", return_value=True):
            self.assertTrue(runtime._restart_outdated_bridge(health(code="older")))
        kill.assert_called_once()
        self.assertEqual(kill.call_args[0][0], 4242)

    def test_busy_outdated_bridge_is_left_running(self):
        for busy in ({"sessions_running": 1}, {"run_lock_held": True}):
            with mock.patch("os.kill") as kill:
                self.assertFalse(runtime._restart_outdated_bridge(health(code="older", **busy)))
            kill.assert_not_called()

    def test_another_checkouts_bridge_is_never_stopped(self):
        with mock.patch("os.kill") as kill:
            self.assertFalse(runtime._restart_outdated_bridge(health(code="older", root="/elsewhere")))
        kill.assert_not_called()

    def test_ensure_bridge_starts_a_new_one_after_the_stop(self):
        with mock.patch.object(runtime, "_bridge_health", side_effect=[health(code="older"), health()]), \
             mock.patch("os.kill"), mock.patch.object(runtime, "_port_available", return_value=True), \
             mock.patch.object(runtime, "_start_process") as start:
            self.assertIsNone(runtime._ensure_bridge())
        start.assert_called_once()


class CodeWarningsTest(unittest.TestCase):
    def test_busy_outdated_bridge_is_reported(self):
        with mock.patch.object(runtime, "_bridge_health", return_value=health(code="older", sessions_running=1)), \
             mock.patch.object(code_version, "stale", return_value=False):
            self.assertIn("still running a batch", " ".join(runtime.code_warnings()))

    def test_stale_mcp_server_is_reported(self):
        with mock.patch.object(runtime, "_bridge_health", return_value=None), \
             mock.patch.object(code_version, "stale", return_value=True):
            self.assertIn("Reload the Scout MCP server", " ".join(runtime.code_warnings()))

    def test_nothing_to_report(self):
        with mock.patch.object(runtime, "_bridge_health", return_value=health()), \
             mock.patch.object(code_version, "stale", return_value=False):
            self.assertEqual(runtime.code_warnings(), [])


if __name__ == "__main__":
    unittest.main()

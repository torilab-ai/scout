import unittest
from unittest.mock import patch

from scout_mobile.core import code_version
from scout_mobile import driver, mcp_server
from checks.tool_patch import patch_tools

START = getattr(mcp_server.mobile_session_start, 'fn', mcp_server.mobile_session_start)


class SessionCodeWarningTest(unittest.TestCase):
    """A driver session on a server older than the code on disk says so, since the fix being tested does not apply."""

    def start(self, stale):
        with patch_tools('_select_device', return_value='SERIAL'), \
             patch.object(driver, 'start', return_value={'ok': True, 'data': {'session_id': 's'}}), \
             patch.object(code_version, 'stale', return_value=stale):
            return START('com.example')

    def test_outdated_server_warns(self):
        self.assertIn('reload the Scout MCP server', self.start(True)['data']['code_warning'])

    def test_current_server_stays_quiet(self):
        self.assertNotIn('code_warning', self.start(False)['data'])


if __name__ == '__main__':
    unittest.main()

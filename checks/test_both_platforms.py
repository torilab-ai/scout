"""Host-only checks for running Android and iOS at the same time: synthetic inputs, no devices or dashboard."""
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from unittest.mock import Mock, patch
from checks.tool_patch import patch_tools

PKG = 'com.example.synthetic'


def case(platform, title='Synthetic'):
    return {'id': str(uuid.uuid4()), 'revision': 1, 'title': title, 'goal': 'Observe', 'steps': 'Observe',
            'expected': 'Visible', 'app_id': PKG, 'platform': platform, 'project': 'P', 'suite': 'S'}


class PlatformLocks(unittest.TestCase):
    def test_android_and_ios_hold_separate_locks(self):
        from scout_mobile import local_server
        android, ios = local_server.run_lock('Android'), local_server.run_lock('iOS')
        self.assertIsNot(android, ios)
        self.assertTrue(android.acquire(blocking=False))
        try:
            self.assertTrue(ios.acquire(blocking=False), 'An Android run must not block an iOS run.')
            ios.release()
            self.assertFalse(local_server.run_lock('Android').acquire(blocking=False), 'Two Android runs must still queue.')
            self.assertEqual(local_server.run_locks_held(), {'Android': True, 'iOS': False})
        finally:
            android.release()
        with self.assertRaises(ValueError):
            local_server.run_lock('Windows')

    def test_sessions_on_two_platforms_start_side_by_side(self):
        from scout_mobile.jobs import library_sessions as module
        from scout_mobile import local_server
        cases = {'Android': case('Android'), 'iOS': case('iOS')}
        started = []
        try:
            for platform in ('Android', 'iOS'):
                client = Mock(); client.url = 'http://localhost:5173'; client.request.return_value = {'cases': [cases[platform]]}
                packet = {'request_id': str(uuid.uuid4()), 'dashboard_url': client.url, 'workspace_id': str(uuid.uuid4()),
                          'cases': [{'id': cases[platform]['id'], 'revision': 1}], 'serial': platform + '-serial',
                          'conditions_confirmed': True, 'client_capabilities': {'contract_versions': [1, 2], 'features': []}}
                with tempfile.TemporaryDirectory() as folder, patch.object(module, 'STORE', Path(folder)), \
                        patch.object(module, 'DashboardClient', return_value=client), \
                        patch.object(module, 'connected', return_value=[platform + '-serial']), \
                        patch.object(module.threading, 'Thread'):
                    started.append(module.Sessions().start(packet, local_server.run_lock))
            self.assertEqual(local_server.run_locks_held(), {'Android': True, 'iOS': True})
            # A second Android session is refused while the first holds the Android lock.
            client = Mock(); client.url = 'http://localhost:5173'; client.request.return_value = {'cases': [cases['Android']]}
            packet = {'request_id': str(uuid.uuid4()), 'dashboard_url': client.url, 'workspace_id': str(uuid.uuid4()),
                      'cases': [{'id': cases['Android']['id'], 'revision': 1}], 'serial': 'Android-serial',
                      'conditions_confirmed': True, 'client_capabilities': {'contract_versions': [1, 2], 'features': []}}
            with tempfile.TemporaryDirectory() as folder, patch.object(module, 'STORE', Path(folder)), \
                    patch.object(module, 'DashboardClient', return_value=client), \
                    patch.object(module, 'connected', return_value=['Android-serial']), \
                    patch.object(module.threading, 'Thread'):
                with self.assertRaisesRegex(ValueError, 'Another Android run'):
                    module.Sessions().start(packet, local_server.run_lock)
        finally:
            for platform in ('Android', 'iOS'):
                if local_server.RUN_LOCKS[platform].locked():
                    local_server.RUN_LOCKS[platform].release()
        self.assertEqual(len(started), 2)


class BothPlatformsTool(unittest.TestCase):
    def setUp(self):
        from scout_mobile import mcp_server
        self.mcp = mcp_server
        self.cases = {'Android': [case('Android', 'A1'), case('Android', 'A2')], 'iOS': [case('iOS', 'I1')]}
        self.client = Mock(); self.client.url = 'http://localhost:5173'
        self.client.library.side_effect = lambda **query: {'items': self.cases[query['platform']], 'next_cursor': None}
        self.enterContext(patch_tools('_library_dashboard', return_value=self.client))

    def run_tool(self, **extra):
        return self.mcp.run_test_suite_on_both_platforms('ws', 'P', 'S', 'emulator-5554', 'IOS-UDID',
                                                        conditions_confirmed=True, **extra)

    def test_starts_one_session_per_platform_with_its_own_device_and_cases(self):
        calls = []
        def start(packet, request_id):
            calls.append((packet, request_id))
            return {'session_id': 'session-' + uuid.UUID(request_id).hex}
        request_id = str(uuid.uuid4())
        android_grant = {'purchase_entries': ['entry']}
        with patch_tools('_start_library_session', side_effect=start):
            result = self.run_tool(request_id=request_id, authorizations={self.cases['Android'][0]['id']: android_grant})
        (android, android_id), (ios, ios_id) = calls
        self.assertEqual(android['serial'], 'emulator-5554'); self.assertEqual(ios['serial'], 'IOS-UDID')
        self.assertEqual([c['id'] for c in android['cases']], [c['id'] for c in self.cases['Android']])
        self.assertEqual([c['id'] for c in ios['cases']], [self.cases['iOS'][0]['id']])
        self.assertEqual(android['authorizations'], {self.cases['Android'][0]['id']: android_grant})
        self.assertEqual(ios['authorizations'], {})
        self.assertNotEqual(android_id, ios_id)
        # A retry with the same request_id derives the same platform request IDs, so starts stay idempotent.
        self.assertEqual(android_id, str(uuid.uuid5(uuid.UUID(request_id), 'Android')))
        self.assertEqual(result['mode'], 'both_platforms')
        self.assertEqual(result['android']['session_id'], 'session-' + uuid.UUID(android_id).hex)

    def test_ios_start_failure_stops_android_and_reports_it(self):
        def start(packet, request_id):
            if packet['serial'] == 'IOS-UDID':
                raise ValueError('Choose an authorized connected device for this platform.')
            return {'session_id': 'session-android'}
        with patch_tools('_start_library_session', side_effect=start), \
                patch_tools('stop_run', return_value={'accepted': True}) as stop:
            with self.assertRaisesRegex(ValueError, 'iOS did not start.*Android session was asked to stop'):
                self.run_tool()
        stop.assert_called_once_with('session-android')

    def test_refuses_one_device_for_both_and_unknown_grants_and_empty_platform(self):
        with self.assertRaisesRegex(ValueError, 'two different devices'):
            self.mcp.run_test_suite_on_both_platforms('ws', 'P', 'S', 'same', 'same', conditions_confirmed=True)
        with patch_tools('_start_library_session') as start:
            with self.assertRaisesRegex(ValueError, 'unselected case'):
                self.run_tool(authorizations={'not-a-case': {}})
            self.cases['iOS'] = []
            with self.assertRaisesRegex(ValueError, 'No saved iOS cases'):
                self.run_tool()
            start.assert_not_called()


if __name__ == '__main__':
    unittest.main()

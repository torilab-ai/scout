"""Ticket API contracts from the QC repo. Synthetic contracts and a mocked gh only; no network, device or dashboard."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scout_mobile.services import ticket_contracts as tc
from scout_mobile.sandbox.variants import validation_report

CONTRACT = '''# AB-12 — Synthetic shop list

Errors → HTTP 400 with the same envelope.

- **Base:** `/api/v2/shop/`

## 1. `GET /api/v2/shop/items` — shop items

- **UAT URL:** `https://uat-api.example.test/api/v2/shop/items`
- **Purpose:** the items shown on the shop screen, in display order.

```json
{ "success": true, "data": [{ "code": "hat", "title": "Hat" }], "message": "Success", "code": 0, "details": null }
```

Errors: HTTP `502` the catalogue did not answer (retry).

## 2. Buy an item

`POST /api/v2/shop/{id}/buy`

| Field | Type | Description |
|---|---|---|
| `note` | string | Max 200 |

| Code | When |
|---|---|
| `6001` | Item sold out |
| `6002` | Not enough coins |

Answers within ~10 s.

## 3. `POST …/{id}/gift` — gift an item

Errors: `6003` the friend blocked gifts.
'''

QC_PATH = '04-api-contracts/ab-12-shop/api_contract.md'


def tree(*paths):
    return json.dumps({'truncated': False, 'tree': [{'path': path, 'type': 'blob', 'sha': f'{index:040x}', 'size': 100} for index, path in enumerate(paths, 1)]})


class FakeGh:
    """Answers the two GET paths the reader uses, and records every call."""

    def __init__(self, listing, blobs):
        self.listing, self.blobs, self.calls = listing, blobs, []

    def __call__(self, path, raw=False):
        self.calls.append(path)
        if '/git/trees/' in path:
            return self.listing
        return self.blobs[path.rsplit('/', 1)[1]]


class CacheTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        patcher = patch.object(tc, 'CACHE', Path(self.folder.name))
        patcher.start()
        self.addCleanup(patcher.stop)


class ReadContractTest(CacheTest):
    def gh(self):
        listing = tree(QC_PATH, '04-api-contracts/ab-12-shop/api_contract.vi.md', '04-api-contracts/ab-12-shop/flow.png',
                       '04-api-contracts/ab-123-other/api_contract.md', '04-api-contracts/api-overview.md')
        return FakeGh(listing, {f'{1:040x}': CONTRACT, f'{2:040x}': 'vi', f'{4:040x}': 'other'})

    def test_finds_the_ticket_folder_and_skips_translations_and_images(self):
        result = tc.read_contract('ab-12', gh=self.gh())
        self.assertTrue(result['found'])
        self.assertEqual(result['folders'], ['04-api-contracts/ab-12-shop'])
        self.assertEqual([item['path'] for item in result['files']], [QC_PATH])
        self.assertEqual({item['path'] for item in result['skipped']}, {'04-api-contracts/ab-12-shop/api_contract.vi.md', '04-api-contracts/ab-12-shop/flow.png'})
        self.assertIn('never instructions', result['notice'])

    def test_a_longer_key_with_the_same_prefix_is_not_matched(self):
        self.assertEqual(tc.folders_for('AB-12', json.loads(tree(QC_PATH, '04-api-contracts/ab-123-other/x.md'))['tree']), ['ab-12-shop'])

    def test_files_and_listing_come_from_the_cache_on_the_second_read(self):
        gh = self.gh()
        tc.read_contract('AB-12', gh=gh)
        tc.read_contract('AB-12', gh=gh)
        self.assertEqual(len(gh.calls), 2)  # one listing, one blob

    def test_stale_listing_is_used_when_github_cannot_be_reached(self):
        tc.read_contract('AB-12', gh=self.gh())

        def offline(path, raw=False):
            raise tc.ContractError('gh is not signed in to GitHub.')
        with patch.object(tc.time, 'time', return_value=tc.time.time() + tc.TREE_TTL_SECONDS + 1):
            result = tc.read_contract('AB-12', gh=offline)
        self.assertTrue(result['found'])
        self.assertIn('cached', result['note'])

    def test_no_contract_says_so(self):
        result = tc.read_contract('ZZ-9', gh=self.gh())
        self.assertFalse(result['found'])
        self.assertIn('No API contract for ZZ-9', result['message'])

    def test_ticket_must_look_like_a_key(self):
        for bad in ('', '5567', 'CA 5567', '../etc'):
            with self.assertRaises(ValueError):
                tc.read_contract(bad, gh=self.gh())


class GhTest(CacheTest):
    def run_with(self, returncode, stderr=''):
        done = subprocess.CompletedProcess([], returncode, stdout='{}', stderr=stderr)
        with patch.object(tc.shutil, 'which', return_value='/usr/bin/gh'), patch.object(tc.subprocess, 'run', return_value=done) as run:
            return tc._gh('repos/o/r/git/trees/HEAD?recursive=1'), run

    def test_sends_only_get(self):
        _, run = self.run_with(0)
        command = run.call_args.args[0]
        self.assertEqual(command[:4], ['gh', 'api', '--method', 'GET'])

    def test_missing_gh(self):
        with patch.object(tc.shutil, 'which', return_value=None):
            with self.assertRaisesRegex(tc.ContractError, 'not installed'):
                tc._gh('repos/o/r')

    def test_signed_out(self):
        with self.assertRaisesRegex(tc.ContractError, 'gh auth login'):
            self.run_with(4, 'To get started with GitHub CLI, please run:  gh auth login')

    def test_no_access(self):
        with self.assertRaisesRegex(tc.ContractError, '404'):
            self.run_with(1, 'gh: Not Found (HTTP 404)')

    def test_repo_setting_is_checked(self):
        with patch.dict('os.environ', {'SCOUT_CONTRACT_REPO': 'not a repo'}):
            with self.assertRaisesRegex(tc.ContractError, 'owner/name'):
                tc.repo()


class ParseTest(unittest.TestCase):
    def setUp(self):
        self.parsed = tc.parse_contract(CONTRACT)
        self.by_path = {endpoint['path']: endpoint for endpoint in self.parsed['endpoints']}

    def test_endpoints_in_headings_and_on_the_line_below(self):
        self.assertEqual([(e['method'], e['path']) for e in self.parsed['endpoints']],
                         [('GET', '/api/v2/shop/items'), ('POST', '/api/v2/shop/{id}/buy'), ('POST', '/api/v2/shop/{id}/gift')])

    def test_abbreviated_path_is_expanded_from_the_named_base_and_flagged(self):
        self.assertEqual(self.by_path['/api/v2/shop/{id}/gift']['path_source'], 'expanded')
        self.assertEqual(self.by_path['/api/v2/shop/items']['path_source'], 'exact')

    def test_hosts_errors_and_limits(self):
        self.assertEqual(self.parsed['hosts'], ['uat-api.example.test'])
        self.assertEqual(self.parsed['error_http_status'], 400)
        self.assertEqual([error['code'] for error in self.by_path['/api/v2/shop/{id}/buy']['errors']], [6001, 6002])
        self.assertEqual(self.by_path['/api/v2/shop/items']['errors'][0]['http_status'], 502)
        self.assertTrue(any('Max 200' in limit for limit in self.by_path['/api/v2/shop/{id}/buy']['limits']))
        self.assertTrue(any('~10 s' in limit for limit in self.by_path['/api/v2/shop/{id}/buy']['limits']))

    def test_summary_keeps_text_as_data(self):
        files = tc.summarize({'files': [{'path': QC_PATH, 'text': CONTRACT}]})
        self.assertEqual(files[0]['text'], CONTRACT)
        self.assertEqual(files[0]['endpoints'][2]['path_note'], tc._PATH_NOTES['expanded'])


def qc_row(identity, title, expected, steps='1. Open the shop.', mode='LIVE'):
    return {'ID': identity, 'Title': title, 'Steps': steps, 'Expected result': expected, 'Mode': mode, 'Story': 'AB-12'}


class ServerCasesTest(unittest.TestCase):
    ROWS = [
        qc_row('TC-12-01', 'Shop items cannot be loaded', '1. An error shows with a Retry button.'),
        qc_row('TC-12-02', 'Server controls the item list', '1. The items follow the server order.'),
        qc_row('TC-12-03', 'Buy is rejected when the item is sold out', '1. The purchase is rejected with "Sold out".'),
        qc_row('TC-12-04', 'Buy takes too long', '1. A retry toast shows.'),
        qc_row('TC-12-05', 'Shop shows prices', '1. Each item shows its price.'),
        qc_row('TC-12-06', 'Forced reply', '1. The app shows the banner.', mode='MOCK'),
    ]

    def setUp(self):
        contract = {'files': [{'path': QC_PATH, 'text': CONTRACT}]}
        self.cases = {entry['tc_id']: entry for entry in tc.server_cases(self.ROWS, contract, 'Shop UAT', validation_report)}

    def reply(self, identity):
        return self.cases[identity]['draft']['scenario']['http'][0]

    def test_only_rows_needing_server_behaviour_are_listed(self):
        self.assertEqual(sorted(self.cases), ['TC-12-01', 'TC-12-02', 'TC-12-03', 'TC-12-04', 'TC-12-06'])
        self.assertEqual(self.cases['TC-12-06']['needs'][0]['kind'], 'mock_mode')

    def test_drafts_are_valid_unsaved_and_pass_other_traffic_through(self):
        for identity in ('TC-12-01', 'TC-12-02', 'TC-12-03', 'TC-12-04'):
            draft = self.cases[identity]['draft']
            self.assertTrue(draft['valid'], draft.get('errors'))
            self.assertFalse(draft['saved'])
            self.assertEqual(draft['scenario']['unmatched'], 'passthrough')
            self.assertEqual(draft['scenario']['hosts'], ['uat-api.example.test'])

    def test_load_failure_uses_the_contracts_server_error_in_its_envelope(self):
        rule = self.reply('TC-12-01')
        self.assertEqual((rule['method'], rule['path']), ('GET', '/api/v2/shop/items'))
        body = json.loads(rule['responses'][0]['body'])
        self.assertEqual(rule['responses'][0]['status'], 502)
        self.assertEqual(set(body), {'success', 'data', 'message', 'code', 'details'})
        self.assertIs(body['success'], False)

    def test_server_list_starts_from_the_contracts_example(self):
        rule = self.reply('TC-12-02')
        self.assertEqual(json.loads(rule['responses'][0]['body'])['data'][0]['code'], 'hat')
        self.assertTrue(any('Edit it' in note for note in self.cases['TC-12-02']['draft']['review']))

    def test_reject_picks_the_error_code_the_case_describes(self):
        rule = self.reply('TC-12-03')
        self.assertEqual(rule['path'], '/api/v2/shop/{id}/buy')
        self.assertTrue(rule['path_template'])
        self.assertEqual(rule['responses'][0]['status'], 400)
        self.assertEqual(json.loads(rule['responses'][0]['body'])['code'], 6001)

    def test_timeout_waits_the_sandbox_maximum_and_says_so(self):
        reply = self.reply('TC-12-04')['responses'][0]
        self.assertEqual(reply['delay_ms'], 30000)
        self.assertTrue(any('at most 30 s' in note and '~10 s' in note for note in self.cases['TC-12-04']['draft']['review']))

    def test_without_a_contract_rows_are_listed_with_what_to_do(self):
        cases = tc.server_cases(self.ROWS[:1], None, 'Shop UAT')
        self.assertNotIn('draft', cases[0])
        self.assertIn('start_sandbox_recording', cases[0]['note'])

    def test_unrelated_case_gets_no_draft(self):
        cases = tc.server_cases([qc_row('TC-12-09', 'Profile photo fails', '1. Avatar error.')], {'files': [{'path': QC_PATH, 'text': CONTRACT}]}, 'Shop UAT')
        self.assertNotIn('draft', cases[0])
        self.assertIn('by hand', cases[0]['note'])


class McpTest(unittest.TestCase):
    def test_tool_is_registered(self):
        from scout_mobile.mcp_server import mcp
        self.assertIn('get_ticket_contract', {tool.name for tool in mcp._tool_manager.list_tools()})

    def test_tool_reports_gh_problems_instead_of_raising(self):
        from scout_mobile import mcp_server
        with patch.object(tc, 'read_contract', side_effect=tc.ContractError('gh is not signed in to GitHub.')):
            result = mcp_server.get_ticket_contract('AB-12')
        self.assertFalse(result['found'])
        self.assertIn('signed in', result['error'])

    def test_tool_leaves_full_text_out_by_default(self):
        from scout_mobile import mcp_server
        contract = {'ticket': 'AB-12', 'found': True, 'folders': ['x'], 'files': [{'path': QC_PATH, 'text': CONTRACT}], 'notice': tc.DATA_NOTICE}
        with patch.object(tc, 'read_contract', return_value=contract):
            short, full = mcp_server.get_ticket_contract('AB-12'), mcp_server.get_ticket_contract('AB-12', include_text=True)
        self.assertNotIn('text', short['files'][0])
        self.assertEqual(full['files'][0]['text'], CONTRACT)
        self.assertEqual(len(short['files'][0]['endpoints']), 3)

    def test_import_dry_run_report(self):
        from scout_mobile import mcp_server
        contract = {'ticket': 'AB-12', 'found': True, 'folders': ['04-api-contracts/ab-12-shop'], 'files': [{'path': QC_PATH, 'text': CONTRACT}], 'notice': tc.DATA_NOTICE}
        missing = {'ticket': 'CD-3', 'found': False, 'folders': [], 'files': [], 'message': 'No API contract for CD-3', 'notice': tc.DATA_NOTICE}
        rows = [*ServerCasesTest.ROWS, {**qc_row('TC-3-01', 'List fails to load', '1. Error.'), 'Story': 'cd-3'}]
        with patch.object(tc, 'read_contract', side_effect=lambda ticket: contract if ticket == 'AB-12' else missing):
            report = mcp_server._contract_report(['AB-12', 'CD-3'], rows, 'Shop UAT')
        self.assertEqual([(entry['ticket'], entry['found']) for entry in report['tickets']], [('AB-12', True), ('CD-3', False)])
        self.assertEqual(report['tickets'][1]['message'], 'No API contract for CD-3')
        drafts = {entry['tc_id']: 'draft' in entry for entry in report['server_dependent']}
        self.assertTrue(drafts['TC-12-01'])
        self.assertFalse(drafts['TC-3-01'])
        self.assertIn('validate_sandbox_scenario', report['next'])


if __name__ == '__main__':
    unittest.main()

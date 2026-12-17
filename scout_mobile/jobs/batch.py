"""What an unattended batch decides between cases: which to leave out, which to try again, and what to report.

A batch attempts every case. One that cannot be judged is set aside with a reason and never ends the batch.
"""
from __future__ import annotations
import json
import shutil
from typing import Any
import uuid
from ..contracts import skill_import
from ..core.config import ROOT
from ..contracts.execution_contract import validate_execution

MIN_FREE_BYTES = 2 * 1024 ** 3  # Recordings and screenshots of a long batch; a full disk loses results.

# Plain words for a run that ended without a verdict; the run's own notes carry the detail.
WHY = {
    'phone_dropped': 'The phone disconnected during the case (USB). Not rerun because it may have spent tickets.',
    'path_not_reached': 'Scout did not find the way to the screen this case checks.',
    'selector_missing': 'A control in the saved path was not on screen.',
    'model_unsure': 'Scout reached the screen but its AI was not sure enough to judge it.',
    'not_observable': 'The screen did not show what the case checks.',
    'evidence_incomplete': 'The run did not collect enough evidence.',
    'runner_error': 'The run ended with an error.',
    'spend_not_approved': 'The case needs tickets that were not approved.',
    'account_not_configured': 'The case needs an account that is not set.',
    'account_unverifiable': 'Scout could not verify the account.',
    'account_mismatch': 'The phone was signed in to another account.',
    'prerequisite_missing': 'The account or data the case needs was missing.',
    'execution_blocked': 'The starting conditions were not met, or a step was refused.',
    'needs_input': 'The app asked for text that Scout could not supply.',
    'cleanup_failed': 'The device was not left clean after the run.',
}
# A second attempt can change these. A Failed or Blocked case would only repeat itself.
RETRY = frozenset({'path_not_reached', 'selector_missing', 'model_unsure', 'not_observable', 'evidence_incomplete', 'runner_error'})


def free_bytes() -> int:
    return shutil.disk_usage(ROOT).free


def phone_warnings(state: str, stay_on: str, wakefulness: str, battery: int | None, charging: bool) -> list[str]:
    """What would stop an unattended Android batch part way: the phone locking, sleeping or going flat."""
    if state != 'device':
        return [f'The phone is not ready over USB ({state or "not connected"}). Plug it in, unlock it and allow USB debugging.']
    warnings = []
    if stay_on.strip() in {'', '0', 'null'}:
        warnings.append('The phone may lock during the batch. Turn on Developer options > Stay awake (screen stays on while charging).')
    if wakefulness and wakefulness != 'Awake':
        warnings.append('The phone screen is off. Wake and unlock it before starting.')
    if battery is not None and battery < 30 and not charging:
        warnings.append(f'The battery is at {battery}% and not charging. Use a cable that charges, or charge it first.')
    return warnings


def phone_readiness(serial: str, adb: str = 'adb') -> list[str]:
    """Read-only ADB checks of an Android phone before a batch. An unreadable value gives no warning."""
    import re, subprocess

    def run(*args: str) -> str:
        try:
            return subprocess.run([adb, '-s', serial, *args], capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.SubprocessError):
            return ''
    state = run('get-state').strip()
    if state != 'device':
        return phone_warnings(state, '', '', None, False)
    power = run('shell', 'dumpsys', 'power')
    battery = run('shell', 'dumpsys', 'battery')
    level = re.search(r'^\s*level: (\d+)', battery, re.M)
    charging = bool(re.search(r'^\s*(AC|USB|Wireless) powered: true', battery, re.M))
    wake = re.search(r'mWakefulness=(\w+)', power)
    return phone_warnings(state, run('shell', 'settings', 'get', 'global', 'stay_on_while_plugged_in'), wake.group(1) if wake else '',
                          int(level.group(1)) if level else None, charging)


def worth_retrying(outcome: dict[str, Any], spends: bool) -> bool:
    """Never repeat a case that may spend tickets: its first attempt may already have spent them."""
    return not spends and outcome['status'] in {'Inconclusive', 'Execution error'} and outcome.get('reason_code', 'runner_error') in RETRY


def why_not_judged(outcome: dict[str, Any]) -> str:
    return WHY.get(str(outcome.get('reason_code')), outcome.get('runner_error') or f'The run ended {outcome["status"]}.')


def report(cases: list[dict[str, Any]], outcomes: list[dict[str, Any]], unrun: dict[str, str]) -> dict[str, Any]:
    """Every case exactly once: passed, failed, or could not run, grouped by reason so one fix covers many cases."""
    by_case = {outcome['case_id']: outcome for outcome in outcomes}
    result: dict[str, Any] = {'total': len(cases), 'passed': [], 'failed': []}
    groups: dict[str, list[dict[str, Any]]] = {}
    for case in cases:
        outcome = by_case.get(case['id'])
        row = {'case_id': case['id'], 'title': case['title'], **({'run_id': outcome['run_id']} if outcome else {})}
        if outcome and outcome['status'] in {'Passed', 'Failed'}:
            result[outcome['status'].lower()].append(row)
        else:
            why = why_not_judged(outcome) if outcome else unrun.get(case['id'], 'The batch ended before this case.')
            groups.setdefault(why, []).append(row)
    result['could_not_run'] = [{'why': why, 'count': len(rows), 'cases': rows} for why, rows in sorted(groups.items(), key=lambda item: -len(item[1]))]
    result['counts'] = {'passed': len(result['passed']), 'failed': len(result['failed']), 'could_not_run': sum(len(rows) for rows in groups.values())}
    result['paths_saved'] = sum(bool(outcome.get('path_saved')) for outcome in outcomes)
    result['retried'] = sum('first_run_id' in outcome for outcome in outcomes)
    result['not_saved_to_dashboard'] = [outcome['run_id'] for outcome in outcomes if outcome.get('sync_error')]
    return result


def note_not_run(client, workspace_id: str, case_id: str, why: str) -> None:
    """Say on the case why it has not run. Cases that already have a run keep that instead."""
    if client.library(action='history', workspace=workspace_id, case_id=case_id, kind='runs', limit=1)['items']:
        return
    client.request('/api/notes', {'workspace_id': workspace_id, 'target_type': 'case', 'target_id': case_id, 'body': f'[Scout]\nNot run: {why}'})


def save_path(client, case: dict[str, Any], run_id: str, actor: str = '') -> str:
    """Keep the path of a first passing run, so the next run replays it. Returns '' when saved, else why not."""
    if (case.get('execution') or {}).get('actions'):
        return 'The case already has a path.'
    if case['platform'] != 'Android':
        return 'Saved paths need Android.'
    if not skill_import.saved_source(case.get('preconditions')):
        return 'Only imported cases get a path automatically.'
    trace = json.loads((ROOT / 'runner-output' / run_id / 'trace.json').read_text(encoding='utf-8'))
    draft = skill_import.draft_path(trace, case['app_id'])
    if draft['unsupported']:
        return draft['unsupported'][0]
    if not draft['execution']['actions']:
        return 'The run needed no steps.'
    saved = client.library(action='case', workspace=case['workspace_id'], case_id=case['id'])['case']
    if saved['revision'] != case['revision']:
        return 'The case was edited during the run.'
    conditions = dict(saved.get('starting_conditions') or {})
    if actor and skill_import.setup_needed(saved.get('preconditions')) and not skill_import.declares_setup(conditions, None):
        conditions['account_role'] = actor
    definition = skill_import.mark_explored(saved, run_id, starting_conditions=conditions, execution=validate_execution(draft['execution']))
    client.request('/api/case-authoring', {'workspace_id': case['workspace_id'], 'dry_run': False, 'items': [{
        'request_id': str(uuid.uuid5(skill_import.NAMESPACE, f'batch|{case["id"]}|{saved["revision"]}|{run_id}')),
        'id': case['id'], 'expected_revision': saved['revision'], 'case': definition}]})
    return ''

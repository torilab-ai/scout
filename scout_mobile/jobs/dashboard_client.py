"""Owner-scoped local dashboard APIs using the normal development sign-in flow."""
from __future__ import annotations
from http.cookiejar import CookieJar
import json
import mimetypes
from pathlib import Path
import re
import threading
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, build_opener, HTTPCookieProcessor, HTTPRedirectHandler
from urllib.error import HTTPError
import uuid

from ..core.config import ROOT
from ..contracts.log_bounds import bound_investigation_logs, bound_log_tail


def local_url(value: str) -> str:
    if not isinstance(value,str):
        raise ValueError('A local dashboard URL is required.')
    url = urlsplit(value)
    if (url.scheme != 'http' or url.hostname not in {'localhost', '127.0.0.1', '::1'}
            or url.username or url.password or url.path not in {'', '/'} or url.query or url.fragment
            or url.port not in range(5173, 5190)):
        raise ValueError('Saved-library MCP tools require the local dashboard on port 5173–5189. Hosted authentication is not supported.')
    return value.rstrip('/')


class LocalRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).netloc != urlsplit(req.full_url).netloc or urlsplit(newurl).scheme != 'http':
            raise ValueError('The local dashboard redirected outside its origin. Sign in through the dashboard instead.')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class DashboardClient:
    def __init__(self, base_url: str):
        self.url = local_url(base_url)
        self.opener = build_opener(HTTPCookieProcessor(CookieJar()), LocalRedirect())
        self.lock = threading.RLock()

    def request(self, path, packet=None, *, data=None, content_type='application/json', method=None, headers=None):
        if not path.startswith('/api/'):
            raise ValueError('Dashboard request must target an API route.')
        if packet is not None:
            data = json.dumps(packet, ensure_ascii=False).encode()
        headers = {'Origin': self.url, 'Content-Type': content_type, **(headers or {})}
        with self.lock:
            for attempt in range(2):
                try:
                    with self.opener.open(Request(self.url+path, data=data, headers=headers, method=method), timeout=30) as response:
                        body = response.read(8_000_001)
                    if len(body) > 8_000_000:
                        raise ValueError('Dashboard response too large. Request a smaller page.')
                    return json.loads(body)
                except HTTPError as exc:
                    if exc.code == 401 and attempt == 0:
                        # Obtain the normal localhost development cookie, never inject
                        # owner headers or bypass a hosted authentication provider.
                        try:
                            with self.opener.open(self.url+'/signin-with-chatgpt?return_to=/api/health', timeout=10) as response:
                                response.read(4096)
                        except (OSError, ValueError):
                            raise ValueError('Local dashboard sign-in unavailable. These tools use local development authentication only.') from None
                        continue
                    try:
                        message = json.loads(exc.read(4096)).get('error', 'Dashboard request failed.')
                    except ValueError:
                        message = 'Dashboard request failed.'
                    raise ValueError(str(message)[:500]) from None
                except (OSError, UnicodeError):
                    raise ValueError('Local dashboard unavailable. Keep it running and retry.') from None
        raise ValueError('Sign in to the local dashboard to access the saved library.')

    def library(self, **params):
        return self.request('/api/library?'+urlencode({k:v for k,v in params.items() if v is not None}))

    def delete_test_case(self, workspace_id: str, case_id: str, expected_revision: int) -> dict:
        """Permanently delete a saved case and everything that belongs only to it.

        Removes its revisions, runs, evidence files, notes, checkpoint reviews, platform
        comparisons, scenario matrices, matrix batches and authoring records. The
        dashboard answers 409 when the case revision changed and 404 when not found.
        """
        workspace_id, case_id = str(uuid.UUID(workspace_id)), str(uuid.UUID(case_id))
        if isinstance(expected_revision, bool) or not isinstance(expected_revision, int) or expected_revision < 1:
            raise ValueError('expected_revision must be the positive revision you last read.')
        return self.request('/api/cases', {'id': case_id, 'workspace_id': workspace_id, 'revision': expected_revision}, method='DELETE')

    def clear_runs(self, workspace_id: str, case_id: str | None = None) -> dict:
        """Permanently delete run history for a workspace, or for one case when case_id is given.

        Removes runs (including scenario-matrix runs), their evidence files, run notes,
        checkpoint reviews, platform comparisons that used them, and matrix batches. Test
        cases, revisions, scenario matrices and case notes are kept. The dashboard answers
        404 when the workspace or case is not found. Returns
        {deleted_runs, deleted_evidence, deleted_batches}.
        """
        packet = {'workspace_id': str(uuid.UUID(workspace_id))}
        if case_id is not None:
            packet['case_id'] = str(uuid.UUID(case_id))
        return self.request('/api/runs', packet, method='DELETE')

    def upload(self, run_id: str, path: Path):
        if not path.stat().st_size or path.stat().st_size > 25*1024*1024:
            raise ValueError('Evidence files must be nonempty and at most 25 MB.')
        boundary = 'scout'+uuid.uuid4().hex
        mime = mimetypes.guess_type(path.name)[0] or 'application/json'
        data = (f'--{boundary}\r\nContent-Disposition: form-data; name="runId"\r\n\r\n{run_id}\r\n'
                f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{path.name}"\r\nContent-Type: {mime}\r\n\r\n').encode()
        return self.request('/api/evidence', data=data+path.read_bytes()+f'\r\n--{boundary}--\r\n'.encode(), content_type='multipart/form-data; boundary='+boundary)


def sync_run(client: DashboardClient, run_id: str, workspace_id: str) -> dict:
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', run_id):
        raise ValueError('Invalid local run ID.')
    folder = ROOT/'runner-output'/run_id
    if not (folder/'.saved-case.json').is_file() or not (folder/'result.json').is_file():
        raise ValueError('A completed saved-library run with its pinned definition is required.')
    result = json.loads((folder/'result.json').read_text())
    pinned = json.loads((folder/'.saved-case.json').read_text())
    if pinned['workspace_id'] != workspace_id or pinned['id'] != result['case_id'] or pinned['revision'] != result['revision']:
        raise ValueError('Run does not belong to this workspace and pinned revision.')
    body=_run_body(result,run_id,pinned['id'],pinned['revision'],'Scout import')
    if pinned.get('matrix'):
        body['matrix']=pinned['matrix']
    saved=client.request('/api/library',{'action':'save_run','workspace':workspace_id,'run':body})
    return _attach_evidence(client,saved['id'],folder,workspace_id)


TRACE_LIMIT = 190_000  # the dashboard refuses a run whose trace is over 200,000 characters (HTTP 413)


def fit_trace(trace: list[dict]) -> list[dict]:
    """Keep the uploaded trace under the dashboard's limit. The Jev audit on each step is nearly all of a long run's
    trace, and the whole audit is also uploaded as jev-output.json: drop the questions' text first, then the answers
    of the oldest steps. Steps, actions, screenshots and checkpoint results are always kept."""
    size = lambda: len(json.dumps(trace))
    if size() <= TRACE_LIMIT:
        return trace
    for entry in trace:
        if 'jev' in entry:
            questions = entry['jev']['request'].get('questions') or {}
            entry['jev']['request']['questions'] = sorted(questions) if isinstance(questions, dict) else []
            entry['jev']['trimmed'] = 'Question text left out to fit the dashboard; see jev-output.json.'
    for entry in trace:
        if size() <= TRACE_LIMIT:
            break
        if 'jev' in entry:
            entry['jev'] = {'trimmed': 'Jev audit left out to fit the dashboard; see jev-output.json.', 'latency_ms': entry['jev'].get('latency_ms')}
    for entry in trace:
        if size() <= TRACE_LIMIT:
            break
        for key in ('verification', 'starting_condition_results'):
            if key in entry:entry[key] = {'trimmed': 'Left out to fit the dashboard; see result.json.'}
    return trace


def _run_body(result: dict, run_id: str, case_id: str, revision: int, source: str) -> dict:
    trace=[]
    for step in result['steps']:
        entry={key:step[key] for key in ('step','operation','label','elapsed_ms','screenshot','verification','checkpoint_results','starting_condition_results') if key in step}
        if 'checkpoint_results' in entry:
            entry['checkpoint_results']=bound_investigation_logs(entry['checkpoint_results'])
        if step.get('jev'):
            audit=step['jev']
            entry['jev']={'request':{'model':audit['request'].get('model',''),'questions':audit['request'].get('questions',{})},'response':audit['response'],'latency_ms':audit['latency_ms']}
        trace.append(entry)
    trace=fit_trace(trace)
    return {'caseId':case_id,'revision':revision,'externalRunId':run_id,
          'status':result['status'],'build':result.get('build') or 'unknown','device':result.get('device') or 'unknown',
          'device_info':result.get('device_info',{}),'app_logs':bound_log_tail(result.get('app_logs','')),
          'notes':result.get('notes') or 'No runner notes.','source':source,'trace':trace}


def _attach_evidence(client: DashboardClient, dashboard_run_id: str, folder: Path, workspace_id: str) -> dict:
    evidence=client.request('/api/evidence?'+urlencode({'run_id':dashboard_run_id}))
    existing={e['name'] for e in evidence}
    uploaded,failed=[],[]
    for file in sorted(folder.iterdir()):
        from ..contracts.evidence import allowed
        if not allowed(folder,file.name):
            continue
        if file.name in existing:
            continue
        try:
            client.upload(dashboard_run_id,file)
            uploaded.append(file.name)
        except (OSError, ValueError):
            failed.append(file.name)
    return {'dashboard_run_id':dashboard_run_id,'uploaded_evidence':uploaded,'evidence_failures':failed,
            'dashboard_url':client.url+'/?'+urlencode({'workspace':workspace_id,'run':dashboard_run_id})}


# A run without a saved case is filed under one made from its result, reused while these fields match.
# dashboard/app/workspace.tsx (saveScoutResult) applies the same rule to a manual Refresh.
_CASE_IDENTITY = ('workspace_id', 'platform', 'project', 'app_id', 'suite', 'title', 'goal', 'steps', 'expected', 'assertion_text',
                  'checkpoints', 'starting_conditions', 'sandbox', 'execution')


def _compact(value):
    """Drop empty values, so a default the dashboard filled in equals one the runner left out."""
    if isinstance(value, dict):
        return {key: kept for key, item in value.items() if (kept := _compact(item)) not in (None, '', [], {}, False)}
    if isinstance(value, list):
        return [_compact(item) for item in value]
    return value.strip() if isinstance(value, str) else value


def _workspace_for(client: DashboardClient, project: str) -> str:
    items = client.library(action='workspaces', limit=50)['items']
    named = [item for item in items if item['name'].casefold() == project.casefold()]
    if len(named) == 1:
        return named[0]['id']
    if len(items) == 1:
        return items[0]['id']
    # A project usually lives inside a workspace ("AI Avatar" in "Twomi UAT"): file the run where that project's cases are.
    holding = [item['id'] for item in items if project.strip()
               and client.library(action='suites', workspace=item['id'], project=project, limit=1)['items']]
    if len(holding) == 1:
        return holding[0]
    raise ValueError('Choose a workspace: the project name matches none of the dashboard workspaces or their projects. Use sync_run_result with a workspace_id.')


def sync_local_run(client: DashboardClient, run_id: str, workspace_id: str | None = None) -> dict:
    """Save a finished driver, prompt or exported-case run and its evidence. Safe to repeat."""
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', run_id):
        raise ValueError('Invalid local run ID.')
    folder = ROOT/'runner-output'/run_id
    if (folder/'.saved-case.json').is_file() or not (folder/'result.json').is_file():
        raise ValueError('A finished run without a pinned saved case is required.')
    result = json.loads((folder/'result.json').read_text(encoding='utf-8'))
    if result.get('covered_cases'):
        reply = {'covered_cases': _sync_covered(client, run_id, folder, result, workspace_id)}
        # The session is filed on its own only when it also had a required check of its own: optional extras alone
        # cannot make a case (one checkpoint must be required), and they stay in this run's local result.
        if any(item.get('required') for item in result.get('checkpoints') or []):
            return {**reply, **_sync_session(client, run_id, folder, result, workspace_id)}
        if result.get('checkpoints'):
            reply['note'] = "The session's own optional checks stay in the local result; only the cases' results were filed."
        return reply
    return _sync_session(client, run_id, folder, result, workspace_id)


def _sync_covered(client: DashboardClient, run_id: str, folder: Path, result: dict, workspace_id: str | None) -> list[dict]:
    """One run per saved case a driver session covered. The dashboard refuses a case edited since the session began."""
    saved = []
    steps = [step for step in result['steps'] if step.get('operation') != 'VERIFY_CHECKPOINTS']
    last = max((step['step'] for step in steps), default=-1)
    for case in result['covered_cases']:
        row = {'case_id': case['case_id'], 'title': case['title'], 'status': case['status']}
        if workspace_id and case['workspace_id'] != workspace_id:
            continue
        mine = [step for step in steps if step.get('operation') != 'CHECK' or step.get('case_id') in (None, case['case_id'])]
        mine.append({'step': last+1, 'operation': 'VERIFY_CHECKPOINTS', 'elapsed_ms': result.get('elapsed_ms', 0),
                     'checkpoint_results': case['checkpoint_results'], 'screenshot': None})
        body = _run_body({**result, 'steps': mine, 'status': case['status'], 'notes': case['notes']}, f"{run_id}-{case['case_id'][:8]}-v{case['revision']}",
                         case['case_id'], case['revision'], 'Driver session')
        try:
            run = client.request('/api/runs', body)
            if run.get('duplicate'):row['already_recorded'] = True
            row.update(_attach_evidence(client, run['id'], folder, case['workspace_id']))
        except (OSError, ValueError, KeyError) as exc:
            row['sync_error'] = f'Result kept locally; retry sync_run_result. {exc}'[:300]
        saved.append(row)
    return saved


def record_session_on_case(client: DashboardClient, run_id: str, case: dict, checks: dict[str, str]) -> dict:
    """Record a finished driver session on a saved case, from the verdicts Scout gave during that session.

    `checks` maps the case's checkpoint IDs to the session's check IDs. A verdict counts only when the session checked
    exactly what the case's current revision asks; nothing is taken from the caller's word.
    """
    folder = ROOT/'runner-output'/run_id
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', run_id) or not (folder/'result.json').is_file():
        raise ValueError('That session has no result on this computer.')
    result = json.loads((folder/'result.json').read_text(encoding='utf-8'))
    if not str(result.get('case_id') or '').startswith('driver-'):
        raise ValueError('Only a driver session can be recorded on a saved case.')
    if result.get('platform') != case['platform'] or result.get('package') != case['package']:
        raise ValueError('That session tested a different platform or app.')
    seen = {item['id']: item for item in result.get('checkpoint_results', [])}
    points = {item['id'] for item in case['checkpoints']}
    unknown = [f'{key}→{value}' for key, value in checks.items() if key not in points or value not in seen]
    if unknown:
        raise ValueError('Unknown checkpoint or session check: ' + ', '.join(unknown)[:300])
    results = []
    for point in case['checkpoints']:
        item, reason = seen.get(checks.get(point['id'], '')), 'The session did not check this.'
        if item and (item['method'], item['expected'], item.get('state')) != (point['method'], point['expected'], point.get('state')):
            item, reason = None, 'The session checked something different from what the case asks now.'
        elif item and item.get('since'):
            item, reason = None, 'The session checked a time label, which the case does not describe.'
        elif item and point['method'] == 'text_absent':
            item, reason = None, 'Absence cannot be confirmed afterwards: the session did not record which screen it was on.'
        results.append({**point, **({key: item[key] for key in ('verdict', 'confidence', 'reason', 'evidence_steps', 'observed')} if item
                                    else {'verdict': 'not_reached', 'confidence': 0.0, 'reason': reason, 'evidence_steps': [], 'observed': ''})})
    if all(item['verdict'] == 'not_reached' for item in results):
        raise ValueError('None of those checks matches the case: ' + '; '.join(f"{item['id']}: {item['reason']}" for item in results)[:400])
    required = [item['verdict'] for item in results if item['required']]
    status = 'Failed' if 'violated' in required else 'Passed' if set(required) == {'satisfied'} else 'Inconclusive'
    note = (f"Recorded afterwards from driver session {run_id}: the host chose the actions; these are the verdicts Scout gave in that session, "
            f"kept only where they match this case's checkpoints (v{case['revision']}). The case's starting conditions were not checked by Scout.")
    row = {'case_id': case['id'], 'workspace_id': case['workspace_id'], 'revision': case['revision'], 'title': case['title'], 'status': status,
           'notes': note, 'checkpoint_results': results}
    reply = _sync_covered(client, run_id, folder, {**result, 'covered_cases': [row]}, None)[0]
    return {**reply, 'checkpoints': [{key: item[key] for key in ('id', 'verdict', 'reason')} for item in results]}


def _sync_session(client: DashboardClient, run_id: str, folder: Path, result: dict, workspace_id: str | None) -> dict:
    run_case = str(result.get('case_id') or '')
    source = 'Driver session' if run_case.startswith('driver-') else 'Prompt run' if run_case.startswith('prompt-') else 'Scout import'
    cases = client.request('/api/cases')
    case = next((item for item in cases if item['id'] == run_case), None)
    if case:
        if workspace_id and case['workspace_id'] != workspace_id:
            raise ValueError('Run does not belong to this workspace.')
        if case['revision'] != result.get('revision'):
            raise ValueError('The test case was revised after this run. Export and run its current revision.')
        workspace_id = case['workspace_id']
    else:
        workspace_id = workspace_id or _workspace_for(client, str(result.get('project') or ''))
        wanted = {'workspace_id': workspace_id, 'platform': result.get('platform') or 'Android', 'project': result.get('project') or 'General',
                  'app_id': result.get('package') or '', 'suite': result.get('suite') or 'Prompt runs', 'ticket_key': result.get('ticket_key') or '',
                  'title': (result.get('case_title') or 'Prompt-driven test')[:160], 'goal': result.get('goal') or 'Run initiated from an assistant prompt.',
                  'preconditions': result.get('preconditions') or 'Executed from a prompt-driven MCP request.',
                  'steps': result.get('case_steps') or 'See the run trace.', 'expected': result.get('expected_result') or 'Review the run evidence.',
                  'assertion_text': result.get('expected_text') or '', 'checkpoints': result.get('checkpoints') or [],
                  'starting_conditions': result.get('starting_conditions') or {}, 'sandbox': result.get('sandbox_scenario'),
                  'execution': (result.get('execution') or {}).get('definition')}
        case = next((item for item in cases if all(_compact(item.get(key)) == _compact(wanted[key]) for key in _CASE_IDENTITY)), None)
        if not case:
            case = client.request('/api/cases', wanted, headers={'X-Scout-Contract': '2'})
    saved = client.request('/api/runs', _run_body(result, run_id, case['id'], case['revision'], source))
    return _attach_evidence(client, saved['id'], folder, workspace_id)

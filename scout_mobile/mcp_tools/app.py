"""The Scout MCP server object, its tool registration, and helpers several tool groups share."""
from __future__ import annotations

from contextlib import nullcontext
from datetime import datetime
import json
from pathlib import Path
import re
import time
import uuid
from threading import Lock, RLock
from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field
from urllib.parse import quote
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from mcp.server.fastmcp import FastMCP
from ..runner.agent import Agent, RunConfig
from ..core.config import ROOT, load_local_env, getenv
from ..jobs.dashboard_runtime import ensure_dashboard
from ..devices.inventory import connected
from ..core.branding import PRODUCT_NAME
from ..runner.capabilities import capabilities
from ..jobs import library_sessions
from ..contracts import skill_import


mcp = FastMCP(PRODUCT_NAME, instructions=skill_import.INSTRUCTIONS)


_register_tool = mcp.tool


def _workspace_scoped_tool(*args: Any, **kwargs: Any):
    """Every tool that takes workspace_id runs inside that workspace (scope.py): its setup blocks, actors and pinned
    accounts are that workspace's own, never another project's."""
    import functools
    import inspect
    from ..core import scope
    register = _register_tool(*args, **kwargs)
    def decorate(fn):
        signature = inspect.signature(fn)
        if 'workspace_id' not in signature.parameters:
            return register(fn)
        @functools.wraps(fn)
        def scoped(*call_args: Any, **call_kwargs: Any):
            bound = signature.bind_partial(*call_args, **call_kwargs)
            with scope.using(str(bound.arguments.get('workspace_id') or '')):
                return fn(*call_args, **call_kwargs)
        return register(scoped)
    return decorate


mcp.tool = _workspace_scoped_tool


EVIDENCE_FILES = {"result.json", "trace.json", "jev-output.json", "run-verification.json", "sandbox.json", "execution-evidence.json", "design-comparison.json"}


PENDING_MCP_RUNS: dict[str, dict[str, Any]] = {}


PENDING_MCP_RUNS_LOCK = RLock()


PENDING_MCP_RUN_TTL = 20 * 60


def _expire_pending_runs() -> None:
    now = time.monotonic()
    with PENDING_MCP_RUNS_LOCK:
        expired = [run_id for run_id, run in PENDING_MCP_RUNS.items() if now - run["updated"] > PENDING_MCP_RUN_TTL]
        for run_id in expired:
            run = PENDING_MCP_RUNS.pop(run_id)
            try:
                run["agent"]._continuation.close()
            except (AttributeError, RuntimeError):
                pass
            finally:run['agent'].lease.release()


def _drive_mcp_agent(agent: Agent, text: str | None = None) -> dict[str, Any]:
    device = agent.device
    try:
        agent.lease.acquire()
        agent.lease_managed=True
        with device.screen_recording(agent.output), device.suppress_credential_prompts(), (nullcontext() if agent.execution and agent.execution['lifecycle']['notification_policy']=='preserve' else device.suppress_notification_prompt(agent.config.package)):
            result = agent.run() if text is None else agent.resume_text(text)
        result=agent.finalize_evidence(result)
        if result.get("status")!="awaiting_input":agent.lease.release()
        return result
    except BaseException:
        if agent._continuation is not None:agent._continuation.close()
        try:device.close()
        finally:agent.lease.release()
        raise


AUTO_SYNC = False  # main() turns it on; imports and checks never write to the dashboard


def _sync_finished(run_id: str) -> dict[str, Any]:
    """Save an ended run to the dashboard. A failure never changes the run's own result."""
    from ..jobs.dashboard_client import sync_local_run
    try:
        return sync_local_run(_library_dashboard(), run_id)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {'sync_error': f'Result kept locally; retry sync_run_result. {exc}'[:500]}


def _mcp_agent_response(
    agent: Agent,
    result: dict[str, Any],
    *,
    project: str,
    title: str,
    prompt_run: bool,
    allow_consent: bool = True,
) -> dict[str, Any]:
    run_id = agent.output.name
    if result.get("status") == "awaiting_input":
        _expire_pending_runs()
        with PENDING_MCP_RUNS_LOCK:
            if run_id not in PENDING_MCP_RUNS and len(PENDING_MCP_RUNS) >= 16:
                raise ValueError("Too many Scout runs are waiting for text. Resume or abandon one before starting another.")
            session = PENDING_MCP_RUNS.setdefault(run_id, {
                "agent": agent,
                "project": project,
                "title": title,
                "prompt_run": prompt_run,
                "allow_consent": allow_consent,
                "lock": Lock(),
            })
            session["updated"] = time.monotonic()
        return {
            "status": "awaiting_input",
            "run_id": run_id,
            "project": project,
            "case_title": title,
            "next_tool": "enter_text",
            "text_request": result["text_request"],
            "checkpoint_results": list(agent.checkpoint_verdicts.values()),
            "starting_condition_results": list(agent.starting_condition_results),
            "screenshot": result.get("screenshot"),
            "expires_in_seconds": PENDING_MCP_RUN_TTL,
        }

    with PENDING_MCP_RUNS_LOCK:
        PENDING_MCP_RUNS.pop(run_id, None)
    response = {
        "run_id": run_id,
        "status": result["status"],
        "notes": result["notes"],
        "verification": result["verification"],
        "checkpoint_results": result.get("checkpoint_results", []),
        "starting_condition_results": result.get("starting_condition_results", []),
        "sandbox": result.get("sandbox"),
        "replay": result.get("replay"),
        "run_directory": str(agent.output),
        "result_file": str(agent.output / "result.json"),
        "trace_file": str(agent.output / "trace.json"),
        "jev_audit_file": str(agent.output / "jev-output.json"),
    }
    if AUTO_SYNC:
        response["dashboard"] = _sync_finished(run_id)
    if prompt_run:
        dashboard_url, dashboard_error = ensure_dashboard()
        response.update({
            "project": project,
            "case_source": "user prompt",
            "case_saved": False,
            "consent_authorized": allow_consent,
            "dashboard_url": f"{dashboard_url}?project={quote(project)}&syncRun={quote(run_id)}",
        })
        if dashboard_error:
            response["dashboard_start_error"] = dashboard_error
    return response


def _run_directory(run_id: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", run_id):
        raise ValueError("Invalid run_id.")
    root = (ROOT / "runner-output").resolve()
    directory = (root / run_id).resolve()
    if directory.parent != root or not directory.is_dir():
        raise ValueError("Run not found.")
    return directory


def _read_run_json(directory: Path, filename: str, fallback: Any) -> Any:
    path = directory / filename
    if not path.is_file():
        return fallback
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Could not read {filename} for this run.") from exc


def _select_device(adb: str, serial: str | None, platform: str = 'Android') -> str:
    devices = connected(platform, adb)
    if serial:
        if serial not in devices:
            raise ValueError(f"{platform} device {serial} is not connected and authorized.")
        return serial
    if len(devices) != 1:
        raise ValueError(f"Expected one connected {platform} device; found {len(devices)}. Pass serial explicitly.")
    return devices[0]


def _run_case(case: dict[str, Any], package: str, platform: str, serial: str | None, max_steps: int, adb: str | None,
              authorizations: dict[str, Any] | None, account_username: str, test_email: str, test_password: str,
              replay: Literal["heal", "strict"] = "heal") -> dict[str, Any]:
    adb_path = adb or getenv("ADB_PATH") or "adb"
    device_serial = _select_device(adb_path, serial, platform)
    output = ROOT / "runner-output" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    assertion = str(case.get("assertion_text", "")).strip()
    agent = Agent(
        RunConfig(
            package=package,
            serial=device_serial,
            test_case=case,
            authorizations=authorizations,
            account_username=account_username,
            output=output,
            adb=adb_path,
            max_steps=max_steps,
            timeout_seconds=180,
            expected_text=assertion,
            test_email=test_email,
            test_password=test_password,
            mcp_host_text=True,
            replay=replay,
        )
    )
    result = _drive_mcp_agent(agent)
    return _mcp_agent_response(agent, result, project=str(case.get("project", "General")), title=str(case.get("title", "")), prompt_run=False)


class CheckpointInput(BaseModel):
    """One independently observable acceptance criterion."""
    model_config = ConfigDict(extra='forbid', strict=True)
    id: str = Field(pattern=r'^[A-Za-z0-9_-]{1,40}$', description='Unique stable checkpoint identifier.')
    expected: str = Field(min_length=1, max_length=1000, description='Observable expectation, or literal text for text methods.')
    scope: Literal['during_run', 'final'] = Field(description='At least once during execution, or only the final observation.')
    required: bool = Field(description='Whether this checkpoint must be satisfied for the case to pass.')
    method: Literal['classification', 'text_present', 'text_absent', 'text_matches', 'control_state']
    state: Literal['enabled', 'disabled', 'checked', 'unchecked', 'absent'] | None = Field(default=None, description='control_state only: required state of the control whose exact label is in expected. absent means no control has that label, needs scope final, and counts only when another final check proves the screen.')


class StartingConditionsInput(BaseModel):
    """Checks on the opening app screen before test actions."""
    model_config = ConfigDict(extra='forbid', strict=True)
    account: str = Field(default='', max_length=160, description='Literal visible account identifier or $SCOUT_TEST_EMAIL for the local test email.')
    login_state: Literal['any', 'signed_in', 'signed_out'] = 'any'
    app_version: str = Field(default='', max_length=120, description='Exact installed app version.')
    required_data: list[str] = Field(default_factory=list, max_length=8, description='Text values visible on the opening app screen.')
    account_role: str = Field(default='', pattern=r'^[a-z0-9_-]{0,40}$', description='Label for the kind of account this case needs. A run without a username is Blocked, and a REQUIRE action with require_account must verify it on screen.')
    account_username: str = Field(default='', max_length=161, description='Visible username this case needs. A username given when starting the run overrides it. Never an email or password.')


def _bridge_request(path: str, packet: dict | None = None) -> dict[str, Any]:
    load_local_env()
    from ..jobs.dashboard_runtime import _ensure_bridge
    error = _ensure_bridge()
    if error:
        raise ValueError(error)
    port = int(getenv('SCOUT_LOCAL_RUNNER_PORT', '8765'))
    request = Request(f'http://127.0.0.1:{port}' + path,
                      data=json.dumps(packet).encode() if packet is not None else None,
                      headers={'Origin': 'http://localhost:5173', 'Content-Type': 'application/json'})
    try:
        with urlopen(request, timeout=20) as response:
            return json.load(response)
    except HTTPError as exc:
        try:
            message = json.loads(exc.read()).get('error', 'Local runner request failed.')
        except ValueError:
            message = 'Local runner request failed.'
        raise ValueError(message) from None
    except (URLError, OSError):
        raise ValueError('The local runner bridge is unavailable. Restart it and try again.') from None


_LIBRARY_CLIENTS: dict[str, Any] = {}


_LIBRARY_CLIENT_LOCK = RLock()


def _library_dashboard():
    from ..jobs.dashboard_client import DashboardClient
    load_local_env()
    url, _error = ensure_dashboard()
    with _LIBRARY_CLIENT_LOCK:
        if url not in _LIBRARY_CLIENTS:
            _LIBRARY_CLIENTS[url] = DashboardClient(url)
        return _LIBRARY_CLIENTS[url]


def _covered_cases(case_ids: list[str], platform: str, package: str) -> list[dict[str, Any]]:
    """Pin the saved cases a driver session will record results for."""
    saved = {case['id']: case for case in _library_dashboard().request('/api/cases')}
    covers = []
    for case_id in dict.fromkeys(case_ids):
        case = saved.get(case_id)
        if case is None:raise ValueError(f'No saved case has ID {case_id}.')
        if case['platform'] != platform or (case['app_id'] and case['app_id'] != package):
            raise ValueError(f"{case['title']} is for {case['platform']} {case['app_id']}, not this session's app.")
        if not case['checkpoints']:raise ValueError(f"{case['title']} has no checkpoints to check.")
        execution = case.get('execution') or {}
        if case.get('sandbox') or execution.get('temporal_assertions') or execution.get('media_assertions'):
            raise ValueError(f"{case['title']} needs network fixtures or timed or media assertions, which a driver session does not provide.")
        conditions = case.get('starting_conditions') or {}
        covers.append({'id': case['id'], 'workspace_id': case['workspace_id'], 'revision': case['revision'], 'title': case['title'],
                       'platform': platform, 'package': package,
                       'checkpoints': [{key: item[key] for key in ('id', 'expected', 'scope', 'required', 'method', 'state') if item.get(key) is not None}
                                       for item in case['checkpoints']],
                       'has_starting_conditions': any(value not in (None, '', [], {}, False, 'any') for value in conditions.values())})
    return covers


def _start_library_session(packet: dict, request_id: str | None, path: str = '/library-sessions'):
    request_id=str(uuid.UUID(request_id)) if request_id else str(uuid.uuid4())
    packet['request_id']=request_id
    packet['client_capabilities']=capabilities()
    try:
        return _bridge_request(path,packet)
    except ValueError as exc:
        raise ValueError(f'{exc} Start request_id: {request_id}. For an unknown start outcome, inspect get_run_progress(session-{uuid.UUID(request_id).hex}) before retrying with the same request_id.') from None


def _suite_cases(client, workspace_id: str, project: str, suite: str, platform: str,
                 case_ids: list[str] | None) -> list[dict[str, Any]]:
    """The suite's cases for one platform, in run order: case_ids' order, else title/ID order."""
    if case_ids is not None and (not 1<=len(case_ids)<=library_sessions.MAX_BATCH_CASES or len(set(case_ids))!=len(case_ids)):
        raise ValueError(f'Select 1–{library_sessions.MAX_BATCH_CASES} unique case IDs in execution order.')
    available=[]
    cursor=None
    while True:
        page=client.library(action='cases',workspace=workspace_id,project=project,suite=suite,
                            platform=platform,limit=50,cursor=cursor)
        available.extend(page['items'])
        cursor=page['next_cursor']
        if not cursor:break
        if len(available)>library_sessions.MAX_BATCH_CASES:
            if case_ids is None:raise ValueError(f'Suite exceeds {library_sessions.MAX_BATCH_CASES} cases. Select an explicit subset.')
            # Fetch only selected definitions rather than truncate a larger suite.
            available=[client.library(action='case',workspace=workspace_id,case_id=i)['case'] for i in case_ids]
            break
    if case_ids is not None:
        lookup={c['id']:c for c in available}
        if any(i not in lookup for i in case_ids):raise ValueError('Selected cases must belong to this suite and platform.')
        chosen=[lookup[i] for i in case_ids]
        if any(c['project']!=project or c['suite']!=suite or c['platform']!=platform for c in chosen):
            raise ValueError('Selected cases must belong to this suite and platform.')
    else:chosen=sorted(available,key=lambda c:(c['title'],c['id']))
    if not chosen:raise ValueError(f'No saved {platform} cases match this suite.')
    return chosen


def _start_batch(packet: dict[str, Any], request_id: str | None) -> dict[str, Any]:
    """Start a run that never stops for one case. Its own path makes an outdated bridge refuse it."""
    try:
        return _start_library_session({**packet, 'keep_going': True}, request_id, '/batch-sessions')
    except ValueError as exc:
        if 'Not found' in str(exc):
            raise ValueError('The running Scout bridge is older than this feature. Stop it (python -m scout_mobile.local_server), then retry.') from None
        raise


def _run_tools_in_threads() -> None:
    """FastMCP calls a plain `def` tool on its event loop, so one slow device call held every other request (a
    second agent's calls, pings, cancellations) until it returned. Run each one in a worker thread instead; the
    driver's per-session locks and the device lease keep calls on one phone in order."""
    import anyio.to_thread
    from functools import wraps

    from ..contracts.reply_size import compact_reply

    def threaded(fn):
        @wraps(fn)
        async def call(**kwargs):
            # Every reply stays in the host's context: saved paths go out without their default-valued fields.
            return compact_reply(await anyio.to_thread.run_sync(lambda: fn(**kwargs)))
        return call

    for tool in mcp._tool_manager.list_tools():
        if not tool.is_async:
            tool.fn, tool.is_async = threaded(tool.fn), True

"""MCP tools: setup blocks."""
from __future__ import annotations

import json
import re
from typing import Any, Literal
from ..contracts.app_alias import canonical
from ..core.config import load_local_env
from ..contracts import setup_blocks
from .app import _library_dashboard, _run_case, _run_directory, mcp
from .cases import draft_typed_path


@mcp.tool()
def save_setup_block(block: dict[str, Any], expected_revision: int = 0, workspace_id: str = '') -> dict[str, Any]:
    """Save a reusable setup block: a named typed-action sequence for one app (package) and platform that saved cases
    start from with {"id":"setup","operation":"USE_BLOCK","package":<package>,"block":<name>,"params":{...}} in their
    execution actions. block = {name, platform, package, starts_from, ends_on, description, params:[{name, description, default?, choices?}],
    actions:[typed actions as in a case execution, all in the block's package]}. Write {{param}} in an action's text,
    wait_text, require_text, require_absent, reason or selector text; add "when":{"param":..,"equals":[..]} (or
    not_equals) to keep an action only for some values. PURCHASE_ENTRY and USE_BLOCK are not allowed inside a block.
    starts_from says where it can start, ends_on the screen and state it leaves and ends_on_text a literal text visible
    there (all required); after names the block that must run just before it ('' if it starts on its own). controls
    lists the control labels seen on the ends_on screen (from the snapshot), so test design names real controls in the
    steps after the block; runs never read it. Every save rewrites the app's MAP.md next to the blocks, which
    generate-test-cases reads to fill a case's Setup column.
    expected_revision is 0 for a new block, else the revision you read; every save adds a revision and every case
    that uses the block runs the new one from its next run. Saving identical content changes nothing. Never executes.
    """
    return setup_blocks.save(block, expected_revision)


@mcp.tool()
def list_setup_blocks(package: str | None = None, platform: Literal['Android', 'iOS'] | None = None, query: str | None = None, workspace_id: str = '',
                      case_id: str | None = None) -> dict[str, Any]:
    """List the setup blocks in this checkout's setup-blocks folder (shared through git), latest revision of each:
    name, starts_from, ends_on, params, revision, fingerprint and action count. Filter by app package, platform, or
    query (text in the name, description, starts_from or ends_on, e.g. "Step 3"). Check here before exploring a path
    to a screen: chain blocks whose ends_on matches the next block's starts_from. With a package, `app_notes` is that
    app's NOTES.md beside its blocks: what earlier runs learned about its screens, waits and builds (read it before
    driving the app, and add what your run teaches). Never executes.
    Pass case_id (with workspace_id) to read only what that saved case needs: its app's blocks, with the ones Jev
    judges its setup passes through (and their `after` chains, and any it already uses) in full, and the rest under
    other_blocks by name and end screen. If Jev is unavailable every block is listed."""
    if case_id:
        case = _library_dashboard().library(action='case', workspace=workspace_id, case_id=case_id)['case']
        package, platform = package or case.get('app_id'), platform or case.get('platform')
    reply: dict[str, Any] = {'blocks': setup_blocks.list_blocks(platform, package, query)}
    if case_id:
        from ..judge.block_picker import pick
        reply.update(pick(case, reply['blocks']))
    if package:
        notes = [setup_blocks.store() / plat / canonical(package) / 'NOTES.md' for plat in ([platform] if platform else ['Android', 'iOS'])]
        found = [path for path in notes if path.is_file()]
        if found:reply['app_notes'] = found[0].read_text()[:20000]
    return reply


@mcp.tool()
def get_setup_block(name: str, package: str, platform: Literal['Android', 'iOS'] = 'Android', revision: int | None = None,
                    params: dict[str, str] | None = None, workspace_id: str = '') -> dict[str, Any]:
    """Read a setup block, its latest revision unless revision is given (a run records the revision it used). Pass
    params to preview the actions a case using those params would run, with their expanded IDs. Never executes."""
    block = setup_blocks.load(platform, package, name, revision)
    if params is None:
        return {'block': block, 'chain': setup_blocks.chain(platform, package, name)}
    preview, records = setup_blocks.expand({'schema_version': 2, 'required_capabilities': ['setup_blocks'], 'actions': [
        {'id': 'setup', 'operation': 'USE_BLOCK', 'package': package, 'block': name, 'params': params}]}, platform,
        lambda *_: block)
    return {'block': block, 'expanded_actions': preview['actions'], 'required_capabilities': preview['required_capabilities'], 'expansion': records[0]}


def _block_run_case(name: str, package: str, platform: str, params: dict[str, dict[str, str]] | None,
                    shared_params: dict[str, str] | None, project: str) -> dict[str, Any]:
    """An unsaved case that runs `name` after its after-chain and passes only when the block's ends_on_text is visible."""
    names = setup_blocks.chain(platform, package, name)
    params = params or {}
    unknown = sorted(set(params) - set(names))
    if unknown:
        raise ValueError(f'params names {unknown[0]!r}, which is not in the chain {" -> ".join(names)}.')
    actions = []
    for block_name in names:
        declared = {p['name'] for p in setup_blocks.load(platform, package, block_name)['params']}
        given = {k: v for k, v in (shared_params or {}).items() if k in declared} | params.get(block_name, {})
        actions.append({'id': block_name, 'operation': 'USE_BLOCK', 'package': package, 'block': block_name, 'params': given})
    execution = {'schema_version': 2, 'required_capabilities': ['setup_blocks'], 'actions': actions, 'finish': 'verify', 'timeout_seconds': 900}
    expanded, records = setup_blocks.expand(execution, platform)
    target = setup_blocks.load(platform, package, name)
    values = records[-1]['params']
    fill = lambda text: setup_blocks.PLACEHOLDER.sub(lambda m: values.get(m.group(1).strip(), m.group(0)), text)
    return {'id': f'setup-block-{name}', 'revision': 1, 'platform': platform, 'app_id': package, 'project': project,
            'suite': 'Setup blocks', 'title': f'Setup block: {name}', 'goal': f'Reach {fill(target["ends_on"])}',
            'steps': 'Run the setup blocks ' + ' -> '.join(names) + '.', 'expected': fill(target['ends_on']),
            'assertion_text': fill(target['ends_on_text']), 'execution': execution}


@mcp.tool()
def run_setup_block(name: str, package: str, serial: str, platform: Literal['Android', 'iOS'] = 'Android',
                    params: dict[str, dict[str, str]] | None = None, shared_params: dict[str, str] | None = None,
                    account_username: str = '', project: str = 'Setup blocks', dry_run: bool = False, workspace_id: str = '') -> dict[str, Any]:
    """Run one setup block on a device as a smoke test, after the blocks its `after` chain needs, and check that the
    block's ends_on_text is visible at the end: Passed means the saved path still reaches its screen, Failed or Blocked
    names the action that broke (its ID is <block>.<action>). params maps a block name to its params; shared_params
    (e.g. {"name": "Mio"}) goes to every block in the chain that declares that param. Pass account_username when a
    block checks the account. Runs synchronously on the chosen device (pass its serial; never guess between devices),
    and the run is saved like any MCP run under `project`. dry_run=True returns the case and the expanded actions
    without touching the device. To check a whole app, call it for every block in list_setup_blocks, leaves first.
    """
    case = _block_run_case(name, package, platform, params, shared_params, project)
    if dry_run:
        expanded, records = setup_blocks.expand(case['execution'], platform)
        return {'dry_run': True, 'case': case, 'expanded_actions': expanded['actions'], 'blocks': records}
    load_local_env()
    return _run_case(case, package, platform, serial, 40, None, None, account_username, '', '')


@mcp.tool()
def draft_setup_block(exploration_run_id: str, name: str, description: str = '', texts: list[str] | None = None,
                      params: dict[str, str] | None = None, first_step: int | None = None, last_step: int | None = None, workspace_id: str = '') -> dict[str, Any]:
    """Draft a setup block from a local exploration or driver-session run, like draft_typed_path. Pass the text typed in
    the run, in order, as texts; first_step/last_step keep only that part of the run; params maps a param name to the
    value seen in the run (e.g. {"style": "Anime", "name": "Mio"}), which becomes {{style}} wherever it appears in the
    actions' text. Returns the draft, review notes, unsupported steps and any validation error. Never saves or
    executes: review it (add REQUIRE steps, waits, defaults and choices; fill in starts_from, ends_on, ends_on_text and
    after), then save it with save_setup_block.
    """
    drafted = draft_typed_path(exploration_run_id, texts)
    run = json.loads((_run_directory(exploration_run_id) / 'result.json').read_text(encoding='utf-8'))
    def kept(action):
        if first_step is None and last_step is None:
            return True
        found = re.fullmatch(r'step_(\d+)', action['id'])
        return bool(found) and (first_step is None or int(found[1]) >= first_step) and (last_step is None or int(found[1]) <= last_step)
    actions = [a for a in drafted['execution']['actions'] if kept(a)]
    literals = dict(params or {})
    actions, notes = setup_blocks.parameterize(actions, literals)
    package = str(run.get('package'))
    review = list(drafted.get('review', [])) + notes
    if any(a['package'] != package for a in actions):
        review.append(f'Some steps acted outside {package}; a block acts only in its own package, so remove them.')
    draft = {'schema_version': 1, 'name': name, 'platform': 'Android', 'package': package, 'description': description,
             'starts_from': '', 'ends_on': '', 'ends_on_text': '', 'after': '',
             'params': [{'name': key, 'description': '', 'default': value, 'choices': []} for key, value in literals.items()],
             'actions': actions}
    try:
        setup_blocks.validate_block(draft)
        error = None
    except ValueError as problem:
        error = str(problem)
    return {'block': draft, 'review': review, 'unsupported': drafted.get('unsupported', []), 'validation_error': error, 'saved': False}

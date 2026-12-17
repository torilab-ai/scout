"""Setup blocks: a named typed-action sequence saved once per app and platform, used by many saved cases.

A case's execution refers to a block with one action:

    {"id": "setup", "operation": "USE_BLOCK", "package": "com.example.app", "block": "create_step2", "params": {"style": "Anime"}}

The reference is checked when the case is saved (the block must exist and accept the params, and the case must still
be valid once expanded) and expanded when a run or a batch starts, so editing a block changes every case that uses it
from its next run. The expanded actions keep their block IDs behind the reference ID ("setup.tap_create"), and the run
records the block revision and fingerprint it used.

Blocks are files in the checkout, tracked by git so the whole team shares them: setup-blocks/<platform>/<package>/<name>/<revision>.json
(SCOUT_BLOCKS_DIR overrides the folder). Every revision is kept, so a run's recorded revision can be read back. Two people
saving the same revision on different branches produce the same new file name, which git reports as a conflict.
"""
from __future__ import annotations

import copy
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, ValidationError, model_validator

from .app_alias import canonical, rebase
from .config import ROOT
from .execution_contract import (ACTION_ID, BLOCK_NAME, ID, PACKAGE, PARAM_NAME, Action, Execution, Strict,
                                 action_features, fingerprint, validate_execution)

PLACEHOLDER = re.compile(r'\{\{\s*([^{}\s]*)\s*\}\}')
# Filled when the action runs, from the run itself, never declared: the username the run checks (require_account).
RUN_VALUES = frozenset({'account_username'})
# Params may appear only in text an action matches or types; never in operations, packages or numbers.
TEXT_FIELDS = ('text', 'wait_text', 'require_text', 'require_absent', 'reason', 'only_if_text')
SELECTOR_FIELDS = ('selector', 'destination')
# Purchase entries are declared per case, and blocks do not nest.
BLOCK_OPERATIONS = {'TAP', 'LONG_PRESS', 'BACK', 'SWIPE', 'DRAG', 'TAP_BURST', 'OBSERVE', 'BACKGROUND', 'TYPE_TEXT',
                    'CLEAR_TEXT', 'SUBMIT', 'REQUIRE', 'RESTART_APP'}


class BlockError(ValueError):
    pass


class Param(Strict):
    name: str = Field(pattern=PARAM_NAME)
    description: str = Field(default='', max_length=200)
    # A param without a default must be given by every case that uses the block.
    default: str | None = Field(default=None, max_length=200)
    choices: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode='after')
    def shape(self):
        if any(not c or len(c) > 200 for c in self.choices) or len(set(self.choices)) != len(self.choices):
            raise ValueError(f'Param {self.name}: choices must be unique, nonempty and at most 200 characters.')
        if self.choices and self.default is not None and self.default not in self.choices:
            raise ValueError(f'Param {self.name}: the default must be one of its choices.')
        return self


class When(Strict):
    """Keep the action only for some values of a param, e.g. a swipe that only Chibi needs."""
    param: str = Field(pattern=PARAM_NAME)
    equals: list[str] = Field(default_factory=list, max_length=20)
    not_equals: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode='after')
    def shape(self):
        if bool(self.equals) == bool(self.not_equals):
            raise ValueError('when needs exactly one of equals or not_equals.')
        return self


class Block(Strict):
    schema_version: Literal[1] = 1
    name: str = Field(pattern=BLOCK_NAME)
    platform: Literal['Android', 'iOS'] = 'Android'
    package: str = Field(pattern=PACKAGE)
    description: str = Field(default='', max_length=1000)
    # Where the block can start and the screen and state it leaves the app in, so a session can find the block for
    # the screen it needs and chain blocks (one block's ends_on is the next one's starts_from). {{param}} may appear.
    starts_from: str = Field(min_length=1, max_length=300)
    ends_on: str = Field(min_length=1, max_length=300)
    # Literal text visible once the block has reached ends_on ({{param}} allowed); run_setup_block checks it.
    ends_on_text: str = Field(min_length=1, max_length=240)
    # The block that must run immediately before this one ('' when it starts on its own), same platform and package.
    after: str = Field(default='', pattern=r'^(?:[a-z][a-z0-9_]{0,39})?$')
    params: list[Param] = Field(default_factory=list, max_length=20)
    # Labels of the controls seen on the ends_on screen, as a snapshot shows them, so test design can name real controls
    # in the steps that follow the block. Descriptive only: runs never read it.
    controls: list[str] = Field(default_factory=list, max_length=40)
    # What test cases call the ends_on screen ("step 2 Look", "Customize Info"), so an imported case whose Pre-condition
    # names one starts from this block. Descriptive only: runs never read it.
    screen_names: list[str] = Field(default_factory=list, max_length=10)
    # Typed actions as in a case's execution, with {{param}} in their text and an optional `when`.
    actions: list[dict[str, Any]] = Field(min_length=1, max_length=100)


def store() -> Path:
    """The current workspace's blocks (scope.py): each project keeps its own blocks, app notes and map."""
    from .scope import folder
    return folder(Path(os.environ.get('SCOUT_BLOCKS_DIR') or ROOT / 'setup-blocks'))


def _folder(platform: str, package: str, name: str) -> Path:
    if platform not in {'Android', 'iOS'} or not re.fullmatch(PACKAGE, package or '') or not re.fullmatch(BLOCK_NAME, name or ''):
        raise BlockError('Name a block by platform (Android or iOS), app package and block name.')
    return store() / platform / canonical(package) / name  # an alias ID reads the saved app's blocks


def _revisions(folder: Path) -> list[int]:
    return sorted(int(p.stem) for p in folder.glob('*.json') if p.stem.isdigit()) if folder.is_dir() else []


def _placeholders(value: str) -> list[str]:
    names = PLACEHOLDER.findall(value)
    if any(not re.fullmatch(PARAM_NAME, n) for n in names):
        raise BlockError('Write params as {{name}}, with a lowercase name.')
    return names


def _texts(action: dict[str, Any]):
    """(path, value) for every string in the action, so placeholders outside text fields can be refused."""
    for key, value in action.items():
        if isinstance(value, str):
            yield (key,), value
        elif isinstance(value, dict):
            for inner, item in value.items():
                if isinstance(item, str):
                    yield (key, inner), item


def _substitute(action: dict[str, Any], values: dict[str, str]) -> dict[str, Any]:
    out = copy.deepcopy(action)
    fill = lambda text: PLACEHOLDER.sub(lambda m: m.group(0) if m.group(1).strip() in RUN_VALUES and m.group(1).strip() not in values else values[m.group(1).strip()], text)
    for key in TEXT_FIELDS:
        if isinstance(out.get(key), str):
            out[key] = fill(out[key])
    for key in SELECTOR_FIELDS:
        if isinstance(out.get(key), dict):
            out[key] = {k: fill(v) if isinstance(v, str) else v for k, v in out[key].items()}
    return out


def _sample(param: dict[str, Any]) -> str:
    return param['default'] if param['default'] is not None else (param['choices'][0] if param['choices'] else 'x')


def validate_block(value: Any) -> dict[str, Any]:
    """Check a block on its own: action shapes, params declared and used, and the actions valid with sample values."""
    try:
        block = Block.model_validate(value).model_dump()
    except ValidationError as error:
        raise BlockError(str(error)) from None
    params = {p['name']: p for p in block['params']}
    if len(params) != len(block['params']):
        raise BlockError('Param names must be unique.')
    if any(not label.strip() or len(label) > 80 for label in block['controls']) or len(set(block['controls'])) != len(block['controls']):
        raise BlockError('controls must be unique, nonempty labels of at most 80 characters.')
    if any(len(name.strip()) < 3 or len(name) > 80 for name in block['screen_names']) or len({n.casefold() for n in block['screen_names']}) != len(block['screen_names']):
        raise BlockError('screen_names must be unique names of 3 to 80 characters.')
    used: set[str] = set()
    ids: set[str] = set()
    for index, raw in enumerate(block['actions']):
        where = f'Action {index + 1} ({raw.get("id", "?")})'
        if not isinstance(raw.get('id'), str) or not re.fullmatch(ID, raw['id']) or raw['id'] in ids:
            raise BlockError(f'{where}: every block action needs a unique id of letters, digits, _ and -.')
        ids.add(raw['id'])
        if raw.get('operation') not in BLOCK_OPERATIONS:
            raise BlockError(f'{where}: a block cannot use {raw.get("operation")!r}; purchase entries stay in the case and blocks do not nest.')
        if raw.get('package') != block['package']:
            raise BlockError(f'{where}: block actions act in the block\'s package {block["package"]}.')
        action = {k: v for k, v in raw.items() if k != 'when'}
        if 'when' in raw:
            try:
                when = When.model_validate(raw['when']).model_dump()
            except ValidationError as error:
                raise BlockError(f'{where}: {error}') from None
            if when['param'] not in params:
                raise BlockError(f'{where}: when names the undeclared param {when["param"]!r}.')
            choices = params[when['param']]['choices']
            if choices and not set(when['equals'] + when['not_equals']) <= set(choices):
                raise BlockError(f'{where}: when compares {when["param"]} with a value outside its choices.')
            used.add(when['param'])
        for path, text in _texts(action):
            names = _placeholders(text)
            if not names:
                continue
            if path[0] not in TEXT_FIELDS + SELECTOR_FIELDS:
                raise BlockError(f'{where}: params may appear only in text, wait_text, require_text, require_absent, reason and selectors, not in {".".join(path)}.')
            if set(names) & RUN_VALUES and path[0] not in SELECTOR_FIELDS:
                raise BlockError(f'{where}: {{{{account_username}}}} may appear only in a selector.')
            unknown = sorted(set(names) - set(params) - RUN_VALUES)
            if unknown:
                raise BlockError(f'{where}: undeclared param {unknown[0]!r}.')
            used.update(names)
        try:
            Action.model_validate(_substitute(action, {n: _sample(p) for n, p in params.items()}))
        except ValidationError as error:
            raise BlockError(f'{where}: {error}') from None
    for field in ('ends_on_text', 'ends_on', 'starts_from'):
        unknown = sorted(set(_placeholders(block[field])) - set(params))
        if unknown:
            raise BlockError(f'{field} uses the undeclared param {unknown[0]!r}.')
    used.update(_placeholders(block['ends_on_text']))  # the run check substitutes it too
    unused = sorted(set(params) - used)
    if unused:
        raise BlockError(f'Param {unused[0]!r} is declared but no action uses it.')
    return block


def block_fingerprint(block: dict[str, Any]) -> str:
    # An empty controls list is left out so blocks saved before the field keep their fingerprint.
    return fingerprint({k: block[k] for k in Block.model_fields if k in block and not (k in ('controls', 'screen_names') and not block[k])})


def load(platform: str, package: str, name: str, revision: int | None = None) -> dict[str, Any]:
    folder = _folder(platform, package, name)
    revisions = _revisions(folder)
    if not revisions:
        raise BlockError(f'No setup block {name!r} is saved for {package} on {platform}. Save it with save_setup_block first.')
    chosen = revisions[-1] if revision is None else revision
    if chosen not in revisions:
        raise BlockError(f'Setup block {name!r} has no revision {revision}.')
    block = json.loads((folder / f'{chosen}.json').read_text(encoding='utf-8'))
    # Asked for by an alias ID (apps.json): the same block, acting in the ID that was asked for.
    return rebase(block, block['package'], package) if canonical(package) == block['package'] != package else block


def save(value: Any, expected_revision: int = 0) -> dict[str, Any]:
    """Save a new revision. expected_revision is 0 for a new block, else the revision being replaced."""
    if isinstance(value, dict) and canonical(value.get('package')) != value.get('package'):
        value = rebase(value, value['package'], canonical(value['package']))  # saved once, under the app's saved ID
    block = validate_block(value)
    folder = _folder(block['platform'], block['package'], block['name'])
    revisions = _revisions(folder)
    current = revisions[-1] if revisions else 0
    if expected_revision != current:
        raise BlockError(f'Setup block {block["name"]!r} is at revision {current}, not {expected_revision}. Read it again before saving.')
    if block['after']:
        names = chain(block['platform'], block['package'], block['after'])
        if block['name'] in names:
            raise BlockError(f'after would make a loop: {" -> ".join(names)} -> {block["name"]}.')
    previous = load(block['platform'], block['package'], block['name']) if current else None
    if previous and previous['fingerprint'] == block_fingerprint(block):
        write_map(block['platform'], block['package'])
        return {**previous, 'unchanged': True}
    record = {**block, 'revision': current + 1, 'fingerprint': block_fingerprint(block),
              'saved_at': datetime.now(timezone.utc).isoformat(timespec='seconds')}
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        # Exclusive create: two saves from the same revision cannot both win.
        with open(folder / f'{current + 1}.json', 'x', encoding='utf-8') as handle:
            json.dump(record, handle, indent=2, ensure_ascii=False)
    except FileExistsError:
        raise BlockError(f'Setup block {block["name"]!r} was saved by someone else meanwhile. Read it again before saving.') from None
    write_map(block['platform'], block['package'])
    return record


def chain(platform: str, package: str, name: str) -> list[str]:
    """Block names to run, in order, to reach `name`: its `after` predecessors first. Fails on a missing block or a loop."""
    names = [name]
    while True:
        after = load(platform, package, names[0])['after']
        if not after:
            return names
        if after in names or len(names) >= 20:
            raise BlockError(f'The after chain of {name!r} loops or is longer than 20 blocks.')
        names.insert(0, after)


def render_map(platform: str, package: str) -> str:
    """A Markdown map of an app's blocks as a tree of after links, generated from the blocks so it cannot drift."""
    blocks = {b['name']: load(platform, package, b['name']) for b in list_blocks(platform, package)}
    children: dict[str, list[str]] = {}
    for block in blocks.values():
        children.setdefault(block['after'] if block['after'] in blocks else '', []).append(block['name'])
    lines = [f'# Setup block map: {package} ({platform})', '',
             'Generated by save_setup_block from the blocks in this folder; do not edit by hand. Each block runs after its parent.',
             'Run one with its prerequisites using run_setup_block. In a generate-test-cases CSV, name the block a case starts',
             'from in the Setup column as `block | param=value | ...`; its Steps then begin on that block\'s end screen.', '']
    def visit(name: str, depth: int):
        block = blocks[name]
        params = ', '.join(p['name'] + (f'={p["default"]}' if p['default'] is not None else ' (required)') +
                           (f' [{"|".join(p["choices"])}]' if p['choices'] else '') for p in block['params'])
        indent = '  ' * depth
        lines.append(f'{indent}- **{name}** (rev {block["revision"]}, {len(block["actions"])} actions){": " + params if params else ""}')
        if not block['after']:
            lines.append(f'{indent}  - starts from: {block["starts_from"]}')
        lines.append(f'{indent}  - ends on: {block["ends_on"]} (checks "{block["ends_on_text"]}")')
        if block.get('screen_names'):
            lines.append(f'{indent}  - called: {", ".join(block["screen_names"])}')
        if block.get('controls'):
            lines.append(f'{indent}  - controls there: {", ".join(block["controls"])}')
        for child in sorted(children.get(name, [])):
            visit(child, depth + 1)
    for root in sorted(children.get('', [])):
        visit(root, 0)
    return '\n'.join(lines) + '\n'


def map_path(platform: str, package: str) -> Path:
    return store() / platform / canonical(package) / 'MAP.md'


def write_map(platform: str, package: str) -> None:
    map_path(platform, package).write_text(render_map(platform, package), encoding='utf-8')


def list_blocks(platform: str | None = None, package: str | None = None, query: str | None = None) -> list[dict[str, Any]]:
    root = store()
    found = []
    for folder in sorted(root.glob('*/*/*')) if root.is_dir() else []:
        if (platform and folder.parent.parent.name != platform) or (package and folder.parent.name != canonical(package)) or not _revisions(folder):
            continue
        block = load(folder.parent.parent.name, package or folder.parent.name, folder.name)
        if query and query.casefold() not in ' '.join((block['name'], block['description'], block['starts_from'], block['ends_on'])).casefold():
            continue
        found.append({key: block[key] for key in ('name', 'platform', 'package', 'after', 'starts_from', 'ends_on', 'ends_on_text', 'description', 'params', 'revision', 'fingerprint', 'saved_at')}
                     | {'actions': len(block['actions'])})
    return found


def _names(text: str, phrase: str) -> bool:
    return re.search(rf'(?<![\w]){re.escape(phrase)}(?![\w])', text, re.I) is not None


def pick_setup(platform: str, package: str, text: str) -> tuple[str, list[str]]:
    """The Setup cell (`block | param=value`) for a case whose preconditions are `text`: the deepest block one of whose
    screen_names the text mentions, with each choice param the text names exactly one choice of. A block that needs a
    param the text cannot give is left for its parent. Returns ('', notes) when no block fits."""
    blocks = {item['name']: load(platform, package, item['name']) for item in list_blocks(platform, package)}
    named = [name for name, block in blocks.items() if any(_names(text, phrase) for phrase in block.get('screen_names') or [])]
    notes: list[str] = []
    deepest = max(named, key=lambda item: len(chain(platform, package, item)), default='')
    if stray := [name for name in named if name not in chain(platform, package, deepest)]:
        # Names on two separate paths ("story sheet" in the create flow and in Customize): guessing would start the case
        # on the wrong screen, so leave it for a person.
        return '', [f'Not picked: the preconditions name screens on different paths ({", ".join(sorted([deepest, *stray]))}).']
    for name in sorted(named, key=lambda item: -len(chain(platform, package, item))):
        given: dict[str, str] = {}
        missing = ''
        for step in chain(platform, package, name):
            for param in blocks[step]['params']:
                if param['choices']:
                    found = [choice for choice in param['choices'] if _names(text, choice)]
                    if len(found) == 1:
                        given[param['name']] = found[0]
                # Test data written as "Description: Messy bun, big eyes." gives a free-text param its value.
                elif stated := re.search(rf'(?<![\w]){re.escape(param["name"].replace("_", " "))}:\s*(.+?)(?:\.(?:\s|$)|$)', text, re.I | re.M):
                    given[param['name']] = stated.group(1).strip()
                if param['name'] not in given and param['default'] is None:
                    missing = missing or f'{step} needs {param["name"]}'
        if missing:
            notes.append(f'{name} was named but {missing}, which the preconditions do not give.')
            continue
        return ' | '.join([name, *(f'{key}={value}' for key, value in given.items())]), notes
    return '', notes


def resolve_params(block: dict[str, Any], given: dict[str, str]) -> dict[str, str]:
    declared = {p['name']: p for p in block['params']}
    unknown = sorted(set(given) - set(declared))
    if unknown:
        raise BlockError(f'Setup block {block["name"]!r} has no param {unknown[0]!r}; it takes {", ".join(declared) or "none"}.')
    values = {}
    for name, param in declared.items():
        value = given.get(name, param['default'])
        if value is None:
            raise BlockError(f'Setup block {block["name"]!r} needs the param {name!r}.')
        if param['choices'] and value not in param['choices']:
            raise BlockError(f'Setup block {block["name"]!r}: {name} must be one of {", ".join(param["choices"])}, not {value!r}.')
        values[name] = value
    return values


def _holds(when: dict[str, Any] | None, values: dict[str, str]) -> bool:
    if not when:
        return True
    value = values[when['param']]
    return value in when['equals'] if when.get('equals') else value not in when.get('not_equals', [])


def expand(execution: dict[str, Any], platform: str, loader=load) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Replace each USE_BLOCK action with its block's actions. Returns the validated expanded execution and a record
    of each block used. A temporal assertion triggered by a USE_BLOCK action fires after that block's last action."""
    execution = validate_execution(execution)
    actions: list[dict[str, Any]] = []
    records: list[dict[str, Any]] = []
    last: dict[str, str] = {}
    for action in execution['actions']:
        if action['operation'] != 'USE_BLOCK':
            actions.append(action)
            continue
        block = loader(platform, action['package'], action['block'])
        values = resolve_params(block, action['params'])
        expanded = []
        for raw in block['actions']:
            if not _holds(raw.get('when'), values):
                continue
            item = _substitute({k: v for k, v in raw.items() if k != 'when'}, values)
            item['id'] = f'{action["id"]}.{raw["id"]}'
            if not re.fullmatch(ACTION_ID, item['id']):
                raise BlockError(f'Expanded action ID {item["id"]!r} is not valid.')
            expanded.append(item)
        if not expanded:
            raise BlockError(f'Setup block {block["name"]!r} keeps no actions for params {values}.')
        records.append({'action_id': action['id'], 'block': block['name'], 'platform': block['platform'], 'package': block['package'],
                        'revision': block['revision'], 'fingerprint': block['fingerprint'], 'params': values,
                        'action_ids': [item['id'] for item in expanded]})
        last[action['id']] = expanded[-1]['id']
        actions.extend(expanded)
    if not records:
        return execution, []
    capabilities = list(execution['required_capabilities'])
    capabilities += sorted(action_features(actions) - set(capabilities))
    result = {**execution, 'actions': actions, 'required_capabilities': capabilities,
              'temporal_assertions': [{**t, 'after_action': last.get(t['after_action'], t['after_action'])} for t in execution['temporal_assertions']]}
    if len(actions) > 100:
        raise BlockError(f'With its setup blocks expanded the case has {len(actions)} actions; the limit is 100.')
    try:
        return validate_execution(result, expanded=True), records
    except ValidationError as error:
        raise BlockError('The case is not valid with its setup blocks expanded: ' + str(error)) from None


def uses_blocks(execution: Any) -> bool:
    return isinstance(execution, dict) and any(isinstance(a, dict) and a.get('operation') == 'USE_BLOCK' for a in execution.get('actions') or [])


def resolve_case(case: dict[str, Any], platform: str) -> None:
    """Expand a case's setup blocks in place, once. The saved definition is kept beside the expansion, so the run
    reports the definition that was saved and the block revisions it ran."""
    if case.get('block_expansion') or not uses_blocks(case.get('execution')):
        return
    from .scope import using
    source = validate_execution(case['execution'])
    with using(case.get('workspace_id')):  # the case's own workspace's blocks
        expanded, records = expand(source, platform)
    case['block_expansion'] = {'source_execution': source, 'blocks': records}
    case['execution'] = expanded


def check_case(case: dict[str, Any]) -> None:
    """Save-time check: every referenced block exists for the case's platform, accepts its params, and the case stays
    valid once expanded. Fails closed with the reason."""
    if not uses_blocks(case.get('execution')):
        return
    platform = case.get('platform')
    if platform not in {'Android', 'iOS'}:
        raise BlockError('Set the case platform (Android or iOS): setup blocks are saved per platform.')
    from .scope import using
    try:
        with using(case.get('workspace_id')):
            expand(case['execution'], platform)
    except ValidationError as error:
        raise BlockError(str(error)) from None


def parameterize(actions: list[dict[str, Any]], literals: dict[str, str]) -> tuple[list[dict[str, Any]], list[str]]:
    """Replace observed values (e.g. {"style": "Anime"}) with {{param}} in the actions' text fields. Returns the actions
    and a line for each replacement, so a person can review what changed."""
    notes = []
    out = []
    for action in actions:
        item = copy.deepcopy(action)
        for name, literal in sorted(literals.items(), key=lambda kv: -len(kv[1])):
            if not literal:
                continue
            for key in TEXT_FIELDS:
                if isinstance(item.get(key), str) and literal in item[key]:
                    item[key] = item[key].replace(literal, '{{' + name + '}}')
                    notes.append(f'{item["id"]}: {key} now uses {{{{{name}}}}}.')
            for key in SELECTOR_FIELDS:
                for inner, text in list((item.get(key) or {}).items()):
                    if isinstance(text, str) and literal in text:
                        item[key][inner] = text.replace(literal, '{{' + name + '}}')
                        notes.append(f'{item["id"]}: {key}.{inner} now uses {{{{{name}}}}}.')
        out.append(item)
    return out, notes

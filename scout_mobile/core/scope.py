"""Which workspace's local data a call uses.

Scout serves several projects. Each dashboard workspace keeps its own setup blocks (with the app notes and map),
actors and pinned accounts, and block-resume state, in `<folder>/workspaces/<workspace>/`. The workspace comes from
the call (`workspace_id`), else the driver session, else SCOUT_WORKSPACE, else the only workspace that has data
there. With several and none named, Scout refuses instead of guessing. A folder with no `workspaces/` yet is the
single-project layout used before workspaces, and is used as it is; `register` (or moving the data into
`workspaces/<name>/`) switches it to one folder per workspace.

`workspaces.json` in each folder names the subfolder of each workspace (readable names, e.g. "twomi-uat");
a workspace that is not listed uses its ID.
"""
from __future__ import annotations

import json
import os
import re
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

_WORKSPACE: ContextVar[str] = ContextVar('scout_workspace', default='')
_ID = re.compile(r'^[A-Za-z0-9_-]{1,80}$')


class ScopeError(ValueError):
    pass


@contextmanager
def using(workspace_id: str | None):
    """Run the block with this workspace as the current one (unchanged when it is empty)."""
    workspace_id = (workspace_id or '').strip()
    if workspace_id and not _ID.fullmatch(workspace_id):
        raise ScopeError('workspace_id must be a dashboard workspace ID.')
    token = _WORKSPACE.set(workspace_id) if workspace_id else None
    try:
        yield
    finally:
        if token is not None:
            _WORKSPACE.reset(token)


def current() -> str:
    return _WORKSPACE.get() or (os.environ.get('SCOUT_WORKSPACE') or '').strip()


def _names(base: Path) -> dict[str, str]:
    try:
        data = json.loads((base / 'workspaces.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return {str(k): str(v['folder'] if isinstance(v, dict) else v) for k, v in (data or {}).items()}


def register(base: Path, workspace_id: str, folder: str, name: str = '') -> None:
    """Give a workspace a readable subfolder name under base (kept in base/workspaces.json)."""
    if not _ID.fullmatch(workspace_id) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,60}', folder):
        raise ScopeError('A workspace folder name uses lowercase letters, digits, - and _.')
    path = base / 'workspaces.json'
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        data = {}
    if any((v['folder'] if isinstance(v, dict) else v) == folder for k, v in data.items() if k != workspace_id):
        raise ScopeError(f'The folder {folder!r} already belongs to another workspace.')
    data[workspace_id] = {'folder': folder, 'name': name}
    (base / 'workspaces' / folder).mkdir(parents=True, exist_ok=True)  # from now on every workspace keeps its own data
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + '\n', encoding='utf-8')


def folder(base: Path) -> Path:
    """The current workspace's folder under base."""
    root = base / 'workspaces'
    if not root.is_dir():
        return base  # the single-project layout: this checkout has never kept data per workspace
    workspace = current()
    if workspace:
        return root / _names(base).get(workspace, workspace)
    present = sorted(p for p in root.iterdir() if p.is_dir())
    if len(present) == 1:
        return present[0]
    if not present:
        return base
    raise ScopeError('Several workspaces keep their own data here: name the workspace (workspace_id), so one project never '
                     'uses another one\'s blocks or accounts.')

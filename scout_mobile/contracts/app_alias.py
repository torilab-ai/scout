"""Other app IDs of the same app: a build with an ID suffix (com.torilab.twomi.uat.reborn) is the same app as the ID
its blocks, notes, profile and account switching are saved under (com.torilab.twomi.uat).

The map is app data in data-profiles/apps.json under "aliases" ({"other.id": "saved.id"}), so no app's IDs live in code.
Everything saved stays under the saved ID; a run still launches and acts in the ID the case or session names.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

from ..core.config import ROOT


def apps_file() -> Path:
    return Path(os.environ.get('SCOUT_APPS_FILE') or ROOT / 'data-profiles' / 'apps.json')


def aliases(path: Path | None = None) -> dict[str, str]:
    path = path or apps_file()
    try:
        data = json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}
    except (OSError, ValueError):
        return {}
    found = data.get('aliases') if isinstance(data, dict) else None
    return {k: v for k, v in (found or {}).items() if isinstance(k, str) and isinstance(v, str) and k != v}


def canonical(package: str | None, path: Path | None = None) -> str:
    """The ID this app's saved data lives under: the package itself unless apps.json names it an alias."""
    return aliases(path).get(package or '', package or '')


def rebase(value: Any, old: str, new: str) -> Any:
    """A copy of value with every "package" field that names old naming new, so a block saved under one ID acts in
    the other. Nothing else changes."""
    if old == new:
        return value
    value = copy.deepcopy(value)

    def visit(item: Any) -> None:
        if isinstance(item, dict):
            if item.get('package') == old:
                item['package'] = new
            for inner in item.values():
                visit(inner)
        elif isinstance(item, list):
            for inner in item:
                visit(inner)
    visit(value)
    return value

#!/usr/bin/env python3
"""Has anything scripts/setup.sh installs from changed since it last ran here?

setup.sh writes the stamp after a successful run; the git hooks and Scout's diagnose_environment compare against it
so a teammate learns after a pull that new tooling (a pinned agent-browser, an Appium driver, a dependency or a
database migration) needs `scripts/setup.sh`. Standard library only: the hooks run it with the system python3.

  python3 scripts/setup_stamp.py            # prints "current", "stale: <files>" or "never" (exit 0 / 1 / 1)
  python3 scripts/setup_stamp.py --write    # record the current inputs (setup.sh does this)
"""
from __future__ import annotations
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STAMP = ROOT / '.scout-setup-stamp'
INPUTS = ('pyproject.toml', 'uv.lock', 'scripts/setup.sh', 'tooling/appium/package-lock.json',
          'tooling/agent-browser/package-lock.json', 'dashboard/package-lock.json', 'dashboard/drizzle/*.sql')


def digests() -> dict[str, str]:
    found = {}
    for pattern in INPUTS:
        for path in sorted(ROOT.glob(pattern)):
            if path.is_file():found[path.relative_to(ROOT).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    return found


def status() -> tuple[str, list[str]]:
    if not STAMP.is_file():return 'never', []
    try:recorded = json.loads(STAMP.read_text(encoding='utf-8'))
    except (OSError, ValueError):return 'never', []
    current = digests()
    changed = sorted(name for name in set(current) | set(recorded) if current.get(name) != recorded.get(name))
    return ('stale' if changed else 'current'), changed


def main() -> int:
    if sys.argv[1:] == ['--write']:
        STAMP.write_text(json.dumps(digests(), indent=1, sort_keys=True) + '\n', encoding='utf-8')
        return 0
    state, changed = status()
    print(state + (': ' + ', '.join(changed) if changed else ''))
    return 0 if state == 'current' else 1


if __name__ == '__main__':
    sys.exit(main())

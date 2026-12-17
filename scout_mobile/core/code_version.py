"""Which Scout code a long-running process loaded, so a stale MCP server or bridge is caught instead of silently running
yesterday's rules. A process records `fingerprint()` when it starts; comparing it with a fresh one later says whether the
code on disk changed (a pull, a merge, an edit) since then."""
from __future__ import annotations

import hashlib
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]  # all of scout_mobile, not just core/


def fingerprint() -> str:
    """Short hash of every Scout Python file's path, size and modification time."""
    digest = hashlib.sha1()
    for path in sorted(PACKAGE.rglob('*.py')):
        if '__pycache__' in path.parts:
            continue
        stat = path.stat()
        digest.update(f'{path.relative_to(PACKAGE)}:{stat.st_size}:{stat.st_mtime_ns}\n'.encode())
    return digest.hexdigest()[:16]


# Taken once, when this process first imports Scout.
LOADED = fingerprint()


def stale() -> bool:
    """True when the code on disk is not the code this process loaded."""
    return fingerprint() != LOADED

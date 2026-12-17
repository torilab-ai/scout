"""Read owner-only local configuration without evaluating shell syntax."""
from __future__ import annotations
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]  # the repository: scout_mobile/core/config.py is two folders down

def getenv(name: str, default: str | None = None) -> str | None:
    """Prefer Scout settings; accept the previous prefix for existing setups."""
    if name in os.environ:
        return os.environ[name]
    legacy = name.replace('SCOUT_', 'JEV_', 1) if name.startswith('SCOUT_') else name
    return os.environ.get(legacy, default)

def named_account(name: str) -> tuple[str, str]:
    """A test account kept in the local provider as SCOUT_ACCOUNT_<NAME>_EMAIL / _PASSWORD; empty when not set."""
    key = 'SCOUT_ACCOUNT_' + name.upper()
    return (getenv(key + '_EMAIL', '') or '').strip(), getenv(key + '_PASSWORD', '') or ''

def fixed_uat_passwords() -> list[str]:
    """The shared passwords UAT test accounts sign in with: SCOUT_UAT_TEST_PASSWORD, then SCOUT_UAT_TEST_PASSWORD_2,
    _3 and so on, as many as QA uses (any account may use any of them). Scout matches each account's stored salted
    hash against these locally to learn its password, and reads its email from the database, so only these passwords
    live in .env — no per-account email or password, and no sign-in attempts to find the right one."""
    numbered = sorted((int(m.group(1)), name) for name in os.environ if (m := re.fullmatch(r'(?:SCOUT|JEV)_UAT_TEST_PASSWORD_(\d{1,3})', name)))
    found: list[str] = []
    for value in [getenv('SCOUT_UAT_TEST_PASSWORD', '') or '', *(os.environ[name] for _, name in numbered)]:
        if value and value not in found:found.append(value)
    return found

def screen_recording_enabled() -> bool:
    """Video evidence is off unless SCOUT_SCREEN_RECORDING is explicitly enabled."""
    return (getenv('SCOUT_SCREEN_RECORDING', '') or '').strip().lower() in {'1', 'true', 'yes', 'on'}

def load_local_env(path: Path | None = None) -> None:
    path = path or ROOT / '.env'
    if not path.exists():
        return
    for line in path.read_text(encoding='utf-8').splitlines():
        item = line.strip()
        if not item or item.startswith('#') or '=' not in item:
            continue
        name, value = item.split('=', 1)
        name = name.strip()
        if not name.isidentifier() or name in os.environ:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        os.environ[name] = value

def default_package(platform: str, project: str = 'General') -> str:
    """Optional Android app used when a case names none.

    Applies only to the General project or SCOUT_DEFAULT_PROJECT, so a case for another
    project never launches a different app by accident.
    """
    package = (getenv('SCOUT_DEFAULT_PACKAGE') or '').strip()
    if platform != 'Android' or not package:
        return ''
    projects = {'general', (getenv('SCOUT_DEFAULT_PROJECT') or '').strip().casefold()} - {''}
    return package if (project or 'General').strip().casefold() in projects else ''

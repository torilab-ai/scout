"""Read facts about approved test accounts from the UAT database. One fixed query, read only.

Callers supply usernames only. There is deliberately no way to pass SQL, and no personal columns are selected.
"""
from __future__ import annotations

import csv
import io
import os
import re
import shutil
import subprocess
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from ..contracts.actors import clean_usernames
from ..core.config import getenv

SETTING = 'SCOUT_UAT_DB_URL'
READ_ONLY = '-c default_transaction_read_only=on -c statement_timeout=15000 -c lock_timeout=2000'
PSQL_PATHS = ('/opt/homebrew/bin/psql', '/opt/homebrew/opt/libpq/bin/psql', '/usr/local/bin/psql', '/usr/local/opt/libpq/bin/psql', '/usr/bin/psql')
# One row per username. The other facts cover the whole login, which can hold several usernames. Status 6 is a username
# without an avatar yet. The flag and sign-in columns only filter the search; nothing personal is ever selected.
EMPTY = 'status = 6'
_FACTS = f"""
select
  p.username, p.is_empty as empty_account,
  coalesce((select max(t.ticket_num) from member_tickets t where t.member_id = m.id and not t.is_deleted), 0) as tickets,
  (select count(*) from custom_avatars a where a.member_id = m.id and not a.is_deleted and not a.{EMPTY}) as avatars,
  (select count(*) from custom_avatars a where a.member_id = m.id and not a.is_deleted and a.{EMPTY}) as empty_accounts,
  (select coalesce(string_agg(distinct a.style, ','), '') from custom_avatars a where a.member_id = m.id and not a.is_deleted and a.style <> '') as styles,
  (select count(*) from custom_avatars a where a.member_id = m.id and not a.is_deleted and not a.{EMPTY} and coalesce(a.style, '') = '') as avatars_without_style,
  (select count(*) from avatar_home_videos v where v.member_id = m.id and not v.is_deleted) as videos,
  exists (select 1 from member_entitlements e where e.member_id = m.id and e.is_active and not e.is_deleted) as active_plan,
  -- The username's own avatar has a finished Emotion pack (status 2), so its chat shows no heart that sells one.
  exists (select 1 from emotion_pack_flows f where f.custom_avatar_id = p.avatar_id and f.status = 2) as emotion_pack,
  m.id as login, m.last_login_time::date as last_used
from picked p join members m on m.id = p.member_id and not m.is_deleted"""
# :'usernames' is quoted by psql.
QUERY = f"""begin transaction read only;
with picked as (
  select a.member_id, a.id as avatar_id, lower(a.username) as username, a.{EMPTY} as is_empty
  from custom_avatars a
  where lower(a.username) = any(string_to_array(:'usernames', ',')) and not a.is_deleted
){_FACTS};
rollback;
"""
SEARCH = f"""begin transaction read only;
with picked as (
  select a.member_id, a.id as avatar_id, lower(a.username) as username, a.{EMPTY} as is_empty
  from custom_avatars a join members t on t.id = a.member_id
  where a.username <> '' and not a.is_deleted and t.is_test_account = 1 and t.status = 1 and t.password <> ''
){_FACTS}
order by m.last_login_time desc nulls last, p.username limit 1000;
rollback;
"""
# Email is personal, so it is selected only here: to sign an account in for a run, and to show the tester which account
# a tool reply means (account picks, top-up lines, search results). It is never kept, or written to a run session,
# case, dashboard, report or trace. :'usernames' is quoted by psql.
EMAILS = """begin transaction read only;
with picked as (
  select distinct a.member_id, lower(a.username) as username
  from custom_avatars a
  where lower(a.username) = any(string_to_array(:'usernames', ',')) and not a.is_deleted
)
select p.username, m.email
from picked p join members m on m.id = p.member_id and not m.is_deleted
where coalesce(m.email, '') <> '';
rollback;
"""
# Salt and stored password hash, so Scout can match an account against the shared password(s) it holds and learn
# which one signs that account in. These are one-way values (no email, no plaintext); the match is done locally.
LOGINS = """begin transaction read only;
with picked as (
  select distinct a.member_id, lower(a.username) as username
  from custom_avatars a
  where lower(a.username) = any(string_to_array(:'usernames', ',')) and not a.is_deleted
)
select p.username, coalesce(m.salt, '') as salt, coalesce(m.password, '') as password
from picked p join members m on m.id = p.member_id and not m.is_deleted;
rollback;
"""


class LookupUnavailable(ValueError):
    """The database cannot be used now. Actors still work with accounts checked on the phone."""


def configured() -> bool:
    return bool((getenv(SETTING) or '').strip())


def connection(value: str) -> dict[str, str]:
    """Connection settings for psql's environment, so no secret reaches a command line. Errors never quote the value."""
    if value.startswith(SETTING):
        raise LookupUnavailable(f'{SETTING} repeats its own name in .env. Keep one "{SETTING}=" at the start of the line.')
    try:
        url = urlsplit(value)
        port = url.port or 5432
    except ValueError:
        raise LookupUnavailable(f'{SETTING} cannot be read. URL-encode special characters in the password.') from None
    database = unquote(url.path.strip('/'))
    if url.scheme not in {'postgresql', 'postgres'} or not all((url.hostname, url.username, url.password, database)):
        raise LookupUnavailable(f'{SETTING} must look like postgresql://USER:PASSWORD@HOST:5432/DATABASE.')
    if database == 'DATABASE':
        raise LookupUnavailable(f'{SETTING} still ends in the placeholder DATABASE. Put the real database name there.')
    host = url.hostname.casefold()
    if re.search(r'(?<![a-z])prod', f'{host} {database.casefold()}') or not re.search(r'uat|stg|staging|sit|test|dev|^localhost$|^127\.0\.0\.1$', host):
        raise LookupUnavailable(f'{SETTING} does not look like a UAT or test server, so Scout will not connect.')
    return {'PGHOST': url.hostname, 'PGPORT': str(port), 'PGUSER': unquote(url.username), 'PGPASSWORD': unquote(url.password), 'PGDATABASE': database,
            'PGSSLMODE': parse_qs(url.query).get('sslmode', ['require'])[0], 'PGGSSENCMODE': 'disable', 'PGCONNECT_TIMEOUT': '8',
            'PGAPPNAME': 'scout-readonly', 'PGOPTIONS': READ_ONLY}


def _psql() -> str:
    found = shutil.which('psql') or next((path for path in PSQL_PATHS if os.path.exists(path)), None)
    if not found:
        raise LookupUnavailable('psql is not installed on this computer, so accounts cannot be looked up in the database.')
    return found


def _failure(stderr: str) -> str:
    text = stderr.casefold()
    for clue, message in (('password authentication failed', 'The database refused the username or password.'),
                          ('does not exist', 'The database name is wrong, or a table Scout reads has changed.'),
                          ('permission denied', 'This login may not read a table Scout needs.'),
                          ('timeout', 'The database did not answer in time. Check the VPN.'), ('timed out', 'The database did not answer in time. Check the VPN.'),
                          ('could not translate', 'The database server was not found. Check the VPN.'), ('no route', 'The database server cannot be reached. Check the VPN.')):
        if clue in text:
            return message
    return 'The database lookup failed.'


def _csv(query: str, *variables: str) -> list[dict[str, str]]:
    """Run one read-only query and return its rows as dicts. No value ever reaches a command line."""
    value = (getenv(SETTING) or '').strip()
    if not value:
        raise LookupUnavailable(f'{SETTING} is not set in .env.')
    environment = {**os.environ, **connection(value)}
    command = [_psql(), '-X', '-q', '--csv', '-v', 'ON_ERROR_STOP=1', *(part for item in variables for part in ('-v', item))]
    try:
        result = subprocess.run(command, input=query, env=environment, capture_output=True, text=True, timeout=40)
    except (OSError, subprocess.TimeoutExpired):
        raise LookupUnavailable('The database did not answer in time. Check the VPN.') from None
    if result.returncode:
        raise LookupUnavailable(_failure(result.stderr))
    return list(csv.DictReader(io.StringIO(result.stdout)))


def _rows(query: str, *variables: str) -> list[tuple[str, dict[str, Any]]]:
    return [(row['username'], {**{key: int(row[key]) for key in ('tickets', 'avatars', 'empty_accounts', 'avatars_without_style', 'videos')},
                               'styles': [item for item in row['styles'].split(',') if item], 'empty_account': row['empty_account'] == 't',
                               'active_plan': row['active_plan'] == 't', 'emotion_pack': row.get('emotion_pack') == 't', 'login': row['login'], 'last_used': row['last_used']})
            for row in _csv(query, *variables)]


def lookup(usernames: list[str]) -> dict[str, dict[str, Any]]:
    """Facts per username that exists. Usernames that are not found are simply absent."""
    wanted = clean_usernames(usernames)
    if not wanted:
        return {}
    return {name: {key: value for key, value in facts.items() if key not in {'login', 'last_used'}}
            for name, facts in _rows(QUERY, f'usernames={",".join(wanted)}') if name in wanted}


def search() -> dict[str, dict[str, Any]]:
    """Facts for usernames whose login the database flags as a test account and that signs in with a password."""
    return dict(_rows(SEARCH))


def emails(usernames: list[str]) -> dict[str, str]:
    """Email per username, read live to sign the account in for a run or to name the account in a tool reply. It is
    never stored, or written to a run session, case, dashboard, report or trace."""
    wanted = clean_usernames(usernames)
    if not wanted:
        return {}
    found = {row['username']: row['email'] for row in _csv(EMAILS, f'usernames={",".join(wanted)}')}
    return {name: found[name] for name in wanted if found.get(name)}


def logins(usernames: list[str]) -> dict[str, tuple[str, str]]:
    """Per username, its (salt, stored password hash), read live only to match the account against the shared
    password(s). One-way values, kept in memory for the match alone; never stored or returned to the host."""
    wanted = clean_usernames(usernames)
    if not wanted:
        return {}
    found = {row['username']: (row['salt'], row['password']) for row in _csv(LOGINS, f'usernames={",".join(wanted)}')}
    return {name: found[name] for name in wanted if name in found}

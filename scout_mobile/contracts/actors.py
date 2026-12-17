"""Actors: the kinds of account test cases need, and which of the tester's accounts can play them.

The actor list is shared through Git. The usernames each tester picked stay in a local file.
Matching uses fixed rules only, so the same case always gets the same answer and the reason for it.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .app_alias import canonical
from ..core.config import ROOT, fixed_uat_passwords, named_account
from .skill_import import RUN_CASE, SOURCE_LABEL

ACTORS_FILE = ROOT / 'data-profiles' / 'actors.json'
APPS_FILE = ROOT / 'data-profiles' / 'apps.json'
ACCOUNTS_FILE = ROOT / 'data-profiles' / 'accounts.local.json'


def _scoped(path: Path) -> Path:
    # Actors and pinned accounts belong to one workspace (apps.json, per app package, is shared).
    from ..core.scope import folder
    return folder(path.parent) / path.name
# Underscores only: the key also names the login settings, SCOUT_ACCOUNT_<KEY>_EMAIL and _PASSWORD.
KEY = re.compile(r'[a-z][a-z0-9_]{0,39}')
USERNAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._]{0,59}')
MAX_ACCOUNTS = 10


class Needs(BaseModel):
    """What must be true of the account. Everything except phone_check is read from the database."""
    model_config = ConfigDict(extra='forbid')
    signed_out: bool = False
    min_tickets: int = Field(default=0, ge=0, le=100_000)
    min_avatars: int = Field(default=0, ge=0, le=1000)
    min_videos: int = Field(default=0, ge=0, le=1000)
    min_avatars_without_style: int = Field(default=0, ge=0, le=1000)
    empty_account: bool = False  # The username itself has no avatar yet.
    min_empty_accounts: int = Field(default=0, ge=0, le=1000)  # Usernames without an avatar under the same login.
    styles: list[str] = Field(default_factory=list, max_length=20)
    active_plan: bool = False
    # Yes/no facts the account lookup returns, by name, that must have this value (from the workspace's conditions).
    facts: dict[str, bool] = Field(default_factory=dict, max_length=20)
    phone_check: str = Field(default='', max_length=200)


class Condition(BaseModel):
    """An account state a case's preconditions name, declared in the workspace's actors.json under `conditions`, so the
    app's own words stay out of Scout. `fact` names a yes/no fact the account lookup returns (left empty when the lookup
    cannot see it); `phone_check` is what a person must still confirm on the phone."""
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    patterns: list[str] = Field(min_length=1, max_length=10)
    fact: str = Field(default='', max_length=40)
    value: bool = True
    gap: str = Field(default='', max_length=120)  # Why an account fails it, e.g. "its own avatar has no Emotion pack".
    phone_check: str = Field(default='', max_length=200)

    @field_validator('patterns')
    @classmethod
    def _patterns(cls, value: list[str]) -> list[str]:
        for item in value:
            if not 1 <= len(item) <= 300:
                raise ValueError('Each pattern must be 1–300 characters.')
            re.compile(item)
        return value

    def found_in(self, text: str) -> bool:
        return any(re.search(pattern, text) for pattern in self.patterns)


class Actor(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    key: str
    name: str = Field(min_length=1, max_length=60)
    description: str = Field(min_length=1, max_length=300)
    phrases: list[str] = Field(default_factory=list, max_length=60)
    priority: int = Field(default=10, ge=0, le=100)
    used_up: str = Field(default='', max_length=200)
    needs: Needs = Field(default_factory=Needs)

    @field_validator('key')
    @classmethod
    def _key(cls, value: str) -> str:
        if not KEY.fullmatch(value):
            raise ValueError('key must be 1–40 lowercase letters, digits or underscores, starting with a letter.')
        return value

    @field_validator('phrases')
    @classmethod
    def _phrases(cls, value: list[str]) -> list[str]:
        cleaned = list(dict.fromkeys(' '.join(item.casefold().split()) for item in value))
        if any(not 3 <= len(item) <= 80 for item in cleaned):
            raise ValueError('Each phrase must be 3–80 characters.')
        return cleaned


def _problem(exc: ValidationError) -> str:
    return '; '.join(f"{'.'.join(map(str, item['loc']))}: {item['msg']}" for item in exc.errors()[:5])


def parse_actor(value: dict[str, Any]) -> Actor:
    try:
        return Actor.model_validate(value)
    except ValidationError as exc:
        raise ValueError(f'Invalid actor. {_problem(exc)}') from None


def load(path: Path | None = None) -> list[Actor]:
    path = path or _scoped(ACTORS_FILE)
    if not path.is_file():
        return []
    actors = [parse_actor(item) for item in json.loads(path.read_text(encoding='utf-8'))['actors']]
    if len({actor.key for actor in actors}) != len(actors):
        raise ValueError(f'{path.name} has two actors with the same key.')
    return actors


def conditions(path: Path | None = None) -> list[Condition]:
    """The workspace's account conditions (`conditions` in actors.json). Patterns run on the lower-cased preconditions."""
    path = path or _scoped(ACTORS_FILE)
    if not path.is_file():
        return []
    try:
        return [Condition.model_validate(item) for item in json.loads(path.read_text(encoding='utf-8')).get('conditions', [])]
    except ValidationError as exc:
        raise ValueError(f'Invalid condition in {path.name}. {_problem(exc)}') from None


def default_key(path: Path | None = None) -> str:
    """The actor for cases that do not say which account they need (`default_actor` in actors.json), or ''. QC tables
    often leave the main test account unsaid ("The user is on step 2 Look")."""
    path = path or _scoped(ACTORS_FILE)
    if not path.is_file():
        return ''
    key = str(json.loads(path.read_text(encoding='utf-8')).get('default_actor') or '')
    if key:
        find(load(path), key)
    return key


def _write(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    os.replace(temporary, path)


def find(actors: list[Actor], key: str) -> Actor:
    for actor in actors:
        if actor.key == key:
            return actor
    raise ValueError(f'No actor "{key}". Known actors: {", ".join(actor.key for actor in actors) or "none"}.')


def save(value: dict[str, Any], dry_run: bool = True, path: Path | None = None) -> dict[str, Any]:
    """Add or replace one actor. Reports overlaps so small differences become case conditions, not new actors."""
    path = path or _scoped(ACTORS_FILE)
    actor, actors = parse_actor(value), load(path)
    others = [item for item in actors if item.key != actor.key]
    existing = next((item for item in actors if item.key == actor.key), None)
    warnings = [f'{item.name} already needs exactly the same account. Reuse it unless this must be a different account.'
                for item in others if item.needs == actor.needs]
    for item in others:
        shared = sorted(set(item.phrases) & set(actor.phrases))
        if shared and item.priority == actor.priority:
            warnings.append(f'{item.name} uses the same phrases at the same priority ({", ".join(shared)}), so those cases will need a person to choose.')
    if not actor.phrases:
        warnings.append('No phrases: only cases that name this actor in account_role will use it.')
    if not dry_run:
        updated = [actor if item.key == actor.key else item for item in actors] if existing else [*actors, actor]
        default = default_key(path)
        _write(path, {'version': 1, **({'default_actor': default} if default else {}), 'actors': [item.model_dump(exclude_defaults=True) for item in updated]})
    return {'dry_run': dry_run, 'action': 'update' if existing else 'create', 'actor': actor.model_dump(), 'warnings': warnings}


def spend_labels(package: str, path: Path | None = None) -> list[str]:
    """Patterns for the controls that spend in-app tickets in this app. App data, so no app's wording lives in code."""
    path = path or APPS_FILE
    apps = json.loads(path.read_text(encoding='utf-8')).get('apps', {}) if path.is_file() else {}
    patterns = (apps.get(package) or apps.get(canonical(package, path)) or {}).get('spends', [])
    for pattern in patterns:
        re.compile(pattern)
    return patterns


def ticket_balances(spending: dict[str, int], facts: dict[str, dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Each account that spends tickets, with its balance (None when the database could not say) and what its cases need."""
    rows = []
    for name, needed in spending.items():
        if needed <= 0:
            continue
        balance = facts[name].get('tickets') if facts and name in facts else None
        rows.append({'account': name, 'tickets': balance, 'needed': needed, 'enough': balance is not None and balance >= needed})
    return rows


def short_of_tickets(balances: list[dict[str, Any]], database: str, emails: dict[str, str] | None = None) -> list[str]:
    """Why a batch must not start: an account with too few tickets, or one whose balance could not be read. With emails,
    each account also shows its login email, so the tester tops up the right one in the admin tool."""
    reasons = []
    for row in balances:
        name = f"{row['account']} ({emails[row['account']]})" if emails and emails.get(row['account']) else row['account']
        if row['tickets'] is None:
            reasons.append(f"Could not read the ticket balance of {name}, whose cases need about {row['needed']}. {database}".strip())
        elif not row['enough']:
            reasons.append(f"{name} has {row['tickets']} tickets, but its cases need about {row['needed']}. "
                           f"Top it up with at least {row['needed'] - row['tickets']} more, then start the batch again.")
    return reasons


def over_limit(cases: list[dict[str, Any]], limit: int) -> dict[str, str]:
    """Cases, in run order, whose stated ticket cost does not fit in what is left of the approved limit."""
    left, refused = limit, {}
    for case in cases:
        # Sandbox cases run on fixtures, so nothing real is spent.
        cost = 0 if case.get('sandbox') else case_conditions(case, [])['spends']
        if cost > left:
            refused[case['id']] = f'It spends about {cost} ticket(s), and {left} of the {limit} approved are left.'
        else:
            left -= cost
    return refused


def accounts(path: Path | None = None) -> dict[str, list[str]]:
    """Usernames this tester approved per actor: the main account first, then spares in order."""
    path = path or _scoped(ACCOUNTS_FILE)
    return json.loads(path.read_text(encoding='utf-8'))['accounts'] if path.is_file() else {}


def clean_usernames(usernames: list[str]) -> list[str]:
    cleaned = list(dict.fromkeys(item.strip().removeprefix('@').casefold() for item in usernames))
    if len(cleaned) > MAX_ACCOUNTS or any(not USERNAME.fullmatch(item) for item in cleaned):
        raise ValueError(f'Give up to {MAX_ACCOUNTS} visible usernames, without spaces. Never an email address.')
    return cleaned


def assign(key: str, usernames: list[str], actors_path: Path | None = None, path: Path | None = None) -> dict[str, list[str]]:
    actor = find(load(actors_path), key)
    if actor.needs.signed_out:
        raise ValueError(f'{actor.name} is signed out, so it needs no account.')
    chosen = accounts(path)
    cleaned = clean_usernames(usernames)
    if cleaned:
        chosen[key] = cleaned
    else:
        chosen.pop(key, None)
    _write(path or _scoped(ACCOUNTS_FILE), {'version': 1, 'accounts': chosen})
    return chosen


def login_saved(key: str) -> bool:
    """A login can be signed in for this actor: a shared UAT password (matched to the picked account, whose email
    is read from the database), or a per-actor email and password in .env."""
    return bool(fixed_uat_passwords()) or all(named_account(key))


def auto_pick(actors_list: list[Actor], used: set[str], approved: dict[str, list[str]],
              facts: dict[str, dict[str, Any]]) -> tuple[dict[str, list[str]], dict[str, dict[str, Any]]]:
    """Reserve a fitting database account for each used actor that has no username pinned (a pinned one always wins).
    One login serves at most one actor. Returns the augmented approved map and, per auto-picked actor, what was chosen.
    """
    by_key = {actor.key: actor for actor in actors_list}
    reserved = {facts[name]['login'] for names in approved.values() for name in names if name in facts}
    result, picks = dict(approved), {}
    for actor in actors_list:
        if actor.key not in used or actor.key not in by_key or approved.get(actor.key) or actor.needs.signed_out:
            continue
        for username, values in facts.items():
            if values['login'] in reserved or (values['empty_account'] and not actor.needs.empty_account):
                continue
            result_for = choose_account(actor, [username], facts)
            if result_for['status'] == 'needs_fix':
                continue
            result[actor.key] = [username]
            reserved.add(values['login'])
            picks[actor.key] = {'username': username, 'confirm': result_for['why'] if result_for['status'] == 'check_on_phone' else ''}
            break
    return result, picks


def _has(phrase: str, text: str) -> bool:
    return re.search(rf'(?<!\w){re.escape(phrase)}(?!\w)', text) is not None


UNSTATED = 'The preconditions do not say which account this case needs.'
UNDER_TICKETS = re.compile(r'\b(?:fewer than|less than|under|below)\s+([1-9]\d{0,4})\s+(?:credits?|tickets?)\b')


def stated_needs(case: dict[str, Any]) -> str:
    """The author's preconditions without the importer's footer, in one normalised line."""
    return ' '.join(str(case.get('preconditions') or '').split(SOURCE_LABEL)[0].casefold().split())


def pick_actor(case: dict[str, Any], actors: list[Actor]) -> dict[str, Any]:
    """Choose the actor a case needs: a named one first, then the matching phrases with the highest priority."""
    conditions = case.get('starting_conditions') or {}
    role = str(conditions.get('account_role') or '').replace('-', '_')
    if role:
        if any(actor.key == role for actor in actors):
            return {'actor': role, 'why': 'The case names this actor.'}
        return {'actor': None, 'why': f'The case names "{role}", which is not in the actor list.'}
    signed_out = [actor for actor in actors if actor.needs.signed_out]
    if conditions.get('login_state') == 'signed_out' and len(signed_out) == 1:
        return {'actor': signed_out[0].key, 'why': 'The case starts signed out.'}
    text = stated_needs(case)
    matches = [(actor, [phrase for phrase in actor.phrases if _has(phrase, text)]) for actor in actors]
    matches = [(actor, phrases) for actor, phrases in matches if phrases]
    if not matches:
        return {'actor': None, 'why': UNSTATED}
    top = max(actor.priority for actor, _ in matches)
    best = [(actor, phrases) for actor, phrases in matches if actor.priority == top]
    if len(best) > 1:
        return {'actor': None, 'why': f'More than one actor fits: {", ".join(actor.name for actor, _ in best)}.'}
    actor, phrases = best[0]
    return {'actor': actor.key, 'why': f'The preconditions say "{phrases[0]}".'}


_STATED_SPEND = re.compile(r'(?<![\w.])(\d{1,5})\s+(?:tickets?|credits?)\s+(?:is|are)\s+(?:taken|charged|used|deducted|spent)\b'
                           r'|\b(?:takes|charges|costs|uses|spends)\s+(?:about\s+)?(\d{1,5})\s+(?:tickets?|credits?)\b', re.I)


def spend_estimate(case: dict[str, Any]) -> int:
    """Tickets a case may spend: the most of what it states ("spends 2 tickets", "1 ticket is taken") and of its own steps
    that tap a spending control from data-profiles/apps.json (one ticket each unless the step says more). QC tables rarely
    state a cost; they say "Tap Bring to life"."""
    preconditions = stated_needs(case)
    stated = [int(value) for value in re.findall(r'\bspends (?:about )?(\d{1,5}) (?:ticket|credit)', preconditions)]
    stated += [int(a or b) for a, b in _STATED_SPEND.findall(str(case.get('expected') or ''))]
    patterns = spend_labels(str(case.get('app_id') or ''))
    tapped = 0
    # Setup text before "Then run the case:" belongs to the saved path; "Look at the Bring to life button" spends nothing.
    for line in str(case.get('steps') or '').split(RUN_CASE)[-1].splitlines():
        if not (tap := re.search(r'\b(?:tap|taps|tapped|press|click)\s+(?:on\s+)?(?:the\s+)?["\u201c]?(.+)', line, re.I)):
            continue
        label = tap[1].strip(' ."\u201d')
        if any(re.search(pattern, label, re.I) for pattern in patterns):
            price = re.search(r'(\d{1,5})\s+tickets?\b', label)
            tapped += int(price[1]) if price else 1
    return max([tapped, *stated], default=0)


DEFAULT_WHY = 'The case does not say, so it uses the default actor.'
# Words that name a kind of account; a case using one but matched to no actor may need an actor of its own.
_ACCOUNT_WORDS = re.compile(r'\b(?:subscri\w+|premium|vip|banned|blocked|suspended|verified|unverified|guest|signed[- ]out|logged[- ]out|'
                            r'(?:free|paid|trial) (?:user|account|plan)|level \d+|followers?|admin|moderator|minor|under 18|second account|'
                            r'another account|other account|new account)\b', re.I)
# A control that looks like it costs something: tickets, coins, a price or a purchase.
_PAID_LOOK = re.compile(r'\b(?:\d+\s*(?:tickets?|coins?|credits?|gems?|diamonds?)|tickets?|coins?|buy|purchase|pay|subscribe|premium|top ?up|unlock)\b|[$€£₫]\s*\d', re.I)
_TAP = re.compile(r'\b(?:tap|taps|tapped|press|click)\s+(?:on\s+)?(?:the\s+)?["\u201c]?(.+)', re.I)


def readiness(cases: list[dict[str, Any]], rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What a new ticket's cases lack before a batch, so a tester fixes it first instead of reading Inconclusive results:
    cases with no setup block or saved path (grouped by module, so one walk covers each), cases that fall back to the
    default account, and steps that tap a control that looks paid but is not a known spending control. Warns only."""
    by_id = {case['id']: case for case in cases}
    groups: list[dict[str, Any]] = []
    modules: dict[str, list[str]] = {}
    for case in cases:
        actions = (case.get('execution') or {}).get('actions') or []
        if not actions:
            trace = re.search(r'Trace: ([^;]+);', str(case.get('preconditions') or ''))
            modules.setdefault(trace[1].strip() if trace and trace[1].strip() != 'none' else 'No module', []).append(case['title'])
    if modules:
        groups.append({'check': 'no_start_point', 'cases': sum(map(len, modules.values())),
                       'why': 'No setup block or saved path, so Scout\'s AI starts from the app\'s opening screen and has to find the screen '
                              'the case needs. Walk each module\'s screens once in driver mode and save a setup block with screen_names '
                              'in the words these cases use, then re-import so the cases pick it.',
                       'modules': [{'module': name, 'cases': len(titles), 'titles': titles} for name, titles in sorted(modules.items(), key=lambda item: -len(item[1]))]})
    defaulted = [row for row in rows if row.get('actor_why') == DEFAULT_WHY]
    if defaulted:
        named = [row['title'] for row in defaulted if _ACCOUNT_WORDS.search(stated_needs(by_id.get(row['case_id'], {})))]
        groups.append({'check': 'default_account', 'cases': len(defaulted),
                       'why': 'The preconditions name no known kind of account, so these use the default actor. Check that it fits; a '
                              'case that names an account kind no actor covers (listed under names_account) may need save_actor.',
                       'names_account': named, 'titles': [row['title'] for row in defaulted]})
    unlisted: dict[str, list[str]] = {}
    for case in cases:
        patterns = spend_labels(str(case.get('app_id') or ''))
        for line in str(case.get('steps') or '').split(RUN_CASE)[-1].splitlines():
            if (tap := _TAP.search(line)) and _PAID_LOOK.search(label := tap[1].strip(' ."\u201d')) and not any(re.search(p, label, re.I) for p in patterns):
                unlisted.setdefault(label[:80], []).append(case['title'])
    if unlisted:
        groups.append({'check': 'unlisted_paid_control', 'cases': len({title for titles in unlisted.values() for title in titles}),
                       'why': 'A step taps a control that looks paid but is not in data-profiles/apps.json, so the batch counts no ticket for '
                              'it and refuses it at run time. If it spends, add its pattern under the app\'s "spends"; if not, ignore this.',
                       'controls': [{'label': label, 'titles': titles} for label, titles in unlisted.items()]})
    return groups


def case_conditions(case: dict[str, Any], styles: list[str], declared: list[Condition] | None = None) -> dict[str, Any]:
    """What this case needs beyond its actor: tickets it names or spends, and styles of avatars it must already have."""
    text = stated_needs(case)
    # "Fewer than 2 tickets" is an upper limit; reading it as an amount to own would pick exactly the wrong account.
    limits = [int(value) - 1 for value in UNDER_TICKETS.findall(text)]
    text = UNDER_TICKETS.sub(' ', text)
    amounts = [int(value) for value in re.findall(r'(?<![\w.])(\d{1,5})\s+(?:credits?|tickets?)\b|(?<![\w.])(\d{1,5})\s+ticket\(s\)', text) for value in value if value]
    found = [style for style in styles if re.search(rf'(?<!\w){re.escape(style.replace("_", " "))}\s+avatars?(?!\w)', text)]
    if listed := re.search(r'\bavatars: ([^.]+)', text):
        found += [style for style in styles if _has(style.replace('_', ' '), listed[1]) and style not in found]
    # "The user has 0 tickets. Tap Bring to life" tests the not-enough flow: a case cannot spend more than it says the user holds.
    held = [*([max(amounts)] if amounts else []), *limits]
    spends = min([spend_estimate(case), *held])
    named = [item for item in (conditions() if declared is None else declared) if item.found_in(text)]
    return {'min_tickets': max(amounts, default=0), 'max_tickets': min(limits, default=None), 'styles': found, 'spends': spends,
            'facts': {item.fact: item.value for item in named if item.fact},
            'gaps': {f'{item.fact}={item.value}': item.gap for item in named if item.fact and item.gap},
            'phone_check': ' '.join(dict.fromkeys(item.phone_check for item in named if item.phone_check))}


def missing(needs: Needs, facts: dict[str, Any], gaps_for: dict[str, str] | None = None) -> list[str]:
    """Everything the account lacks, in words a tester can act on. Empty means it fits."""
    gaps = [f'needs {minimum} {label}, has {facts[field]}' for field, minimum, label in (
        ('tickets', needs.min_tickets, 'tickets'), ('avatars', needs.min_avatars, 'avatar(s)'), ('videos', needs.min_videos, 'posted video(s)'),
        ('avatars_without_style', needs.min_avatars_without_style, 'avatar(s) without a style'),
        ('empty_accounts', needs.min_empty_accounts, 'account(s) without an avatar under the same login')) if facts[field] < minimum]
    if needs.empty_account and not facts['empty_account']:
        gaps.append('already has an avatar')
    if absent := [style for style in needs.styles if style not in facts['styles']]:
        gaps.append(f'has no {", ".join(absent)} avatar')
    if needs.active_plan and not facts['active_plan']:
        gaps.append('has no active plan')
    for name, wanted in needs.facts.items():
        if name not in facts:
            gaps.append(f'the account lookup does not read {name}')
        elif bool(facts[name]) != wanted:
            gaps.append((gaps_for or {}).get(f'{name}={wanted}') or f'{name} is not {str(wanted).lower()}')
    return gaps


def matches(actor: Actor, facts: dict[str, dict[str, Any]], extra: dict[str, Any] | None = None, limit: int = 10) -> list[dict[str, Any]]:
    """Logins that can play an actor, one entry each, in the order given. A suggestion only: the tester picks."""
    found: dict[str, dict[str, Any]] = {}
    for username, values in facts.items():
        result = choose_account(actor, [username], facts, extra)
        # An actor that needs avatars starts on a username that has one.
        if result['status'] == 'needs_fix' or (values['empty_account'] and not actor.needs.empty_account):
            continue
        entry = found.setdefault(values['login'], {'usernames': [], 'confirm': result['why'] if result['status'] == 'check_on_phone' else '',
                                                   **{key: value for key, value in values.items() if key not in {'login', 'empty_account'}}})
        entry['usernames'].append(username)
    return list(found.values())[:limit]


def choose_account(actor: Actor, usernames: list[str], facts: dict[str, dict[str, Any]] | None,
                   extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """Pick the first approved account that fits. Never suggests one the tester did not approve."""
    if actor.needs.signed_out:
        return {'status': 'ready', 'account': None, 'why': 'Signed out; no account needed.'}
    if not usernames:
        return {'status': 'needs_fix', 'account': None, 'why': f'No account picked for {actor.name}.'}
    if facts is None:
        return {'status': 'check_on_phone', 'account': usernames[0], 'why': 'The database was not checked.'}
    extra = extra or {}
    needs = actor.needs.model_copy(update={'min_tickets': max(actor.needs.min_tickets, extra.get('min_tickets', 0)),
                                           'styles': list(dict.fromkeys([*actor.needs.styles, *extra.get('styles', [])])),
                                           'facts': {**actor.needs.facts, **extra.get('facts', {})}})
    phone_check = ' '.join(item for item in (needs.phone_check, extra.get('phone_check', '')) if item)
    problems = []
    for username in usernames:
        if username not in facts:
            # An account without an avatar cannot be found by username, so only actors confirmed on the phone may continue.
            if needs.phone_check:
                return {'status': 'check_on_phone', 'account': username, 'why': f'Not found by username in the database. {phone_check}'}
            problems.append(f'{username} was not found')
            continue
        gaps = missing(needs, facts[username], extra.get('gaps'))
        if extra.get('max_tickets') is not None and facts[username]['tickets'] > extra['max_tickets']:
            gaps.append(f"needs at most {extra['max_tickets']} tickets, has {facts[username]['tickets']}")
        if gaps:
            problems.append(f'{username} {" and ".join(gaps)}')
            continue
        if phone_check:
            return {'status': 'check_on_phone', 'account': username, 'why': phone_check}
        return {'status': 'ready', 'account': username, 'why': 'Fits.' if username == usernames[0] else f'Spare account: {"; ".join(problems)}.'}
    return {'status': 'needs_fix', 'account': None, 'why': '; '.join(problems) + '.'}


def check_cases(cases: list[dict[str, Any]], actors: list[Actor], chosen: dict[str, list[str]],
                facts: dict[str, dict[str, Any]] | None, styles: list[str], default_actor: str = '') -> dict[str, Any]:
    """Sort cases into ready, check_on_phone and needs_fix before anything runs, grouped so one fix covers many cases."""
    by_key = {actor.key: actor for actor in actors}
    rows = []
    for case in cases:
        picked = pick_actor(case, actors)
        if picked['actor'] is None and default_actor and picked['why'] == UNSTATED:
            picked = {'actor': find(actors, default_actor).key, 'why': DEFAULT_WHY}
        row = {'case_id': case['id'], 'title': case['title'], 'actor': picked['actor'], 'actor_why': picked['why']}
        if picked['actor'] is None:
            row.update(status='needs_fix', account=None, why=picked['why'])
        else:
            extra = case_conditions(case, styles)
            row.update(choose_account(by_key[picked['actor']], chosen.get(picked['actor'], []), facts, extra))
            row['conditions'] = {key: value for key, value in extra.items() if key != 'gaps' and (value or (key == 'max_tickets' and value is not None))}
        rows.append(row)
    spending: dict[str, int] = {}
    fixtures = {case['id'] for case in cases if case.get('sandbox')}  # Sandbox cases run on fixtures and spend nothing real.
    for row in rows:
        if row['account'] and row['status'] != 'needs_fix' and row['case_id'] not in fixtures:
            spending[row['account']] = spending.get(row['account'], 0) + row['conditions'].get('spends', 0)
    order = {actor.key: index for index, actor in enumerate(actors)}
    rows.sort(key=lambda row: (order.get(row['actor'], len(order)), row['title'], row['case_id']))
    fixes: dict[tuple[str | None, str], list[str]] = {}
    for row in rows:
        if row['status'] == 'needs_fix':
            fixes.setdefault((row['actor'], row['why']), []).append(row['title'])
    return {
        'counts': {status: sum(row['status'] == status for row in rows) for status in ('ready', 'check_on_phone', 'needs_fix')},
        'by_actor': {key: sum(row['actor'] == key for row in rows) for key in order if any(row['actor'] == key for row in rows)},
        'fixes': [{'actor': actor, 'problem': why, 'cases': len(titles), 'titles': titles} for (actor, why), titles in sorted(fixes.items(), key=lambda item: -len(item[1]))],
        'ticket_warnings': [f'{name} has {facts[name]["tickets"]} tickets, but these cases spend about {total}. Add tickets or a spare account.'
                            for name, total in spending.items() if facts and name in facts and total > facts[name]['tickets']],
        # Per account that spends tickets: its balance in the database (None when unread) against what its cases state.
        'ticket_balances': ticket_balances(spending, facts),
        # In actor order, so the tester changes account as rarely as possible.
        'runnable_case_ids': [row['case_id'] for row in rows if row['status'] != 'needs_fix'],
        'cases': rows,
    }

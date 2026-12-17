"""MCP tools: actors and test accounts (UAT database reads only)."""
from __future__ import annotations

import os
import uuid
from typing import Any, Literal
from ..core.config import load_local_env, fixed_uat_passwords, named_account
from ..runner import account_switch
from ..contracts import actors, skill_import
from ..jobs import batch, dashboard_runtime
from ..services import uat_accounts
from .app import _library_dashboard, _start_batch, _suite_cases, mcp
from .runs import get_run_progress


AVATAR_STYLES = ['realistic', 'anime', 'chibi', '3d_game', 'animal']


def _account_facts(usernames: list[str]) -> tuple[dict[str, dict[str, Any]] | None, str]:
    """Database facts, or None with the reason. Scout keeps working without the database."""
    if not usernames:
        return {}, 'No accounts to look up.'
    try:
        facts: dict[str, dict[str, Any]] = {}
        for start in range(0, len(usernames), actors.MAX_ACCOUNTS):
            facts.update(uat_accounts.lookup(usernames[start:start + actors.MAX_ACCOUNTS]))
        return facts, 'Checked in the UAT database.'
    except uat_accounts.LookupUnavailable as exc:
        return None, str(exc)


@mcp.tool()
def list_actors(workspace_id: str = '') -> dict[str, Any]:
    """List the actors (kinds of account test cases need), the usernames this tester approved for each, and whether a
    login is saved locally, and the workspace's account conditions (case wording mapped to a fact the account lookup
    reads). Never returns emails or passwords. The list is open: add more with save_actor.
    """
    load_local_env()
    chosen = actors.accounts()
    return {'actors': [{**actor.model_dump(), 'accounts': chosen.get(actor.key, []),
                        'login_saved': None if actor.needs.signed_out else actors.login_saved(actor.key)} for actor in actors.load()],
            'conditions': [item.model_dump() for item in actors.conditions()],
            'database_configured': uat_accounts.configured()}


@mcp.tool()
def save_actor(actor: dict[str, Any], dry_run: bool = True, workspace_id: str = '') -> dict[str, Any]:
    """Add or update one actor in the shared list. Dry-run by default: show the user the result and warnings, and save
    only after they approve. First ask whether the case really needs a different account; an amount of tickets or an
    avatar style is a condition on the case, not a new actor. Fields: key, name, description, phrases (words in
    preconditions that point to it), priority (higher wins), used_up, and needs: signed_out, min_tickets, min_avatars,
    min_videos, min_avatars_without_style, empty_account, min_empty_accounts, styles, active_plan, phone_check (what only the phone can confirm).
    """
    return actors.save(actor, dry_run)


@mcp.tool()
def set_actor_accounts(actor: str, usernames: list[str], workspace_id: str = '') -> dict[str, Any]:
    """Save the test accounts the user picked for an actor on this computer: the main one first, then spares. Use only
    visible usernames the user named, never an email, and never choose one for them. An empty list clears the actor.
    """
    return {'actor': actor, 'accounts': actors.assign(actor, usernames).get(actor, [])}


@mcp.tool()
def check_actor_accounts(actor: str, usernames: list[str] | None = None, workspace_id: str = '') -> dict[str, Any]:
    """Check whether the approved accounts, or the usernames the user names, can play an actor. Reads the UAT database
    with one fixed read-only query and returns counts only. Saves nothing.
    """
    load_local_env()
    chosen = actors.find(actors.load(), actor)
    wanted = actors.clean_usernames(usernames) if usernames else actors.accounts().get(actor, [])
    facts, database = _account_facts([] if chosen.needs.signed_out else wanted)
    return {'actor': actor, 'database': database, 'login_saved': None if chosen.needs.signed_out else actors.login_saved(actor),
            'accounts': [{'username': name, **actors.choose_account(chosen, [name], facts), 'facts': (facts or {}).get(name)} for name in wanted]}


@mcp.tool()
def find_accounts(actor: str, styles: list[str] | None = None, min_tickets: int = 0, max_tickets: int | None = None, limit: int = 10, facts: dict[str, bool] | None = None) -> dict[str, Any]:
    """Find logins that could play an actor, when the user asks for a search. Reads the UAT database with one fixed read-only
    query, limited to logins flagged there as test accounts that sign in with a password. Returns usernames, counts and the
    login email, so the tester can tell accounts apart in the admin tool. Saves nothing: show the result, let the user pick, then use set_actor_accounts. last_used helps to spot accounts a
    colleague may be using. The user puts the login in .env; never ask for a password in chat. facts asks for yes/no
    facts the lookup returns, by the names the workspace's conditions use (list_actors shows them).
    """
    if type(limit) is not int or not 1 <= limit <= 50:raise ValueError('limit must be 1-50.')
    load_local_env()
    chosen = actors.find(actors.load(), actor)
    if chosen.needs.signed_out:raise ValueError(f'{chosen.name} is signed out, so it needs no account.')
    try:facts = uat_accounts.search()
    except uat_accounts.LookupUnavailable as exc:return {'actor': actor, 'database': str(exc), 'logins': []}
    logins = actors.matches(chosen, facts, {'styles': styles or [], 'min_tickets': min_tickets, 'max_tickets': max_tickets, 'facts': facts or {}}, limit)
    emails = _account_emails([name for login in logins for name in login.get('usernames', [])])
    for login in logins:
        login['email'] = next((emails[name] for name in login.get('usernames', []) if name in emails), '')
    return {'actor': actor, 'database': 'Checked in the UAT database.', 'logins': logins}


def _account_emails(usernames: list[str]) -> dict[str, str]:
    """Login email per username, read only to show the tester which account is meant (topping up, signing in by hand).
    It goes in the tool reply alone: never into a run session, case, dashboard, evidence or report."""
    try:
        found = uat_accounts.emails(sorted({name for name in usernames if name}))
    except uat_accounts.LookupUnavailable:
        return {}
    return {name: found[name.casefold()] for name in usernames if name and found.get(name.casefold())}


def _check_suite(workspace_id: str, project: str, suite: str, platform: str, case_ids: list[str] | None, default_actor: str = '') -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """The account report for a suite, and the saved cases it covers."""
    default_actor = default_actor or actors.default_key()
    uuid.UUID(workspace_id)
    load_local_env()
    client = _library_dashboard()
    chosen = _suite_cases(client, workspace_id, project, suite, platform, case_ids)
    saved = {case['id']: case for case in client.request('/api/cases')}
    if absent := [case['title'] for case in chosen if case['id'] not in saved]:
        raise ValueError(f'These cases could not be read: {", ".join(absent[:5])}.')
    known, approved = actors.load(), actors.accounts()
    if default_actor:actors.find(known, default_actor)
    cases = [saved[case['id']] for case in chosen]
    used = {key for case in cases if (key := actors.pick_actor(case, known)['actor'] or default_actor)}
    # Auto-pick a fitting database account for any used actor with none pinned (pinned wins). The search facts also
    # serve the per-case fit check, so pinned usernames the search did not return are looked up and merged in.
    try:
        facts: dict[str, dict[str, Any]] | None = uat_accounts.search()
        database = 'Checked in the UAT database.'
        # Auto-pick only accounts Scout can actually sign in to: those whose stored hash matches a shared password.
        if fixed_uat_passwords():
            usable = account_switch.loginnable(list(facts))
            pickable = {name: values for name, values in facts.items() if name in usable}
        else:
            pickable = facts
        approved, picks = actors.auto_pick(known, used, approved, pickable)
    except uat_accounts.LookupUnavailable as exc:
        facts, database, picks = None, str(exc), {}
    wanted = list(dict.fromkeys(name for key in sorted(used) for name in approved.get(key, [])))
    if facts is not None:
        absent = [name for name in wanted if name not in facts]
        if absent:
            extra, _ = _account_facts(absent)
            facts = {**facts, **(extra or {})}
    else:
        facts, database = _account_facts(wanted)
    report = actors.check_cases(cases, known, approved, facts, AVATAR_STYLES, default_actor)
    signed_out = {actor.key for actor in known if actor.needs.signed_out}
    return {'execution_started': False, 'database': database, **report,
            'auto_picked': [{'actor': key, 'username': pick['username'], 'confirm': pick['confirm']} for key, pick in picks.items()],
            'logins_missing': _logins_missing(report, signed_out),
            # What a new ticket lacks before its first batch (start points, account kinds, paid controls); warns only.
            'readiness': actors.readiness(cases, report['cases'])}, {case['id']: case for case in cases}


def _logins_missing(report: dict[str, Any], signed_out: set[str]) -> list[str]:
    """Actors Scout cannot sign in. A shared password counts only for accounts whose stored hash it matches, so a
    pinned account that uses another password is listed here before a run instead of failing at the switch."""
    assigned: dict[str, set[str]] = {}
    for case in report.get('cases', []):
        if case.get('actor') and case.get('account'):
            assigned.setdefault(case['actor'], set()).add(case['account'])
    usable = account_switch.loginnable(sorted({name for names in assigned.values() for name in names})) if fixed_uat_passwords() else set()
    missing = []
    for key in report['by_actor']:
        if key in signed_out or all(named_account(key)):
            continue
        names = assigned.get(key)
        if names and not names <= usable or not names and not actors.login_saved(key):
            missing.append(key)
    return missing


@mcp.tool()
def check_before_run(workspace_id: str, project: str, suite: str, platform: Literal['Android','iOS','Web'],
                     case_ids: list[str] | None = None, default_actor: str = '') -> dict[str, Any]:
    """Check a suite's accounts before running it. Never touches a device, edits a case or starts a run. Sorts cases into
    ready, check_on_phone and needs_fix, and groups fixes so one answer settles many cases. This covers accounts, plus
    `readiness` (cases with no start point by module, default-account cases, unlisted paid controls), not whether steps
    are right. account_emails gives each picked account's login email. runnable_case_ids are in actor order; run each actor's cases as their own
    run_test_suite call after signing in that account. default_actor is used for cases that do not say (empty: the actors file's default_actor). Show the user `fixes` and never pick an account for them.
    """
    report = _check_suite(workspace_id, project, suite, platform, case_ids, default_actor)[0]
    # Login emails for the accounts picked, so the tester can tell them apart; in this reply only.
    report['account_emails'] = _account_emails([row['account'] for row in report['cases'] if row.get('account')])
    return report


@mcp.tool()
def run_suite_by_actor(workspace_id: str, project: str, suite: str, serial: str, case_ids: list[str] | None = None,
                       dry_run: bool = True, conditions_confirmed: bool = False, max_steps: int = 40, ticket_limit: int | None = None,
                       default_actor: str = '', resume_session_id: str | None = None,
                       allow_consent: bool = True, allow_purchase: bool = True, allow_delete_account: bool = True, allow_transfer: bool = True, allow_store_checkout: bool = True,
                       authorizations: dict[str, Any] | None = None, replay: Literal['heal','strict'] = 'heal',
                       evidence_level: Literal['standard','minimal'] | None = None, request_id: str | None = None) -> dict[str, Any]:
    """Run a whole Android suite unattended, switching accounts on the phone. No approval is needed to start.
    Dry-run by default: returns the plan, tickets_needed, ticket_balances, the cases left out and why, and logins_missing.
    Then start the whole suite with dry_run=false and report the plan. Before starting, it checks each ticket-spending
    account's balance in the UAT database against what its cases need. If any balance is short or unreadable it does not
    start and returns top_up: tell the user which account to top up and by how much. Do not pick a few cases, wait for
    saved paths, or ask again per case. It returns a session_id for get_run_progress.
    Every case is attempted. One without a saved path is worked out on the screen from its steps, and its path is saved when
    it passes. A case that fails, is blocked or ends unclear is set aside and the next one starts. An unplugged phone pauses
    the batch until it is back, and a case the phone dropped during runs once more unless it may have spent tickets. `phone`
    lists read-only warnings (screen off, Stay awake off, low battery, not authorized): relay them to the user.
    `readiness` lists what a new ticket lacks before its first batch: cases with no setup block or saved path by module
    (walk those screens and save blocks first), cases that fall back to the default account, and taps on controls that
    look paid but are not known spending controls. Show it with the plan; it never blocks.
    `case_warnings` groups case problems that end runs Inconclusive however the app behaves (a bundled checkpoint, no
    text to type, steps never explored, another app needed): relay them with the plan, and fix the shared ones. Unclear cases and accounts that could not be put in place get one more try at the end, except
    cases that may have spent tickets. The finished session has `report`: every case passed, failed, or could not run with
    the reason, also noted on cases that have never run. ticket_limit is the total in-app tickets the stated costs may add up
    to, by default tickets_needed; a case that states no cost may not spend any. default_actor names the account kind for cases that do not say; empty uses default_actor from data-profiles/actors.json.
    resume_session_id runs only the cases an interrupted session never reached. Twomi Android UAT only; for other apps
    use run_test_suite with keep_going=true.
    """
    if resume_session_id:
        if case_ids is not None:raise ValueError('Give either case_ids or resume_session_id.')
        case_ids = get_run_progress(resume_session_id).get('skipped_case_ids') or []
        if not case_ids:raise ValueError('That session is still running or left no cases to resume.')
    if ticket_limit is not None and (type(ticket_limit) is not int or not 0 <= ticket_limit <= 1000):raise ValueError('ticket_limit must be 0-1000.')
    report, saved = _check_suite(workspace_id, project, suite, 'Android', case_ids, default_actor)
    if ticket_limit is None:
        # The stated costs of the cases that can run; the balance check below decides whether the accounts can pay them.
        ticket_limit = min(1000, sum(actors.case_conditions(saved[row['case_id']], [])['spends'] for row in report['cases']
                                     if row['status'] != 'needs_fix' and not saved[row['case_id']].get('sandbox')))
    left_out = [{'case_id': row['case_id'], 'title': row['title'], 'why': 'No account fits. ' + row['why']} for row in report['cases'] if row['status'] == 'needs_fix']
    usable = [row for row in report['cases'] if row['status'] != 'needs_fix']
    # Grouped by account first, because the limit is used up in run order.
    groups: dict[tuple[str, str | None], list[dict[str, Any]]] = {}
    for row in usable:
        groups.setdefault((row['actor'], row['account']), []).append(row)
    ordered = [row for rows in groups.values() for row in rows]
    refused = actors.over_limit([saved[row['case_id']] for row in ordered], ticket_limit)
    left_out += [{'case_id': row['case_id'], 'title': row['title'], 'why': refused[row['case_id']]} for row in ordered if row['case_id'] in refused]
    plan = [{'actor': actor, 'username': username, 'case_ids': ids} for (actor, username), rows in groups.items()
            if (ids := [row['case_id'] for row in rows if row['case_id'] not in refused])]
    summary = {'counts': report['counts'], 'database': report['database'], 'fixes': report['fixes'], 'ticket_warnings': report['ticket_warnings'], 'logins_missing': report['logins_missing'],
               'auto_picked': report['auto_picked'],
               'tickets_needed': sum(actors.case_conditions(saved[row['case_id']], [])['spends'] for row in ordered if not saved[row['case_id']].get('sandbox')), 'ticket_limit': ticket_limit,
               'ticket_balances': report.get('ticket_balances', []),
               'top_up': actors.short_of_tickets(report.get('ticket_balances', []), report['database']),
               'left_out': left_out,
               'confirm_on_phone': [{'title': row['title'], 'why': row['why']} for row in usable if row['status'] == 'check_on_phone'],
               'plan': [{**group, 'cases': len(group['case_ids'])} for group in plan],
               # Read-only checks; they warn and never block, since the batch also waits for an unplugged phone.
               'phone': batch.phone_readiness(serial, os.getenv('ADB_PATH') or 'adb'),
               # Case problems that end a run Inconclusive however the app behaves; they warn and never leave a case out.
               'case_warnings': skill_import.group_case_warnings([saved[row['case_id']] for row in report['cases']]),
               'readiness': report.get('readiness', []),
               # An MCP server or busy bridge on older code would run this batch by yesterday's rules.
               'code_warnings': dashboard_runtime.code_warnings()}
    # Emails go in this reply only; `plan` and the session keep usernames.
    emails = _account_emails([row['account'] for row in report['cases'] if row.get('account')] + [row['account'] for row in summary['ticket_balances']])
    summary['plan'] = [{**group, 'email': emails.get(group['username'] or '', '')} for group in summary['plan']]
    summary['ticket_balances'] = [{**row, 'email': emails.get(row['account'], '')} for row in summary['ticket_balances']]
    summary['top_up'] = actors.short_of_tickets(report.get('ticket_balances', []), report['database'], emails)
    if dry_run:
        return {'dry_run': True, 'execution_started': False, **summary}
    if summary['top_up']:
        # Never start a batch the accounts cannot pay for: the user tops up first.
        return {'dry_run': False, 'execution_started': False, 'stopped_for': 'tickets', **summary}
    client = _library_dashboard()
    if not plan:
        for item in left_out:
            batch.note_not_run(client, workspace_id, item['case_id'], item['why'])
        return {'dry_run': False, 'execution_started': False, **summary}
    session = _start_batch({'workspace_id': workspace_id, 'dashboard_url': client.url,
        'cases': [{'id': case_id, 'revision': saved[case_id]['revision']} for group in plan for case_id in group['case_ids']],
        'actor_plan': plan, 'left_out': left_out, 'ticket_limit': ticket_limit, 'serial': serial, 'conditions_confirmed': conditions_confirmed, 'start_mode': 'relaunch', 'max_steps': max_steps,
        'allow_consent': allow_consent, 'allow_purchase': allow_purchase, 'allow_delete_account': allow_delete_account, 'allow_transfer': allow_transfer, 'allow_store_checkout': allow_store_checkout,
        'replay': replay, 'authorizations': authorizations or {}, 'evidence_level': evidence_level or ''}, request_id)
    return {'dry_run': False, **summary, 'session': session}

"""Actor matching and the read-only account lookup. Synthetic inputs only; no database, device or dashboard is used."""
import os
from pathlib import Path
import re
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scout_mobile.contracts import actors
from scout_mobile import mcp_server
from scout_mobile.services import uat_accounts
from checks.tool_patch import patch_tools

STYLES = mcp_server.AVATAR_STYLES
URL = 'postgresql://reader:S3cret%21@uat-db.example.internal:5432/twomi_uat'


def case(preconditions='', title='TC-1-01 A case', **conditions):
    return {'id': title, 'title': title, 'preconditions': preconditions, 'starting_conditions': conditions}


def facts(**values):
    return {'tickets': 10, 'avatars': 2, 'styles': ['anime'], 'avatars_without_style': 0, 'empty_account': False, 'empty_accounts': 0, 'videos': 1, 'active_plan': False, **values}


class PickActorTest(unittest.TestCase):
    def setUp(self):
        self.actors = actors.load()

    def pick(self, *args, **kwargs):
        return actors.pick_actor(case(*args, **kwargs), self.actors)['actor']

    def test_phrases_and_priority(self):
        for text, expected in (('Signed in with an avatar', 'creator'), ('Signed in, avatarless account', 'newcomer'),
                               ('Signed in; old avatar with free text', 'old_timer'), ('Signed in with two accounts', 'switcher'), ('Guest on the feed', 'guest')):
            self.assertEqual(self.pick(text), expected, text)

    def test_named_actor_wins_and_unknown_one_is_not_guessed(self):
        self.assertEqual(self.pick('Guest', account_role='creator'), 'creator')
        self.assertEqual(self.pick('Guest', account_role='old-timer'), 'old_timer')
        self.assertIsNone(self.pick('Guest', account_role='premium'))

    def test_signed_out_condition_means_guest(self):
        self.assertEqual(self.pick('', login_state='signed_out'), 'guest')

    def test_unstated_account_goes_to_a_person(self):
        self.assertIsNone(self.pick('Feed has loaded'))

    def test_phrase_must_be_whole_words(self):
        self.assertIsNone(self.pick('Avatarium screen is open'))

    def test_importer_footer_is_ignored(self):
        self.assertIsNone(self.pick(f'Feed has loaded\n\n{actors.SOURCE_LABEL} avatar guest'))

    def test_equal_priority_is_a_tie_for_a_person(self):
        tied = [actors.parse_actor({'key': key, 'name': key, 'description': 'd', 'phrases': ['member']}) for key in ('one', 'two')]
        self.assertIn('More than one actor', actors.pick_actor(case('A member'), tied)['why'])


class ChooseAccountTest(unittest.TestCase):
    def setUp(self):
        self.creator = actors.find(actors.load(), 'creator')

    def test_fits_then_spare_then_hold(self):
        known = {'main': facts(tickets=0), 'spare': facts()}
        self.assertEqual(actors.choose_account(self.creator, ['spare'], known)['status'], 'ready')
        chosen = actors.choose_account(self.creator, ['main', 'spare'], known)
        self.assertEqual(chosen['account'], 'spare')
        self.assertIn('needs 1 tickets, has 0', chosen['why'])
        self.assertEqual(actors.choose_account(self.creator, ['main'], known)['status'], 'needs_fix')

    def test_never_offers_an_account_that_was_not_approved(self):
        result = actors.choose_account(self.creator, ['missing'], {'other': facts()})
        self.assertEqual((result['status'], result['account']), ('needs_fix', None))

    def test_fewer_than_is_an_upper_limit(self):
        extra = actors.case_conditions(case('Own avatar. The login has fewer than 2 tickets.'), STYLES)
        self.assertEqual((extra['min_tickets'], extra['max_tickets']), (0, 1))
        rich = actors.choose_account(self.creator, ['rich'], {'rich': facts(tickets=127)}, extra)
        self.assertEqual(rich['status'], 'needs_fix')
        self.assertIn('needs at most 1 tickets, has 127', rich['why'])
        both = actors.choose_account(self.creator, ['rich', 'poor'], {'rich': facts(tickets=127), 'poor': facts(tickets=1)}, extra)
        self.assertEqual(both['account'], 'poor')

    def test_case_conditions_are_added(self):
        extra = actors.case_conditions(case('Signed in, 50 credits and a Chibi avatar'), STYLES)
        self.assertEqual(extra, {'min_tickets': 50, 'max_tickets': None, 'styles': ['chibi'], 'spends': 0, 'facts': {}, 'gaps': {}, 'phone_check': ''})
        result = actors.choose_account(self.creator, ['main'], {'main': facts()}, extra)
        self.assertIn('needs 50 tickets, has 10', result['why'])
        self.assertIn('no chibi avatar', result['why'])

    def test_without_database_or_with_phone_check_it_is_not_called_ready(self):
        self.assertEqual(actors.choose_account(self.creator, ['main'], None)['status'], 'check_on_phone')
        newcomer = actors.find(actors.load(), 'newcomer')
        self.assertEqual(actors.choose_account(newcomer, ['main'], {})['status'], 'check_on_phone')

    # Synthetic conditions: a workspace declares its own in actors.json, so Scout holds no app's words.
    PACK = [actors.Condition(patterns=[r'with the gold pack'], fact='gold_pack', value=True, gap='has no gold pack'),
            actors.Condition(patterns=[r'shows the gold pack offer'], fact='gold_pack', value=False, gap='already has the gold pack',
                             phone_check='Confirm the offer shows on the phone.'),
            actors.Condition(patterns=[r'owns a framed photo'], phone_check='Confirm on the phone that the account owns a framed photo.')]

    def test_declared_conditions_are_read_from_the_lookup_facts(self):
        without = actors.case_conditions(case('An own avatar that shows the gold pack offer.'), STYLES, self.PACK)
        self.assertEqual(without['facts'], {'gold_pack': False})
        bought = actors.choose_account(self.creator, ['main'], {'main': facts(gold_pack=True)}, without)
        self.assertEqual((bought['status'], bought['why']), ('needs_fix', 'main already has the gold pack.'))
        self.assertEqual(actors.choose_account(self.creator, ['main'], {'main': facts(gold_pack=False)}, without)['status'], 'check_on_phone')
        unlocked = actors.case_conditions(case('Own avatar with the gold pack.'), STYLES, self.PACK)
        self.assertEqual(actors.choose_account(self.creator, ['main'], {'main': facts(gold_pack=False)}, unlocked)['why'], 'main has no gold pack.')
        self.assertEqual(actors.choose_account(self.creator, ['main'], {'main': facts(gold_pack=True)}, unlocked)['status'], 'ready')
        unread = actors.choose_account(self.creator, ['main'], {'main': facts()}, unlocked)
        self.assertIn('does not read gold_pack', unread['why'])
        self.assertEqual(actors.case_conditions(case('Signed in, 50 credits'), STYLES, self.PACK)['facts'], {})

    def test_what_the_lookup_cannot_see_is_never_called_ready(self):
        extra = actors.case_conditions(case('Signed in and owns a framed photo'), STYLES, self.PACK)
        result = actors.choose_account(self.creator, ['main'], {'main': facts()}, extra)
        self.assertEqual(result['status'], 'check_on_phone')
        self.assertIn('framed photo', result['why'])

    def test_twomi_declares_its_conditions_in_its_workspace(self):
        declared = actors.conditions(actors.ROOT / 'data-profiles' / 'workspaces' / 'twomi-uat' / 'actors.json')
        extra = actors.case_conditions(case('An own avatar whose chat shows the Emotion pack (heart) button (CA-6030).'), STYLES, declared)
        self.assertEqual(extra['facts'], {'emotion_pack': False})

    def test_cases_that_fit_alone_but_not_together_are_reported(self):
        cases = [case('Signed in. Spends about 4 ticket(s).', f'TC-1-0{n}') for n in range(3)]
        for tickets, warnings in ((12, 0), (11, 1)):
            report = actors.check_cases(cases, actors.load(), {'creator': ['main']}, {'main': facts(tickets=tickets)}, STYLES)
            self.assertEqual((report['counts']['ready'], len(report['ticket_warnings'])), (3, warnings))

    def test_each_paying_account_gets_its_balance_against_what_its_cases_need(self):
        cases = [case('Signed in. Spends about 4 ticket(s).', f'TC-1-0{n}') for n in range(3)] + [case('Signed in', 'TC-1-09')]
        cases.append({**case('Signed in. Spends about 9 ticket(s).', 'TC-1-08'), 'sandbox': {'scenario': 'x'}})  # Fixtures spend nothing real.
        report = actors.check_cases(cases, actors.load(), {'creator': ['main']}, {'main': facts(tickets=11)}, STYLES)
        self.assertEqual(report['ticket_balances'], [{'account': 'main', 'tickets': 11, 'needed': 12, 'enough': False}])
        self.assertEqual(len(actors.short_of_tickets(report['ticket_balances'], '')), 1)
        self.assertEqual(actors.short_of_tickets([{'account': 'main', 'tickets': 12, 'needed': 12, 'enough': True}], ''), [])

    def test_report_groups_one_fix_for_many_cases(self):
        cases = [case('Signed in', f'TC-1-0{n}') for n in range(3)] + [case('Guest', 'TC-1-09')]
        report = actors.check_cases(cases, actors.load(), {}, None, STYLES)
        self.assertEqual(report['counts'], {'ready': 1, 'check_on_phone': 0, 'needs_fix': 3})
        self.assertEqual([fix['cases'] for fix in report['fixes']], [3])
        self.assertEqual(report['runnable_case_ids'], ['TC-1-09'])


class StoreTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.list, self.local = Path(folder.name) / 'actors.json', Path(folder.name) / 'accounts.local.json'
        self.actor = {'key': 'subscriber', 'name': 'Subscriber', 'description': 'Has a plan', 'phrases': ['active plan'], 'needs': {'active_plan': True}}

    def test_new_actor_is_saved_only_after_dry_run(self):
        actors.save(self.actor, path=self.list)
        self.assertFalse(self.list.exists())
        actors.save(self.actor, False, self.list)
        self.assertEqual(actors.load(self.list)[0].needs.active_plan, True)

    def test_overlap_is_reported(self):
        actors.save(self.actor, False, self.list)
        warnings = actors.save({**self.actor, 'key': 'copy', 'name': 'Copy'}, path=self.list)['warnings']
        self.assertTrue(any('exactly the same account' in item for item in warnings))

    def test_unknown_needs_and_bad_keys_are_refused(self):
        for change in ({'needs': {'email': 'x'}}, {'key': 'Bad Key'}):
            with self.assertRaises(ValueError):
                actors.parse_actor({**self.actor, **change})

    def test_accounts_accept_usernames_only(self):
        actors.save(self.actor, False, self.list)
        self.assertEqual(actors.assign('subscriber', ['@QA_One', 'qa_one', 'qa_two'], self.list, self.local)['subscriber'], ['qa_one', 'qa_two'])
        with self.assertRaisesRegex(ValueError, 'Never an email'):
            actors.assign('subscriber', ['qa@example.com'], self.list, self.local)
        self.assertEqual(actors.assign('subscriber', [], self.list, self.local), {})


class LookupTest(unittest.TestCase):
    def run_lookup(self, usernames, stdout='', returncode=0, stderr=''):
        with patch.dict(os.environ, {'SCOUT_UAT_DB_URL': URL}), patch.object(uat_accounts, '_psql', return_value='psql'), \
                patch.object(uat_accounts.subprocess, 'run', return_value=SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)) as run:
            return uat_accounts.lookup(usernames), run

    def test_query_only_reads_and_selects_nothing_personal(self):
        for query in (uat_accounts.QUERY, uat_accounts.SEARCH.replace("and t.password <> ''", '')):self.check_query(query)

    def check_query(self, query):
        statements = [item.strip().casefold() for item in query.split(';') if item.strip()]
        self.assertEqual(statements[0], 'begin transaction read only')
        self.assertTrue(statements[1].startswith('with picked as'))
        self.assertEqual(statements[2:], ['rollback'])
        for word in ('insert', 'update', 'delete', 'merge', 'truncate', 'create', 'alter', 'drop', 'grant', 'email', 'phone', 'password', 'token', 'otp', 'message', 'salt', 'dob'):
            self.assertIsNone(re.search(rf'\b{word}', query.casefold()), word)

    def test_read_only_session_and_no_secret_on_the_command_line(self):
        found, run = self.run_lookup(['QA_One'], 'username,empty_account,tickets,avatars,empty_accounts,styles,avatars_without_style,videos,active_plan,login,last_used\nqa_one,f,5,2,1,"anime,chibi",1,0,t,7,2026-12-01\n')
        self.assertEqual(found, {'qa_one': {'tickets': 5, 'avatars': 2, 'styles': ['anime', 'chibi'], 'avatars_without_style': 1, 'empty_account': False, 'empty_accounts': 1, 'videos': 0, 'active_plan': True, 'emotion_pack': False}})
        command, options = run.call_args.args[0], run.call_args.kwargs
        self.assertFalse(any(secret in ' '.join(command) for secret in ('S3cret', 'reader', 'example.internal')))
        self.assertIn('default_transaction_read_only=on', options['env']['PGOPTIONS'])
        self.assertIn('statement_timeout', options['env']['PGOPTIONS'])
        self.assertEqual(options['input'], uat_accounts.QUERY)

    def test_search_suggests_one_entry_per_login_that_fits(self):
        row = lambda **values: {'tickets': 5, 'avatars': 1, 'styles': ['anime'], 'avatars_without_style': 0, 'empty_account': False, 'empty_accounts': 0, 'videos': 0, 'active_plan': False, 'last_used': '', **values}
        facts = {'main': row(login='1', empty_accounts=1), 'spare': row(login='1', empty_accounts=1, empty_account=True), 'solo': row(login='2'), 'new': row(login='3', avatars=0, empty_accounts=1, empty_account=True)}
        names = lambda key, **extra: [entry['usernames'] for entry in actors.matches(actors.find(actors.load(), key), facts, extra)]
        self.assertEqual(names('newcomer'), [['spare'], ['new']])
        self.assertEqual(names('switcher'), [['main']])
        self.assertEqual(names('creator'), [['main'], ['solo']])
        self.assertEqual((names('creator', max_tickets=1), names('creator', styles=['realistic'])), ([], []))

    def test_sql_in_a_username_never_reaches_the_database(self):
        for name in ("x'; drop table members; --", 'a,b', 'qa@example.com'):
            with patch.object(uat_accounts.subprocess, 'run') as run, self.assertRaises(ValueError):
                uat_accounts.lookup([name])
            run.assert_not_called()

    def test_bad_settings_are_refused_without_quoting_them(self):
        for value in (f'SCOUT_UAT_DB_URL={URL}', URL.replace('twomi_uat', 'DATABASE'), URL.replace('uat-db', 'prod-db'), URL.replace('uat-db', 'db'), 'uat-db.example.internal'):
            with self.assertRaises(uat_accounts.LookupUnavailable) as caught:
                uat_accounts.connection(value)
            for secret in ('S3cret', 'reader', 'example.internal'):
                self.assertNotIn(secret, str(caught.exception))

    def test_database_errors_are_not_passed_through(self):
        with self.assertRaises(uat_accounts.LookupUnavailable) as caught:
            self.run_lookup(['qa_one'], returncode=2, stderr='password authentication failed for user "reader" at 10.0.0.1')
        self.assertNotIn('reader', str(caught.exception))


class ToolTest(unittest.TestCase):
    def test_tools_are_registered_and_none_accepts_sql(self):
        tools = {tool.name: tool for tool in mcp_server.mcp._tool_manager.list_tools()}
        for name in ('list_actors', 'save_actor', 'set_actor_accounts', 'check_actor_accounts', 'check_before_run'):
            self.assertFalse({'sql', 'query'} & set(tools[name].parameters['properties']), name)

    def test_check_before_run_works_without_the_database(self):
        saved = [case('Signed in', 'TC-1-01'), case('Guest', 'TC-1-02')]
        client = SimpleNamespace(request=lambda path: saved)
        with patch_tools('load_local_env'), patch_tools('_library_dashboard', return_value=client), \
                patch_tools('_suite_cases', return_value=saved), patch.object(actors, 'accounts', return_value={'creator': ['qa_one']}), \
                patch.object(actors, '_scoped', lambda path: path.parent / 'workspaces' / 'twomi-uat' / path.name), \
                patch.dict(os.environ, {'SCOUT_UAT_DB_URL': '', 'SCOUT_ACCOUNT_CREATOR_EMAIL': '', 'JEV_ACCOUNT_CREATOR_EMAIL': ''}):
            report = mcp_server.check_before_run('00000000-0000-4000-8000-000000000001', 'P', 'S', 'Android')
        self.assertEqual(report['counts'], {'ready': 1, 'check_on_phone': 1, 'needs_fix': 0})
        self.assertIn('not set', report['database'])
        self.assertEqual(report['logins_missing'], ['creator'])
        self.assertFalse(report['execution_started'])


class LoginsMissingTest(unittest.TestCase):
    REPORT = {'by_actor': {'creator': 2, 'newcomer': 1, 'guest': 1},
              'cases': [{'actor': 'creator', 'account': 'shared_dog'}, {'actor': 'creator', 'account': 'shared_dog'},
                        {'actor': 'newcomer', 'account': 'own_pw'}, {'actor': 'guest', 'account': None}]}

    def run_check(self, usable, env=None):
        with patch_tools('fixed_uat_passwords', lambda: ['Shared-1']), \
                patch.object(mcp_server.account_switch, 'loginnable', lambda names: set(usable) & set(names)), \
                patch.dict(os.environ, {'SCOUT_ACCOUNT_NEWCOMER_EMAIL': '', 'JEV_ACCOUNT_NEWCOMER_EMAIL': '', **(env or {})}):
            return mcp_server._logins_missing(self.REPORT, {'guest'})

    def test_shared_password_counts_only_for_accounts_it_matches(self):
        self.assertEqual(self.run_check({'shared_dog'}), ['newcomer'])

    def test_per_actor_env_login_covers_an_account_with_its_own_password(self):
        self.assertEqual(self.run_check({'shared_dog'}, {'SCOUT_ACCOUNT_NEWCOMER_EMAIL': 'x', 'SCOUT_ACCOUNT_NEWCOMER_PASSWORD': 'y'}), [])


class AutoPickTest(unittest.TestCase):
    def setUp(self):
        self.actors = actors.load()

    def test_reserves_one_login_per_actor_and_pinned_wins(self):
        data = {'pinned_dog': facts(login=1, avatars=2, tickets=5, styles=['anime']),
                'free_dog': facts(login=1, avatars=2, tickets=5, styles=['anime']),  # same login as the pinned one
                'empty_one': facts(login=2, avatars=0, empty_account=True, styles=[])}
        approved, picks = actors.auto_pick(self.actors, {'creator', 'newcomer'}, {'creator': ['pinned_dog']}, data)
        # The pinned creator account is kept; newcomer gets a fitting account on a different login.
        self.assertEqual(approved['creator'], ['pinned_dog'])
        self.assertEqual(approved['newcomer'], ['empty_one'])
        self.assertEqual(set(picks), {'newcomer'})

    def test_no_double_booking_when_only_one_login_fits(self):
        data = {'only_empty': facts(login=7, avatars=0, empty_account=True, styles=[])}
        # Both newcomer and switcher want an empty account, but one login cannot serve two actors.
        approved, picks = actors.auto_pick(self.actors, {'newcomer', 'switcher'}, {}, data)
        picked = [names[0] for names in approved.values()]
        self.assertEqual(picked.count('only_empty'), 1)


if __name__ == '__main__':
    unittest.main()


class DefaultActorTest(unittest.TestCase):
    """actors.json's default_actor covers cases that do not say which account they need, and survives saves."""

    def test_default_is_read_checked_and_kept(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / 'actors.json'
        path.write_text('{"version": 1, "default_actor": "creator", "actors": [{"key": "creator", "name": "Creator", "description": "Main account"}]}')
        self.assertEqual(actors.default_key(path), 'creator')
        actors.save({'key': 'subscriber', 'name': 'Subscriber', 'description': 'Has a plan', 'phrases': ['active plan']}, False, path)
        self.assertEqual(actors.default_key(path), 'creator')
        path.write_text('{"version": 1, "default_actor": "nobody", "actors": []}')
        with self.assertRaisesRegex(ValueError, 'No actor "nobody"'):
            actors.default_key(path)


class SpendEstimateTest(unittest.TestCase):
    """Ticket spend from QC wording: a stated cost, or a step that taps a spending control from apps.json (synthetic)."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        apps = Path(folder.name) / 'apps.json'
        apps.write_text('{"version": 1, "apps": {"com.example.app": {"spends": ["\\\\bto life\\\\b", "^unlock\\\\b"]}}}')
        patcher = patch.object(actors, 'APPS_FILE', apps)
        patcher.start()
        self.addCleanup(patcher.stop)

    def spend(self, steps='', expected='', preconditions=''):
        return actors.spend_estimate({'platform': 'Android', 'app_id': 'com.example.app', 'steps': steps, 'expected': expected, 'preconditions': preconditions})

    def test_tapping_a_paid_control_counts_but_looking_at_it_does_not(self):
        self.assertEqual(self.spend('1. Fill in the story.\n2. Tap Bring Mio to life.'), 1)
        self.assertEqual(self.spend('1. Look at the Bring to life button.'), 0)
        self.assertEqual(self.spend('1. Tap "Unlock for 3 tickets".'), 3)
        # Setup text before "Then run the case:" is the saved path's, not the case's.
        self.assertEqual(self.spend('Setup (...): the Bring to life screen.\n\nThen run the case:\n1. Tap Back.'), 0)

    def test_stated_costs_count(self):
        self.assertEqual(self.spend(expected='1. 2 tickets are taken once.'), 2)
        self.assertEqual(self.spend(preconditions='The case spends 3 tickets.'), 3)
        self.assertEqual(actors.spend_estimate({'platform': 'Android', 'app_id': 'com.other.app', 'steps': '1. Tap Bring Mio to life.'}), 0)

    def test_spend_never_exceeds_the_tickets_the_user_holds(self):
        tap = {'platform': 'Android', 'app_id': 'com.example.app', 'steps': '1. Tap Bring Mio to life.'}
        self.assertEqual(actors.case_conditions({**tap, 'preconditions': 'The user has 0 tickets.'}, [])['spends'], 0)
        self.assertEqual(actors.case_conditions({**tap, 'preconditions': 'The user has 5 tickets.'}, [])['spends'], 1)
        self.assertEqual(actors.case_conditions({**tap, 'preconditions': 'The user is on Tell her more.'}, [])['spends'], 1)


class ReadinessTest(unittest.TestCase):
    """The dry run's readiness check on synthetic cases: start points by module, default accounts, unlisted paid controls."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        apps = Path(folder.name) / 'apps.json'
        apps.write_text('{"version": 1, "apps": {"com.example.app": {"spends": ["\\\\bto life\\\\b"]}}}')
        patcher = patch.object(actors, 'APPS_FILE', apps)
        patcher.start()
        self.addCleanup(patcher.stop)

    def case(self, title, trace='Shop (REQ-01)', steps='1. Tap Back.', actions=(), preconditions='The user is on Home.'):
        return {'id': title, 'title': title, 'app_id': 'com.example.app', 'steps': steps, 'execution': {'actions': list(actions)} if actions else None,
                'preconditions': f'{preconditions}\n\n[generate-test-cases] ID: {title}; Trace: {trace}; Steps: from the spec; Source: x'}

    def test_groups_what_a_new_ticket_lacks(self):
        cases = [self.case('TC-1-A'), self.case('TC-1-B'), self.case('TC-1-C', trace='Chat (REQ-02)'),
                 self.case('TC-1-D', actions=[{'operation': 'USE_BLOCK'}], steps='1. Tap "Buy for 50 coins".\n2. Tap Bring Mio to life.'),
                 self.case('TC-1-E', actions=[{'operation': 'TAP'}], preconditions='A premium subscriber is on Home.')]
        rows = [{'case_id': 'TC-1-E', 'title': 'TC-1-E', 'actor_why': actors.DEFAULT_WHY}, {'case_id': 'TC-1-A', 'title': 'TC-1-A', 'actor_why': 'Named.'}]
        found = {group['check']: group for group in actors.readiness(cases, rows)}
        self.assertEqual([(m['module'], m['cases']) for m in found['no_start_point']['modules']], [('Shop (REQ-01)', 2), ('Chat (REQ-02)', 1)])
        self.assertEqual((found['default_account']['titles'], found['default_account']['names_account']), (['TC-1-E'], ['TC-1-E']))
        # Bring to life is a known spending control; the coin purchase is not.
        self.assertEqual([c['label'] for c in found['unlisted_paid_control']['controls']], ['Buy for 50 coins'])

    def test_nothing_to_report(self):
        self.assertEqual(actors.readiness([self.case('TC-1-A', actions=[{'operation': 'USE_BLOCK'}])], []), [])


class AccountEmailTest(unittest.TestCase):
    """Login emails are shown with usernames in account replies (synthetic lookups)."""

    def test_top_up_names_the_email(self):
        line = actors.short_of_tickets([{'account': 'qa_one', 'tickets': 0, 'needed': 2, 'enough': False}], '', {'qa_one': 'qa1@example.test'})
        self.assertTrue(line[0].startswith('qa_one (qa1@example.test) has 0 tickets'))
        self.assertTrue(actors.short_of_tickets([{'account': 'qa_one', 'tickets': 0, 'needed': 2, 'enough': False}], '')[0].startswith('qa_one has'))

    def test_lookup_is_case_insensitive_and_survives_no_database(self):
        with patch.object(uat_accounts, 'emails', return_value={'qa_one': 'qa1@example.test'}):
            self.assertEqual(mcp_server._account_emails(['QA_One', '']), {'QA_One': 'qa1@example.test'})
        with patch.object(uat_accounts, 'emails', side_effect=uat_accounts.LookupUnavailable('no database')):
            self.assertEqual(mcp_server._account_emails(['qa_one']), {})

"""Convert the generate-test-cases skill's cases.csv into Scout saved-case definitions.

Pure and dependency-light: no device, dashboard or network access. The skill's CSV is
the input contract; anything Scout cannot honestly run is reported, never saved.
"""
from __future__ import annotations

import csv
import hashlib
import io
import re
import uuid
from typing import Any, Callable

from . import setup_blocks

COLUMNS = ('ID', 'Title', 'Story', 'Priority', 'Mode', 'Negative', 'Preconditions', 'Steps', 'Expected result', 'Trace', 'Status')
# Optional: the setup block (from the app's MAP.md) whose end screen the steps start on, as `block | param=value | ...`.
OPTIONAL_COLUMNS = ('Setup',)
PRIORITIES = {'P0', 'P1', 'P2'}
HELD_MODES = {
    'MOCK': 'Needs forced server responses: attach a sandbox fixture from a real contract, then author it as a scenario matrix variant.',
    'STORE': 'Needs a tester to confirm the store or system dialog; Scout stops at purchase entry and never confirms checkout.',
    'BE': 'Needs BE/ops to trigger the change first; only the app-side check can be automated.',
    'MANUAL': 'Judged by eye; checkpoints cannot prove visual, media or timing quality.',
    'DEV': 'Logic only a unit test can prove; belongs to the developer.',
}
MODES = {'LIVE', *HELD_MODES}
SOURCE_LABEL = '[generate-test-cases]'
# Bump when conversion output changes, so re-imports update cases whose CSV rows did not change.
CONVERTER_VERSION = '3'
NAMESPACE = uuid.UUID('6f0c3a52-5a0e-4c61-9d3b-2f1e7f6a9b10')

# TC-6819-01 from a generate-test-cases CSV; TC-5567-STY-01 from a QC team table whose own IDs are STY-01.
_ID = re.compile(r'^TC-\d+-(?:[A-Z]{2,8}-)?\d+[a-z]?$')
_TBD = re.compile(r'\bTBD\b|pending contract', re.I)
_QUOTED = re.compile(r'"([^"]+)"|“([^”]+)”|「([^」]+)」')
# A quoted phrase in these clauses is not simply on screen, so it must stay a classification.
_NOT_LITERAL = re.compile(r"\b(no|not|never|without|absent|hidden|removed|disappears?|doesn't|or|if|unless|when|instead|before|until|previously)\b", re.I)
# Stating an absence or an end state only means something once the flow has finished.
_FINAL_ONLY = re.compile(r"\b(no|not|never|without|absent|hidden|removed|disappears?|doesn't|at the end|ends? on|remains? on|stays? on|finally)\b", re.I)
# A clause starting with a pronoun can't be judged without the clause before it.
_NEEDS_PREVIOUS = re.compile(r"^(it|its|they|their|this|that|these|those)\b", re.I)
SPEC_STEPS = 'Steps: from spec, confirm with exploration'
# Preconditions naming an account or test data, which plain text cannot enforce.
_NEEDS_SETUP = re.compile(r"\b(signed[ -]in|logged[ -]in|log[ -]?in|account|member|premium|owner|owns?|has an?|draft)\b", re.I)
# A trailing count changes between runs, so a label ending in one is matched by its prefix.
_TRAILING_COUNT = re.compile(r',?\s*\d[\d.,]*\s*[A-Za-z]*\s*$')
_STEPS_NOTE = re.compile(re.escape(SPEC_STEPS) + r'|Steps: explored in run [A-Za-z0-9_-]+')
UNEXPLORED_NOTE = ' Review first: this imported case\'s steps come from the spec and were not confirmed by exploration, and its setup may not have been checked, so this result does not establish an app bug.'
_SOURCE = re.compile(re.escape(SOURCE_LABEL) + r'.*\bSource: ([0-9a-f]{16})\s*$', re.S)
_LIMITATIONS = (
    (re.compile(r'\b(never|always|throughout|at no point|endless)\b', re.I), 'Claims an invariant over time; final checkpoints cannot prove it, so consider temporal_assertions.'),
    (re.compile(r'\b(analytics|event fires?|tracking)\b', re.I), 'Mentions analytics or backend behaviour, which screen evidence cannot prove.'),
    (re.compile(r'\brotat(e|ion)\b', re.I), 'Needs rotation, which Scout has no execution operation for.'),
)


INSTRUCTIONS = (
    'Output from the generate-test-cases skill (a cases.csv with TC-<ticket>-<NN> IDs) is the standard input for saved '
    'Scout cases, and so is a QC team test case list (tc_<feature>_<date>.md from rbt_manual_testing, one table headed '
    '# | Test Case | Pre-condition | Steps | Expected | Test Data | Priority), as a .md or .csv file (csv_path) or a Google '
    'Sheets link (sheet_url). Always convert '
    'them with import_generated_test_cases, dry run first; never map them by hand. Report held and rejected rows to the '
    'user. A held row with try_on_phone is not blocked: try it on the phone by its phone_routes (set its Mode to LIVE with '
    'those steps and re-import), and give it record_not_run_reason only after trying. After saving, run check_before_run: '
    'it reads each case\'s account needs from the UAT database and flags an account that does not fit, so a case that '
    'needs one is put to the user (find_accounts) instead of being marked not run. Also report '
    'the dry run\'s contract.server_dependent rows: their sandbox drafts come from the ticket\'s API contract '
    '(get_ticket_contract) and need a human review before save_sandbox_scenario. To run a ticket or suite, drive every one of its cases yourself in '
    'driver mode, one case at a time: mobile_session_start with case_ids=[case], check its checkpoints with mobile_check '
    'case_id, mobile_session_end; record_not_run_reason for a case that cannot run. Jev chooses steps only in runs '
    'started without an assistant: use run_suite_by_actor / run_test_suite (batches) only when the user asks for an '
    'unattended run. Read get_test_case_template before authoring any other case. '
    'Driver mode is the default way to explore and verify on a device: mobile_session_start, act on snapshot refs, '
    'record expectations with mobile_check, then mobile_session_end. Decide from the UI tree each reply returns; do not take '
    'a screenshot after an action, view one only for a visual question, and never open saved run screenshots to choose a step. Use run_mobile_test_from_prompt, run_test_case or '
    'run_test_suite only when the user asks for an unattended run.'
)
STANDARD = {
    'version': 1,
    'tool': 'import_generated_test_cases',
    'rule': 'Never map this CSV by hand. create_test_case, update_test_case, validate_test_cases and import_test_cases refuse TC-<ticket>-<NN> titles that lack the importer footer.',
    'columns': list(COLUMNS),
    'qc_markdown': 'A QC team file (tc_<feature>_<date>.md, columns # | Test Case | Pre-condition | Steps | Expected | Test Data | Priority) imports through the same tool: ID TC-<ticket>-<#>, Story the ticket, Mode LIVE, module the Trace, Test Data appended to the preconditions, Critical/High/Medium/Low as P0/P1/P2/P2; tracking and CMS rows are held. Rows without a Setup cell start from the setup block their preconditions name, through each block\'s screen_names.',
    'optional_columns': {'Setup': 'The setup block whose end screen the steps start on, from setup-blocks/<platform>/<package>/MAP.md, as `block | param=value | ...`; the importer runs its whole after chain first. Leave empty when the app has no map or no block fits.'},
    'mapping': {
        'title': '<ID> <Title>, cut to 160 characters', 'goal': 'Title and Expected result, which give the checkpoint classifier context', 'suite': '<Story> <Mode>', 'ticket_key': 'Story, uppercase',
        'comparison_key': 'ID', 'steps': 'Steps, one per line', 'expected': 'Expected result',
        'preconditions': 'Preconditions plus a footer holding ID, Priority, Mode, Negative, Trace and the source hash',
        'checkpoints': 'One required classification per semicolon-separated clause, joined to the clause before it when it starts with a pronoun; final for the last clause and for stated absences or end states, during_run otherwise; plus optional during_run text_present for quoted copy that is stated plainly',
        'execution': 'From Setup: one USE_BLOCK step per block in its after chain, each with the params it declares; the case\'s own steps then run from that block\'s end screen',
        'starting_conditions': 'Left at defaults, because the opening screen often cannot prove them; confirm prerequisites before running',
    },
    'saved_modes': ['LIVE'],
    'held_modes': HELD_MODES,
    'also_held': 'Rows marked TBD or pending contract.',
    'after_import': 'Explore each case with a bounded prompt run. Turn the confirmed path into a typed execution with draft_typed_path, adding REQUIRE steps for its account and test data, then call mark_generated_case_explored with that run ID, the execution, starting_conditions and checkpoints. Prefer control_state and exact text seen in that run over clauses the classifier must judge, because a final check sees only the last screen. Rows whose preconditions name an account or data are listed under setup_required and cannot be marked explored until something enforces them. Non-passing runs carry a review note until then.',
}


class Rejected(ValueError):
    """The row cannot be converted as written."""


class Held(ValueError):
    """The row is valid, but Scout should not run it yet."""


# A held mode is a guess made from the spec. These are ways a driver session can still run such a row on the phone,
# so a held row is tried there before anyone calls it blocked: (pattern over the row's text, modes it applies to, how).
PHONE_ROUTES = (
    (re.compile(r'\b(offline|no (?:internet|network|connection)|network (?:is )?(?:off|down|lost)|connection (?:drops|lost)|airplane|'
                r'(?:send|sending) fails?|failed (?:send|message)|fails? to send)\b', re.I), {'MOCK', 'BE', 'MANUAL'},
     'Turn the network off on the phone during a driver session (supplemental ADB: adb shell svc wifi disable and svc data '
     'disable, then enable both); label that evidence as supplemental.'),
    (re.compile(r'\b(analytics|tracking|track(?:ed)?|log(?:s|ged)? (?:an? )?event|event (?:fires|is sent|is logged)|logEvent|firebase)\b', re.I),
     {'DEV', 'BE', 'MANUAL', 'LIVE'},
     'Debug builds may log analytics events to logcat (see the app\'s NOTES.md): drive the steps and read logcat as '
     'supplemental ADB evidence.'),
    (re.compile(r'\b(language|japanese|日本語|locale|english)\b', re.I), {'MANUAL', 'DEV'},
     'Switch the app language with a setup block (MAP.md) inside the session, and switch it back afterwards.'),
    (re.compile(r'\b(background|foreground|restart|kill(?:ed)?|cold start|reopen)\b', re.I), {'MANUAL', 'DEV', 'BE'},
     'Background or restart the app with Scout\'s typed actions in a driver session.'),
)
MANUAL_ROUTE = ('Drive it: record each visual expectation as a described checkpoint, check it with mobile_check case_id, '
                'then judge the screenshot with review_check (not_observable when a still cannot settle it).')


def phone_routes(row: dict[str, Any], mode: str) -> list[str]:
    """Ways a held row can still run on the phone. Empty when none is known; then the hold stands."""
    text = ' '.join(str(row.get(name) or '') for name in ('Title', 'Preconditions', 'Steps', 'Expected result'))
    routes = [how for pattern, modes, how in PHONE_ROUTES if mode in modes and pattern.search(text)]
    return routes + ([MANUAL_ROUTE] if mode == 'MANUAL' else [])


QC_COLUMNS = ('#', 'Test Case', 'Pre-condition', 'Steps', 'Expected', 'Test Data', 'Priority')
QC_PRIORITY = {'CRITICAL': 'P0', 'HIGH': 'P1', 'MEDIUM': 'P2', 'LOW': 'P2'}
_QC_ID = re.compile(r'^[A-Z]{2,8}-\d+[a-z]?$')
_QC_MODULE = re.compile(r'^\*\*Module:\s*(.+?)\*\*$')
_TICKET = re.compile(r'\b([A-Z][A-Z0-9]{1,9})-(\d+)\b')
# Rows Scout cannot settle on a device screen, held with the reason instead of saved as LIVE cases.
_QC_HELD = (
    (re.compile(r'\b(tracking|analytics|event (?:fires|is sent|is logged))\b', re.I), 'Checks analytics events, which screen evidence cannot prove; check them in the analytics tool.'),
    (re.compile(r'\bCMS\b'), 'Runs on the CMS website; import it with platform Web and the CMS start URL.'),
)


def is_qc_markdown(text: str) -> bool:
    """A QC team test case file (rbt_manual_testing): one pipe table headed `| # | Test Case | Pre-condition | ...`."""
    return any(_cells(line)[:len(QC_COLUMNS)] == list(QC_COLUMNS) for line in text.splitlines() if line.startswith('|'))


def _cells(line: str) -> list[str]:
    parts = re.split(r'(?<!\\)\|', line.strip())
    return [part.replace('\\|', '|').strip() for part in parts[1:-1]]


def _qc_ticket(lines: list[str], file_name: str, ticket: str) -> tuple[str, str]:
    """(story, number) from an explicit ticket, a `Jira: KEY-123` line near the top, or a tc_<key><number> file name."""
    if ticket:
        if not (given := _TICKET.fullmatch(ticket.strip().upper())):
            raise ValueError(f'ticket must look like CA-5567, not {ticket!r}.')
        return given.group(0), given.group(2)
    header = next((match for line in lines[:40] if line.strip().strip('|,"').lower().startswith('jira:') and (match := _TICKET.search(line))), None)
    if header:
        return header.group(0), header.group(2)
    if named := re.search(r'tc[_ -]?([a-z]{2,10})[_ -]?(\d+)', file_name, re.I):
        return f'{named.group(1).upper()}-{named.group(2)}', named.group(2)
    raise ValueError('Cannot tell the ticket: pass ticket (for example CA-5567), or add a "Jira: CA-5567" line, or name the file tc_ca5567_….')


def _qc_row(values: dict[str, str], module: str, story: str, number: str) -> dict[str, Any]:
    """One QC table row in the generate-test-cases CSV shape."""
    values = {key: value.replace('<br>', '\n').replace('<br/>', '\n').strip() for key, value in values.items()}
    data = values['Test Data'] if values['Test Data'].casefold() not in {'', 'none', '-', 'n/a'} else ''
    row = {'ID': f'TC-{number}-{values["#"]}', 'Title': values['Test Case'], 'Story': story,
           'Priority': QC_PRIORITY.get(values['Priority'].upper(), values['Priority']), 'Mode': 'LIVE', 'Negative': '',
           'Preconditions': ' '.join(part for part in (values['Pre-condition'], f'Test data: {data}' if data else '') if part),
           'Steps': values['Steps'], 'Expected result': values['Expected'], 'Trace': module, 'Status': '', 'Setup': ''}
    # What the case does, not what it needs first: a CMS setting in the preconditions is setup for an app case.
    about = ' '.join((module, values['Test Case'], values['Steps']))
    if reason := next((why for pattern, why in _QC_HELD if pattern.search(about)), ''):
        row['_held'] = reason
    return row


def _qc_header(cells: list[str]) -> bool:
    return [cell.strip().casefold() for cell in cells[:len(QC_COLUMNS)]] == [name.casefold() for name in QC_COLUMNS]


def parse_qc_markdown(text: str, file_name: str = '', ticket: str = '') -> list[dict[str, Any]]:
    """Rows in the generate-test-cases CSV shape from a QC team table, so the same import, checks and re-import rules
    apply. Ticket from `ticket`, the file's `Jira:` line, or its name; module rows become the Trace; Test Data joins the
    preconditions as `Test data:`; <br> becomes a line break. There is no Mode column: every row is LIVE unless it only
    checks tracking or the CMS, which are held with the reason."""
    story, number = _qc_ticket(text.splitlines(), file_name, ticket)
    rows, module, in_table = [], '', False
    for line in text.splitlines():
        if not line.startswith('|'):
            in_table = in_table and not line.strip() == ''
            continue
        cells = _cells(line)
        if _qc_header(cells):
            in_table = True
            continue
        if not in_table or all(set(cell) <= set('-: ') for cell in cells):
            continue
        if found := _QC_MODULE.match(cells[0]):
            module = found.group(1).strip()
            continue
        if not _QC_ID.match(cells[0]) or len(cells) < len(QC_COLUMNS):
            continue
        rows.append(_qc_row(dict(zip(QC_COLUMNS, cells)), module, story, number))
    if not rows:
        raise ValueError('No test case rows found under a "| # | Test Case | Pre-condition | ..." header.')
    return rows


def parse_qc_csv(text: str, file_name: str = '', ticket: str = '') -> list[dict[str, Any]]:
    """The QC table exported as CSV, or a Google Sheet in the same columns. The header row may follow title rows; a row
    whose first cell is "Module: X" (bold or not) sets the Trace for the rows below it."""
    table = list(csv.reader(io.StringIO(text.lstrip('\ufeff'), newline='')))
    start = next((index for index, cells in enumerate(table) if _qc_header(cells)), None)
    if start is None:
        raise ValueError('No "# | Test Case | Pre-condition | Steps | Expected | Test Data | Priority" header row.')
    story, number = _qc_ticket([','.join(cells) for cells in table[:start + 1]], file_name, ticket)
    rows, module = [], ''
    for cells in table[start + 1:]:
        first = (cells[0] if cells else '').strip()
        if found := re.match(r'^\**\s*Module:\s*(.+?)\s*\**$', first):
            module = found.group(1).strip()
            continue
        if _QC_ID.match(first) and len(cells) >= len(QC_COLUMNS):
            rows.append(_qc_row(dict(zip(QC_COLUMNS, [first, *cells[1:len(QC_COLUMNS)]])), module, story, number))
    if not rows:
        raise ValueError('No test case rows (IDs such as STY-01) under the QC header row.')
    return rows


def read_rows(text: str, file_name: str = '', ticket: str = '') -> list[dict[str, Any]]:
    """Import rows from any input a tester brings: the QC team's markdown table, a CSV or Google Sheet in the QC
    columns, or the generate-test-cases cases.csv."""
    if is_qc_markdown(text):
        return parse_qc_markdown(text, file_name, ticket)
    first = text.lstrip('\ufeff').splitlines()[:40]
    if any(_qc_header(cells) for cells in csv.reader(first)):
        return parse_qc_csv(text, file_name, ticket)
    return parse_csv(text)


_SHEET = re.compile(r'^https://docs\.google\.com/spreadsheets/d/([A-Za-z0-9_-]{20,})(?:/[^?#]*)?(?:[?#].*)?$')


def fetch_sheet(url: str, timeout: float = 30) -> tuple[str, str]:
    """(CSV text, sheet title) of the tab a Google Sheets link points at, through Google's CSV export. Works for sheets
    shared as "anyone with the link"; a private sheet answers with a sign-in page, which is refused with what to do."""
    import urllib.error, urllib.request
    match = _SHEET.match(url.strip())
    if not match:
        raise ValueError('sheet_url must be a https://docs.google.com/spreadsheets/d/<id>/… link.')
    gid = re.search(r'[#&?]gid=(\d+)', url)
    export = f'https://docs.google.com/spreadsheets/d/{match.group(1)}/export?format=csv' + (f'&gid={gid.group(1)}' if gid else '')
    private = ('The sheet is not shared for reading by link. Share it as "Anyone with the link: Viewer", or use File → Download → '
               'Comma-separated values (.csv) and pass that file as csv_path.')
    try:
        with urllib.request.urlopen(urllib.request.Request(export, headers={'User-Agent': 'scout-import'}), timeout=timeout) as response:
            body = response.read(5_000_001)
            kind, disposition = response.headers.get('Content-Type', ''), response.headers.get('Content-Disposition', '')
    except urllib.error.HTTPError as exc:
        raise ValueError(private if exc.code in {401, 403, 404} else f'Google Sheets answered {exc.code}.') from None
    except urllib.error.URLError as exc:
        raise ValueError(f'Could not reach Google Sheets: {exc.reason}.') from None
    if len(body) > 5_000_000:
        raise ValueError('The sheet export is over 5 MB.')
    if 'text/csv' not in kind:
        raise ValueError(private)
    title = re.search(r"filename\*=UTF-8''([^;]+)|filename=\"([^\"]+)\"", disposition)
    from urllib.parse import unquote
    return body.decode('utf-8'), unquote((title.group(1) or title.group(2)) if title else '')


def parse_csv(text: str) -> list[dict[str, Any]]:
    reader = csv.DictReader(io.StringIO(text.lstrip('﻿'), newline=''))
    missing = [name for name in COLUMNS if name not in (reader.fieldnames or [])]
    if missing:
        raise ValueError(f'Not a generate-test-cases CSV; missing columns: {", ".join(missing)}.')
    return list(reader)


def split_steps(text: str) -> str:
    """Put `1. … 2. …` on separate lines, only following consecutive numbering."""
    text = text.strip()
    quoted = [found.span() for found in _QUOTED.finditer(text)]
    starts, position, number = [], 0, 1
    while match := re.compile(rf'(?:^|(?<=\s)){number}[.)]\s+').search(text, position):
        # "Go back to step 2. 2. Pick Chibi": the same number straight after this one starts the item, not this one.
        # '"That's 3. Tap one to swap it out."' is copy, not item 3.
        if re.match(rf'{number}[.)]\s+', text[match.end():]) or any(left < match.start() < right for left, right in quoted):
            position = match.end()
            continue
        starts.append(match.start())
        position, number = match.end(), number + 1
    if len(starts) < 2 or starts[0] != 0:
        return text
    return '\n'.join(text[start:end].strip() for start, end in zip(starts, [*starts[1:], len(text)]))


def split_clauses(text: str) -> list[str]:
    """Split an expected result on semicolons that are outside quoted copy."""
    quoted = [match.span() for match in _QUOTED.finditer(text)]
    clauses, start = [], 0
    for index, char in enumerate(text):
        if char in ';；' and not any(left < index < right for left, right in quoted):
            clauses.append(text[start:index])
            start = index + 1
    clauses.append(text[start:])
    return [clause.strip() for clause in clauses if clause.strip()]


def merge_clauses(clauses: list[str]) -> list[str]:
    """Keep together clauses the classifier could not judge alone."""
    merged: list[str] = []
    for clause in clauses:
        if merged and _NEEDS_PREVIOUS.match(clause):
            merged[-1] = f'{merged[-1]}; {clause}'
        else:
            merged.append(clause)
    return merged


_ITEM_NUMBER = re.compile(r'^\d+[.)]\s+')


def numbered_items(text: str) -> list[str]:
    """The items of a `1. … 2. …` list without their numbers, or [] when the text is not a numbered list."""
    lines = split_steps(text).split('\n')
    return [_ITEM_NUMBER.sub('', line).strip() for line in lines] if len(lines) > 1 else []


def build_checkpoints(expected: str) -> list[dict[str, Any]]:
    checkpoints, literals = [], []
    items = numbered_items(expected)
    # A numbered expected result describes one screen per step: one checkpoint each, judged during the run, the last
    # at the end. A single checkpoint for the whole list could only be judged on the final screen.
    clauses = [clause for item in items for clause in merge_clauses(split_clauses(item))] if items else merge_clauses(split_clauses(expected))
    for index, clause in enumerate(clauses, 1):
        # Earlier clauses may describe earlier screens; the last one is where the flow must end. In a numbered list an
        # absence belongs to its own step's screen.
        scope = 'final' if index == len(clauses) or (not items and _FINAL_ONLY.search(clause)) else 'during_run'
        checkpoints.append({'id': f'expected_{index}', 'expected': clause, 'scope': scope, 'required': True, 'method': 'classification'})
        if not _NOT_LITERAL.search(clause):
            for match in _QUOTED.finditer(clause):
                copy = next(group for group in match.groups() if group).strip()
                # Short single words match unrelated text, because the check is a substring.
                if (len(copy) >= 4 or ' ' in copy) and copy not in literals:
                    literals.append(copy)
    # Copy can be a toast between samples or in another language, so not seeing it cannot fail the run alone.
    checkpoints += [{'id': f'copy_{index}', 'expected': copy, 'scope': 'during_run', 'required': False, 'method': 'text_present'} for index, copy in enumerate(literals, 1)]
    if len(checkpoints) > 12:
        checkpoints = [{'id': 'expected_1', 'expected': expected, 'scope': 'final', 'required': True, 'method': 'classification'}]
    if any(len(item['expected']) > 1000 for item in checkpoints):
        raise Rejected('Expected result is too long for a checkpoint (1000 characters each); split the case.')
    return checkpoints


def setup_needed(preconditions: Any) -> str:
    """The author's preconditions, when they name an account or data a run should enforce."""
    text = str(preconditions or '').split(SOURCE_LABEL)[0].strip()
    return text if _NEEDS_SETUP.search(text) else ''


def declares_setup(starting_conditions: Any, execution: Any) -> bool:
    conditions = starting_conditions or {}
    return bool(conditions.get('account_role') or conditions.get('account_username') or conditions.get('required_data') or conditions.get('account') or conditions.get('login_state', 'any') != 'any'
                or any(action.get('operation') == 'REQUIRE' for action in (execution or {}).get('actions', [])))


_VIEW_NAME = re.compile(r'[a-z][a-z0-9]*(?:_[a-z0-9]+)+|[a-z]+[A-Z][A-Za-z0-9]*|[A-Z][A-Za-z0-9_]*\.[A-Za-z0-9_.]+')


def _screen_items(text: str) -> list[str]:
    """Visible text items: Android joins them with " · ", iOS with line breaks. iOS also lists internal view names
    (view_container, Twomi_UAT.LoginView), which users never see and which make poor wait texts."""
    if ' · ' in text or '\n' not in text:  # Android: visible text only, where usernames such as hilarious_dog are real
        return [item.strip() for item in text.split(' · ') if item.strip()]
    return [item.strip() for item in text.split('\n') if item.strip() and not _VIEW_NAME.fullmatch(item.strip())]


WEB_TEXT_ROLES = {'textbox', 'searchbox', 'combobox'}


def draft_path(trace: list[dict[str, Any]], package: str, texts: list[str] | None = None) -> dict[str, Any]:
    """Turn an exploration trace into a typed path to review. It never guesses: anything it cannot express is reported."""
    actions: list[dict[str, Any]] = []
    review: list[str] = []
    unsupported: list[str] = []
    pending = list(texts or [])
    before = ''
    for entry in trace:
        operation, label = entry.get('operation'), str(entry.get('label') or '')
        screen = str((entry.get('screen') or {}).get('text') or '')
        step = entry.get('step')
        if entry.get('block') and operation != 'BLOCK':
            continue  # replayed by a setup block: the path names the block instead of copying its steps
        if operation == 'BLOCK':
            for record in entry.get('blocks') or []:
                use = {'id': record['action_id'], 'operation': 'USE_BLOCK', 'package': record['package'], 'block': record['block'], 'params': record['params']}
                # A block's `after` chain replays the block run just before it (open_inbox, then open_chat after
                # open_inbox): the path needs it once, and a repeated step ID would not save.
                if actions and actions[-1] == use:continue
                actions.append(use)
            if entry.get('status') != 'Passed':
                review.append(f'Step {step}: setup block {label!r} stopped and the rest of its route was done by hand; check the steps after it.')
            before = screen or before
            continue
        if entry.get('error'):
            review.append(f'Step {step}: left out {operation} {label!r}, which failed: {entry["error"]}')
            before = screen or before
            continue
        if entry.get('stale') or (operation in {'TAP', 'BACK'} and entry.get('page_changed') is False):
            if operation in {'TAP', 'BACK'}:
                review.append(f'Step {step}: left out {operation} {label!r}, which changed nothing.')
            before = screen or before
            continue
        if operation == 'OBSERVE':
            before = screen
            continue
        if operation in {'SWIPE_UP', 'SWIPE_DOWN', 'SWIPE_LEFT', 'SWIPE_RIGHT', 'SET_VALUE', 'TAP_BURST', 'DRAG'}:
            unsupported.append(f'Step {step}: {operation} has no recorded target; add it by hand from the observed screen.')
            before = screen or before
            continue
        if operation not in {'TAP', 'LONG_PRESS', 'BACK', 'TYPE_TEXT', 'CLEAR_TEXT', 'SWIPE'}:
            continue
        # Driver-mode traces record the app each step acted in; pipeline traces act only in the target package.
        action: dict[str, Any] = {'id': f'step_{step}', 'operation': operation, 'package': str(entry.get('foreground') or package)}
        resource = str(entry.get('resource_id') or '')
        recorded_class = str(entry.get('class_name') or '')
        # Web text boxes are matched by their role and label: a page can have several fields of the same role.
        web_field = recorded_class in WEB_TEXT_ROLES and bool(label)
        field_class = recorded_class if recorded_class.endswith(('EditText', 'AutoCompleteTextView')) or recorded_class.startswith('XCUIElementType') else 'android.widget.EditText'
        if operation == 'LONG_PRESS' and entry.get('text_target'):
            # A press on plain text replays on that exact text, at a point clear of nearby controls.
            action['selector'] = {'text': str(entry['text_target'])}
            action['appear_ms'] = 8000
            action['hold_ms'] = int(entry.get('hold_ms') or 800)
        elif operation in {'TAP', 'LONG_PRESS', 'SWIPE'}:
            prefix = _TRAILING_COUNT.sub('', label).strip()
            if resource:
                action['selector'] = {'resource_id': resource}
            elif prefix != label and prefix:
                action['selector'] = {'text_starts_with': prefix}
                review.append(f'Step {step}: matches {prefix!r} by prefix, because its label ends in a count.')
            elif label:
                action['selector'] = {'text': label}
            else:
                unsupported.append(f'Step {step}: {operation} has no label or resource ID.')
                before = screen or before
                continue
            if int(entry.get('twins') or 1) > 1 and entry.get('nth'):
                action['selector']['nth'] = int(entry['nth'])
                review.append(f"Step {step}: picks match {entry['nth']} of {entry['twins']} identical {label!r} controls, counted top to bottom; "
                              'check the screen lists them in a stable order.')
            action['appear_ms'] = 8000
            if operation == 'LONG_PRESS':
                action['hold_ms'] = int(entry.get('hold_ms') or 800)
            if operation == 'SWIPE':
                if entry.get('direction') not in {'left', 'right', 'up', 'down'}:
                    unsupported.append(f'Step {step}: SWIPE has no recorded direction.')
                    before = screen or before
                    continue
                action['direction'] = entry['direction']
        elif operation == 'CLEAR_TEXT':
            action['selector'] = ({'resource_id': resource} if resource else {'class_name': recorded_class, 'text': label} if web_field
                                  else {'class_name': field_class})
        elif operation == 'TYPE_TEXT':
            action['selector'] = ({'resource_id': resource} if resource else {'class_name': recorded_class, 'text': label} if web_field
                                  else {'class_name': field_class})
            recorded = str(entry.get('text') or '')  # Kept in the trace only for text that is not a credential.
            if not pending and recorded and '<' not in recorded:
                pending.append(recorded)
            if not pending:
                unsupported.append(f'Step {step}: the text typed here was not recorded; pass it in texts, in order.')
                before = screen or before
                continue
            action['text'] = pending.pop(0)
        known = set(_screen_items(before))
        fresh = [item for item in _screen_items(screen) if len(item) >= 4 and not item.replace(',', '').replace('.', '').isdigit() and item not in known]
        if fresh and operation not in {'TYPE_TEXT', 'CLEAR_TEXT'}:
            # Text with digits is usually data that changes between runs (counts, dates, usage), so prefer stable copy.
            stable = [item for item in fresh if not any(char.isdigit() for char in item)]
            if stable:
                action.update(wait_text=stable[0][:240], timeout_ms=10000)
            else:
                review.append(f'Step {step}: every new text on screen contains numbers (e.g. {fresh[0][:60]!r}); add a stable wait_text by hand.')
        actions.append(action)
        before = screen or before
    if pending:
        review.append(f'{len(pending)} supplied text value(s) had no TYPE_TEXT step.')
    needed = sorted(({'text_entry'} if any(item['operation'] in {'TYPE_TEXT', 'CLEAR_TEXT'} for item in actions) else set())
                    | ({'target_gestures'} if any(item['operation'] == 'SWIPE' for item in actions) else set())
                    | ({'long_press'} if any(item['operation'] == 'LONG_PRESS' for item in actions) else set())
                    | ({'setup_blocks'} if any(item['operation'] == 'USE_BLOCK' for item in actions) else set()))
    review.append('Add REQUIRE steps for the account and test data this case depends on, then the final checkpoints.')
    return {'execution': {'schema_version': 2, 'required_capabilities': needed, 'actions': actions, 'finish': 'verify', 'timeout_seconds': 300}, 'review': review, 'unsupported': unsupported}


def source_hash(row: dict[str, Any], package: str) -> str:
    values = [str(row.get(name) or '').strip() for name in COLUMNS if name != 'Status']
    # An empty optional column leaves the hash as it was, so older CSVs do not look changed.
    values += [f'{name}={value}' for name in OPTIONAL_COLUMNS if (value := str(row.get(name) or '').strip())]
    return hashlib.sha256('\0'.join([*values, package, CONVERTER_VERSION]).encode()).hexdigest()[:16]


SETUP_NOTE = 'Setup (done by the saved path before these steps; do not repeat it): '
RUN_CASE = 'Then run the case:'


def setup_execution(value: str, platform: str, package: str) -> tuple[dict[str, Any], str]:
    """USE_BLOCK steps for a Setup cell (`block | param=value | ...`), and the screen they end on."""
    name, *pairs = [part.strip() for part in value.split('|')]
    given: dict[str, str] = {}
    for pair in pairs:
        key, sep, item = pair.partition('=')
        if not sep or not key.strip():
            raise Rejected(f'Setup {value!r}: write each param as name=value, separated by |.')
        given[key.strip()] = item.strip()
    try:
        names = setup_blocks.chain(platform, package, name)
        blocks = [setup_blocks.load(platform, package, block) for block in names]
    except setup_blocks.BlockError as exc:
        known = ', '.join(block['name'] for block in setup_blocks.list_blocks(platform, package)) or 'none'
        raise Rejected(f'Setup names no saved block for this app: {exc} Saved blocks: {known}.') from None
    claimed = {param['name'] for block in blocks for param in block['params']}
    if unknown := sorted(set(given) - claimed):
        raise Rejected(f'Setup {name!r}: no block in its chain takes {unknown[0]!r}; they take {", ".join(sorted(claimed)) or "none"}.')
    actions, values = [], {}
    for block in blocks:
        mine = {param['name']: given[param['name']] for param in block['params'] if param['name'] in given}
        try:
            values.update(setup_blocks.resolve_params(block, mine))
        except setup_blocks.BlockError as exc:
            raise Rejected(f'Setup: {exc}') from None
        actions.append({'id': block['name'], 'operation': 'USE_BLOCK', 'package': package, 'block': block['name'], **({'params': mine} if mine else {})})
    ends_on = setup_blocks.PLACEHOLDER.sub(lambda match: values.get(match.group(1), match.group(0)), blocks[-1]['ends_on'])
    execution = {'schema_version': 2, 'required_capabilities': ['setup_blocks'], 'actions': actions, 'finish': 'model', 'timeout_seconds': 900}
    return execution, ends_on


def convert_row(row: dict[str, Any], platform: str, package: str, project: str) -> dict[str, Any]:
    if row.get(None):
        raise Rejected('Row has more cells than the header; quote any cell containing a comma.')
    values = {name: str(row.get(name) or '').strip() for name in COLUMNS}
    identity, title, story = values['ID'], values['Title'], values['Story'].upper()
    if not _ID.match(identity):
        raise Rejected('ID must look like TC-6819-01 or TC-6819-07a.')
    empty = [name for name in ('Title', 'Story', 'Priority', 'Mode', 'Steps', 'Expected result') if not values[name]]
    if empty:
        raise Rejected(f'Empty: {", ".join(empty)}.')
    if identity.startswith('TC-0000-'):
        raise Rejected('This is the template\'s example row.')
    mode, priority = values['Mode'].upper(), values['Priority'].upper()
    if mode not in MODES or priority not in PRIORITIES:
        raise Rejected(f'Unknown Mode {values["Mode"]!r} or Priority {values["Priority"]!r}.')
    if mode in HELD_MODES:
        raise Held(HELD_MODES[mode])
    if row.get('_held'):
        raise Held(row['_held'])
    if any(_TBD.search(value) for value in values.values()):
        raise Held('Marked TBD or pending contract; there is no settled result to check yet.')
    digest = source_hash(row, package)
    footer = (f'{SOURCE_LABEL} ID: {identity}; Priority: {priority}; Mode: {mode}; Negative: {values["Negative"] or "no"}; '
              f'Trace: {values["Trace"] or "none"}; {SPEC_STEPS}; Source: {digest}')
    preconditions = f'{values["Preconditions"]}\n\n{footer}'.strip()
    steps = split_steps(values['Steps'])
    setup = str(row.get('Setup') or '').strip()
    execution, picked = None, []
    if not setup and setup_blocks.map_path(platform, package).is_file():
        # No Setup cell (a QC table, or a CSV written without the map): start from the block the preconditions name.
        setup, picked = setup_blocks.pick_setup(platform, package, f'{values["Preconditions"]}\n{values["Trace"]}')
        picked = ([f'Setup picked from the preconditions: {setup}.'] if setup else []) + picked
    if setup:
        execution, ends_on = setup_execution(setup, platform, package)
        steps = f'{SETUP_NOTE}{ends_on} Use the test data for anything the steps change.\n\n{RUN_CASE}\n{steps}'
    limits = {'Story': (story, 40), 'Preconditions': (preconditions, 4000), 'Steps': (steps, 8000), 'Expected result': (values['Expected result'], 4000), 'Title': (title, 4000)}
    too_long = [name for name, (value, limit) in limits.items() if len(value) > limit]
    suite = f'{story} {mode}'
    if too_long or len(suite) > 80:
        raise Rejected(f'Too long for Scout: {", ".join(too_long) or "Story"}.')
    full_title = f'{identity} {title}'
    return {
        'tc_id': identity,
        'source_hash': digest,
        'warnings': [message for pattern, message in _LIMITATIONS if pattern.search(values['Expected result'] + ' ' + values['Steps'])] + picked,
        'definition': (definition := {
            'title': full_title if len(full_title) <= 160 else full_title[:159] + '…',
            'platform': platform, 'project': project, 'suite': suite, 'ticket_key': story, 'app_id': package,
            'comparison_key': identity, 'goal': f'{title}. Expected result: {values["Expected result"]}'[:4000], 'preconditions': preconditions, 'steps': steps,
            'expected': values['Expected result'], 'checkpoints': build_checkpoints(values['Expected result']),
            **({'execution': execution} if execution else {}),
        }),
    }


def import_warnings(converted: dict[str, Any]) -> dict[str, Any]:
    """Add the pre-run checks that apply at import. Every imported case is unexplored, so that one is left out here."""
    kinds = [kind for kind in case_warnings(converted['definition']) if kind != 'unexplored']
    return {**converted, 'warnings': [*converted['warnings'], *(CASE_WARNINGS[kind] for kind in kinds)]}


def plan_import(rows: list[dict[str, Any]], platform: str, package: str, project: str) -> dict[str, list[dict[str, Any]]]:
    """Sort rows into ready, held and rejected. Duplicated IDs are rejected on every occurrence."""
    seen: dict[str, int] = {}
    for row in rows:
        identity = str(row.get('ID') or '').strip()
        seen[identity] = seen.get(identity, 0) + 1
    plan: dict[str, list[dict[str, Any]]] = {'ready': [], 'held': [], 'rejected': []}
    for row in rows:
        identity = str(row.get('ID') or '').strip()
        try:
            if seen[identity] > 1:
                raise Rejected('Duplicate ID in this CSV.')
            plan['ready'].append(import_warnings(convert_row(row, platform, package, project)))
        except Held as reason:
            mode = str(row.get('Mode') or '').strip().upper()
            entry = {'tc_id': identity, 'story': str(row.get('Story') or '').strip().upper(), 'mode': mode, 'reason': str(reason)}
            if routes := phone_routes(row, mode):
                entry |= {'try_on_phone': True, 'phone_routes': routes}
            plan['held'].append(entry)
        except Rejected as reason:
            plan['rejected'].append({'tc_id': identity, 'reason': str(reason)})
    return plan


def tc_id_of(title: Any) -> str | None:
    first = str(title or '').split(' ', 1)[0]
    return first if _ID.match(first) else None


def saved_source(preconditions: Any) -> str | None:
    match = _SOURCE.search(str(preconditions or ''))
    return match.group(1) if match else None


def require_standard(case: dict[str, Any]) -> None:
    """Keep skill cases consistent: a TC-titled case must have come through the importer."""
    identity = tc_id_of(case.get('title'))
    if identity and not saved_source(case.get('preconditions')):
        raise ValueError(f'{identity} looks like generate-test-cases output. Import the CSV with import_generated_test_cases instead of mapping it by hand; updates must keep the {SOURCE_LABEL} footer in preconditions.')


def run_note(status: str, preconditions: Any) -> str:
    """Note for a non-passing run of an imported case nobody has explored yet."""
    return UNEXPLORED_NOTE if status in {'Failed', 'Inconclusive'} and SOURCE_LABEL in str(preconditions or '') and SPEC_STEPS in str(preconditions) else ''


def check_against_run(checkpoints: list[dict[str, Any]], trace: list[dict[str, Any]]) -> None:
    """Refuse exact-text checks the run's screens contradict, so they can't be invented."""
    screens = [str((entry.get('screen') or {}).get('text') or '') for entry in trace if entry.get('screen')]
    if not screens:
        raise ValueError('The exploration run has no observed screens.')
    for item in checkpoints:
        if item['method'] == 'classification':
            continue
        if item['method'] == 'control_state':
            controls = [entry['screen'].get('elements') or [] for entry in trace if entry.get('screen')]
            if item['state'] == 'absent':
                from .validation import control_shown
                if control_shown(controls[-1], item['expected']):
                    raise ValueError(f'{item["id"]}: control "{item["expected"]}" is on the final screen in the exploration run.')
                continue
            if not any(str(control.get('label', '')).casefold() == item['expected'].casefold() for elements in (controls[-1:] if item['scope'] == 'final' else controls) for control in elements):
                raise ValueError(f'{item["id"]}: control "{item["expected"]}" is not in the exploration run.')
            continue
        text, final = item['expected'].casefold(), item['scope'] == 'final'
        pool = screens[-1:] if final else screens
        if item['method'] == 'text_matches':
            from .validation import text_matches
            found = any(text_matches(item['expected'], screen) for screen in pool)
        else:
            found = any(text in screen.casefold() for screen in pool)
        where = 'its final screen' if final else 'any of its screens'
        if item['method'] in {'text_present', 'text_matches'} and not found:
            raise ValueError(f'{item["id"]}: "{item["expected"]}" is not on {where} in the exploration run.')
        if item['method'] == 'text_absent' and found and final:
            raise ValueError(f'{item["id"]}: "{item["expected"]}" is on {where} in the exploration run.')


def mark_explored(saved: dict[str, Any], run_id: str, steps: str | None = None, starting_conditions: dict[str, Any] | None = None, checkpoints: list[dict[str, Any]] | None = None, execution: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return a saved imported case recorded as explored, with any corrections from that run."""
    preconditions = str(saved.get('preconditions') or '')
    if not saved_source(preconditions) or not _STEPS_NOTE.search(preconditions):
        raise ValueError('This case is not an imported case.')
    fields = ('workspace_id', 'project', 'ticket_key', 'comparison_key', 'app_id', 'title', 'platform', 'suite', 'goal', 'expected', 'assertion_text', 'checkpoints', 'sandbox', 'execution', 'starting_conditions', 'steps')
    definition = {field: saved[field] for field in fields if field in saved}
    definition['preconditions'] = _STEPS_NOTE.sub(f'Steps: explored in run {run_id}', preconditions)
    if checkpoints is not None:
        definition['checkpoints'] = checkpoints
    if steps and steps.strip():
        definition['steps'] = steps.strip()
    if starting_conditions is not None:
        definition['starting_conditions'] = starting_conditions
    if execution is not None:
        definition['execution'] = execution
    named = setup_needed(preconditions)
    if named and not declares_setup(definition.get('starting_conditions'), definition.get('execution')):
        raise ValueError(f'Preconditions name an account or test data ({named[:120]!r}) that nothing enforces. Declare an account_role, required_data or login_state, or a REQUIRE step.')
    return definition


def explored_in(preconditions: Any) -> str | None:
    """The run ID a saved imported case was explored in, or None while its steps still come from the spec."""
    match = re.search(r'Steps: explored in run ([A-Za-z0-9_-]+)', str(preconditions or ''))
    return match.group(1) if match else None


def spec_text(value: Any) -> str:
    """A spec field without the importer's own source note, for telling whether the author changed it."""
    return ' '.join(str(value or '').split(SOURCE_LABEL)[0].split())


def build_items(workspace_id: str, ready: list[dict[str, Any]], existing: dict[str, dict[str, Any]],
                read_case: Callable[[str], dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return authoring items plus unchanged cases.

    A row the skill has not changed writes nothing, so edits made after exploration
    survive a re-run. A changed row replaces spec-owned fields but keeps the saved
    starting conditions, sandbox and execution, which a CSV cannot express.
    """
    items, unchanged = [], []
    for entry in ready:
        definition = {**entry['definition'], 'workspace_id': workspace_id}
        summary = existing.get(entry['tc_id'])
        item: dict[str, Any] = {'case': definition}
        if summary:
            saved = read_case(summary['id'])
            if saved_source(saved.get('preconditions')) == entry['source_hash']:
                unchanged.append({'tc_id': entry['tc_id'], 'id': summary['id'], 'revision': saved.get('revision')})
                continue
            for field in ('starting_conditions', 'sandbox', 'execution'):
                if saved.get(field) is not None:
                    definition[field] = saved[field]
            # A saved execution of setup blocks alone came from an earlier Setup cell: the row's Setup replaces it.
            if entry['definition'].get('execution') and all(action.get('operation') == 'USE_BLOCK' for action in (saved.get('execution') or {}).get('actions') or []):
                definition['execution'] = entry['definition']['execution']
            if explored_in(saved.get('preconditions')):
                # Steps and checkpoints confirmed on the device outlive a spec edit: keep them, carry the explored note
                # over, and report the spec fields that changed so a person decides whether to explore again.
                for field in ('steps', 'checkpoints'):
                    if saved.get(field):
                        definition[field] = saved[field]
                definition['preconditions'] = _STEPS_NOTE.sub(_STEPS_NOTE.search(str(saved['preconditions'])).group(0), str(definition.get('preconditions') or ''))
                # Explored steps replaced the spec's, so a steps edit shows only as a changed source with nothing else changed.
                item['explored_kept'] = [field for field in ('title', 'preconditions', 'expected') if spec_text(entry['definition'].get(field)) != spec_text(saved.get(field))] or ['steps']
            item.update(id=summary['id'], expected_revision=saved['revision'])
        key = '|'.join([workspace_id, definition['platform'], definition['project'], entry['tc_id'], entry['source_hash'], str(item.get('id', '')), str(item.get('expected_revision', ''))])
        items.append({**item, 'request_id': str(uuid.uuid5(NAMESPACE, key))})
    return items, unchanged


def batches(items: list[dict[str, Any]], max_items: int = 100, max_chars: int = 900_000) -> list[list[dict[str, Any]]]:
    """Stay inside the authoring limits of 100 items and 1 MB per request."""
    groups: list[list[dict[str, Any]]] = []
    size = 0
    for item in items:
        length = len(str(item).encode())
        if not groups or len(groups[-1]) >= max_items or size + length > max_chars:
            groups.append([])
            size = 0
        groups[-1].append(item)
        size += length
    return groups


# Pre-run checks for a saved case: problems that end a run Inconclusive however well the app behaves. Each finding
# names its kind, so a batch can group cases that one fix covers.
_TYPE_STEP = re.compile(r'\b(type|paste|enter|fill in)\b', re.I)
_COUNT_TEXT = re.compile(r'\b\d+\s+(characters?|chars?|letters?|spaces?|words?)\b', re.I)
_OTHER_APP = re.compile(r'\b(photo library|gallery|from photos|camera roll|file picker|pick a photo|upload a photo|photo path|browser|share sheet)\b', re.I)
CASE_WARNINGS = {
    'bundled_checkpoint': 'One checkpoint holds a whole numbered list, so it can only be judged on the final screen. Re-import the cases.csv so each item gets its own checkpoint.',
    'no_text_to_type': 'A step asks to type or paste text the case does not give. Put the exact text in the step or the test data.',
    'counted_text': 'A step asks for text of a given length; give the exact text in the test data.',
    'unexplored': 'Its own steps come from the spec and were never walked on the device, so Scout\'s AI has to find them. Explore it once and save the path.',
    'other_app': 'A step opens another app (photo picker, browser), which the app boundary stops. Prepare its data and declare the app in execution.external_flows.',
}


def case_warnings(case: dict[str, Any]) -> list[str]:
    """Kinds from CASE_WARNINGS that apply to a saved or imported case definition."""
    found = []
    for item in case.get('checkpoints') or []:
        if item.get('method') == 'classification' and len(numbered_items(str(item.get('expected') or ''))) > 1:
            found.append('bundled_checkpoint')
            break
    execution = case.get('execution') or {}
    # Setup (a setup block or copied setup_* steps) does not walk the case's own steps.
    own_actions = [a for a in execution.get('actions') or [] if a.get('operation') != 'USE_BLOCK' and not str(a.get('id', '')).startswith('setup')]
    preconditions = str(case.get('preconditions') or '')
    if SPEC_STEPS in preconditions and not own_actions:
        found.append('unexplored')
    if own_actions:
        # A saved path already types its own text and handles any other app.
        return found
    steps = str(case.get('steps') or '')
    own_steps = steps.split('Then run the case:')[-1]
    has_test_data = bool(re.search(r'\bTest data:\s*\S', preconditions))
    for step in own_steps.split('\n'):
        if _TYPE_STEP.search(step) and not _QUOTED.search(step) and not has_test_data:
            found.append('no_text_to_type')
            break
    if _COUNT_TEXT.search(own_steps) and _TYPE_STEP.search(own_steps):
        found.append('counted_text')
    if _OTHER_APP.search(own_steps) and not execution.get('external_flows'):
        found.append('other_app')
    return found


def group_case_warnings(cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """case_warnings for many cases, grouped by kind so one fix covers each group."""
    groups: dict[str, list[str]] = {}
    for case in cases:
        for kind in case_warnings(case):
            groups.setdefault(kind, []).append(str(case.get('title') or case.get('id') or ''))
    return [{'warning': kind, 'why': CASE_WARNINGS[kind], 'cases': len(titles), 'titles': titles} for kind, titles in groups.items()]

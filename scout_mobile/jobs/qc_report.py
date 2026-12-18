"""QC test report: every case of a QC list with its result, note and screenshots in order, as one zip for a ticket.

The host assistant supplies results and picks screenshots through the MCP tools; this module stores the draft, checks
it and writes the files. It reads local run folders only: it never drives a device, changes a Scout verdict or
publishes anything.
"""
from __future__ import annotations
import csv
import html
import io
import json
import re
import shutil
import subprocess
import tempfile
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any

from . import project_report as pr
from ..contracts import skill_import
from ..core.config import ROOT

RUNS = ROOT / 'runner-output'
REPORTS = RUNS / 'reports'
RUN_ID = re.compile(r'^[A-Za-z0-9_-]{1,80}$')
TICKET = re.compile(r'^[A-Z][A-Z0-9]{1,9}-\d+$')
IMAGES = {'.png', '.jpg', '.jpeg', '.webp'}
DETAILS = ('title', 'environment', 'build_tested', 'device', 'date', 'intro', 'sessions', 'questions')
FIELDS = ('result', 'note', 'shots', 'no_shots_reason')
QC_CHECK = re.compile(r'^qc[_-]?([A-Za-z]*-?\d+)(?:_|$)', re.I)
SHOT = re.compile(r'^\d{3,4}\.png$')
SENSITIVE = re.compile(r'[\w.+-]+@[\w-]+\.[a-z]{2,}|\bpassword\b|●{3,}|<(?:email|test credential|credential)', re.I)
ORDER = ('fail', 'partial', 'blocked', 'not tested', 'n/a', 'pass')
ACTIONS = {'TAP': 'Tap', 'LONG_PRESS': 'Long press', 'CHECK': 'Check', 'BACK': 'Press Back', 'SWIPE_UP': 'Scroll down',
           'SWIPE_DOWN': 'Scroll up', 'SWIPE_LEFT': 'Swipe left', 'SWIPE_RIGHT': 'Swipe right', 'SWIPE': 'Swipe',
           'OBSERVE': 'Screen at this point', 'CLEAR_TEXT': 'Clear the text field', 'TYPE_TEXT': 'Type text', 'WAIT': 'Wait'}


def trace_of(run: str, runs: Path = RUNS) -> list[dict[str, Any]]:
    if not RUN_ID.match(run):
        raise ValueError(f'Not a run ID: {run}')
    if not (runs / run / 'trace.json').is_file():
        raise ValueError(f'Run {run} has no recorded steps on this machine')
    return json.loads((runs / run / 'trace.json').read_text(encoding='utf-8'))


def record_of(run: str, runs: Path = RUNS) -> dict[str, Any]:
    try:
        return json.loads((runs / run / 'result.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def caption(row: dict[str, Any]) -> str:
    """What the tester did, without any typed text."""
    operation, label = str(row.get('operation') or ''), str(row.get('label') or '')[:80]
    verb = ACTIONS.get(operation, operation.replace('_', ' ').capitalize())
    if operation == 'TYPE_TEXT':
        return f'Type in “{label}”' if label and not label.startswith('<') else 'Type in the text field'
    return f'{verb} “{label}”' if operation in {'TAP', 'LONG_PRESS', 'CHECK'} and label and not label.startswith('<') else verb


def screen_text(row: dict[str, Any]) -> str:
    return re.sub(r'\s+', ' ', str((row.get('screen') or {}).get('text') or ''))


def usable(run: str, index: int, row: dict[str, Any], runs: Path = RUNS) -> tuple[Path | None, str]:
    """The step's screenshot, or why it cannot be shared."""
    name = row.get('screenshot')
    if not isinstance(name, str) or not SHOT.match(name) or not (runs / run / name).is_file():
        return None, 'no screenshot saved'
    if row.get('operation') == 'TYPE_CREDENTIAL' or SENSITIVE.search(screen_text(row)):
        return None, 'left out: the screen may show a login'
    return runs / run / name, ''


def indexes(spec: Any, size: int) -> list[int]:
    if spec in (None, 'all'):
        return list(range(size))
    found: list[int] = []
    for part in str(spec).split(','):
        first, _, last = part.strip().partition('-')
        found += range(int(first), int(last or first) + 1)
    if any(index >= size for index in found):
        raise ValueError(f'step {max(found)} does not exist (last is {size - 1})')
    return found


def resolve(shots: list[dict[str, Any]], base: Path, runs: Path = RUNS) -> tuple[list[tuple[Path, str]], list[str]]:
    """Screenshots of one case in order, plus the requested ones that were left out."""
    found, skipped = [], []
    for shot in shots:
        if shot.get('file'):
            path = base / Path(shot['file']).expanduser()
            if path.suffix.lower() not in IMAGES:
                raise ValueError(f'{path.name} is not a screenshot (png, jpg or webp)')
            if not path.is_file():
                raise ValueError(f'missing file {path}')
            if not shot.get('caption'):
                raise ValueError(f'{path.name} needs a caption')
            found.append((path, shot['caption']))
            continue
        if not shot.get('run'):
            raise ValueError('each shot needs "run" and "steps", or "file" and "caption"')
        rows = trace_of(shot['run'], runs)
        for index in indexes(shot.get('steps'), len(rows)):
            path, reason = usable(shot['run'], index, rows[index], runs)
            if path:
                found.append((path, shot.get('caption') or caption(rows[index])))
            elif shot.get('steps') not in (None, 'all'):
                skipped.append(f'{shot["run"]} step {index}: {reason}')
    return found, skipped


def blank(number: str, section: str, title: str, preconditions: str, steps: str, expected: str) -> dict[str, Any]:
    return {'number': number, 'section': section, 'title': title, 'preconditions': preconditions, 'steps': steps,
            'expected': expected, 'result': '', 'note': '', 'shots': [], 'no_shots_reason': ''}


def read_cases(text: str) -> list[dict[str, Any]]:
    """Cases of a QC list: their Markdown table, or a sheet export with a "Test case" and a "Steps" column. In a sheet,
    section titles may sit in the first column above or beside their cases; rows without an ID are numbered in order."""
    if skill_import.is_qc_markdown(text):
        return [blank(row['ID'].split('-', 2)[2], row['Trace'], row['Title'], row['Preconditions'], row['Steps'], row['Expected result'])
                for row in skill_import.parse_qc_markdown(text, ticket='QC-0')]
    rows = list(csv.reader(io.StringIO(text.lstrip('\ufeff'), newline='')))
    names = {'title': ('test case', 'title', 'test case title', 'name'), 'steps': ('steps', 'test steps'),
             'expected': ('expected', 'expected result', 'expected results'),
             'preconditions': ('pre-condition', 'pre-conditions', 'precondition', 'preconditions'), 'number': ('#', 'id', 'tc id', 'no', 'no.')}
    for start, row in enumerate(rows):
        heads = [cell.strip().lower() for cell in row]
        at = {key: next((heads.index(name) for name in options if name in heads), None) for key, options in names.items()}
        if at['title'] is not None and at['steps'] is not None:
            break
    else:
        raise ValueError('No header row with a "Test case" (or "Title") and a "Steps" column.')
    cases, section = [], ''
    for row in rows[start + 1:]:
        cell = lambda key: row[at[key]].strip() if at[key] is not None and at[key] < len(row) else ''
        number, title = cell('number'), cell('title')
        numbered = bool(re.search(r'\d', number)) and ' ' not in number
        if number and not numbered:
            section = number
        if not title:
            section = section if number else next((value.strip() for value in row if value.strip()), section)
            continue
        cases.append(blank(number if numbered else str(len(cases) + 1), section, title, cell('preconditions'), cell('steps'), cell('expected')))
    if not cases:
        raise ValueError('No test cases under the header row.')
    return cases


def known(result: str) -> bool:
    return bool(re.match(r'(?:fail|partial|blocked|not tested|n/a|pass)(?![a-z])', re.sub(r'^(pass|fail)ed\b', r'\1', result.lower())))


def problems(data: dict[str, Any]) -> list[str]:
    found = [f'"{key}" is empty' for key in ('ticket', 'title', 'environment', 'build_tested') if not str(data.get(key) or '').strip()]
    numbers = Counter(str(case.get('number')) for case in data['cases'])
    found += [f'#{number} appears {count} times' for number, count in numbers.items() if count > 1]
    for case in data['cases']:
        name, result = f'#{case.get("number")}', str(case.get('result') or '').strip()
        if not known(result):
            found.append(f'{name}: result "{result}" must start with one of: {", ".join(ORDER)}')
        elif not result.lower().startswith('pass') and not str(case.get('note') or '').strip():
            found.append(f'{name}: {result} needs a note saying why')
        if not case.get('shots') and not str(case.get('no_shots_reason') or '').strip():
            found.append(f'{name}: add shots, or say why there are none in "no_shots_reason"')
    return found


def rank(status: str) -> int:
    return next((index for index, name in enumerate(ORDER) if status.lower().startswith(name)), len(ORDER))


_STYLE = '''.s-k-fail{background:var(--badb);color:var(--bad)}.s-k-partial,.s-k-n-a,.s-k-not-tested{background:var(--incb);color:var(--inc)}.s-k-blocked{background:var(--nob);color:var(--no)}.s-k-pass{background:var(--passb);color:var(--pass)}
.steps figure,.steps img{width:190px}.lb{position:fixed;inset:0;background:#000d;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:10px;z-index:9;color:#fff}.lb[hidden]{display:none}.lb img{max-height:82vh;max-width:92vw;border-radius:10px}.lb button{font:inherit;padding:8px 16px;border-radius:8px;border:1px solid #fff6;background:#222;color:#fff;cursor:pointer}.lb button:disabled{opacity:.35}.lb div{display:flex;gap:10px}'''
_VIEWER = '''<div class="lb" role="dialog" aria-label="Screenshot" hidden><span id="lc"></span><img id="li" alt=""><div><button id="lp">Previous</button><button id="ln">Next</button><button id="lx">Close</button></div></div><script>(()=>{const L=document.querySelector('.lb'),g=i=>document.getElementById(i);let a=[],k=0,back=null;const show=()=>{const t=a[k].querySelector('figcaption').textContent;g('li').src=a[k].querySelector('img').src;g('li').alt=t;g('lc').textContent=t+'  ('+(k+1)+' of '+a.length+')';g('lp').disabled=k==0;g('ln').disabled=k==a.length-1},mv=d=>{if(a[k+d]){k+=d;show()}},cl=()=>{L.hidden=true;back&&back.focus()};document.addEventListener('click',e=>{const l=e.target.closest('.steps a');if(!l)return;e.preventDefault();back=l;const f=l.closest('figure');a=[...f.parentNode.children];k=a.indexOf(f);L.hidden=false;show();g('lx').focus()});g('lp').onclick=()=>mv(-1);g('ln').onclick=()=>mv(1);g('lx').onclick=cl;L.onclick=e=>{if(e.target===L)cl()};document.addEventListener('keydown',e=>{if(L.hidden)return;if(e.key=='ArrowLeft')mv(-1);if(e.key=='ArrowRight')mv(1);if(e.key=='Escape')cl()})})()</script>'''


def page(title: str, subtitle: str, intro: str, entries: list[dict[str, Any]], open_shots: bool) -> str:
    """The Scout report look, in the order given, with a screenshot viewer. `intro` is trusted HTML."""
    clean = pr._cleaner([])
    counts = Counter(pr.status_of(entry['item']) for entry in entries)
    stats = ''.join(f'<button class="stat" data-f="{html.escape(status)}"><b>{count}</b><span>{html.escape(status)}</span></button>'
                    for status, count in sorted(counts.items(), key=lambda pair: (rank(pair[0]), pair[0])))
    groups: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        groups.setdefault(str(entry['item'].get('suite') or 'Cases'), []).append(entry)
    body = ''
    for name, rows in groups.items():
        tally = ', '.join(f'{count} {html.escape(status)}' for status, count in Counter(pr.status_of(row['item']) for row in rows).most_common())
        cards = ''.join(pr._card(row, clean) for row in rows)
        body += f'<section><h2>{html.escape(name)} <small>{tally}</small></h2>{cards}</section>'
    for status in counts:
        group = next((name for name in ORDER if status.lower().startswith(name)), '')
        if group:
            body = body.replace(f'class="s s-{re.sub(chr(92) + "W+", "-", status.lower())}"', f'class="s s-k-{re.sub(chr(92) + "W+", "-", group)}"')
    body = re.sub(r'<details class="ev"><summary>Evidence · (\d+) steps</summary>',
                  lambda match: f'<details class="ev"{" open" if open_shots else ""}><summary>Screenshots · {match[1]} in order</summary>', body)
    body = body.replace('<h4>Latest run</h4>', '<h4>Tested on</h4>')
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{html.escape(title)}</title>'
            f'<style>{pr._CSS}{_STYLE}</style></head><body><main><h1>{html.escape(title)}</h1><p class="sub">{html.escape(subtitle)}</p><div class="stats">{stats}</div>'
            f'<div class="notice">{intro}</div><input id="q" type="search" placeholder="Search" aria-label="Search">{body}<p id="none" class="m" hidden>Nothing matches.</p></main>'
            f'<script>{pr._JS}</script>{_VIEWER}</body></html>')


def build(data: dict[str, Any], base: Path, out: Path, runs: Path = RUNS, make_zip: bool = True) -> dict[str, Any]:
    wrong = problems(data)
    if wrong:
        raise ValueError(f'{len(wrong)} things to finish with update_qc_report:\n- ' + '\n- '.join(wrong[:40]))
    name = re.sub(r'[^\w.-]+', '-', f'{data["ticket"]}-test-report')
    target, shared = out / name, out / f'{name}.zip'
    if target.exists():
        if not (target / '.qc-report').is_file():
            raise ValueError(f'{target} was not made by this tool; move it away first')
        shutil.rmtree(target)
    images = target / 'screenshots'
    images.mkdir(parents=True)
    (target / '.qc-report').write_text('')
    sips = shutil.which('sips')

    def copy(source: Path) -> str:
        stem = f'{source.parent.name}-{source.stem}' if SHOT.match(source.name) else re.sub(r'[^\w.-]+', '-', f'{source.parent.name}-{source.stem}')
        for suffix in ('.jpg', source.suffix):
            if (images / (stem + suffix)).is_file():
                return f'screenshots/{stem}{suffix}'
        if sips:
            subprocess.run([sips, '-s', 'format', 'jpeg', '-s', 'formatOptions', '60', '-Z', '1100', str(source), '--out', str(images / f'{stem}.jpg')],
                           capture_output=True, timeout=30)
            if (images / f'{stem}.jpg').is_file():
                return f'screenshots/{stem}.jpg'
        shutil.copyfile(source, images / f'{stem}{source.suffix}')
        return f'screenshots/{stem}{source.suffix}'

    figures = lambda found: [{'step': number, 'operation': '', 'label': text, 'image': copy(path)} for number, (path, text) in enumerate(found, 1)]
    entries, left_out, sessions = [], [], list(data.get('sessions') or [])
    for case in data['cases']:
        found, skipped = resolve(case.get('shots') or [], base, runs)
        left_out += [f'#{case["number"]}: {line}' for line in skipped]
        sessions += [shot['run'] for shot in case.get('shots') or [] if shot.get('run')]
        note = str(case.get('note') or '').strip() or 'As expected.'
        if not found:
            note += ' No screenshots: ' + (str(case.get('no_shots_reason') or '').strip() or 'the recorded steps have none that can be shared.')
        entries.append({'item': {'title': f'#{case["number"]} {case["title"]}', 'suite': case.get('section'), 'latest_run_status': case['result'].strip()},
                        'case': {key: case.get(key) for key in ('expected', 'steps', 'preconditions')},
                        'run': {'run': {'notes': 'Note: ' + note, 'build': data['build_tested'], 'device': data.get('device')}},
                        'steps': figures(found)})
    sessions = sorted(dict.fromkeys(sessions))
    e = html.escape
    intro = (f'<strong>Reading this report.</strong> Tested on {e(data["build_tested"])}, {e(data["environment"])}. Click a count to filter. Open a case for its steps, '
             'expected result, note and screenshots in order; click a screenshot to enlarge it, then use Previous / Next or the arrow keys. '
             'One session can cover several cases, so a screenshot may appear more than once.')
    intro += f' {e(data["intro"])}' if data.get('intro') else ''
    intro += ' The raw test sessions are on <a href="sessions.html">the sessions page</a>.' if sessions else ''
    title = f'{data["ticket"]} · {data["title"]} · test report'
    subtitle = f'{len(entries)} cases · {data["environment"]} · {data.get("date") or ""}'.rstrip(' ·')
    (target / 'index.html').write_text(page(title, subtitle, intro, entries, True), encoding='utf-8')
    if sessions:
        cards = []
        for run in sessions:
            record = record_of(run, runs)
            found, _ = resolve([{'run': run, 'steps': 'all'}], base, runs)
            cards.append({'item': {'title': f'{run} · {record.get("case_title") or "Session"}', 'suite': 'Test sessions', 'latest_run_status': record.get('status') or 'No verdict'},
                          'run': {'run': {'build': record.get('build'), 'device': record.get('device')}}, 'steps': figures(found)})
        text = ('<strong>Reading this page.</strong> <a href="index.html">Back to the case results</a>. Each card is one Scout session with the screenshots it saved. '
                'The status is Scout\'s own verdict for the session, not a case result; Inconclusive means the session recorded no verdict. Login screens are left out.')
        (target / 'sessions.html').write_text(page(f'{data["ticket"]} · test sessions', f'{len(cards)} sessions', text, cards, False), encoding='utf-8')
    with (target / 'results.csv').open('w', newline='', encoding='utf-8-sig') as handle:
        writer = csv.writer(handle)
        writer.writerow(['#', 'Section', 'Test case', 'Result', 'Note', 'Screenshots'])
        for case, entry in zip(data['cases'], entries):
            row = [case['number'], case.get('section'), case['title'], case['result'], case.get('note'), len(entry['steps'])]
            writer.writerow([f"'{value}" if str(value or '')[:1] in '=+-@' and str(value or '') else value for value in row])
    shared.unlink(missing_ok=True)
    if make_zip:
        with zipfile.ZipFile(shared, 'w', zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(target.rglob('*')):
                if path.is_file() and not path.name.startswith('.'):
                    archive.write(path, path.relative_to(out))
    texts = [html.unescape(path.read_text(encoding='utf-8-sig')) for path in (*target.glob('*.html'), target / 'results.csv')]
    return {'folder': str(target), 'zip': str(shared) if make_zip else None, 'zip_mb': round(shared.stat().st_size / 1e6, 1) if make_zip else None,
            'cases': len(entries), 'counts': dict(sorted(Counter(case['result'].strip() for case in data['cases']).items(), key=lambda pair: (rank(pair[0]), pair[0]))),
            'with_screenshots': sum(bool(entry['steps']) for entry in entries), 'sessions': len(sessions), 'left_out': left_out,
            'emails_in_text': len({mail for text in texts for mail in re.findall(r'[\w.+-]+@[\w-]+\.[a-z]{2,}', text)})}




def folder_of(ticket: str, reports: Path = REPORTS) -> Path:
    if not TICKET.match(ticket):
        raise ValueError('ticket must look like CA-1234.')
    return reports / f'qc-{ticket}'


def load(ticket: str, reports: Path = REPORTS) -> dict[str, Any]:
    path = folder_of(ticket, reports) / 'results.json'
    if not path.is_file():
        raise ValueError(f'No QC report for {ticket} yet; call start_qc_report first.')
    return json.loads(path.read_text(encoding='utf-8'))


def save(data: dict[str, Any], reports: Path = REPORTS) -> Path:
    folder = folder_of(data['ticket'], reports)
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile('w', dir=folder, suffix='.tmp', delete=False, encoding='utf-8') as handle:
        json.dump(data, handle, ensure_ascii=False, indent=1)
    return Path(handle.name).replace(folder / 'results.json')


def linked_steps(run: str, runs: Path = RUNS) -> dict[str, list[dict[str, Any]]]:
    """Screenshots of each case whose checks were named qc<case number>_...: every step after the previous case's last
    check, up to this case's own last check."""
    found: dict[str, list[dict[str, Any]]] = {}
    current, first, last = '', 0, -1

    def close() -> None:
        if current:
            found.setdefault(current, []).append({'run': run, 'steps': f'{first}-{last}'})
    for index, row in enumerate(trace_of(run, runs)):
        match = QC_CHECK.match(str(row.get('check_id') or ''))
        if not match:
            continue
        key = match[1].lower()
        if key != current:
            close()
            current, first = key, last + 1
        last = index
    close()
    return found


def start(ticket: str, text: str, details: dict[str, Any], run_ids: list[str], replace: bool = False,
          reports: Path = REPORTS, runs: Path = RUNS) -> dict[str, Any]:
    if (folder_of(ticket, reports) / 'results.json').is_file() and not replace:
        raise ValueError(f'A QC report for {ticket} exists. Continue it with update_qc_report, or pass replace=true to drop its results.')
    data = {'ticket': ticket, 'title': '', 'environment': '', 'build_tested': '', 'device': '', 'date': '', 'intro': '', 'questions': [],
            'sessions': list(dict.fromkeys(run_ids)), 'cases': read_cases(text)}
    data.update({key: value for key, value in details.items() if value})
    cases = {str(case['number']).lower(): case for case in data['cases']}
    linked, unknown = set(), set()
    for run in data['sessions']:
        for key, shots in linked_steps(run, runs).items():
            if key in cases:
                cases[key]['shots'] += shots
                linked.add(cases[key]['number'])
            else:
                unknown.add(key)
    builds = sorted({str(record_of(run, runs).get('build') or '') for run in data['sessions']} - {''})
    save(data, reports)
    sections = dict(Counter(case['section'] or '(none)' for case in data['cases']))
    return {'ticket': ticket, 'cases': len(data['cases']), 'sections': sections, 'screenshots_linked': sorted(linked, key=str),
            'checks_for_unknown_cases': sorted(unknown), 'builds_in_runs': builds}


def update(ticket: str, cases: list[dict[str, Any]], details: dict[str, Any], reports: Path = REPORTS, runs: Path = RUNS) -> dict[str, Any]:
    """Merge results into the draft. Nothing is saved when any entry is wrong, so a retry starts from a known state."""
    data = load(ticket, reports)
    extra = sorted(set(details) - set(DETAILS))
    if extra:
        raise ValueError(f'Unknown details: {", ".join(extra)}. Known: {", ".join(DETAILS)}.')
    data.update(details)
    by_number, wrong = {str(case['number']).lower(): case for case in data['cases']}, []
    for change in cases:
        number = str(change.get('number') or '').lstrip('#').lower()
        case = by_number.get(number)
        if case is None:
            wrong.append(f'#{number}: no such case')
            continue
        unknown = sorted(set(change) - {'number', *FIELDS})
        if unknown:
            wrong.append(f'#{number}: unknown fields {", ".join(unknown)}')
        result = change.get('result')
        if result is not None and not known(str(result).strip()):
            wrong.append(f'#{number}: result "{result}" must start with one of: {", ".join(ORDER)}')
        try:
            resolve(change.get('shots') or [], folder_of(ticket, reports), runs)
        except (ValueError, OSError, TypeError, AttributeError) as error:
            wrong.append(f'#{number}: {error}')
        case.update({key: change[key] for key in FIELDS if key in change})
    if wrong:
        raise ValueError('Nothing was saved:\n- ' + '\n- '.join(wrong[:40]))
    save(data, reports)
    left = problems(data)
    return {'updated': len(cases), 'counts': dict(Counter(case['result'] or 'no result yet' for case in data['cases'])),
            'left_to_do': left[:40], 'left_to_do_count': len(left)}


def steps(run: str, query: str = '', offset: int = 0, limit: int = 60, runs: Path = RUNS) -> dict[str, Any]:
    record, rows = record_of(run, runs), []
    for index, row in enumerate(trace_of(run, runs)):
        path, reason = usable(run, index, row, runs)
        entry = {'step': index, 'action': caption(row), 'screen': '' if reason.startswith('left out') else screen_text(row)[:160]}
        if row.get('check_id'):
            entry['check'] = row['check_id']
        if not path:
            entry['no_screenshot'] = reason
        if not query or query.casefold() in f'{entry["action"]} {entry["screen"]} {entry.get("check", "")}'.casefold():
            rows.append(entry)
    part = rows[offset:offset + limit]
    return {'run_id': run, 'title': record.get('case_title'), 'status': record.get('status'), 'build': record.get('build'), 'device': record.get('device'),
            'steps': part, 'total': len(rows), 'next_offset': offset + limit if offset + limit < len(rows) else None}


def thumbnail(path: Path, edge: int = 560) -> tuple[bytes, str]:
    """A small picture to recognise the screen by; the original when this machine cannot shrink it."""
    sips = shutil.which('sips')
    if sips:
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'small.jpg'
            subprocess.run([sips, '-s', 'format', 'jpeg', '-s', 'formatOptions', '70', '-Z', str(edge), str(path), '--out', str(target)], capture_output=True, timeout=30)
            if target.is_file():
                return target.read_bytes(), 'jpeg'
    suffix = path.suffix.lower().lstrip('.')
    return path.read_bytes(), 'jpeg' if suffix == 'jpg' else suffix


def preview(ticket: str, numbers: list[str], limit: int = 24, reports: Path = REPORTS, runs: Path = RUNS) -> tuple[list[tuple[str, Path]], list[str]]:
    """Labelled screenshots of the named cases, whole cases only, plus the cases that did not fit."""
    data = load(ticket, reports)
    by_number = {str(case['number']).lower(): case for case in data['cases']}
    shown: list[tuple[str, Path]] = []
    for position, number in enumerate(numbers):
        case = by_number.get(str(number).lstrip('#').lower())
        if case is None:
            raise ValueError(f'#{number}: no such case')
        found, _ = resolve(case['shots'], folder_of(ticket, reports), runs)
        if shown and len(shown) + len(found) > limit:
            return shown, [str(item) for item in numbers[position:]]
        shown += [(f'#{case["number"]}.{index} {text}', path) for index, (path, text) in enumerate(found, 1)]
    return shown, []


def comment(data: dict[str, Any], zip_name: str) -> str:
    """A short ticket comment in Markdown: what QC must act on. The detail stays in the zip."""
    cell = lambda value: re.sub(r'\s+', ' ', str(value or '')).replace('|', '\\|').strip()
    counts = sorted(Counter(case['result'].strip() for case in data['cases']).items(), key=lambda pair: (rank(pair[0]), pair[0]))
    lines = [f'### Test results: {cell(data["title"])}', '', f'Tested on {cell(data["build_tested"])}, {cell(data["environment"])}.', '',
             '| Total | ' + ' | '.join(cell(name) for name, _ in counts) + ' |', '|---' * (len(counts) + 1) + '|',
             f'| {len(data["cases"])} | ' + ' | '.join(str(count) for _, count in counts) + ' |']
    for heading, group in (('Failed', 'fail'), ('Partial: still to check', 'partial'), ('Blocked', 'blocked'), ('Not tested', 'not tested'), ('N/A', 'n/a')):
        notes: dict[tuple[str, str], list[str]] = {}
        for case in data['cases']:
            if case['result'].strip().lower().startswith(group):
                notes.setdefault((case['result'].strip(), cell(case['note'])), []).append(f'#{case["number"]}')
        if notes:
            lines += ['', f'### {heading}', '', '| Cases | Result | Note |', '|---|---|---|']
            lines += [f'| {", ".join(numbers)} | {cell(result)} | {note} |' for (result, note), numbers in notes.items()]
    if data.get('questions'):
        lines += ['', '### Open questions', ''] + [f'{index}. {cell(question)}' for index, question in enumerate(data['questions'], 1)]
    lines += ['', f'**Details:** unzip `{zip_name}` and open `index.html`. Every case has its steps, expected result, note and screenshots in order.']
    return '\n'.join(lines)


def export(ticket: str, reports: Path = REPORTS, runs: Path = RUNS) -> dict[str, Any]:
    data, folder = load(ticket, reports), folder_of(ticket, reports)
    result = build(data, folder, folder, runs)
    text = comment(data, Path(result['zip']).name)
    (folder / 'ticket-comment.md').write_text(text, encoding='utf-8')
    return {**result, 'ticket_comment': text}

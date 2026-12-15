"""Crashes and ANRs of the app under test, read from Android's logcat (pure parsing; the device reads the log).

The device runs one bounded command (see AndroidDevice.failure_log):

    logcat -d -v epoch -b events -b crash -T <since> am_crash:I am_anr:I AndroidRuntime:E DEBUG:F *:S

- events `am_crash` / `am_anr`: ActivityManager's record of every crash (Java and native) and ANR, with the process name.
- crash `AndroidRuntime` (Java stack) and `DEBUG` (native tombstone): the detail, joined to a crash by its process ID.

A crash ends the app's process, so a log read by the app's current PID (Agent.capture_app_logs) misses it. This reads
by package instead. Only lines that name the package (or one of its `package:sub` processes) are kept.

The package comes from am_crash / am_anr. A Java stack alone names it only on builds that log `Process: <name>, PID: <n>`
(Samsung's One UI logs only `PID: <n>`), so there the stack is kept only when its am_crash record is in the window.
Checked on a Galaxy S22 (Android 14): the `-T <epoch>` window is honoured, ~0.1 s for an empty window, ~0.2 s for 3 days.
"""
from __future__ import annotations
import re
from typing import Any

FILTERS = ('am_crash:I', 'am_anr:I', 'AndroidRuntime:E', 'DEBUG:F', '*:S')
LINE = re.compile(r'^\s*(\d+(?:\.\d+)?)\s+(\d+)\s+(\d+)\s+([VDIWEFA])\s+([^:]+?)\s*:\s?(.*)$')
TRAILER = re.compile(r',([^,]*),(-?\d+)(?:,(\d+))?$')  # file, line[, recoverable] at the end of am_crash
NATIVE_PID = re.compile(r'\bpid: (\d+), tid: \d+, name: .*?>>> ([^ ]+) <<<')
DETAIL_LINES = 15
# System dialogs that mean the app stopped or hangs. Text, so English only: a cheap trigger for a log read, not a verdict.
SYSTEM_DIALOG = re.compile(r"\b(?:keeps stopping|has stopped|isn['’]t responding|is not responding|unfortunately, .{1,80} has stopped)\b", re.I)


def _ours(process: str, package: str) -> bool:
    return process == package or process.startswith(package + ':')


def parse(text: str, package: str, since: float = 0.0) -> list[dict[str, Any]]:
    """Each crash or ANR of package at or after since (device epoch seconds), oldest first:
    {kind: crash|anr, at, pid, process, summary, detail: [log lines]}."""
    failures: dict[tuple[str, int], dict[str, Any]] = {}
    java: dict[int, list[str]] = {}      # AndroidRuntime lines by the crashing process's PID (the line's own PID)
    native: dict[int, list[str]] = {}    # DEBUG lines by the crash_dump PID that wrote them
    first: dict[tuple[str, int], float] = {}  # when each group's first line was logged
    for raw in text.splitlines():
        match = LINE.match(raw)
        if not match:continue
        at, pid, tag, message = float(match.group(1)), int(match.group(2)), match.group(5).strip(), match.group(6).rstrip()
        if at < since:continue
        if tag == 'AndroidRuntime':
            java.setdefault(pid, []).append(message);first.setdefault(('java', pid), at)
        elif tag == 'DEBUG':
            native.setdefault(pid, []).append(message);first.setdefault(('native', pid), at)
        elif tag in {'am_crash', 'am_anr'} and message.startswith('[') and message.endswith(']'):
            fields = message[1:-1].split(',', 4)
            if len(fields) < 5:continue
            if tag == 'am_crash':
                crash_pid, process, rest = fields[0], fields[2], fields[4]
                exception, _, detail = rest.partition(',')
                summary = f'{exception}: {TRAILER.sub("", detail)}'.rstrip(': ')
                kind = 'crash'
            else:
                crash_pid, process, summary, kind = fields[1], fields[2], fields[4], 'anr'
            if not _ours(process, package) or not crash_pid.strip().isdigit():continue
            failures.setdefault((kind, int(crash_pid)), {'kind': kind, 'at': at, 'pid': int(crash_pid), 'process': process,
                                                         'summary': summary[:300], 'detail': []})
    for pid, lines in java.items():
        process = next((m.group(1) for line in lines if (m := re.match(r'Process: ([\w.:]+), PID: \d+', line))), '')
        if not _ours(process, package):continue
        entry = failures.setdefault(('crash', pid), {'kind': 'crash', 'at': first[('java', pid)], 'pid': pid, 'process': process,
                                                     'summary': next((line for line in lines[2:] if line.strip()), 'Java crash')[:300], 'detail': []})
        entry['detail'] = lines[:DETAIL_LINES]
    for writer, lines in native.items():
        found = next((m for line in lines if (m := NATIVE_PID.search(line))), None)
        if not found or not _ours(found.group(2), package):continue
        pid = int(found.group(1))
        entry = failures.setdefault(('crash', pid), {'kind': 'crash', 'at': first[('native', writer)], 'pid': pid, 'process': found.group(2),
                                                     'summary': 'Native crash', 'detail': []})
        signal = next((line.strip() for line in lines if line.lstrip().startswith('signal ')), '')
        if signal and entry['summary'] in {'Native crash', 'native crash'}:entry['summary'] = f'Native crash: {signal}'[:300]
        if not entry['detail']:entry['detail'] = [line for line in lines if line.strip() and not set(line.replace(' ', '')) <= {'*'}][:DETAIL_LINES]
    return sorted(failures.values(), key=lambda item: (item['at'], item['pid']))


def describe(failures: list[dict[str, Any]], since: float = 0.0) -> str:
    """One sentence for result notes: the kind, when (seconds into the run) and the summary of each failure."""
    if not failures:return ''
    parts = []
    for item in failures[:5]:
        when = f' at +{item["at"] - since:.0f} s' if item['at'] and since else ''
        parts.append(f'{"ANR" if item["kind"] == "anr" else "crash"} of {item["process"]}{when} ({item["summary"][:160]})')
    more = f' and {len(failures) - 5} more' if len(failures) > 5 else ''
    return 'App failures in the device log: ' + '; '.join(parts) + more + '.'


def log_section(failures: list[dict[str, Any]]) -> str:
    """The failures' log lines, for the top of the run's app log (the per-PID tail misses a process that crashed)."""
    if not failures:return ''
    blocks = []
    for item in failures:
        head = f'--- {item["kind"].upper()} {item["process"]} pid {item["pid"]}: {item["summary"]}'
        blocks.append('\n'.join([head, *item['detail']]))
    return '\n'.join(blocks) + '\n--- end of app failures\n'

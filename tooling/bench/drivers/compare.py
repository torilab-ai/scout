"""Print a p50/p95 table from bench_appium.py and bench_agent_device.mjs results.

    python3 tooling/bench/drivers/compare.py results/appium.json results/agent-device.json
"""
import json
import math
import sys

ROWS = [
    ('observe', 'Read the full screen tree'),
    ('screenshot', 'Screenshot'),
    ('tap_cmd', 'Tap command'),
    ('tap_to_sheet', 'Tap until the sheet shows'),
    ('back_cmd', 'Back command'),
    ('back_to_screen', 'Back until the sheet is gone'),
    ('swipe_cmd', 'Swipe command'),
    ('poll_reads', 'Tree reads per wait'),
]


def pct(values, p):
    s = sorted(values)
    return s[max(0, math.ceil(p / 100 * len(s)) - 1)] if s else None  # nearest rank


def main(paths):
    runs = [json.load(open(p)) for p in paths]
    names = [r['meta']['driver'] for r in runs]
    print('| Operation | ' + ' | '.join(f'{n} p50 | {n} p95' for n in names) + ' | n |')
    print('|---|' + '---:|---:|' * len(runs) + '---:|')
    for key, label in ROWS:
        cells = []
        for r in runs:
            v = r['samples'].get(key, [])
            cells += [f'{pct(v, 50):.0f}' if v else '–', f'{pct(v, 95):.0f}' if v else '–']
        n = '/'.join(str(len(r['samples'].get(key, []))) for r in runs)
        print(f'| {label} | ' + ' | '.join(cells) + f' | {n} |')
    print()
    for r in runs:
        m = r['meta']
        extra = {k: v for k, v in m.items() if k not in ('driver', 'serial', 'package', 'rounds')}
        print(f"{m['driver']}: {json.dumps(extra)}")


if __name__ == '__main__':
    main(sys.argv[1:])

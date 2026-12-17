"""Benchmark Scout's Appium/UiAutomator2 driver on the same loop bench_agent_device.mjs runs.

Uses scout_mobile.devices.appium_device.AppiumAndroidDevice as Scout's runner does, so observe() includes Scout's own
hierarchy parse. Run from the repository root:

    uv run python tooling/bench/drivers/bench_appium.py --serial SERIAL --package PKG --out results/appium.json
"""
from __future__ import annotations

import argparse
import json
import shutil
import statistics
import sys
import time
from pathlib import Path

from scout_mobile.devices.appium_device import AppiumAndroidDevice


def ms(start: float) -> float:
    return round((time.perf_counter() - start) * 1000, 1)


def wait_for(device: AppiumAndroidDevice, predicate, timeout_s: float) -> tuple[float, int]:
    """Poll full-tree reads until predicate(screen) holds. Returns (elapsed ms from call, reads)."""
    start, reads = time.perf_counter(), 0
    while True:
        screen = device.observe()
        reads += 1
        if predicate(screen):
            return ms(start), reads
        if time.perf_counter() - start > timeout_s:
            raise TimeoutError(f'condition not met after {reads} reads')


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument('--serial', required=True)
    p.add_argument('--package', required=True)
    p.add_argument('--target', default='Relationship to you', help='control to tap; must open a sheet Back closes')
    p.add_argument('--sheet-text', default='How does Mio fit into your life?', help='text visible only while the sheet is open')
    p.add_argument('--nav', nargs='*', default=['Account', 'Edit'], help='controls to tap, in order, to reach the target screen')
    p.add_argument('--rounds', type=int, default=20)
    p.add_argument('--out', required=True)
    a = p.parse_args()

    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    shots = out.parent / 'shots-appium'
    shots.mkdir(exist_ok=True)
    samples: dict[str, list[float]] = {k: [] for k in
        ('observe', 'screenshot', 'tap_cmd', 'tap_to_sheet', 'back_cmd', 'back_to_screen', 'swipe_cmd', 'poll_reads')}
    meta: dict = {'driver': 'appium-uiautomator2', 'serial': a.serial, 'package': a.package, 'rounds': a.rounds}

    device = AppiumAndroidDevice(a.serial, shutil.which('adb') or 'adb')
    try:
        start = time.perf_counter()
        device.launch(a.package)  # starts the Appium session, then brings the app to the front
        meta['session_and_launch_ms'] = ms(start)
        meta['session_start_ms'] = device.session_start_ms

        deadline = time.monotonic() + 20  # the app may still be starting; wait for controls
        screen = device.observe()
        while not any(e.label in (a.target, *a.nav) for e in screen.elements) and time.monotonic() < deadline:
            time.sleep(.5)
            screen = device.observe()
        # Reach the target screen the way driver mode confirmed (home -> Account -> Edit). Not timed.
        for label in a.nav:
            if any(e.label == a.target for e in screen.elements):
                break
            step = next((e for e in screen.elements if e.label == label), None)
            if step is not None:
                device.tap(step, screen)
                time.sleep(2)
                screen = device.observe()
                for _ in range(10):  # wait for the next screen's controls
                    if any(e.label in (a.target, *a.nav) for e in screen.elements): break
                    time.sleep(.5); screen = device.observe()
        meta['navigated_to_target'] = any(e.label == a.target for e in screen.elements)
        if a.sheet_text in screen.text:
            raise SystemExit('The sheet is already open; close it and start on the screen that has the target.')
        meta['tree_elements'] = len(screen.elements)
        meta['tree_xml_bytes'] = len(screen.xml)
        w, h = screen.width, screen.height

        for i in range(a.rounds):
            t = time.perf_counter(); screen = device.observe(); samples['observe'].append(ms(t))
            if i % 2 == 0:
                t = time.perf_counter(); device.screenshot(shots / f'{i:03}.png'); samples['screenshot'].append(ms(t))

            target = next((e for e in screen.elements if e.label == a.target), None)
            if target is None:
                raise SystemExit(f'{a.target!r} is not on screen (round {i}).')
            t = time.perf_counter(); device.tap(target, screen); samples['tap_cmd'].append(ms(t))
            waited, reads = wait_for(device, lambda s: a.sheet_text in s.text, 10)
            samples['tap_to_sheet'].append(round(samples['tap_cmd'][-1] + waited, 1)); samples['poll_reads'].append(reads)

            t = time.perf_counter(); device.back(); samples['back_cmd'].append(ms(t))
            waited, reads = wait_for(device, lambda s: a.sheet_text not in s.text, 10)
            samples['back_to_screen'].append(round(samples['back_cmd'][-1] + waited, 1)); samples['poll_reads'].append(reads)

            if i % 2 == 0:
                for y1, y2 in ((int(h * .7), int(h * .4)), (int(h * .4), int(h * .7))):
                    t = time.perf_counter(); device.swipe_coordinates(w // 2, y1, w // 2, y2, 300); samples['swipe_cmd'].append(ms(t))
                time.sleep(.8)
            print(f'round {i + 1}/{a.rounds}', file=sys.stderr)
    finally:
        device.close()

    out.write_text(json.dumps({'meta': meta, 'samples': samples}, indent=1))
    print(json.dumps({k: statistics.median(v) for k, v in samples.items() if v}))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

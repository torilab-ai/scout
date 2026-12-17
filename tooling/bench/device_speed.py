"""Time each device operation a Scout step pays for, on a real Android device.

Run as: python -m tooling.bench.device_speed --serial SERIAL [--samples 5] [--tap-text "Static heading"]

What it measures, on whatever screen is in front:
  observe        hierarchy read + parse, ADB backend and Appium backend (Appium split into source and parse)
  snapshot       what driver mode reads before every action: Appium observe + foreground package
  screenshot     ADB screencap and Appium screenshot (Scout captures these in the background between steps)
  lookup         the XPath re-lookup of an observed control, which a tap paid before clicking until the
                 coordinate-tap change; read-only
  tap            only with --tap-text: one UiAutomator2 click gesture and one W3C pointer tap on a node whose
                 text matches exactly and that neither it nor any ancestor marks clickable, so the tap reaches
                 nothing. The screen is re-read afterwards and the run stops if it changed.

Without --tap-text nothing is tapped, typed, launched or saved on the device. No model is called. Numbers are
device + transport latency only; they do not include model time, settle waits, or app rendering.
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

from scout_mobile.devices.appium_device import AppiumAndroidDevice
from scout_mobile.core.config import ROOT
from scout_mobile.devices.device import AndroidDevice, DeviceError

BOUNDS = re.compile(r'\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]')


def sample(samples: int, action) -> dict:
    timings = []
    for _ in range(samples):
        started = time.perf_counter()
        action()
        timings.append(round((time.perf_counter() - started) * 1000))
    return {'median_ms': round(statistics.median(timings)), 'min_ms': min(timings), 'max_ms': max(timings), 'samples_ms': timings}


def inert_point(xml: str, text: str) -> tuple[int, int]:
    """Centre of the one node whose text or description is exactly `text`, when no node on its path is clickable."""
    root = ET.fromstring(xml)
    parents = {child: parent for parent in root.iter() for child in parent}
    matches = [node for node in root.iter() if text in {(node.get('text') or '').strip(), (node.get('content-desc') or '').strip()}]
    if len(matches) != 1:
        raise SystemExit(f'--tap-text must match exactly one node on the current screen; it matched {len(matches)}.')
    node = matches[0]
    walk = node
    while walk is not None:
        if any(walk.get(flag) == 'true' for flag in ('clickable', 'long-clickable', 'checkable')):
            raise SystemExit('--tap-text matches a node inside a clickable control; choose static text so the tap does nothing.')
        walk = parents.get(walk)
    found = BOUNDS.fullmatch(node.get('bounds', ''))
    if not found:
        raise SystemExit('--tap-text node has no bounds.')
    left, top, right, bottom = map(int, found.groups())
    return (left + right) // 2, (top + bottom) // 2


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--serial', required=True)
    parser.add_argument('--samples', type=int, default=5)
    parser.add_argument('--appium-url', default='http://127.0.0.1:4723')
    parser.add_argument('--tap-text', default='', help='Exact text of a static, non-clickable node to tap for dispatch timing.')
    parser.add_argument('--output', type=Path, help='JSON report path (default: runner-output/benchmarks/device-speed-<time>.json)')
    args = parser.parse_args()
    if not 1 <= args.samples <= 30:
        parser.error('Use 1–30 samples.')
    if args.serial not in AndroidDevice.connected():
        parser.error('Select a connected, authorized device (adb devices -l).')

    report: dict = {'serial': args.serial, 'samples': args.samples, 'measured_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
                    'scope': 'On-device transport latency per operation; no model, settle waits or rendering.', 'operations': {}}
    ops = report['operations']

    adb = AndroidDevice(args.serial)
    ops['observe_adb'] = sample(args.samples, adb.observe)
    shot = ROOT / 'runner-output' / 'benchmarks' / '.speed-probe.png'
    shot.parent.mkdir(parents=True, exist_ok=True)
    try:
        ops['screenshot_adb'] = sample(args.samples, lambda: adb.screenshot(shot))
    except DeviceError as exc:
        ops['screenshot_adb'] = {'error': str(exc)}

    device = AppiumAndroidDevice(args.serial, server_url=args.appium_url)
    try:
        _ = device.driver
        report['appium_session_start_ms'] = device.session_start_ms
        report['device'] = {key: value for key, value in device.metadata().items() if key in {'manufacturer', 'model', 'android_version', 'screen_size'}} if hasattr(device, 'metadata') else {}
        source, parse = [], []

        def observe():
            device.observe()
            timing = device.last_observation_timings
            source.append(timing.get('page_source_ms', 0))
            parse.append(timing.get('total_ms', 0) - timing.get('page_source_ms', 0))

        ops['observe_appium'] = sample(args.samples, observe)
        ops['observe_appium']['page_source_median_ms'] = round(statistics.median(source))
        ops['observe_appium']['parse_median_ms'] = round(statistics.median(parse))
        ops['snapshot_appium'] = sample(args.samples, lambda: (device.observe(), device.foreground()))
        ops['screenshot_appium'] = sample(args.samples, lambda: device.screenshot(shot))

        screen = device.observe()
        report['screen'] = {'fingerprint': screen.fingerprint, 'elements': len(screen.elements), 'foreground': device.foreground()}
        target = next((item for item in screen.elements if 'TAP' in item.operations or 'TYPE_TEXT' in item.operations), None)
        if target is None:
            ops['lookup_xpath'] = {'skipped': 'No interactive control on this screen.'}
        else:
            try:
                ops['lookup_xpath'] = sample(args.samples, lambda: device._element(target))
            except DeviceError as exc:
                ops['lookup_xpath'] = {'error': str(exc)}

        if args.tap_text:
            x, y = inert_point(screen.xml, args.tap_text)
            before = screen.fingerprint
            ops['tap_click_gesture'] = sample(args.samples, lambda: device._click_at(x, y))
            ops['tap_w3c_pointer'] = sample(args.samples, lambda: device._pointer_sequence([
                {'type': 'pointerMove', 'duration': 0, 'x': x, 'y': y, 'origin': 'viewport'},
                {'type': 'pointerDown', 'button': 0}, {'type': 'pause', 'duration': 60}, {'type': 'pointerUp', 'button': 0}]))
            after = device.observe().fingerprint
            report['tap_left_screen_unchanged'] = after == before
            if after != before:
                print('Warning: the screen changed after the inert taps; review the device.', file=sys.stderr)
    finally:
        device.close()
        shot.unlink(missing_ok=True)

    lookup = ops.get('lookup_xpath', {}).get('median_ms')
    click = ops.get('tap_click_gesture', {}).get('median_ms')
    if lookup is not None and click is not None:
        report['tap_path'] = {'before_ms': lookup + click, 'after_ms': click,
                              'note': 'before = XPath re-lookup + click; after = coordinate click on the just-observed bounds.'}

    output = args.output or ROOT / 'runner-output' / 'benchmarks' / f'device-speed-{time.strftime("%Y%m%d-%H%M%S")}.json'
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + '\n')

    print(f'{"operation":22} {"median":>8} {"min":>6} {"max":>6}')
    for name, value in ops.items():
        if 'median_ms' in value:
            print(f'{name:22} {value["median_ms"]:>6}ms {value["min_ms"]:>4}ms {value["max_ms"]:>4}ms')
        else:
            print(f'{name:22} {value.get("skipped") or value.get("error")}')
    if 'tap_path' in report:
        print(f'\ntap path: {report["tap_path"]["before_ms"]} ms before -> {report["tap_path"]["after_ms"]} ms after')
    print(f'\nReport: {output}')


if __name__ == '__main__':
    try:
        main()
    except (DeviceError, subprocess.SubprocessError) as exc:
        raise SystemExit(f'Benchmark stopped: {exc}') from None

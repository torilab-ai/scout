"""Accessibility lint of one observed screen: controls with no name, and touch targets under the platform minimum.

Pure: reads the hierarchy XML a device already returned and makes no device call. Android needs the screen density
(`wm density`) to turn pixels into dp; iOS coordinates are already points.

- No name: an enabled control (clickable, checkable or editable) with no text, content description or hint of its
  own or below it (Android), or no label or placeholder (iOS). TalkBack and VoiceOver have nothing to read out.
- Small target: an enabled control whose shorter side is under 48 dp (Android) or 44 pt (iOS).

It is a heuristic and its findings are leads to confirm on a screenshot, never a verdict: a TouchDelegate or padding
outside the reported bounds can make a target larger than it looks here, and a control's image name can stand in for a
real label. Elements cut by the screen edge or by a scrolling container, large containers and the keyboard are skipped.
The idea comes from mobile-agent-testers (MIT, Copyright (c) 2026 Pierre Raffalli); this is a separate implementation.
"""
from __future__ import annotations
import re
import xml.etree.ElementTree as ET
from typing import Any

ANDROID_MIN_DP = 48
IOS_MIN_PT = 44
MAX_ITEMS = 8           # items listed per screen; the counts cover all of them
CONTAINER_SHARE = 0.4   # a control covering more of the screen than this is a container, not a target
NOTE = ('Heuristic leads, not a verdict: confirm on a screenshot. A touch delegate or padding outside the reported bounds '
        'can make a target larger, and an image name can stand in for a label.')

BOUNDS = re.compile(r'\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]')
ANDROID_SCROLLERS = ('ScrollView', 'RecyclerView', 'ListView', 'GridView', 'ViewPager', 'HorizontalScrollView', 'NestedScrollView')
IOS_CONTROLS = frozenset({'XCUIElementTypeButton', 'XCUIElementTypeLink', 'XCUIElementTypeSwitch', 'XCUIElementTypeToggle',
                          'XCUIElementTypeTextField', 'XCUIElementTypeSecureTextField', 'XCUIElementTypeTextView',
                          'XCUIElementTypeSearchField', 'XCUIElementTypeSlider', 'XCUIElementTypeStepper',
                          'XCUIElementTypeCheckBox', 'XCUIElementTypeRadioButton', 'XCUIElementTypePopUpButton',
                          'XCUIElementTypeMenuButton', 'XCUIElementTypePageIndicator'})
IOS_SCROLLERS = frozenset({'XCUIElementTypeScrollView', 'XCUIElementTypeTable', 'XCUIElementTypeCollectionView',
                           'XCUIElementTypeWebView'})
IOS_KEYBOARD = frozenset({'XCUIElementTypeKeyboard', 'XCUIElementTypeKey'})
IOS_FIELDS = frozenset({'XCUIElementTypeTextField', 'XCUIElementTypeSecureTextField', 'XCUIElementTypeTextView',
                        'XCUIElementTypeSearchField'})

Rect = tuple[float, float, float, float]


def _cut(box: Rect, frames: list[Rect]) -> bool:
    """True when the box touches or crosses the edge of a frame (the screen or a scrolling container) along its shorter
    side: only part of it is on screen, so its size says nothing."""
    x1, y1, x2, y2 = box
    by_height = (y2 - y1) <= (x2 - x1)
    for fx1, fy1, fx2, fy2 in frames:
        if by_height and (y1 <= fy1 or y2 >= fy2):return True
        if not by_height and (x1 <= fx1 or x2 >= fx2):return True
    return False


def _summary(platform: str, items: list[dict[str, Any]], minimum: str) -> dict[str, Any] | None:
    if not items:return None
    unnamed = [item for item in items if item['issue'] == 'no_name']
    small = [item for item in items if item['issue'] == 'small_target']
    return {'platform': platform, 'minimum_target': minimum, 'unnamed_controls': len(unnamed), 'small_targets': len(small),
            'items': (unnamed + small)[:MAX_ITEMS], 'note': NOTE}


def _short(value: str, limit: int = 80) -> str:
    return ' '.join(value.split())[:limit]


# ----- Android: uiautomator dump, or Appium's page source normalized to <node class=...> ----------------------------

def _android_name(node: ET.Element) -> str:
    for item in node.iter():
        for key in ('text', 'content-desc', 'hint'):
            value = (item.get(key) or '').strip()
            if value:return value
    return ''


def android(xml: str, width: int, height: int, density: int, package: str = '') -> dict[str, Any] | None:
    """Findings for one Android screen, or None when it passes. density is the dpi from `wm density`; without it only
    unnamed controls are reported."""
    try:root = ET.fromstring(xml)
    except ET.ParseError:return None
    scale = 160 / density if density > 0 else 0.0
    screen = (0, 0, width, height)
    items: list[dict[str, Any]] = []
    seen: set[tuple] = set()

    def walk(node: ET.Element, frames: list[Rect]) -> None:
        for child in node:
            if child.tag != 'node':
                walk(child, frames);continue
            match = BOUNDS.fullmatch(child.get('bounds', ''))
            box = tuple(map(int, match.groups())) if match else None
            scroller = child.get('scrollable') == 'true' or child.get('class', '').rsplit('.', 1)[-1] in ANDROID_SCROLLERS
            inner = frames + [box] if box and scroller and box[2] > box[0] and box[3] > box[1] else frames
            check(child, box, frames)
            walk(child, inner)

    def check(node: ET.Element, box, frames: list[Rect]) -> None:
        if not box or box[2] <= box[0] or box[3] <= box[1]:return
        if node.get('displayed', 'true') == 'false' or node.get('enabled', 'true') == 'false':return
        if package and node.get('package') and node.get('package') != package:return  # keyboard, system UI, other apps
        cls = node.get('class', '')
        editable = cls.endswith(('EditText', 'AutoCompleteTextView')) or node.get('editable') == 'true'
        if not (node.get('clickable') == 'true' or node.get('checkable') == 'true' or node.get('long-clickable') == 'true' or editable):return
        w, h = box[2] - box[0], box[3] - box[1]
        if w * h > CONTAINER_SHARE * width * height:return
        name = _android_name(node)
        key = (box, cls)
        if key in seen:return
        seen.add(key)
        base = {'class': cls.rsplit('.', 1)[-1], 'bounds': list(box)}
        if node.get('resource-id'):base['id'] = node.get('resource-id', '').rsplit('/', 1)[-1]
        if not name:
            items.append({'issue': 'no_name', **base})
        if scale and min(w, h) * scale < ANDROID_MIN_DP - 0.5 and not _cut(box, [screen, *frames]):
            items.append({'issue': 'small_target', 'size': f'{round(w * scale)}x{round(h * scale)} dp', **({'label': _short(name)} if name else {}), **base})

    walk(root, [])
    return _summary('Android', items, f'{ANDROID_MIN_DP} dp' if scale else 'unknown (no density)')


# ----- iOS: XCUITest page source, points ---------------------------------------------------------------------------

def ios(xml: str, width: float, height: float) -> dict[str, Any] | None:
    try:root = ET.fromstring(xml)
    except ET.ParseError:return None
    screen = (0.0, 0.0, float(width), float(height))
    items: list[dict[str, Any]] = []

    def frame(node: ET.Element) -> Rect | None:
        try:x, y, w, h = (float(node.get(key, '0')) for key in ('x', 'y', 'width', 'height'))
        except ValueError:return None
        return (x, y, x + w, y + h) if w > 0 and h > 0 else None

    def walk(node: ET.Element, frames: list[Rect]) -> None:
        for child in node:
            kind = child.get('type', child.tag)
            if kind in IOS_KEYBOARD or child.get('visible') == 'false':continue
            box = frame(child)
            if kind in IOS_CONTROLS and box and child.get('enabled') != 'false':check(child, kind, box, frames)
            walk(child, frames + [box] if kind in IOS_SCROLLERS and box else frames)

    def check(node: ET.Element, kind: str, box: Rect, frames: list[Rect]) -> None:
        x1, y1, x2, y2 = box
        if x1 >= width or y1 >= height or x2 <= 0 or y2 <= 0:return
        w, h = x2 - x1, y2 - y1
        if w * h > CONTAINER_SHARE * width * height:return
        name = (node.get('label') or '').strip() or ((node.get('placeholderValue') or '').strip() if kind in IOS_FIELDS else '')
        base = {'class': kind.removeprefix('XCUIElementType'), 'bounds': [round(v) for v in box]}
        if node.get('name') and node.get('name') != node.get('label'):base['id'] = node.get('name', '')[:80]
        if not name:
            items.append({'issue': 'no_name', **base})
        if min(w, h) < IOS_MIN_PT - 0.5 and not _cut(box, [screen, *frames]):
            items.append({'issue': 'small_target', 'size': f'{round(w)}x{round(h)} pt', **({'label': _short(name)} if name else {}), **base})

    walk(root, [])
    return _summary('iOS', items, f'{IOS_MIN_PT} pt')


def audit(platform: str, xml: str, width: float, height: float, density: int = 0, package: str = '') -> dict[str, Any] | None:
    """Findings for a native screen, or None when it passes or the platform has no native tree (Web)."""
    if platform == 'Android':return android(xml, int(width), int(height), density, package)
    if platform == 'iOS':return ios(xml, width, height)
    return None


def merge(found: list[dict[str, Any]]) -> dict[str, Any] | None:
    """One run-level summary from per-screen findings: each distinct control once (by issue, class, id and label)."""
    distinct: dict[tuple, dict[str, Any]] = {}
    screens = 0
    for summary in found:
        if not summary:continue
        screens += 1
        for item in summary['items']:
            distinct.setdefault((item['issue'], item.get('class'), item.get('id'), item.get('label'), item.get('size')), item)
    if not distinct:return None
    items = list(distinct.values())
    first = next(summary for summary in found if summary)
    return {'platform': first['platform'], 'minimum_target': first['minimum_target'], 'screens_with_findings': screens,
            'unnamed_controls': sum(item['issue'] == 'no_name' for item in items),
            'small_targets': sum(item['issue'] == 'small_target' for item in items),
            'items': sorted(items, key=lambda item: item['issue'] != 'no_name')[:20], 'note': NOTE}

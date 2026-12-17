"""Look around a screen before acting on a guess or giving up: scroll every scrollable area and see what was hidden.

Specs and QC cases name controls ("Tap Show me 4 more") that an app keeps below the fold or inside an inner list
(Twomi's face thumbnails). A run that only reads the visible screen then loops, or ends Inconclusive with the answer one
swipe away. Three uses, for any app:

- `RevealNamedControl` (a step node): a control the case's own steps name is not on screen, so look for it first.
- `final_look` (called by Agent.write_result): before a run ends Inconclusive, scroll everything once and check the
  checkpoints on each new view.
- `missing_controls`: after that look, a control the steps name that no screen in the run ever showed is reported as
  missing, and the run ends Failed (reason_code `control_missing`), but only when the run got where the case starts.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Any

from ..devices.device import BOUNDS, IOS_SCROLL_TYPES, Screen

RUN_CASE = 'Then run the case:'
# How far one look goes: swipes per scrollable area, and areas per look.
SWIPES_PER_AREA = 3
MAX_AREAS = 3
# A control a step tells the tester to use: 'Tap Show me 4 more', 'Press "Next"', 'Tap the Edit button',
# 'try to tap Show me 4 more, Edit and the main button' (a list: each capitalized item is a label).
_VERB = re.compile(r'\b(?:tap|press|click|select|choose|open)\s+(?:on\s+)?', re.I)
_SPAN_END = re.compile(r'[.;:!?\n]|\s(?:while|until|if|so that|when|and then)\s', re.I)
_QUOTED = re.compile(r'"([^"\n]{1,40})"|“([^”\n]{1,40})”')
_ITEM_SPLIT = re.compile(r',\s*|\s+(?:and|or|then)\s+', re.I)
_SUFFIX = re.compile(r'\s+(?:button|tab|card|link|chip|toggle|icon|option)$', re.I)
# Words that start a description, not a label: 'Tap A small preview', 'Tap Each style'.
_NOT_A_LABEL = {'a', 'an', 'any', 'each', 'every', 'one', 'it', 'them', 'this', 'that', 'there', 'here', 'all', 'some',
                'another', 'other', 'its', 'her', 'his', 'their', 'your', 'my'}


def _span(text: str) -> str:
    """The words after a verb up to the end of its clause, keeping quoted labels whole."""
    out, quoted = [], None
    for index, char in enumerate(text):
        if quoted:
            out.append(char)
            if char == quoted:quoted = None
            continue
        if char in '"“':quoted = '"' if char == '"' else '”';out.append(char);continue
        if _SPAN_END.match(text, index):break
        out.append(char)
    return ''.join(out)


def _labels_in(span: str) -> list[str]:
    # Only a quote right after the verb is a label ('Tap "Next"'); one later is text to type ('add ", wearing glasses"').
    quoted = _QUOTED.match(re.sub(r'^(?:the|on the)\s+', '', span.strip(), flags=re.I))
    if quoted:return [(quoted.group(1) or quoted.group(2)).strip()]
    if _QUOTED.search(span):span = _QUOTED.sub('', span)
    labels = []
    for item in _ITEM_SPLIT.split(span):
        item = _SUFFIX.sub('', re.sub(r'^(?:the|on the)\s+', '', item.strip(), flags=re.I)).strip()
        if not item or len(item) > 40 or not item[0].isupper() or item.split()[0].casefold() in _NOT_A_LABEL:continue
        labels.append(item)
    return labels


# Words a step adds after a label: 'Next twice', 'Back to Look', 'Try again 3 times', 'Outfit tab of each avatar'.
_QUALIFIER = re.compile(r'(?:to|on|of|again|twice|during|with|in|at|from|for|sheet|tab|screen|button|\d+ times?)\b')


def _norm(text: str) -> str:
    return ' '.join(re.sub(r'[^\w\s]', ' ', text.casefold()).split())


def named_steps(case: dict[str, Any]) -> list[tuple[str, int | None]]:
    """(label, step number) for each control the case's own steps (after its setup) tell the tester to use, in step
    order. The number comes from a numbered step ('5. Finish the flow and tap Bring to life.'), else None."""
    steps = str(case.get('steps') or case.get('case_steps') or '')
    own = steps.split(RUN_CASE)[-1]
    found: list[tuple[str, int | None]] = []
    number: int | None = None
    for line in own.splitlines():
        numbered = re.match(r'\s*(\d{1,2})[.)]\s', line)
        if numbered:number = int(numbered.group(1))
        for verb in _VERB.finditer(line):
            for label in _labels_in(_span(line[verb.end():])):
                if _norm(label) and _norm(label) not in {_norm(item) for item, _ in found}:found.append((label, number))
    return found


def named_controls(case: dict[str, Any]) -> list[str]:
    """Labels of the controls the case's own steps (after its setup) tell the tester to use, in step order."""
    return [label for label, _ in named_steps(case)]


SPLIT_LABEL_ITEMS = 4


def shows(screen_text: str, labels: list[str], label: str) -> bool:
    """Whether a screen shows `label`, ignoring case and punctuation. Steps add words around a label ('Tap Next twice',
    'Open Customize Info of the new avatar'), so a control or text part the step's words start with also counts."""
    wanted = _norm(label)
    if not wanted:return False
    whole = re.compile(r'(?:^| )' + re.escape(wanted) + r'(?: |$)')  # 'save' is not in 'saved stories'
    if whole.search(_norm(screen_text)) or any(whole.search(_norm(item)) for item in labels):return True
    parts = {_norm(part) for part in [*labels, *screen_text.split('·')]} - {''}
    words = wanted.split()
    def in_order(part: str) -> bool:  # 'bring to life' in 'bring mio to life 1 ticket'
        rest = iter(part.split())
        return all(word in rest for word in words)
    def qualified(part: str) -> bool:  # 'next twice to return', 'customize info of the new avatar', not 'show me' + '4 more'
        return len(part) >= 3 and wanted.startswith(part + ' ') and bool(_QUALIFIER.match(wanted[len(part) + 1:]))
    if any(in_order(part) or qualified(part) for part in parts):return True
    # A label split across neighbouring items, such as a title and its tab ('Customize · 108 · INFO' for
    # 'Customize Info'): its words in order within a few consecutive items, the first word starting an item.
    items = [_norm(part) for part in screen_text.split('·')]
    items = [item for item in items if item]
    return len(words) > 1 and any(items[start].split()[:1] == words[:1] and in_order(' '.join(items[start:start + SPLIT_LABEL_ITEMS]))
                                  for start in range(len(items)))


def screen_shows(screen: Screen, label: str) -> bool:
    return shows(screen.text, [element.label for element in screen.elements], label)


def scroll_areas(screen: Screen) -> list[tuple[int, int, int, int]]:
    """On-screen bounds of every scrollable area big enough to swipe in, inner (smaller) areas first."""
    try:root = ET.fromstring(screen.xml)
    except ET.ParseError:return []
    areas = []
    for node in root.iter():
        scrollable = node.get('scrollable') == 'true' or node.get('type', node.tag) in IOS_SCROLL_TYPES
        if not scrollable or node.get('enabled') == 'false':continue
        match = BOUNDS.fullmatch(node.get('bounds', ''))
        if match:left, top, right, bottom = map(int, match.groups())
        else:
            try:
                left, top = int(float(node.get('x', ''))), int(float(node.get('y', '')))
                right, bottom = left + int(float(node.get('width', ''))), top + int(float(node.get('height', '')))
            except ValueError:continue
        rect = (max(0, left), max(0, top), min(screen.width, right), min(screen.height, bottom))
        if rect[2] - rect[0] >= 120 and rect[3] - rect[1] >= 200 and rect not in areas:areas.append(rect)
    return sorted(areas, key=lambda r: (r[2] - r[0]) * (r[3] - r[1]))[:MAX_AREAS]


def _swipe(agent, rect, direction: str) -> None:
    left, top, right, bottom = rect
    x = (left + right) // 2
    low, high = top + int((bottom - top) * .8), top + int((bottom - top) * .2)
    start, end = (low, high) if direction == 'up' else (high, low)
    agent.device.swipe_coordinates(x, start, x, end, 320)


def look(agent, screen: Screen, step: int, want=None, why: str = 'look around') -> tuple[Screen | None, Screen]:
    """Scroll each scrollable area of `screen`, record and check every new view. Returns (the first view where
    `want(view)` is true, left on screen, or None; the screen the look ended on). Without a match each area is
    scrolled back."""
    for rect in scroll_areas(screen):
        current, moved = screen, 0
        for _ in range(SWIPES_PER_AREA):
            _swipe(agent, rect, 'up')
            fresh = agent.device.observe()
            if fresh.fingerprint == current.fingerprint:break
            moved += 1;current = fresh
            agent.history.append({'step': step, 'operation': 'SWIPE', 'label': why, 'note': 'scrolled to look for hidden content',
                                  'gesture': {'area': list(rect), 'direction': 'up'}, 'elapsed_ms': agent.elapsed_ms(),
                                  'screen': agent.public_screen(fresh), 'screenshot': agent.screenshot(fresh, step)})
            agent.assess_checkpoints(fresh, step)
            if want and want(fresh):return fresh, fresh
        for _ in range(moved):_swipe(agent, rect, 'down')
        if moved:
            back = agent.device.observe()
            agent.history.append({'step': step, 'operation': 'SWIPE', 'label': why, 'note': 'scrolled back after looking',
                                  'gesture': {'area': list(rect), 'direction': 'down', 'swipes': moved}, 'elapsed_ms': agent.elapsed_ms(),
                                  'screen': agent.public_screen(back)})
            screen = back
    return None, screen


def seen_in_run(agent, label: str) -> bool:
    """Whether any screen this run recorded showed `label`."""
    for entry in agent.history:
        screen = entry.get('screen')
        if isinstance(screen, dict) and shows(str(screen.get('text') or ''), [str(e.get('label') or '') for e in screen.get('elements') or []], label):
            return True
    return False


def reached_case_start(agent) -> bool:
    """The run got where the case's own steps begin: its saved path (setup) replayed to the end, or it had none."""
    protocol = getattr(agent, 'protocol', None)
    return protocol is None or protocol.replay.get('mode') == 'replayed'


def reached_step(agent, number: int | None) -> bool:
    """Evidence that the run got to step `number`: the checks of every earlier step passed, and there was at least one. QC cases number their
    checks like their steps (expected_1 is step 1). Without that numbering, every required during-run check must
    have passed. No checks at all is no evidence."""
    verdicts = getattr(agent, 'checkpoint_verdicts', None) or {}
    if not verdicts:return False
    numbered = {int(m.group(1)): value['verdict'] for key, value in verdicts.items() if (m := re.fullmatch(r'expected_(\d+)', key))}
    if numbered and number is not None:
        # At least one earlier step's check must have passed: a replayed setup alone does not show the run reached
        # the content the case is about (TC-5567-INF-08: step 1's 'Try again' sits on a story card this account's
        # screen did not have), so a control in a case's first step never fails the run by itself.
        earlier = [numbered[n] for n in range(1, number) if n in numbered]
        return bool(earlier) and all(verdict == 'satisfied' for verdict in earlier)
    during = [value['verdict'] for value in verdicts.values() if value.get('required') and value.get('scope') == 'during_run']
    return bool(during) and all(verdict == 'satisfied' for verdict in during)


def missing_controls(agent) -> list[str]:
    """The first control the case's steps name that no screen in the run showed, when the run demonstrably got to
    its step (the setup replayed and the checks of the earlier steps passed). A control after it may sit on a screen
    only the missing one opens, and a run that went another way proves nothing about the app."""
    if not reached_case_start(agent):return []
    for label, number in named_steps(agent.config.test_case):
        if seen_in_run(agent, label):continue
        return [label] if reached_step(agent, number) else []
    return []


def final_look(agent, screen: Screen | None) -> Screen | None:
    """Before a run ends Inconclusive: scroll the final screen once, checking the checkpoints on every new view.
    Returns the screen it ends on (or None when nothing could be scrolled)."""
    if screen is None or getattr(agent, '_final_look_done', False):return None
    agent._final_look_done = True
    step = max((entry.get('step') or 0 for entry in agent.history), default=0) + 1
    labels = [label for label in named_controls(agent.config.test_case) if not seen_in_run(agent, label)]
    found, _ = look(agent, screen, step, want=(lambda view: any(screen_shows(view, label) for label in labels)) if labels else None,
                 why='final look before ending')
    return found

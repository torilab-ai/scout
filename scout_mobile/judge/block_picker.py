"""Narrow a setup-block listing to the blocks one saved case needs, so the host reads a few blocks instead of all.

Jev judges, code decides. One request asks one Noul per block: does this case's setup need the route this block
walks? Code then keeps in full every block that
  - the case's execution already uses (USE_BLOCK), or
  - Jev did not rule out (noul >= KEEP_FROM; recall matters more than size here), or
  - runs before a kept block in its `after` chain,
and lists the rest by name and end screen only, so nothing is hidden: get_setup_block reads any of them. When Jev is
unavailable or answers badly, the whole listing is returned unchanged with a note; a failed call is never a "no".
"""
from __future__ import annotations

from typing import Any

from ..core.config import getenv
from .model import ModelError, post_json

KEEP_FROM = 0.3  # Below this a block reads as "not needed"; between 0.3 and 0.7 the question is unsettled, so keep it.
ENDPOINT = 'https://api.typesafe.ai/v1/systemone'
CASE_FIELDS = ('title', 'goal', 'preconditions', 'steps', 'expected')


def _question(block: dict[str, Any]) -> dict[str, Any]:
    return {'type': 'noul',
            'instructions': {'question': 'Does the setup of `case` (the screens it must reach before its own steps start) pass through the route this setup block walks?',
                             'block': {'name': block['name'], 'starts_from': block['starts_from'], 'ends_on': block['ends_on'],
                                       'description': block['description']}},
            'criteria': {'true': "The case starts on the block's end screen, or on a screen reached through it.",
                         'false': "The case starts somewhere this block's route never reaches, such as another flow of the app."}}


def request(case: dict[str, Any], blocks: list[dict[str, Any]]) -> dict[str, Any]:
    """The exact payload sent to Jev (kept for logs and reruns)."""
    return {'model': getenv('TYPESAFE_MODEL', 'jev-latest'),
            'state': {'case': {key: case.get(key) or '' for key in CASE_FIELDS}},
            'questions': {f'needs_{index}': _question(block) for index, block in enumerate(blocks)}}


def used_blocks(case: dict[str, Any]) -> set[str]:
    execution = case.get('execution') or {}
    return {action.get('block') for action in execution.get('actions') or [] if isinstance(action, dict) and action.get('operation') == 'USE_BLOCK'} - {None, ''}


def decide(blocks: list[dict[str, Any]], relevance: dict[str, float], used: set[str]) -> set[str]:
    """Names to show in full: used or not ruled out, plus every block before them in their `after` chains."""
    parent = {block['name']: block.get('after') or '' for block in blocks}
    keep = {name for name in parent if name in used or relevance.get(name, 1.0) >= KEEP_FROM}
    for name in list(keep):
        seen = set()
        while (name := parent.get(name, '')) and name not in seen:
            seen.add(name)
            keep.add(name)
    return keep


def pick(case: dict[str, Any], blocks: list[dict[str, Any]], post=post_json) -> dict[str, Any]:
    """{'blocks': full entries to read, 'other_blocks': [{name, ends_on}], 'picked': how}."""
    if len(blocks) <= 1:
        return {'blocks': blocks, 'picked': {'by': 'none', 'note': 'One block or none: nothing to narrow.'}}
    key = getenv('TYPESAFE_API_KEY')
    payload = request(case, blocks)
    try:
        if not key:raise ModelError('TYPESAFE_API_KEY is missing from local .env.')
        answers = post(ENDPOINT, key, payload).get('answers') or {}
        relevance = {}
        for index, block in enumerate(blocks):
            value = (answers.get(f'needs_{index}') or {}).get('noul')
            if type(value) not in (int, float) or not 0 <= value <= 1:raise ModelError('Jev returned no valid answer for every block.')
            relevance[block['name']] = round(float(value), 3)
    except ModelError as exc:
        return {'blocks': blocks, 'picked': {'by': 'none', 'note': f'Showing every block: {exc}'}}
    keep = decide(blocks, relevance, used_blocks(case))
    return {'blocks': [block for block in blocks if block['name'] in keep],
            'other_blocks': [{'name': block['name'], 'ends_on': block['ends_on']} for block in blocks if block['name'] not in keep],
            'picked': {'by': 'jev', 'model': payload['model'], 'case_id': case.get('id'), 'relevance': relevance,
                       'note': 'Blocks this case likely needs are in full; other_blocks are listed by name only. Read any of them with get_setup_block.'}}

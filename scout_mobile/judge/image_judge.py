"""Jev passes a described (classification) checkpoint from its screenshot when it is confident; nothing else.

One Noul per screenshot: does this app screen show the expected result? Code decides:
  - noul >= PASS_FROM: the checkpoint is satisfied, labelled judged_by=jev;
  - anything else (unsure, "not shown", a failed call, no key, switched off): no verdict, and the assistant reviews
    the screenshot as before.
Jev never fails a checkpoint. On 77 past checks reviewed by the assistant (2026-12-17), Jev's answers of 0.7 or more
matched the assistant every time (38 of them, jev-1.14.0 and jev-1.16.0), while its "not shown" and "cannot tell"
answers were often wrong (several screens, counting sentences, tone), so only the pass is trusted.
SCOUT_JEV_IMAGE_PASS=off turns it off. Images are a TypeSafe Danger Zone feature (not yet production-ready).
"""
from __future__ import annotations

import base64
from typing import Any

from ..core.config import getenv
from .model import ModelError, post_json
from ..contracts.reply_size import review_image

PASS_FROM = 0.8  # A margin above the 0.7 where no wrong pass was seen.
ENDPOINT = 'https://api.typesafe.ai/v1/systemone'
HEADERS = {'TypeSafe-Danger-Zone-Images': 'true'}


def enabled() -> bool:
    return (getenv('SCOUT_JEV_IMAGE_PASS', 'on') or 'on').strip().lower() not in {'off', '0', 'false', 'no'}


def request(image: bytes, expected: str, case_title: str) -> dict[str, Any]:
    data, image_format = review_image(image)
    ref = 'screen-image'
    return {'model': getenv('TYPESAFE_MODEL', 'jev-latest'),
            'state': {'test_case': case_title, 'screen': ref},
            'assets': {ref: {'type': 'image', 'format': 'jpg' if image_format == 'jpeg' else 'png', 'data_base64': base64.b64encode(data).decode()}},
            'questions': {'holds': {'type': 'noul', 'instructions': f'Does the app screen in `screen` show this expected result: "{expected}"?',
                                    'criteria': {'true': 'The screen visibly shows the expected result.',
                                                 'false': 'The screen shows something different, or shows the opposite of the expected result.'}}}}


def judge(image: bytes, expected: str, case_title: str, post=post_json) -> dict[str, Any]:
    """{'pass': bool, 'noul': float | None, 'model': str, 'note': str}. Never raises for a model failure."""
    if not enabled():return {'pass': False, 'noul': None, 'model': '', 'note': 'Jev image pass is off (SCOUT_JEV_IMAGE_PASS).'}
    key = getenv('TYPESAFE_API_KEY')
    if not key:return {'pass': False, 'noul': None, 'model': '', 'note': 'TYPESAFE_API_KEY is missing from local .env.'}
    try:
        body = request(image, expected, case_title)
        result = post(ENDPOINT, key, body, headers=HEADERS)
        value = ((result.get('answers') or {}).get('holds') or {}).get('noul')
        if type(value) not in (int, float) or not 0 <= value <= 1:raise ModelError('Jev returned no valid answer.')
    except (ModelError, OSError, ValueError) as exc:
        return {'pass': False, 'noul': None, 'model': '', 'note': f'Jev could not judge it: {exc}'[:300]}
    value = round(float(value), 3)
    return {'pass': value >= PASS_FROM, 'noul': value, 'model': result.get('model') or body['model'],
            'note': f'Jev: {value} that the screen shows it (passes from {PASS_FROM}).'}

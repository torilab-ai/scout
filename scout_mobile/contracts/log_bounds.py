"""Bound app log text to the dashboard's limits, keeping the tail.

The dashboard validates string length in UTF-16 code units (JavaScript ``String.length``),
while Python slices by code points. A log with emoji or other non-BMP characters sliced to
20000 code points can still be over 20000 units and is rejected on sync. This module
measures in UTF-16 units so a bounded log always fits.
"""
from __future__ import annotations

RUN_APP_LOGS_LIMIT = 20000          # dashboard runInput.app_logs
INVESTIGATION_APP_LOGS_LIMIT = 6000  # dashboard checkpointResult.investigation.app_logs


def utf16_length(text: str) -> int:
    return len(text) + sum(1 for char in text if ord(char) > 0xFFFF)


def _tail_within(text: str, budget: int) -> str:
    """The longest suffix of text whose UTF-16 length is at most budget."""
    used, start = 0, len(text)
    while start > 0:
        width = 2 if ord(text[start - 1]) > 0xFFFF else 1
        if used + width > budget:
            break
        used += width
        start -= 1
    return text[start:]


def bound_log_tail(text: object, limit: int = RUN_APP_LOGS_LIMIT) -> str:
    """Keep the end of a log within limit UTF-16 units, marking any cut with a leading line."""
    text = '' if text is None else str(text)
    if utf16_length(text) <= limit:
        return text
    # The marker counts characters dropped; its own width depends on that count, so settle it.
    kept = text
    for _ in range(3):
        marker = f'[truncated {len(text) - len(kept)} chars]\n'
        kept = _tail_within(text, max(0, limit - utf16_length(marker)))
    marker = f'[truncated {len(text) - len(kept)} chars]\n'
    return (marker + kept) if utf16_length(marker + kept) <= limit else _tail_within(marker + kept, limit)


def bound_investigation_logs(results: object) -> object:
    """Copy checkpoint results with each investigation's app_logs bounded; other values pass through."""
    if not isinstance(results, list):
        return results
    bounded = []
    for item in results:
        investigation = item.get('investigation') if isinstance(item, dict) else None
        if isinstance(investigation, dict) and 'app_logs' in investigation:
            item = {**item, 'investigation': {**investigation, 'app_logs': bound_log_tail(investigation['app_logs'], INVESTIGATION_APP_LOGS_LIMIT)}}
        bounded.append(item)
    return bounded

"""Input validation shared by Scout MCP entry points and dependency-light tests."""
from __future__ import annotations

import re

READ_ONLY_VERIFICATION = re.compile(r"^(?:verify|confirm|check|observe)\b", re.I)


def validate_prompt_steps(goal: str, steps: str, assertion_text: str) -> None:
    """Allow step-free runs only when they are explicit visible-state assertions."""
    if len(steps) > 8000:
        raise ValueError("steps must be at most 8000 characters.")
    if not steps and (not READ_ONLY_VERIFICATION.match(goal) or not assertion_text.strip()):
        raise ValueError("Empty steps are only valid for a read-only verification goal with assertion_text.")


def validate_prompt_account(email: object, password: object) -> tuple[str, str]:
    """An account the user gave in the prompt for one run. Messages never repeat the values."""
    if not isinstance(email, str) or not isinstance(password, str):
        raise ValueError("test_email and test_password must be text.")
    email = email.strip()
    if len(email) > 254 or len(password) > 200:
        raise ValueError("test_email or test_password exceeds the supported length.")
    if email and "@" not in email:
        raise ValueError("test_email must be a valid-looking email address.")
    if bool(email) != bool(password):
        raise ValueError("Give both test_email and test_password, or neither.")
    return email, password


def _repeats_a_repeating_group(pattern):
    """True for a group that contains a quantifier and is itself quantified, such as (a+)+ or ((x*))*. Those can
    backtrack for minutes on a long screen, and Python's re has no timeout."""
    stack, index = [], 0
    while index < len(pattern):
        char = pattern[index]
        if char == '\\':
            index += 2
            continue
        if char == '[':  # A character class: quantifier characters inside it are literals.
            index = pattern.find(']', index + 2)
            if index < 0:return False
        elif char == '(':
            stack.append(False)
        elif char in '+*{' and stack:
            stack[-1] = True
        elif char == ')' and stack:
            inner = stack.pop()
            if stack and inner:stack[-1] = True
            if inner and index + 1 < len(pattern) and pattern[index + 1] in '+*{':return True
        index += 1
    return False


def compile_pattern(pattern):
    """A text_matches pattern: a case-insensitive Python regular expression searched in the screen text."""
    if not isinstance(pattern, str) or not pattern.strip() or len(pattern) > 300:
        raise ValueError('A text_matches pattern must be 1–300 characters.')
    if _repeats_a_repeating_group(pattern):
        raise ValueError('A text_matches pattern cannot repeat a group that itself repeats, such as (a+)+.')
    try:
        return re.compile(pattern, re.I)
    except re.error as exc:
        raise ValueError(f'The text_matches pattern is not a valid regular expression: {exc}.') from None


def text_matches(pattern, text):
    return bool(compile_pattern(pattern).search(text))


def control_shown(elements, label: str) -> bool:
    """Whether a control has this label, alone or followed by a badge ("Emotions, NEW")."""
    name = label.casefold()
    return any(item == name or item.startswith(name + ',') for item in (str(element.get('label', '')).casefold() for element in elements))

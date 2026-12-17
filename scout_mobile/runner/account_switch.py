"""Put the right account on the phone before an actor's cases run, using the app's own screens.

Scout first reads who is signed in, then tries the app's Switch list, and signs out and in only when it must.
Every tap goes through a driver session, so the usual guards, evidence and device lease apply. Credentials come
only from the local provider. The labels are Twomi's Android ones, seen in real runs on 1.21.0-UAT.
"""
from __future__ import annotations

import hashlib
import re
import time
from typing import Any

from ..services import uat_accounts
from ..contracts.app_alias import canonical
from ..core.config import fixed_uat_passwords, named_account
from ..devices.device import DeviceError
from ..driver import DENY_LABEL, PERMISSION_CONTROLLERS, DriverError, DriverSession
from ..contracts.safety import SWIPE_INSTRUCTION

SUPPORTED = {'com.torilab.twomi.uat'}
CHUNK = 10  # The database lookup takes at most this many usernames at once (actors.MAX_ACCOUNTS).
SIGNED_OUT_TEXT = 'Log in and start enjoying'
NEW_LOGIN_TEXT = 'We Detected a New Login'  # signed in on another phone, or after a reinstall
AGREEMENT_TEXT = 'User Agreement and Consent'  # a fresh install's first screen
# After one of these, a case may have left another account, or none, selected.
CHANGES_ACCOUNT = re.compile(r'\b(?:log ?out|log ?in|sign ?out|sign ?in|switch|manage accounts|delete account|create avatar|to life)\b', re.I)


class SwitchFailed(ValueError):
    """The account could not be put in place. The message is safe to show and names no credential."""


def supported(platform: str, package: str) -> bool:
    return platform == 'Android' and canonical(package) in SUPPORTED  # alias IDs (apps.json) are the same app


def may_change_account(steps: list[dict[str, Any]]) -> bool:
    return any(CHANGES_ACCOUNT.search(str(step.get('label') or '')) for step in steps)


def words(data: dict[str, Any]) -> list[str]:
    """The screen's separate texts, so a username is compared whole and 'qa' never matches 'qa_2'."""
    return [item.strip() for item in re.split(r' · |\n', data['text']) if item.strip()]


class Switcher:
    def __init__(self, session: DriverSession, can_sign_in: bool):
        self.session, self.can_sign_in = session, can_sign_in

    @staticmethod
    def ref(data: dict[str, Any], label: str) -> str | None:
        found = [item['ref'] for item in data['elements'] if item.get('label') == label and 'TAP' in item['actions']]
        return found[0] if len(found) == 1 else None

    def until(self, ready, seconds: float, problem: str) -> dict[str, Any]:
        deadline = time.monotonic() + seconds
        while True:
            data = self.session.snapshot()
            if ready(data):
                return data
            if time.monotonic() >= deadline:
                raise SwitchFailed(problem)
            time.sleep(.4)

    def tap(self, data: dict[str, Any], label: str) -> None:
        ref = self.ref(data, label)
        if ref is None:
            raise SwitchFailed(f'The "{label}" control was not found where Scout expected it.')
        self.session.tap(ref)

    def signed_out(self, data: dict[str, Any]) -> bool:
        return SIGNED_OUT_TEXT in data['text'] and self.ref(data, 'Login') is not None

    def on_account(self, data: dict[str, Any]) -> bool:
        return self.signed_out(data) or (self.ref(data, 'More options') is not None and self.switch_ref(data) is not None)

    def switch_ref(self, data: dict[str, Any]) -> str | None:
        """What opens the account list on one's own Account page: a "Switch" button (up to 1.21), or from 1.22 the
        username at the top (shown first, with Edit on the page)."""
        if (ref := self.ref(data, 'Switch')) is not None:
            return ref
        texts = words(data)
        if texts and self.ref(data, 'Edit') is not None and (ref := self.ref(data, texts[0])) is not None:
            return ref
        return None

    @staticmethod
    def permission_deny(data: dict[str, Any]) -> str | None:
        """The deny button of an Android permission dialog left open by the last case, if one is in front."""
        if data.get('foreground') not in PERMISSION_CONTROLLERS:
            return None
        found = [item['ref'] for item in data['elements'] if DENY_LABEL.fullmatch(str(item.get('label') or '').strip()) and 'TAP' in item['actions']]
        return found[0] if len(found) == 1 else None

    def elsewhere(self, data: dict[str, Any]) -> bool:
        """Another app is in front: a photo picker, a system update prompt or a browser a case left open."""
        package = getattr(self.session, 'package', '')
        foreground = data.get('foreground') or ''
        return bool(package and foreground and foreground != package and foreground not in PERMISSION_CONTROLLERS)

    def open_account(self) -> dict[str, Any]:
        """Reach the Account tab, closing at most a few sheets, promotions, permission dialogs or other apps on the way."""
        backs = 0
        for _ in range(8):
            data = self.until(lambda item: self.on_account(item) or self.permission_deny(item) is not None or self.elsewhere(item)
                              or NEW_LOGIN_TEXT in item['text'] or AGREEMENT_TEXT in item['text']
                              or any(self.ref(item, label) for label in ('Account', 'Close', 'Close sheet')),
                              15, 'The app did not show its Account tab.')
            if self.on_account(data):
                return data
            # Signed in on another phone (or after a reinstall): the app asks to log in again. OK leaves it signed out.
            if NEW_LOGIN_TEXT in data['text'] and self.ref(data, 'OK'):
                self.tap(data, 'OK')
                continue
            # A fresh install opens on the app's own user agreement. Accept it only while consent is allowed.
            if AGREEMENT_TEXT in data['text'] and self.ref(data, 'I Agree'):
                if not self.session.agent.config.allow_consent:
                    raise SwitchFailed('The app shows its user agreement and consent is not allowed for this run.')
                self.tap(data, 'I Agree')
                self.tap(self.until(lambda item: self.ref(item, 'Start') and any(e.get('label') == 'Start' and 'TAP' in e['actions'] for e in item['elements']),
                                    8, 'Start did not become available after I Agree.'), 'Start')
                continue
            # A case can leave a system permission dialog (microphone, photos) over the app. Denying grants nothing.
            if (deny := self.permission_deny(data)) is not None:
                self.session.tap(deny)
                continue
            # Back closes a picker or prompt without choosing anything in it; relaunch the app if Back does not get there.
            if self.elsewhere(data):
                backs += 1
                if backs <= 3:
                    self.session.back()
                else:
                    self.session.device.launch(self.session.package)
                    self.session.device.wait_for_content(20)
                continue
            # The feed's "swipe up" tip covers the tabs until it is followed.
            if SWIPE_INSTRUCTION.search(data['text']) and not any(self.ref(data, label) for label in ('Close', 'Close sheet')):
                self.session.swipe('up')
                continue
            try:
                self.session.tap(next(ref for label in ('Close sheet', 'Close', 'Account') if (ref := self.ref(data, label))))
            except DriverError as exc:
                # The tip or a promotion can appear between reading and tapping. Nothing was tapped, so look again.
                if exc.delivery != 'not_delivered':
                    raise
        return self.until(self.on_account, 10, 'The Account screen did not open.')

    def shows(self, username: str, seconds: float = 6) -> bool:
        """Whether the Account screen shows this username, allowing for the profile to load."""
        try:
            self.until(lambda data: self.on_account(data) and username in [word.casefold() for word in words(data)], seconds, '')
            return True
        except SwitchFailed:
            return False

    def pick_from_list(self, username: str) -> bool:
        """Choose the account in the app's Switch list, when it is under the login already signed in."""
        data = self.session.snapshot()
        ref = self.switch_ref(data)
        if ref is None:
            raise SwitchFailed('Nothing on the Account page opens the account list.')
        self.session.tap(ref)
        try:
            data = self.until(lambda item: 'Manage accounts' in words(item) and any(word.endswith('Followers') for word in words(item)), 8, '')
        except SwitchFailed:
            data = self.session.snapshot()
        seen = None
        for _ in range(8):
            texts = words(data)
            match = [index for index, word in enumerate(texts) if word.casefold() == username]
            # Each row reads name, username, followers; the tappable control carries the name.
            if len(match) == 1 and match[0] and (ref := self.ref(data, texts[match[0] - 1])):
                self.session.tap(ref)
                self.open_account()
                return self.shows(username, 12)
            row = next((item['label'] for item in data['elements'] if item.get('label') in texts and item['label'] not in {'Close sheet', 'Create avatar', 'Manage accounts'}), None)
            if match or data['fingerprint'] == seen or row is None:
                break
            seen = data['fingerprint']
            # Scroll inside the list: the buttons under it are fixed, so a swipe across the screen does not move it.
            self.session.swipe('up', text=row)
            data = self.session.snapshot()
        data = self.session.snapshot()
        if self.ref(data, 'Close sheet'):
            self.tap(data, 'Close sheet')
        return False

    def sign_out(self) -> None:
        self.tap(self.open_account(), 'More options')
        self.tap(self.until(lambda data: self.ref(data, 'User Settings'), 8, 'User Settings did not appear in the menu.'), 'User Settings')
        data = self.until(lambda item: 'USER INFORMATION' in item['text'], 10, 'The User Settings screen did not open.')
        for _ in range(6):
            if self.ref(data, 'Log out'):
                break
            self.session.swipe('up')
            data = self.session.snapshot()
        self.tap(data, 'Log out')
        self.tap(self.until(lambda item: 'Are you sure you want to log out?' in item['text'], 8, 'The log out question did not appear.'), 'OK')
        self.until(lambda item: item['elements'] and 'Are you sure you want to log out?' not in item['text'], 15, 'The app did not finish logging out.')
        if not self.signed_out(self.open_account()):
            raise SwitchFailed('The app still shows a signed-in account after logging out.')

    def sign_in(self) -> None:
        self.tap(self.open_account(), 'Login')
        data = self.until(lambda item: self.ref(item, 'Next') and self.field(item), 15, 'The login screen did not open.')
        self.session.type(self.field(data), credential='email')
        self.tap(self.session.snapshot(), 'Next')
        # "Forgot your password?" tells a login from a sign-up, which Scout must never complete.
        data = self.until(lambda item: 'Forgot your password?' in item['text'] and self.field(item), 20,
                          'The app did not ask for a password. The saved email may be unknown, or the app may want a code.')
        self.session.type(self.field(data), credential='password')
        self.tap(self.session.snapshot(), 'Login')
        # One attempt only, so a wrong password cannot lock the account.
        self.until(lambda item: item['elements'] and 'Forgot your password?' not in item['text'], 25, 'The app did not accept the saved login.')

    @staticmethod
    def field(data: dict[str, Any]) -> str | None:
        fields = [item['ref'] for item in data['elements'] if item['role'] == 'textbox']
        return fields[0] if len(fields) == 1 else None

    def ensure(self, username: str | None) -> str:
        """Put `username` in place, or sign out when it is None. Returns how."""
        data = self.open_account()
        if username is None:
            if self.signed_out(data):
                return 'already signed out'
            if not self.can_sign_in:
                # Signing out would strand the tester's own session; say so instead of doing it silently.
                raise SwitchFailed('No login is saved, so Scout will not sign out an account it cannot sign back in.')
            self.sign_out()
            return 'signed out'
        username = username.casefold()
        if not self.signed_out(data):
            if self.shows(username):
                return 'already signed in'
            if self.pick_from_list(username):
                return 'picked in the Switch list'
            if not self.can_sign_in:
                raise SwitchFailed(f'{username} is not under the login now on the phone, and no login is saved for it.')
            self.sign_out()
        elif not self.can_sign_in:
            raise SwitchFailed(f'The phone is signed out, and no login is saved for {username}.')
        self.sign_in()
        self.open_account()
        if self.shows(username, 12) or self.pick_from_list(username):
            return 'signed in'
        raise SwitchFailed(f'Signed in, but {username} is not under the saved login.')


def password_for(salt: str, stored_hash: str) -> str:
    """The shared password that signs this account in, found by reproducing its stored salted MD5 hash
    (md5(password || salt)). Empty when none of the configured passwords match."""
    for password in fixed_uat_passwords():
        if stored_hash and hashlib.md5((password + salt).encode()).hexdigest() == stored_hash:
            return password
    return ''


def loginnable(usernames: list[str]) -> set[str]:
    """Of these usernames, the ones whose stored hash matches a shared password Scout holds, so it can sign them
    in. Empty when no shared password is set. The matching is done locally; no password reaches the database."""
    if not fixed_uat_passwords() or not usernames:
        return set()
    usable: set[str] = set()
    try:
        for start in range(0, len(usernames), CHUNK):
            rows = uat_accounts.logins(usernames[start:start + CHUNK])
            usable |= {name for name, (salt, stored) in rows.items() if password_for(salt, stored)}
    except uat_accounts.LookupUnavailable:
        return set()
    return usable


def credentials(actor: str, username: str | None = None) -> tuple[str, str] | None:
    """Email and password to sign an account in. Prefer a shared UAT password matched to the account's stored
    hash, with the email read live from the database for `username`; fall back to a per-actor login in .env.
    None when neither is available."""
    if fixed_uat_passwords() and username:
        try:
            email = uat_accounts.emails([username]).get(username.casefold(), '')
            salt, stored = uat_accounts.logins([username]).get(username.casefold(), ('', ''))
        except uat_accounts.LookupUnavailable:
            email, salt, stored = '', '', ''
        password = password_for(salt, stored)
        if email and password:
            return email, password
    email, legacy = named_account(actor)
    return (email, legacy) if email and legacy else None


def any_login_possible(plan: list[dict[str, Any]]) -> bool:
    """Whether some account in the plan can be signed in, without touching the database. True once a shared
    password is set (a picked username then resolves at switch time), else any per-actor .env login."""
    return bool(fixed_uat_passwords()) or any(all(named_account(group['actor'])) for group in plan)


def ensure_account(platform: str, package: str, serial: str, adb: str, actor: str, username: str | None,
                   any_login: bool = False, account: tuple[str, str] | None = None) -> dict[str, Any]:
    """Run the switch in its own driver session. Never raises; the result says what happened. `account` is the
    resolved (email, password), passed in so the database email is read once per switch, not per case."""
    started = time.monotonic()
    result: dict[str, Any] = {'actor': actor, 'username': username, 'ok': False}
    session = None
    try:
        if not supported(platform, package):
            raise SwitchFailed('Scout can switch accounts only in the Twomi Android UAT app. Sign in by hand for other apps.')
        if account is None and username:
            account = credentials(actor, username)
        saved = account is not None if username else any_login
        email, password = account if account else ('', '')
        session = DriverSession(platform, package, serial, adb, title=f'Account for {actor}',
                                test_email=email if saved and email else '', test_password=password if saved and email else '')
        result['run_id'] = session.run_id
        session.start(launch=False)
        # A clean start, so a half-finished screen from the last case cannot get in the way.
        session.device.terminate(package)
        session.device.launch(package)
        session.device.wait_for_content(20)
        result.update(ok=True, how=Switcher(session, saved).ensure(username))
    except (SwitchFailed, DriverError) as exc:
        result['why'] = str(exc)[:300]
    except (DeviceError, OSError, ValueError) as exc:
        result['why'] = (session.agent.redact(str(exc)) if session else 'The phone could not be used.')[:300]
    finally:
        if session is not None:
            try:
                session.close('Account check finished.')
            except Exception:
                pass
    result['seconds'] = round(time.monotonic() - started, 1)
    return result

"""Safety policy patterns shared by the run engine and the deterministic execution runtime."""
from __future__ import annotations
import re

GUARD_TEXT='This application is not supported on rooted devices or emulators.'
RISKY=re.compile(r'\b(?:pay|purchase|buy|transfer|delete account|subscribe|withdraw)\b',re.I)
# Runs target test builds, so in-app purchase controls are allowed unless a run sets allow_purchase=False.
# Account deletion (allow_delete_account) and transfer or withdrawal (allow_transfer) are allowed too unless a run
# turns them off; use a disposable account when a run may delete it or move its balance.
PURCHASE=re.compile(r'\b(?:pay|purchase|buy|subscribe)\b',re.I)
DELETE_ACCOUNT=re.compile(r'\bdelete (?:my |your |this )?account\b',re.I)
SPEND_PRICE=re.compile(r'\bfor (\d+) (?:tickets?|credits?|coins?)\b',re.I)
TRAILING_PRICE=re.compile(r'(?:·|,|\s)\s*(\d+)(?:\s*(?:tickets?|credits?|coins?))?\s*$',re.I)
MONEY_OUT=re.compile(r'\b(?:transfer|withdraw)\b',re.I)
# The store's own payment sheet (App Store, Google Play) may be confirmed when allow_store_checkout is on (the default)
# and the sheet shows a test payment: Apple's sandbox marker or a Google Play license tester's test card. A sheet
# without one would charge a real payment method, so only a deny-style choice may be tapped there.
STORE_PACKAGE='com.android.vending'
TEST_PAYMENT=re.compile(r'\[\s*Environment:\s*Sandbox\s*\]|\bTest card\b',re.I)
STORE_SHEET_TEXT=re.compile(r'\b(?:App Store|Apple Account|Apple ID|In-App Purchase|Google Play)\b',re.I)
STORE_SHEET_EXIT=re.compile(r"^\s*(?:cancel|close|not now|don[’']t allow|do not allow|deny|×|x)\s*$",re.I)

def test_payment(text:str)->bool:
    """The store sheet pays with a test instrument: App Store sandbox or a Google Play test card."""
    return bool(TEST_PAYMENT.search(text))

def store_payment_sheet(text:str,ios_alert:bool=False,foreground:str='')->bool:
    """A store payment sheet: Google Play in front, a test-payment marker, or an iOS system alert about the store."""
    return foreground==STORE_PACKAGE or test_payment(text) or bool(ios_alert and STORE_SHEET_TEXT.search(text))

def store_refusal(label:str,text:str,allow_store_checkout:bool,require_test_payment:bool=True)->str:
    """Why a control on the store payment sheet is refused, or '' when it may be tapped. require_test_payment is
    False only when the run's guards are off (SCOUT_GUARDS=off): then a real payment method is not refused."""
    if STORE_SHEET_EXIT.fullmatch(label):return ''
    if not allow_store_checkout:return 'Store checkout is refused for this run (allow_store_checkout=false)'
    if require_test_payment and not test_payment(text):return 'This store sheet shows no test payment (sandbox or test card), so it would charge a real payment method'
    return ''

def money_refusal(label:str,allow_purchase:bool,allow_delete_account:bool=True,allow_transfer:bool=True)->str:
    """Why a control that moves money or deletes the account is refused, or '' when it may be touched."""
    if MONEY_OUT.search(label) and not allow_transfer:return 'Transfer and withdrawal controls are refused for this run (allow_transfer=false)'
    if DELETE_ACCOUNT.search(label) and not allow_delete_account:
        return 'Account deletion is refused for this run (allow_delete_account=false)'
    if PURCHASE.search(label) and not allow_purchase:return 'Purchase controls are refused for this run (allow_purchase=false)'
    return ''
def ticket_price(label:str,patterns:tuple)->int|None:
    """Tickets a control spends: 0 when none, None when it spends but shows no price."""
    if price:=SPEND_PRICE.search(label):return int(price[1])
    if not any(re.search(pattern,label,re.I) for pattern in patterns):return 0
    return int(price[1]) if (price:=TRAILING_PRICE.search(label)) else None

def spend_refusal(label:str,history:list,patterns:tuple,limit:int|None)->str:
    """Why a control that spends in-app tickets is refused, or ''. limit is how many tickets this case may spend."""
    if limit is None or (price:=ticket_price(label,patterns))==0:return ''
    taps=[str(entry.get('label') or '') for entry in history if entry.get('operation') in {'TAP','LONG_PRESS','TAP_BURST'} and not any(entry.get(key) for key in ('stale','note','error','skipped'))]
    # A control without a price may cost the whole amount, so nothing else may be spent before or after it.
    used=sum(limit if (cost:=ticket_price(value,patterns)) is None else cost for value in taps)
    left=limit-used
    return '' if left>0 and (price is None and not used or price is not None and price<=left) else f'It spends tickets, and this case is approved for {limit} (ticket limit)'
CONSENT_GATE=re.compile(r'\b(?:user agreement|terms of (?:use|service)|privacy policy|consent|personal data processing)\b',re.I)
# Joined as "and", "&" or "+": "Agree & continue" accepted Twomi's terms when only "and" was recognized.
CONSENT_ACTION=re.compile(r'^\s*(?:i\s+agree|agree(?:\s*(?:and|&|\+)\s*continue)?|accept(?:\s+all)?(?:\s*(?:and|&|\+)\s*continue)?|continue\s*(?:and|&|\+)\s*accept|allow|authorize|consent|grant|start|continue|confirm|submit|yes)\s*$',re.I)
# Driver mode is stricter: on a consent screen, any control whose label carries one of these words is consent.
CONSENT_WORD=re.compile(r'\b(?:agree|accept|consent|allow|authori[sz]e|grant|continue|confirm|submit|start|yes)\b',re.I)
EMAIL_VALUE=re.compile(r'\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b',re.I)
EMAIL_FIELD=re.compile(r'email|e-mail|username|user name|account',re.I)
PASSWORD_FIELD=re.compile(r'password|passcode|pass word|passwd',re.I)
PRIVATE_CODE_FIELD=re.compile(r'(?:^|[^a-z0-9])(?:pin|otp|one[- _]?time[- _]?code|verification[- _]?code|security[- _]?code)(?:$|[^a-z0-9])',re.I)
SWIPE_INSTRUCTION=re.compile(r'\bswipe\s+up\b',re.I)
DATE_OF_BIRTH_GATE=re.compile(r'\b(?:your\s+)?birthday\b|\bdate\s+of\s+birth\b|\bdate\s+of\s+birthday\b',re.I)
SELECTED_DATE_LABEL=re.compile(r'\b(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),\s+([A-Za-z]+\s+\d{1,2},\s+\d{4})\b')
DATE_VALUE=re.compile(r'\b(\d{4})/(\d{2})/(\d{2})\b')
CREDENTIAL_MANAGER='com.android.credentialmanager'
SAVE_PASSWORD_PROMPT=re.compile(r'\bSave password (?:for|to) [^?\n]{1,80}\?',re.I)

def known_credential_prompt(text:str)->bool:
    return 'Google Password Manager' in text or bool(SAVE_PASSWORD_PROMPT.search(text))

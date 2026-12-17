"""Opt-in v2 execution definitions; legacy cases retain their original contract."""
from __future__ import annotations
import hashlib
import json
import re
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, model_validator

ID = r'^[A-Za-z0-9_-]{1,40}$'
# A setup block's action keeps its own ID behind the USE_BLOCK action's ID ("setup.tap_create"), so traces stay
# readable. Only an execution expanded at run start may hold such IDs; saved definitions never do.
ACTION_ID = r'^[A-Za-z0-9_-]{1,40}(?:\.[A-Za-z0-9_-]{1,40})?$'
BLOCK_NAME = r'^[a-z][a-z0-9_]{0,39}$'
PARAM_NAME = r'^[a-z][a-z0-9_]{0,29}$'
PACKAGE = r'^[A-Za-z0-9_.]{3,240}$'

class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)

# Secure (password) fields are left out: typed paths never type credentials.
IOS_TEXT_FIELDS={'XCUIElementTypeTextField','XCUIElementTypeTextView','XCUIElementTypeSearchField'}

class Selector(Strict):
    resource_id: str = Field(default='', max_length=240)
    text: str = Field(default='', max_length=240)
    text_starts_with: str = Field(default='', max_length=240)
    class_name: str = Field(default='', max_length=240)
    # 0: the selector must match exactly one control. N: the Nth of several identical matches, top to bottom then left
    # to right (three "Mio" rows in an inbox); replay stops when fewer than N match.
    nth: int = Field(default=0, ge=0, le=20)
    @model_validator(mode='after')
    def grounded(self):
        # A text field's label is its current value, so a field may be selected by class alone; ambiguity still blocks.
        if not self.resource_id and not self.text and not self.text_starts_with and not (self.class_name.endswith(('EditText', 'AutoCompleteTextView')) or self.class_name in IOS_TEXT_FIELDS):
            raise ValueError('A selector requires an exact resource_id or text, a text prefix, or a text-field class (EditText, AutoCompleteTextView, XCUIElementTypeTextField, TextView or SearchField).')
        return self

class Entry(Strict):
    id: str = Field(pattern=ID)
    selector: Selector
    screen_text: str = Field(min_length=1, max_length=240)
    destination_package: str = Field(pattern=PACKAGE)
    destination_text: str = Field(min_length=1, max_length=240)
    timeout_ms: int = Field(default=10000, ge=100, le=30000)

class External(Strict):
    package: str = Field(pattern=PACKAGE)
    from_package: str = Field(pattern=PACKAGE)
    entry_text: str = Field(min_length=1, max_length=240)
    return_text: str = Field(min_length=1, max_length=240)
    max_duration_ms: int = Field(default=30000, ge=100, le=120000)
    max_actions: int = Field(default=2, ge=0, le=10)
    taps: list[Selector] = Field(default_factory=list, max_length=10)
    allow_back: bool = False
    # Billing destinations are observation/back only regardless of their button labels.
    checkout: bool = False
    require_return: bool = True

class Action(Strict):
    id: str = Field(pattern=ACTION_ID)
    operation: Literal['TAP','LONG_PRESS','BACK','SWIPE','DRAG','TAP_BURST','PURCHASE_ENTRY','OBSERVE','BACKGROUND','TYPE_TEXT','CLEAR_TEXT','SUBMIT','REQUIRE','RESTART_APP','USE_BLOCK']
    package: str = Field(pattern=PACKAGE)
    selector: Selector | None = None
    destination: Selector | None = None
    entry_id: str = Field(default='', max_length=40)
    direction: Literal['left','right','up','down'] = 'left'
    duration_ms: int = Field(default=300, ge=50, le=3000)
    hold_ms: int = Field(default=400, ge=0, le=2000)
    count: int = Field(default=2, ge=2, le=5)
    interval_ms: int = Field(default=100, ge=50, le=1000)
    wait_text: str = Field(default='', max_length=240)
    # Up to 30 s; OBSERVE and REQUIRE may wait up to 10 minutes, for work the app says takes minutes (avatar generation).
    timeout_ms: int = Field(default=5000, ge=100, le=600000)
    # SWIPE: [start, end] fractions of the target along the travel axis; start is on the side the finger begins.
    travel: list[float] = Field(default_factory=lambda:[0.85,0.15], min_length=2, max_length=2)
    # BACKGROUND: time the app spends in the background (Home) before it is brought back.
    background_ms: int = Field(default=3000, ge=500, le=120000)
    # TYPE_TEXT replaces the field's content with this ordinary text; credentials are refused.
    text: str = Field(default='', max_length=1000)  # Matches the device typing limit (INPUT_LIMIT), so limit tests can type past a field's cap.
    # TAP only: skip the action when the control does not appear within timeout_ms.
    optional: bool = False
    # Optional TAP only: skipped at once unless this text is on screen (e.g. the leftover draft's "Step 2 of 3"),
    # so steps for a screen that only sometimes shows cost nothing when it does not.
    only_if_text: str = Field(default='', max_length=240)
    # Wait this long for the selected control, for example while a toast covers it.
    appear_ms: int = Field(default=0, ge=0, le=30000)
    # REQUIRE: end the run as Blocked unless this is visible within timeout_ms, naming what is missing.
    require_text: str = Field(default='', max_length=240)
    require_absent: str = Field(default='', max_length=240)
    require_account: bool = False
    reason: str = Field(default='', max_length=200)
    # USE_BLOCK: the setup block saved for this action's package (and the case's platform), expanded at run start.
    block: str = Field(default='', max_length=40)
    params: dict[str, str] = Field(default_factory=dict, max_length=20)
    @model_validator(mode='after')
    def shape(self):
        if self.operation == 'USE_BLOCK':
            if not re.fullmatch(BLOCK_NAME,self.block):
                raise ValueError('USE_BLOCK needs a block name: lowercase letters, digits and underscores, starting with a letter.')
            if any(not re.fullmatch(PARAM_NAME,k) or len(v)>200 for k,v in self.params.items()):
                raise ValueError('Block params map lowercase names to text of at most 200 characters.')
            if self.selector or self.destination or self.optional or self.appear_ms or self.wait_text or self.entry_id:
                raise ValueError('USE_BLOCK takes only id, package, block and params; the block holds its own selectors and waits.')
        elif self.block or self.params:
            raise ValueError('Only USE_BLOCK takes block or params.')
        if self.operation in {'TAP','LONG_PRESS','SWIPE','DRAG','TAP_BURST','TYPE_TEXT','CLEAR_TEXT'} and self.selector is None:
            raise ValueError('This operation requires a grounded selector.')
        if self.operation == 'LONG_PRESS' and self.hold_ms < 300:
            raise ValueError('LONG_PRESS needs hold_ms of at least 300.')
        if self.operation == 'TYPE_TEXT' and not self.text.strip():
            raise ValueError('TYPE_TEXT requires text.')
        if self.operation != 'TYPE_TEXT' and self.text:
            raise ValueError('Only TYPE_TEXT takes text.')
        if self.optional and self.operation != 'TAP':
            raise ValueError('Only TAP can be optional.')
        if self.only_if_text and not self.optional:
            raise ValueError('only_if_text needs optional: true.')
        if self.operation == 'REQUIRE' and (sum((bool(self.require_text.strip()), bool(self.require_absent.strip()), self.require_account)) != 1 or not self.reason.strip()):
            raise ValueError('REQUIRE needs a reason and exactly one of require_text, require_absent or require_account.')
        if self.operation != 'REQUIRE' and (self.require_text or self.require_absent or self.require_account or self.reason):
            raise ValueError('Only REQUIRE takes require_text, require_absent, require_account or reason.')
        if self.appear_ms and self.selector is None:
            raise ValueError('appear_ms needs a selector.')
        if self.timeout_ms > 30000 and self.operation not in {'OBSERVE','REQUIRE'}:
            raise ValueError('Only OBSERVE and REQUIRE may wait longer than 30000 ms.')
        if not (0.05<=self.travel[1]<self.travel[0]<=0.95):
            raise ValueError('Swipe travel must be [start, end] with 0.05 <= end < start <= 0.95.')
        if self.operation == 'DRAG' and self.destination is None:
            raise ValueError('Drag requires a grounded destination selector.')
        if self.operation == 'PURCHASE_ENTRY' and not re.fullmatch(ID,self.entry_id):
            raise ValueError('Purchase entry requires a declared entry_id.')
        return self

class Temporal(Strict):
    id: str = Field(pattern=ID)
    after_action: str = Field(pattern=ACTION_ID)
    mode: Literal['within','never_during','stable_for','ordered','until']
    text: str = Field(min_length=1, max_length=240)
    context_text: str = Field(min_length=1, max_length=240)
    until_text: str = Field(default='', max_length=240)
    ordered_texts: list[str] = Field(default_factory=list, max_length=10)
    window_ms: int = Field(ge=100, le=600000)
    poll_ms: int = Field(default=250, ge=50, le=5000)
    max_gap_ms: int = Field(default=2000, ge=100, le=10000)
    evidence: Literal['sampled_ui','continuous_events'] = 'sampled_ui'
    required: bool = True
    @model_validator(mode='after')
    def shape(self):
        if self.mode == 'ordered' and (len(self.ordered_texts)<2 or any(not t.strip() or len(t)>240 for t in self.ordered_texts)):
            raise ValueError('Ordered assertions require 2–10 nonempty text predicates.')
        if self.mode == 'until' and not self.until_text:
            raise ValueError('Until assertions require until_text.')
        return self

class Hook(Strict):
    id: str = Field(pattern=ID)
    operation: Literal['terminate','permission','wifi','clear_data']
    permission: str = Field(default='', pattern=r'^(?:android\.permission\.[A-Z_]+)?$', max_length=120)
    enabled: bool = False
    @model_validator(mode='after')
    def shape(self):
        if self.operation == 'permission' and not self.permission:
            raise ValueError('Permission hooks require a permission.')
        return self

class Lifecycle(Strict):
    before: list[Hook] = Field(default_factory=list, max_length=10)
    notification_policy: Literal['legacy_suppress','preserve'] = 'legacy_suppress'

class Media(Strict):
    id: str = Field(pattern=ID)
    artifact: str = Field(pattern=r'^[A-Za-z0-9_-]+\.(?:mp4|webm|mov|wav|mp3)$', max_length=100)
    width: int | None = Field(default=None, ge=1, le=16384)
    height: int | None = Field(default=None, ge=1, le=16384)
    duration_min_ms: int = Field(default=0, ge=0, le=3600000)
    duration_max_ms: int = Field(default=3600000, ge=1, le=3600000)
    required: bool = True
    kind: Literal['metadata','frame_change'] = 'metadata'
    frame_start_ms: int = Field(default=0,ge=0,le=3600000)
    frame_end_ms: int = Field(default=1000,ge=1,le=3600000)
    minimum_change: float = Field(default=0.02,ge=0,le=1)
    @model_validator(mode='after')
    def shape(self):
        if self.duration_min_ms > self.duration_max_ms:
            raise ValueError('Invalid media duration interval.')
        if self.frame_start_ms>=self.frame_end_ms:raise ValueError('Frame samples must be ordered.')
        return self

def action_features(actions):
    """Capabilities the actions themselves need."""
    ops={a.operation if isinstance(a,Action) else a['operation'] for a in actions}
    needed=set()
    if ops&{'SWIPE','DRAG'}:needed.add('target_gestures')
    if 'LONG_PRESS' in ops:needed.add('long_press')
    if 'TAP_BURST' in ops:needed.add('tap_burst')
    if 'BACKGROUND' in ops:needed.add('app_background')
    if ops&{'TYPE_TEXT','CLEAR_TEXT','SUBMIT'}:needed.add('text_entry')
    if 'RESTART_APP' in ops:needed.add('app_restart')
    if 'USE_BLOCK' in ops:needed.add('setup_blocks')
    return needed

class Execution(Strict):
    schema_version: Literal[2] = 2
    required_capabilities: list[str] = Field(default_factory=list, max_length=20)
    purchase_entries: list[Entry] = Field(default_factory=list, max_length=5)
    external_flows: list[External] = Field(default_factory=list, max_length=10)
    actions: list[Action] = Field(default_factory=list, max_length=100)
    temporal_assertions: list[Temporal] = Field(default_factory=list, max_length=12)
    lifecycle: Lifecycle = Field(default_factory=Lifecycle)
    media_assertions: list[Media] = Field(default_factory=list, max_length=12)
    finish: Literal['verify','model'] = 'verify'
    timeout_seconds: int = Field(default=600, ge=10, le=1800)
    @model_validator(mode='after')
    def consistent(self, info: ValidationInfo):
        expanded=bool((info.context or {}).get('expanded'))
        if expanded and any(a.operation=='USE_BLOCK' for a in self.actions):
            raise ValueError('An expanded execution cannot reference another setup block.')
        if not expanded and any('.' in a.id for a in self.actions):
            raise ValueError('Action IDs use letters, digits, _ and - only.')
        for items, attr in [(self.actions,'id'),(self.purchase_entries,'id'),(self.temporal_assertions,'id'),(self.media_assertions,'id'),(self.lifecycle.before,'id'),(self.external_flows,'package')]:
            if len({getattr(i,attr) for i in items}) != len(items):
                raise ValueError('Definition IDs and external packages must be unique within their collection.')
        actions={a.id for a in self.actions}; entries={e.id for e in self.purchase_entries}
        if any(t.after_action not in actions for t in self.temporal_assertions):
            raise ValueError('Temporal triggers must reference a declared action.')
        if any(a.entry_id not in entries for a in self.actions if a.operation=='PURCHASE_ENTRY'):
            raise ValueError('Unknown purchase entry.')
        used=[a.entry_id for a in self.actions if a.operation=='PURCHASE_ENTRY']
        if len(used)!=len(set(used)):
            raise ValueError('A purchase entry may be dispatched only once.')
        if used:
            if self.finish!='verify':raise ValueError('Purchase entry ends in verification, never unrestricted model navigation.')
            opened=False
            for action in self.actions:
                if opened and action.operation not in {'OBSERVE','BACK'}:raise ValueError('After purchase entry, only observation or a safe return is supported.')
                if action.operation=='PURCHASE_ENTRY':opened=True
            for action in self.actions:
                if action.operation=='TAP_BURST' and any(action.selector and action.selector.model_dump()==entry.selector.model_dump() for entry in self.purchase_entries):raise ValueError('Purchase entry cannot be dispatched by a tap burst.')
        needed=action_features(self.actions)
        if self.purchase_entries:needed.add('purchase_entry')
        if self.external_flows:needed.add('external_packages')
        if self.temporal_assertions:needed.add('temporal_ui')
        if self.lifecycle.before or self.lifecycle.notification_policy!='legacy_suppress':needed.add('lifecycle')
        if self.media_assertions:needed.add('media_metadata')
        if len(set(self.required_capabilities))!=len(self.required_capabilities) or not needed.issubset(self.required_capabilities):
            raise ValueError('required_capabilities must be unique and include every feature used by this definition: '+', '.join(sorted(needed)))
        return self

class Authorizations(Strict):
    purchase_entries: list[str] = Field(default_factory=list, max_length=5)
    clear_data: bool = False

FEATURES={'purchase_entry','external_packages','target_gestures','tap_burst','temporal_ui','lifecycle','media_metadata','network_contract_v2','request_assertions','app_background','text_entry','app_restart','long_press','setup_blocks'}
# iOS replays the core path through XCUITest: no ADB lifecycle hooks, app restart/background, bursts, drags,
# purchase entries or external flows yet.
IOS_FEATURES={'network_contract_v2','request_assertions','target_gestures','text_entry','long_press','setup_blocks'}
IOS_OPERATIONS={'TAP','LONG_PRESS','BACK','SWIPE','OBSERVE','TYPE_TEXT','CLEAR_TEXT','REQUIRE'}

def validate_execution(value, expanded=False):
    return None if value is None else Execution.model_validate(value,context={'expanded':expanded}).model_dump()

def fingerprint(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()).hexdigest()

def supported(platform='Android', backend='appium'):
    if platform!='Android':return set(IOS_FEATURES)
    # ADB dispatches targeted swipes with `input swipe` inside the element bounds; native bursts and
    # drag-with-hold need Appium (drags are rejected per action in check_support).
    return FEATURES if backend=='appium' else FEATURES-{'tap_burst'}

def check_support(case, platform='Android', backend='appium'):
    # Setup blocks expand here, in place, the first time a run or batch checks the case, so every later check and
    # the run itself use the block revisions pinned at that moment (see setup_blocks.resolve_case).
    from .setup_blocks import resolve_case
    resolve_case(case,platform)
    execution=validate_execution(case.get('execution'),expanded=bool(case.get('block_expansion')))
    sandbox=case.get('sandbox') or {}
    if sandbox.get('schema_version')==2 and 'network_contract_v2' not in supported(platform,backend):raise ValueError('Network contract v2 is unsupported by this adapter.')
    if execution:
        missing=set(execution['required_capabilities'])-supported(platform,backend)
        if missing:raise ValueError('Unsupported capabilities for '+platform+'/'+backend+': '+', '.join(sorted(missing)))
        if platform!='Android':
            unsupported=sorted({a['operation'] for a in execution['actions']}-IOS_OPERATIONS)
            if unsupported or execution['lifecycle']['before'] or execution['temporal_assertions'] or execution['media_assertions']:
                raise ValueError('Not supported in iOS saved paths yet: '+', '.join(unsupported or ['lifecycle hooks, temporal or media assertions']))
        if backend=='adb' and any(a['operation']=='DRAG' for a in execution['actions']):
            raise ValueError('DRAG with an explicit hold requires the Appium adapter; ADB supports SWIPE only.')
    return execution

def validate_authorizations(value, execution):
    grants=Authorizations.model_validate(value or {}).model_dump()
    declared={e['id'] for e in execution['purchase_entries']} if execution else set()
    if len(set(grants['purchase_entries']))!=len(grants['purchase_entries']) or not set(grants['purchase_entries']).issubset(declared):
        raise ValueError('Run authorization cannot widen the declared purchase entries.')
    if grants['clear_data'] and (not execution or not any(h['operation']=='clear_data' for h in execution['lifecycle']['before'])):
        raise ValueError('Data reset must be declared in the case.')
    return grants

def decode_export(value):
    if isinstance(value,dict) and value.get('format')=='scout-case-v2':
        if set(value)!={'format','case'} or not isinstance(value['case'],dict) or not (value['case'].get('execution') or (value['case'].get('sandbox') or {}).get('schema_version')==2):
            raise ValueError('Invalid v2 case export envelope.')
        value=value['case']
    if not isinstance(value,dict):raise ValueError('Case must be an object.')
    validate_execution(value.get('execution'))
    return value

def export_case(case):
    return {'format':'scout-case-v2','case':case} if case.get('execution') or (case.get('sandbox') or {}).get('schema_version')==2 else case

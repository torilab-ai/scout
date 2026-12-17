"""Deterministic actions and sampled assertions owned by the existing device runner."""
from __future__ import annotations
import json
import math
import re
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from ..devices.device import BOUNDS, TOUCH_MARGIN, DeviceError, Element, TargetCovered, clear_press_point, point_element, text_input_class, text_rects
from ..contracts.execution_contract import Selector
from ..judge.model import is_credential_field
from ..contracts.safety import PRIVATE_CODE_FIELD
from ..contracts.temporal import TemporalState

class ExecutionBlocked(DeviceError):pass
class ObservationIncomplete(DeviceError):pass
class PathNotReached(ObservationIncomplete):code='path_not_reached'
class EndMismatch(PathNotReached):
    """Every recorded action ran, but replay cannot show it produced the recorded result."""
class SelectorMissing(ExecutionBlocked):
    code='selector_missing';stop_reason='target_not_found'
class SelectorAmbiguous(SelectorMissing):stop_reason='target_ambiguous'
class PrerequisiteMissing(ExecutionBlocked):code='prerequisite_missing'
class AccountMismatch(ExecutionBlocked):code='account_mismatch'


def locate(screen, selector, tap=False, gesture=False):
    """Exact dynamic matching, including observed non-clickable gesture nodes.

    gesture=True (SWIPE, DRAG): text inside a clickable container resolves to that container, as it does for a tap
    and as driver-mode snapshots report it (a grid tile labeled by its "Draft: 2" badge), so a recorded swipe replays
    across the same area instead of the small text node. Text with no clickable container still matches itself.
    """
    selector=Selector.model_validate(selector).model_dump()
    try:root=ET.fromstring(screen.xml)
    except ET.ParseError:raise ExecutionBlocked('Invalid hierarchy; target cannot be grounded.') from None
    if root.tag!='hierarchy':return locate_observed(screen,selector,tap)
    matches=[]
    def element(a,label,rect,actionable):
        cls=a.get('class','')
        return Element('typed','textbox' if text_input_class(cls) else 'control',label,a.get('resource-id',''),cls,'',rect,('TAP',) if actionable else (),False,password=a.get('password')=='true')
    def onscreen(a):
        b=BOUNDS.fullmatch(a.get('bounds',''))
        if not b:return None
        rect=tuple(map(int,b.groups()))
        return rect if 0<=rect[0]<rect[2]<=screen.width and 0<=rect[1]<rect[3]<=screen.height else None
    def visit(node, visible=True, clickable_parent=None):
        a=node.attrib
        visible=visible and a.get('displayed','true')!='false' and a.get('enabled','true')!='false'
        label=a.get('text','').strip() or a.get('content-desc','').strip()
        cls=a.get('class',node.tag)
        actionable=a.get('clickable')=='true' or a.get('checkable')=='true'
        if visible and all(not selector[k] or selector[k]==v for k,v in [('resource_id',a.get('resource-id','')),('text',label),('class_name',cls)]) and label.startswith(selector['text_starts_with']):
            rect=onscreen(a)
            if rect:
                labels_container=(selector['text'] or selector['text_starts_with']) and not selector['resource_id'] and clickable_parent is not None
                if actionable or not (tap or (gesture and labels_container)):
                    matches.append(element(a,label,rect,actionable))
                elif labels_container:
                    # Observations label a clickable container with its child's text (e.g. a Button wrapping
                    # Text). Resolve that exact text to the container it labels; ambiguity is still rejected.
                    parent=clickable_parent.attrib;parent_rect=onscreen(parent)
                    if parent_rect:matches.append(element(parent,label,parent_rect,True))
        for child in node:visit(child,visible,node if actionable and visible else clickable_parent)
    visit(root)
    return pick({(m.bounds,m.resource_id):m for m in matches},selector)


def pick(unique,selector):
    """The one match, or with `nth` the Nth in reading order (top, then left); never a guess."""
    nth=int(selector.get('nth') or 0)
    if not unique:raise SelectorMissing('Selector is missing or disabled; no action dispatched.')
    if nth:
        ordered=sorted(unique.values(),key=lambda m:(m.bounds[1],m.bounds[0]))
        if len(ordered)<nth:raise SelectorMissing(f'Selector asks for match {nth} but only {len(ordered)} are on screen; no action dispatched.')
        return ordered[nth-1]
    if len(unique)>1:raise SelectorAmbiguous(f'Selector matches {len(unique)} controls; no action dispatched.')
    return next(iter(unique.values()))


def locate_observed(screen,selector,tap=False):
    """iOS: match the parsed controls (identifier as resource ID, label as text); exactly one, or nothing is sent."""
    return pick({(e.bounds,e.resource_id):e for e in screen.elements if selector_matches(e,selector) and (not tap or 'TAP' in e.operations)},selector)


def locate_press(screen,selector,platform='Android'):
    """LONG_PRESS target: a control by resource ID or label, or else a unique piece of plain text, pressed at a point
    clear of every tappable control and its touch margin (a press near a small link would act on the link)."""
    selector=Selector.model_validate(selector).model_dump()
    try:return locate(screen,selector,tap=True)
    except SelectorMissing:
        if selector['resource_id'] or selector['class_name']:raise
    text=selector['text'] or selector['text_starts_with']
    rects=text_rects(screen,text,prefix=not selector['text'])
    if len(rects)!=1:raise SelectorMissing('Long-press text is missing or ambiguous; no action dispatched.')
    try:x,y=clear_press_point(screen,rects[0],TOUCH_MARGIN.get(platform,24))
    except TargetCovered:raise SelectorMissing('Every point of the long-press text is within reach of another control; no action dispatched.') from None
    return point_element(text,x,y)


def selector_matches(element,selector):
    return bool(element and all(not selector.get(k) or selector[k]==v for k,v in [('resource_id',element.resource_id),('text',element.label),('class_name',element.class_name)]) and element.label.startswith(selector.get('text_starts_with') or ''))

class Boundary:
    def __init__(self,agent):
        self.agent=agent;self.target=agent.config.package;self.current=self.target
        # SCOUT_GUARDS=off: follow the foreground without checking it, and authorize every action.
        self.enforce=getattr(agent,'guards_on',True)
        self.flows={f['package']:f for f in agent.execution['external_flows']}
        self.active=None;self.entered=0;self.count=0;self.return_verified=True
        checkout={e['destination_package'] for e in agent.execution['purchase_entries']}
        self.checkout=checkout|{'com.android.vending'}
    def check(self,package,screen):
        if not self.enforce:
            self.current=package or self.current;self.active=None;self.return_verified=True
            return
        now=time.monotonic()
        if not package:raise ExecutionBlocked('Unknown foreground package; no action allowed.')
        if self.active and (now-self.entered)*1000>self.active['max_duration_ms']:
            raise ExecutionBlocked('Approved external flow exceeded its return deadline.')
        if package==self.target:
            if self.active and self.active['return_text'].casefold() not in screen.text.casefold():
                raise ExecutionBlocked('Returned to the target package without the expected return screen.')
            self.active=None;self.current=package;self.return_verified=True
            return
        if package!=self.current:
            flow=self.flows.get(package)
            if not flow or flow['from_package']!=self.current or flow['entry_text'].casefold() not in screen.text.casefold():
                raise ExecutionBlocked('Unexpected or unverified external destination: '+package)
            self.active=flow;self.entered=now;self.count=0;self.current=package;self.return_verified=False
        elif not self.active:
            raise ExecutionBlocked('External package has no approved entry transition.')
    def authorize(self,operation,element=None):
        if self.current==self.target or not self.enforce:return
        flow=self.active
        if operation in {'OBSERVE','WAIT','DONE'}:return
        if self.count>=flow['max_actions']:raise ExecutionBlocked('External action budget exhausted.')
        if operation=='BACK' and flow['allow_back']:
            self.count+=1;return
        if self.current in self.checkout or flow['checkout']:
            raise ExecutionBlocked('Checkout is observation-only; payment confirmation is outside purchase-entry scope.')
        if operation!='TAP' or not any(selector_matches(element,s) for s in flow['taps']):
            raise ExecutionBlocked('This external control/action is not explicitly approved.')
        self.count+=1


def check_text_entry(agent,element,text):
    """Typed text is ordinary case data: never a credential, a private code or a credential field (unless guards are off)."""
    if not getattr(agent,'guards_on',True):return
    if is_credential_field(element) or PRIVATE_CODE_FIELD.search(f'{element.label} {element.resource_id}'):
        raise ExecutionBlocked('Typed actions cannot enter credentials or private codes.')
    if any(secret and secret in text for secret in agent.secrets):
        raise ExecutionBlocked('Typed text must not contain locally configured credentials.')


def check_action(agent,operation,element,screen,purchase=False):
    from ..contracts.safety import money_refusal, spend_refusal
    label=element.label if element else ''
    guarded=getattr(agent,'guards_on',True)
    if element and ((guarded and element.password) or (element.role=='textbox' and operation not in {'TYPE_TEXT','CLEAR_TEXT','SUBMIT'})):
        raise ExecutionBlocked('Typed actions cannot enter credentials or arbitrary text.')
    if agent.consent_confirmation_required(label,screen.text) and not agent.config.allow_consent:
        raise ExecutionBlocked('Explicit consent authorization is required.')
    reason=money_refusal(label,agent.config.allow_purchase or purchase,agent.config.allow_delete_account,agent.config.allow_transfer) if element else ''
    if reason:
        raise ExecutionBlocked(f'Consequential control remains blocked ({reason}): '+agent.redact(label))
    reason=spend_refusal(label,agent.history,agent.config.spend_labels,agent.config.spend_limit) if guarded and operation in {'TAP','TAP_BURST'} else ''
    if reason:
        blocked=ExecutionBlocked(f'Consequential control remains blocked ({reason}): '+agent.redact(label));blocked.code='spend_not_approved'
        raise blocked
    if operation=='TAP_BURST' and (agent.consent_confirmation_required(label,screen.text) or (guarded and agent.boundary.current!=agent.config.package)):
        raise ExecutionBlocked('Burst is not allowed for consent or external controls.')
    agent.boundary.authorize(operation,element)

# Operations that send input to the device; the others only read it.
DISPATCHING={'TAP','LONG_PRESS','BACK','SWIPE','DRAG','TAP_BURST','PURCHASE_ENTRY','BACKGROUND','TYPE_TEXT','CLEAR_TEXT','SUBMIT','RESTART_APP'}
# Android step pacing (fixed-step cases). After an action, Scout reads the screen until two consecutive reads match
# (SETTLE_POLL_SECONDS apart, bounded by the device's settle budget) and hands that settled read to the next action
# instead of reading again, if it is at most REUSE_MAX_AGE_SECONDS old. A screen that has not changed yet is watched
# for the whole budget, because the app may not have reacted. If the next action's target is missing from a reused
# read, Scout reads again for up to SELECTOR_GRACE_SECONDS before failing, the slack the slower pacing used to give.
SETTLE_POLL_SECONDS=.15
REUSE_MAX_AGE_SECONDS=.5
SELECTOR_GRACE_SECONDS=1.0
# An optional step stops waiting for its control once the screen has stayed the same this long: a dialog that is
# coming shows while the screen still changes, and a settled screen without it will not grow it (was: the full timeout).
OPTIONAL_QUIET_SECONDS=2.0
EVIDENCE_LEVELS={'standard','minimal'}

def ms_since(started:float)->int:return round((time.perf_counter()-started)*1000)

# Stop reasons the decision agent may recover from. Guards, missing prerequisites and device faults never hand off.
HEALABLE={'target_not_found','target_ambiguous','end_mismatch','action_uncertain'}


def stop_reason(exc,dispatching=False):
    """Why replay stopped, named as e2e names its replay stop reasons."""
    if isinstance(exc,SelectorMissing):return exc.stop_reason
    if isinstance(exc,(PrerequisiteMissing,AccountMismatch)):return 'prerequisite_missing'
    if isinstance(exc,EndMismatch):return 'end_mismatch'
    if isinstance(exc,PathNotReached):return 'end_mismatch'
    if isinstance(exc,ExecutionBlocked):
        return 'wrong_context' if 'does not match fresh foreground' in str(exc) else 'guarded'
    if isinstance(exc,ObservationIncomplete) and ('Stopped' in str(exc) or 'time budget' in str(exc)):return 'stopped'
    if dispatching and isinstance(exc,DeviceError):return 'action_uncertain'
    if isinstance(exc,ObservationIncomplete):return 'action_uncertain'
    return 'device_error'


class Protocol:
    def __init__(self,agent):
        if (agent.output/'execution-evidence.json').exists():raise ExecutionBlocked('This output directory already contains execution evidence. Use a new run directory; consumed actions cannot be retried.')
        self.a=agent;self.spec=agent.execution;self.samples=[];self.results=[]
        self.events=[];self.consumed=set();self.truncated=False;self.last_wait_screen=None;self.last_wait_package=None
        # (screen, foreground, read_at): the settled read after the last action, for the next action to ground on.
        self.ready=None
        # How the saved path replayed: every action, or how far it got and why it stopped (see stop_reason).
        self.replay={'mode':'not_started','replayed':0,'total':len(self.spec['actions'])}
        self.dispatching=False
        self.reads=0;self.read_ms=0
    @property
    def paced(self)->bool:
        """Android only: reuse settled reads and capture evidence beside them. iOS keeps its measured synchronous pacing."""
        return self.a.platform=='Android'
    def event(self,name,**details):
        self.events.append({'event':name,'elapsed_ms':self.a.elapsed_ms(),**details})
        self.save()
    def save(self):
        path=self.a.output/'execution-evidence.json'
        temporary=path.with_suffix('.tmp')
        temporary.write_text(json.dumps({'schema_version':2,'contract_fingerprint':__import__('scout_mobile.contracts.execution_contract',fromlist=['fingerprint']).fingerprint(getattr(self.a,'execution_template',None) or self.spec),'replay':self.replay,'consumed_purchase_entries':sorted(self.consumed),'events':self.events,'samples':self.samples,'assertions':self.results,'truncated':self.truncated},indent=2)+'\n')
        temporary.replace(path)
    def check_budget(self):
        if self.a.config.should_stop and self.a.config.should_stop():raise ObservationIncomplete('Stopped during deterministic observation.')
        if time.monotonic()-self.a.started>self.spec['timeout_seconds']:raise ObservationIncomplete('Execution time budget reached.')
    def observe(self):
        self.check_budget()
        started=time.perf_counter()
        screen=self.a.device.observe();package=self.a.device.foreground()
        self.reads+=1;self.read_ms+=ms_since(started)
        self.a.boundary.check(package,screen)
        return screen,package
    def grounding(self):
        """The screen the next action grounds on: the settled read after the last action while it is fresh, else a new read."""
        ready,self.ready=self.ready,None
        if ready is not None and time.monotonic()-ready[2]<=REUSE_MAX_AGE_SECONDS:
            self.check_budget()
            return ready[0],ready[1],True
        screen,package=self.observe()
        return screen,package,False
    def settle(self,screen,package,before,dispatched):
        """Read until two consecutive reads match, bounded by the device's settle budget.

        After a dispatched action, a read equal to the pre-action screen is not taken as settled until the budget has
        passed: the app may not have reacted yet. Returns the newest read and its foreground.
        """
        budget=getattr(self.a.device,'settle_budget_seconds',0)
        details={'settle_reads':0,'settled':None}
        if type(budget) not in (int,float) or budget<=0:return screen,package,details
        started=time.monotonic();changed_at=None if dispatched and screen.fingerprint==before else started
        last=screen
        # A setup-block replay knows the next action: once the screen has changed and that action's control is there,
        # it goes on without waiting for two equal reads. Not when the next step taps the same control (Back, Back).
        nxt,this=getattr(self,'next_action',None),getattr(self,'this_action',None)
        def next_ready(current):
            if not nxt or not nxt.get('selector') or nxt.get('optional') or (this or {}).get('selector')==nxt['selector']:return False
            try:
                if nxt['operation']=='LONG_PRESS':locate_press(current,nxt['selector'],self.a.platform)
                else:locate(current,nxt['selector'],tap=nxt['operation'] in {'TAP','TAP_BURST'},gesture=nxt['operation'] in {'SWIPE','DRAG'})
                return True
            except Exception:return False
        if changed_at is not None and next_ready(screen):
            details['settled']='next_ready';return screen,package,details
        while True:
            now=time.monotonic()
            if changed_at is None and now-started>=budget:
                details['settled']=False;details['unchanged']=True;break
            if changed_at is not None and now-changed_at>=budget:
                details['settled']=False;break
            time.sleep(SETTLE_POLL_SECONDS)
            current,package=self.observe();details['settle_reads']+=1
            if changed_at is None and current.fingerprint!=before:changed_at=time.monotonic()
            if current.fingerprint==last.fingerprint and changed_at is not None:
                last=current;details['settled']=True;break
            if changed_at is not None and next_ready(current):
                last=current;details['settled']='next_ready';break
            last=current
        return last,package,details
    def capture(self,screen,index,record,timings):
        """Step evidence. On Android it is captured beside the settle reads and flushed before the next input."""
        started=time.perf_counter()
        if self.paced:
            record['screenshot']=self.a.screenshot_deferred(screen,index)
            timings['screenshot_deferred']=bool(self.a._pending_screenshots)
        else:
            record['screenshot']=self.a.screenshot(screen,index)
        timings['screenshot_ms']=ms_since(started)
    def wait_screen(self,text,timeout_ms,package=None):
        deadline=time.monotonic()+timeout_ms/1000
        while True:
            screen,current=self.observe()
            # Kept for evidence when the wait fails: tells a wrong gesture apart from an app transition.
            self.last_wait_screen=screen;self.last_wait_package=current
            if (not package or current==package) and text.casefold() in screen.text.casefold():return screen
            if time.monotonic()>=deadline:raise PathNotReached('Expected screen was not established within the bounded wait.')
            time.sleep(.1)
    def require(self,action):
        """A missing prerequisite ends the run as Blocked; it says nothing about the app."""
        a=self.a;role=a.starting_conditions['account_role'] or a.account_username
        expected=a.account_username if action['require_account'] else action['require_text']
        absent=action['require_absent']
        deadline=time.monotonic()+action['timeout_ms']/1000
        while True:
            screen,_=self.observe()
            seen=' '.join([screen.text,*[e.label for e in screen.elements]]).casefold()
            if (seen.strip() and absent.casefold() not in seen) if absent else (expected and expected.casefold() in seen):break
            if time.monotonic()>=deadline:
                a.history.append({'step':len(a.history),'operation':'REQUIRE','action_id':action['id'],'label':a.redact(action['reason']),'met':False,'screen':a.public_screen(screen),'screenshot':a.screenshot(screen,len(a.history)),'elapsed_ms':a.elapsed_ms()})
                if action['require_account']:raise AccountMismatch(f'Account "{a.account_username}" is not signed in: {a.redact(action["reason"])}')
                raise PrerequisiteMissing('Prerequisite not established: '+a.redact(action['reason']))
            time.sleep(.2)
        if action['require_account']:a.verified_account={'role':role,'username':expected,'source':a.account_source}
        a.history.append({'step':len(a.history),'operation':'REQUIRE','action_id':action['id'],'label':a.redact(action['reason']),'met':True,'screen':a.public_screen(screen),'screenshot':a.screenshot(screen,len(a.history)),'elapsed_ms':a.elapsed_ms()})
        return screen
    def run_action(self,action):
        a=self.a
        if action['operation']=='REQUIRE':
            self.ready=None
            return self.require(action)
        step_started=time.perf_counter();reads_before=self.reads;read_ms_before=self.read_ms
        timings={}
        if self.paced:screen,package,reused=self.grounding()
        else:
            screen,package=self.observe();reused=False
        if reused and package!=action['package']:
            screen,package=self.observe();reused=False
        timings['grounding_ms']=ms_since(step_started);timings['reused_observation']=reused
        if package!=action['package']:raise ExecutionBlocked('Action package does not match fresh foreground.')
        op=action['operation'];element=None;destination=None;entry=None
        if action.get('selector') and '{{account_username}}' in json.dumps(action['selector']).replace(' ',''):
            # A setup block names the run's own account (e.g. the username that opens the account switcher).
            if not a.account_username:raise AccountMismatch('This step names the run\'s account, but the run has no account_username.')
            action={**action,'selector':{k:re.sub(r'\{\{\s*account_username\s*\}\}',a.account_username,v) if isinstance(v,str) else v for k,v in action['selector'].items()}}
        def resolve(current):
            if op=='LONG_PRESS':return locate_press(current,action['selector'],a.platform)
            return locate(current,action['selector'],tap=op in {'TAP','TAP_BURST'},gesture=op in {'SWIPE','DRAG'})
        if action['optional'] and action.get('only_if_text') and action['only_if_text'].casefold() not in screen.text.casefold():
            a.history.append({'step':len(a.history),'operation':op,'action_id':action['id'],'skipped':True,'skip_reason':'only_if_text absent','elapsed_ms':a.elapsed_ms()})
            return screen
        if action['optional'] or action['appear_ms']:
            deadline=time.monotonic()+(action['timeout_ms'] if action['optional'] else action['appear_ms'])/1000
            quiet_since,seen=time.monotonic(),screen.fingerprint
            while True:
                try:
                    resolve(screen);break
                except SelectorMissing:
                    if screen.fingerprint!=seen:quiet_since,seen=time.monotonic(),screen.fingerprint
                    quiet=action['optional'] and time.monotonic()-quiet_since>=OPTIONAL_QUIET_SECONDS
                    if time.monotonic()>=deadline or quiet:
                        if not action['optional']:raise
                        a.history.append({'step':len(a.history),'operation':op,'action_id':action['id'],'skipped':True,'elapsed_ms':a.elapsed_ms()})
                        return screen
                    time.sleep(.2);screen,package=self.observe()
        if op=='PURCHASE_ENTRY':
            entry=next(e for e in self.spec['purchase_entries'] if e['id']==action['entry_id'])
            if package!=a.config.package or entry['id'] not in a.authorizations['purchase_entries'] or entry['id'] in self.consumed:
                raise ExecutionBlocked('Purchase entry lacks unused run authorization.')
            if entry['screen_text'].casefold() not in screen.text.casefold():raise ExecutionBlocked('Purchase entry screen precondition not established.')
            element=locate(screen,entry['selector'],tap=True)
            # Never authorize transfers, deletion, or withdrawal through an entry exception.
            if re.search(r'\b(?:transfer|withdraw|delete account)\b',element.label,re.I):raise ExecutionBlocked('Not a purchase-entry control.')
        elif action['selector']:
            try:element=resolve(screen)
            except SelectorMissing:
                if not reused:raise
                # A reused read is only as old as the last action's settle; give a slow screen the slack it used to get.
                deadline=time.monotonic()+SELECTOR_GRACE_SECONDS;timings['grounding_grace_reads']=0
                while True:
                    time.sleep(SETTLE_POLL_SECONDS)
                    screen,package=self.observe();timings['grounding_grace_reads']+=1
                    if package!=action['package']:raise ExecutionBlocked('Action package does not match fresh foreground.')
                    try:
                        element=resolve(screen);break
                    except SelectorMissing:
                        if time.monotonic()>=deadline:raise
        if action['destination']:destination=locate(screen,action['destination'])
        if op in {'TYPE_TEXT','CLEAR_TEXT'} or (op=='SUBMIT' and element):
            # The observed field carries the current value and focus that typing needs.
            element=next((e for e in screen.elements if e.role=='textbox' and e.bounds==element.bounds),None)
            if element is None:raise SelectorMissing('The selected control is not an observed text field; no action dispatched.')
            check_text_entry(a,element,action['text'])
        check_action(a,'TAP' if entry or op=='LONG_PRESS' else op,element,screen,purchase=bool(entry))
        if destination:check_action(a,'DRAG',destination,screen)
        index=len(a.history)
        record={'step':index,'operation':op,'action_id':action['id'],'label':a.redact(element.label) if element else None,'resource_id':element.resource_id if element else None,'target_bounds':list(element.bounds) if element else None,'destination_bounds':list(destination.bounds) if destination else None,'before_fingerprint':screen.fingerprint,'foreground':package,'elapsed_ms':a.elapsed_ms()}
        a.history.append(record)
        if entry:
            # Persist the allowance before dispatch. An ambiguous input failure is never retried.
            self.consumed.add(entry['id']);record['coverage']='purchase_entry_only'
            self.event('purchase_entry_consumed',entry_id=entry['id'],action_id=action['id'])
        # The previous step's evidence must be on disk before this input can change the screen.
        started=time.perf_counter();a.flush_screenshots();timings['evidence_flush_ms']=ms_since(started)
        timings['pre_dispatch_ms']=ms_since(step_started)
        self.event('action_start',action_id=action['id'])
        record['dispatch_start_ms']=a.elapsed_ms()
        # From here an error may come after the app received the action, so replay cannot tell whether it took effect.
        self.dispatching=True
        expected_before=bool(action['wait_text']) and action['wait_text'].casefold() in screen.text.casefold()
        if op in {'TAP','PURCHASE_ENTRY'}:a.device.tap(element,screen)
        elif op=='LONG_PRESS':
            a.device.long_press(element,screen,action['hold_ms']);record['hold_ms']=action['hold_ms']
        elif op=='BACK':a.device.back()
        elif op=='TYPE_TEXT':
            a.device.type_text(element,action['text']);record['text']=a.redact(action['text'])
            record['text_entry']=getattr(a.device,'last_text_entry',None)
            if a.platform=='iOS':
                # The iOS adapter already confirmed the exact value; close the keyboard so it covers no later control.
                if hasattr(a.device,'hide_keyboard'):a.device.hide_keyboard(element)
            else:
                # Device adapters compare trimmed values, so confirm whitespace the case depends on from the raw hierarchy.
                fresh,_=self.observe()
                kept=(record['text_entry'] or {}).get('kept_characters') if isinstance(record.get('text_entry'),dict) else None
                # A field with a length limit keeps only the start of a longer value; that is the field working.
                wanted=action['text'][:kept] if kept else action['text']
                if not any(text_input_class(node.get('class','')) and node.get('text','')==wanted for node in ET.fromstring(fresh.xml).iter()):
                    raise ObservationIncomplete('The text field does not hold exactly the requested text.')
        elif op=='CLEAR_TEXT':
            record['transport']=a.device.clear_text(element)
            # A failed clear must not read as an app result.
            fresh,_=self.observe()
            if a.platform!='iOS' and record['transport']!='hint only' and element.value and any(text_input_class(node.get('class','')) and node.get('text','').strip()==element.value for node in ET.fromstring(fresh.xml).iter()):
                raise ObservationIncomplete('The text field still holds its previous text after clearing.')
        elif op=='RESTART_APP':
            a.device.restart_app(action['package']);record['transport']='adb'
        elif op=='SUBMIT':
            # Enter only reaches a focused field, and an adapter may type without focusing it.
            if element and not element.focused:
                a.device.tap(element,screen);time.sleep(.5)
            a.device.press_enter()
        elif op=='SWIPE':
            x1,y1,x2,y2=element.bounds;cx,cy=element.center
            # travel = [start, end] as fractions along the swipe axis, measured from the side the finger starts on
            # (default 0.85 → 0.15); a narrower range keeps the gesture off a control row inside a full-screen pager.
            far,near=action['travel']
            points={'left':(int(x1+(x2-x1)*far),cy,int(x1+(x2-x1)*near),cy),'right':(int(x1+(x2-x1)*near),cy,int(x1+(x2-x1)*far),cy),'up':(cx,int(y1+(y2-y1)*far),cx,int(y1+(y2-y1)*near)),'down':(cx,int(y1+(y2-y1)*near),cx,int(y1+(y2-y1)*far))}
            coords=points[action['direction']]
            if coords[:2]==coords[2:]:raise ExecutionBlocked('Target bounds are too small for this gesture.')
            a.device.swipe_coordinates(*coords,action['duration_ms']);record['gesture']={'start':coords[:2],'end':coords[2:],'duration_ms':action['duration_ms']}
        elif op=='DRAG':
            if not hasattr(a.device,'drag_coordinates'):raise ExecutionBlocked('Adapter cannot perform a drag with explicit hold.')
            a.device.drag_coordinates(*element.center,*destination.center,action['duration_ms'],action['hold_ms'])
        elif op=='BACKGROUND':
            a.device.background_app(action['package'],action['background_ms']);record['background_ms']=action['background_ms']
        elif op=='TAP_BURST':
            if not hasattr(a.device,'tap_burst'):raise ExecutionBlocked('Adapter cannot dispatch a native bounded tap burst.')
            record['burst']=a.device.tap_burst(element,action['count'],action['interval_ms'])
        trigger=time.monotonic()
        self.dispatching=False
        record['dispatch_end_ms']=round((trigger-a.started)*1000);self.event('action_end',action_id=action['id'])
        triggered=[r for r in self.spec['temporal_assertions'] if r['after_action']==action['id']]
        if triggered:self.temporals(triggered,trigger)
        timings['dispatch_ms']=record['dispatch_end_ms']-record['dispatch_start_ms']
        expected=entry['destination_text'] if entry else action['wait_text']
        started=time.perf_counter()
        try:
            if entry:
                screen=self.wait_screen(entry['destination_text'],entry['timeout_ms'],entry['destination_package'])
                package=entry['destination_package']
            elif action['wait_text']:screen=self.wait_screen(action['wait_text'],action['timeout_ms'])
            else:screen,package=self.observe()
        except ObservationIncomplete:
            last=self.last_wait_screen
            record['wait_failed']={'expected_text':a.redact(expected)}
            if last is not None:
                record.update(screen=a.public_screen(last),screenshot=a.screenshot(last,index),after_fingerprint=last.fingerprint,page_changed=last.fingerprint!=record['before_fingerprint'])
            if a.config.on_progress:a.config.on_progress(a.history)
            raise
        if entry or action['wait_text']:package=self.last_wait_package
        timings['post_observe_ms']=ms_since(started)
        # The step's evidence is this first read after the action, as before; settling only prepares the next action.
        record.update(screen=a.public_screen(screen),after_fingerprint=screen.fingerprint,page_changed=screen.fingerprint!=record['before_fingerprint'])
        minimal=a.evidence_level=='minimal' and self.paced
        if not minimal:self.capture(screen,index,record,timings)
        else:record['screenshot']=None
        if expected_before and not record['page_changed']:
            # The expected text was already showing and nothing changed: the wait proves nothing about this action.
            record['wait_failed']={'expected_text':a.redact(action['wait_text']),'already_visible':True}
            if a.config.on_progress:a.config.on_progress(a.history)
            raise EndMismatch('The expected screen was already showing before this action, and nothing changed after it.')
        started=time.perf_counter()
        decided={k for k,v in a.checkpoint_verdicts.items() if v['verdict'] in {'satisfied','violated'}}
        a.assess_checkpoints(screen,index)
        timings['checkpoints_ms']=ms_since(started)
        if minimal and {k for k,v in a.checkpoint_verdicts.items() if v['verdict'] in {'satisfied','violated'}}-decided:
            # Minimal evidence keeps the screens that decided a checkpoint, failures and the final screen.
            self.capture(screen,index,record,timings)
        if a.config.on_progress:a.config.on_progress(a.history)
        if self.paced and not entry:  # After a purchase entry only observation or Back follow, outside the app.
            started=time.perf_counter()
            settled,package,details=self.settle(screen,package,record['before_fingerprint'],op in DISPATCHING)
            details['settle_ms']=ms_since(started);timings.update(details)
            self.ready=(settled,package,time.monotonic())
        timings.update(reads=self.reads-reads_before,read_ms=self.read_ms-read_ms_before,step_ms=ms_since(step_started))
        record['timings_ms']=timings
        self.event('step_timings',action_id=action['id'],**timings)
        return screen
    def temporals(self,rules,trigger):
        states=[TemporalState(r,round((trigger-self.a.started)*1000)) for r in rules]
        try:
            while any(not s.done for s in states):
                start=time.monotonic();screen,_=self.observe();end=time.monotonic()
                text=screen.text.casefold()
                start_ms=round((start-self.a.started)*1000);end_ms=round((end-self.a.started)*1000)
                for state in states:
                    if state.done:continue
                    rule=state.rule
                    context=bool(text.strip()) and rule['context_text'].casefold() in text
                    found=rule['text'].casefold() in text
                    terminal=bool(rule['until_text'] and rule['until_text'].casefold() in text)
                    hits=[i for i,t in enumerate(rule['ordered_texts']) if t.casefold() in text]
                    if len(self.samples)<5000:
                        self.samples.append({'assertion_id':rule['id'],'start_ms':start_ms,'end_ms':end_ms,'context':context,'predicate':found,'terminal':terminal,'ordered_hits':hits,'fingerprint':screen.fingerprint})
                    else:
                        self.truncated=True;state.good=False
                    state.feed(start_ms,end_ms,context,found,terminal,hits)
                active=[s for s in states if not s.done]
                if active:time.sleep(min(min(s.rule['poll_ms'] for s in active)/1000,max(0,(min(s.deadline for s in active)-end_ms)/1000)))
        finally:
            self.results.extend(s.result() for s in states);self.save()

    def run(self):
        """Replay the saved path. When it stops on a recoverable reason and the run may heal, hand the rest of the goal
        to the decision agent (self.replay['mode']=='handed_off') instead of ending the run."""
        screen=None;actions=self.spec['actions']
        self.replay.update(mode='replaying')
        for position,action in enumerate(actions):
            try:
                screen=self.run_action(action)
            except Exception as exc:
                return self.stopped(exc,position,action)
            self.replay['replayed']=position+1
        self.ready=None
        # A failed capture is an execution error, as it was when every capture was synchronous.
        self.a.flush_screenshots()
        if self.a.boundary.active and self.a.boundary.active['require_return']:raise ObservationIncomplete('Approved external flow has not returned to its expected target screen.')
        self.replay.update(mode='replayed')
        self.event('replay_finished',replayed=self.replay['replayed'],total=self.replay['total'])
        return screen or self.observe()[0]

    def stopped(self,exc,position,action):
        reason=stop_reason(exc,self.dispatching)
        self.dispatching=False
        self.replay.update(mode='stopped',stop_reason=reason,action_id=action['id'],operation=action['operation'],
                           stopped_at=position+1,detail=self.a.redact(str(exc)),replayed=position)
        self.event('replay_stopped',action_id=action['id'],stop_reason=reason,replayed=self.replay['replayed'],total=self.replay['total'])
        # The settled read belongs to the stopped action; the agent reads the screen afresh.
        self.ready=None
        if reason in HEALABLE and self.a.may_hand_off():
            self.a.flush_screenshots(raise_errors=False)
            self.replay.update(mode='handed_off',handoff_index=len(self.a.history))
            self.event('replay_handed_off',action_id=action['id'],stop_reason=reason)
            return self.observe()[0]
        raise exc
    def outcome(self):
        expected=[r for r in self.spec['temporal_assertions'] if r['required']]
        identities={r['id'] for r in expected}
        required=[r for r in self.results if r['required'] and r['id'] in identities and r.get('evidence_source')=='sampled_ui']
        if any(r['verdict']=='violated' for r in required):return 'Failed'
        if len(required)!=len(expected) or any(r['verdict']!='satisfied' for r in required):return 'Inconclusive'
        return 'Passed'

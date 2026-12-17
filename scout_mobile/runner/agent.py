"""Run session: owns device, evidence, and verification state, and drives the node pipeline.

The observe → choose → re-observe → act loop itself is the engine pipeline (see engine/).
"""
from __future__ import annotations
import copy
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date,datetime,timezone
import json
import os
from pathlib import Path
import re
import time
from typing import Any, Callable
from ..core.config import ROOT, getenv
from ..devices.device import INPUT_LIMIT, AndroidDevice, DeviceError, Element, Screen
from ..judge.model import ModelError, choose, field_text
from ..judge.checkpoints import MAX_ELEMENTS, validate_checkpoints, evaluate as evaluate_checkpoints
from ..contracts.skill_import import run_note
from ..judge.starting_conditions import validate_account_username, validate_starting_conditions, check_starting_conditions
from ..contracts.execution_contract import check_support, validate_authorizations, fingerprint
from .execution_runtime import Boundary, Protocol, ExecutionBlocked, ObservationIncomplete
from .capabilities import BUILD_IDENTITY
from .device_lease import DeviceLease
from ..contracts.log_bounds import bound_log_tail
from ..contracts.a11y import audit as accessibility_audit, merge as merge_accessibility
from ..contracts.app_failures import SYSTEM_DIALOG, describe as describe_failures, log_section, parse as parse_failures

# Re-exported for existing importers; the policy lives in safety.py.
from ..contracts.safety import GUARD_TEXT, RISKY, CONSENT_GATE, CONSENT_ACTION, EMAIL_VALUE, EMAIL_FIELD, PASSWORD_FIELD, PRIVATE_CODE_FIELD, SWIPE_INSTRUCTION, DATE_OF_BIRTH_GATE, SELECTED_DATE_LABEL, DATE_VALUE, known_credential_prompt
from ..engine import RunContext, build_pipeline

REPLAY_MODES={'heal','strict'}


def with_unique(value:Any,unique:str)->Any:
    """Replace every {unique} in a definition's strings with this run's value."""
    if isinstance(value,str):return value.replace('{unique}',unique)
    if isinstance(value,list):return [with_unique(item,unique) for item in value]
    if isinstance(value,dict):return {key:with_unique(item,unique) for key,item in value.items()}
    return value


@dataclass
class RunConfig:
    package:str
    serial:str
    test_case:dict[str,Any]
    output:Path
    adb:str='adb'
    max_steps:int=40
    timeout_seconds:int=180
    expected_text:str=''
    test_email:str=''
    test_password:str=''
    allow_consent:bool=True
    allow_purchase:bool=True
    allow_delete_account:bool=True
    allow_transfer:bool=True
    allow_store_checkout:bool=True
    # 'on' or 'off'; empty reads SCOUT_GUARDS (default off, so test runs are not blocked). Off skips the real-card store refusal, the ticket spend
    # limit, the credential-typing refusals and the app boundary. Consent/purchase/deletion/transfer keep their flags.
    guards:str=''
    mcp_host_text:bool=False
    # Unattended batch: the text model answers ordinary text prompts, because no person or MCP host is watching.
    auto_text:bool=False
    # In-app tickets this case may spend; None means no limit. spend_labels are the app's patterns.
    spend_limit:int|None=None
    spend_labels:tuple=()
    on_progress:Callable[[list[dict[str,Any]]],None]|None=None
    should_stop:Callable[[],bool]|None=None
    backend:str=''
    appium_url:str=''
    platform:str=''
    authorizations:dict[str,Any]|None=None
    account_username:str=''
    # Run ID of the account check that saw account_username (or a signed-out app) on this device just before this run.
    account_check_run:str=''
    # Fixed-step step screenshots: 'standard' (every step) or 'minimal' (checkpoint-deciding steps, failures and the
    # final screen). Empty uses SCOUT_EVIDENCE_LEVEL, else 'standard'.
    evidence_level:str=''
    # Saved-path replay: 'heal' hands a stopped replay to the decision agent; 'strict' never calls it (CI release gate).
    replay:str='heal'
    # Web only: the page a session opens (package is then the site's host).
    start_url:str=''

class Agent:
    def __init__(self,config:RunConfig):
        self.config=config
        if config.platform and config.test_case.get('platform') and config.platform!=config.test_case['platform']:raise ValueError('Run platform conflicts with the test case.')
        self.platform=config.platform or config.test_case.get('platform') or 'Android'
        if self.platform not in {'Android','iOS','Web'}:raise ValueError('Platform must be Android, iOS or Web.')
        backend=config.backend or ('agent-browser' if self.platform=='Web' else 'appium' if self.platform=='iOS' else getenv('SCOUT_ANDROID_DRIVER') or 'appium')
        if self.platform=='Web' and backend!='agent-browser':raise ValueError('Web requires the agent-browser backend.')
        if self.platform=='iOS' and backend!='appium':raise ValueError('iOS requires Appium/XCUITest.')
        self.backend=backend
        from .execution_runtime import EVIDENCE_LEVELS
        self.evidence_level=config.evidence_level or getenv('SCOUT_EVIDENCE_LEVEL') or 'standard'
        if self.evidence_level not in EVIDENCE_LEVELS:raise ValueError('Evidence level must be standard or minimal.')
        self.lease=DeviceLease(config.serial)
        self.lease_managed=False
        if config.replay not in REPLAY_MODES:raise ValueError('replay must be heal or strict.')
        self.execution=check_support(config.test_case,self.platform,backend)
        # {unique} in a saved path or checkpoint becomes one value per run, so data a run creates never collides with
        # an earlier run's. Evidence records the saved definition, not the substituted one.
        self.execution_template=self.execution
        self.unique_value=time.strftime('%m%d%H%M%S')
        if self.execution:self.execution=with_unique(self.execution,self.unique_value)
        self.authorizations=validate_authorizations(config.authorizations,self.execution)
        self.guards=(config.guards or getenv('SCOUT_GUARDS') or 'off').strip().lower()
        if self.guards not in {'on','off'}:raise ValueError('guards (SCOUT_GUARDS) must be on or off.')
        self.guards_on=self.guards=='on'
        self.boundary=Boundary(self) if self.execution else None
        self.protocol=None
        self.lifecycle=None
        if self.platform=='Web':
            from ..devices.web_device import WebDevice
            self.device=WebDevice(config.serial,config.start_url or config.package)
        elif self.platform=='iOS':
            from ..devices.ios_device import AppiumIOSDevice
            self.device=AppiumIOSDevice(config.serial,config.package,config.appium_url or getenv('SCOUT_APPIUM_URL') or 'http://127.0.0.1:4723')
        elif backend=='appium':
            from ..devices.appium_device import AppiumAndroidDevice
            self.device=AppiumAndroidDevice(config.serial,config.adb,config.appium_url or getenv('SCOUT_APPIUM_URL') or 'http://127.0.0.1:4723')
        elif backend=='adb':
            self.device=AndroidDevice(config.serial,config.adb)
        else:
            raise ValueError('SCOUT_ANDROID_DRIVER must be adb or appium.')
        self.history:list[dict[str,Any]]=[]
        self.checkpoints=with_unique(validate_checkpoints(config.test_case.get('checkpoints', [])),self.unique_value)
        self.starting_conditions=validate_starting_conditions(config.test_case.get('starting_conditions'))
        self.starting_condition_results=[]
        self.stop_code=None
        # The run's input wins over the case, so one case can run against a chosen account.
        run_username=validate_account_username(config.account_username)
        self.account_username=run_username or self.starting_conditions['account_username']
        self.account_source='run input' if run_username else 'test case' if self.account_username else ''
        self.verified_account=None
        self.checkpoint_observations=[]
        self.checkpoint_verdicts={item['id']:{**item,'verdict':'not_reached','confidence':0.0,'reason':'Checkpoint has not been evaluated.','evidence_steps':[],'observed':''} for item in self.checkpoints}
        self.started=time.monotonic()
        self.sandbox_session=None
        self.credential_used=False
        self.instruction_swipe_attempted=False
        self.date_gate_attempted=False
        self.verification={'status':'not_run','method':'exact_visible_text','expected_text':config.expected_text,'observed_text':''}
        self.output=config.output
        self.output.mkdir(parents=True,exist_ok=True)
        self.test_email=config.test_email or getenv('SCOUT_TEST_EMAIL','')
        self.test_password=config.test_password or getenv('SCOUT_TEST_PASSWORD','')
        self.secrets=[s for s in (self.test_email,self.test_password) if s]
        if self.guards_on and self.execution and self.redact_object(self.execution)!=self.execution:
            raise ValueError('Execution definitions cannot contain locally configured credential values.')
        self.checkpoints=self.redact_object(self.checkpoints)
        self.checkpoint_verdicts=self.redact_object(self.checkpoint_verdicts)
        self._continuation=None
        self._pending_text=False
        self._pause_started:float|None=None
        self._evidence_pool:ThreadPoolExecutor|None=None
        self._pending_screenshots:list[tuple[str,Future]]=[]
        # App health: crashes/ANRs read from logcat since the app was launched (Android), and accessibility findings.
        self.failure_since:float|None=None
        self._failures_seen:set[tuple[str,int]]=set()
        self.accessibility_found:list[dict[str,Any]]=[]
        self.last_accessibility:dict[str,Any]|None=None
        if self.execution:
            from .lifecycle import Lifecycle
            self.protocol=Protocol(self)
            self.lifecycle=Lifecycle(self)
        self.pipeline=build_pipeline()

    def may_hand_off(self)->bool:
        """Whether a stopped saved-path replay may continue with the decision agent instead of ending the run."""
        if self.config.replay!='heal' or self.config.max_steps<1 or not self.execution:return False
        # Purchase entries end in verification and external flows are bounded by their declarations: never improvise there.
        if self.execution['purchase_entries'] or (self.protocol and self.protocol.consumed):return False
        if self.boundary and self.boundary.active:return False
        if not str(self.config.test_case.get('goal','')).strip():return False
        decision=(getenv('SCOUT_DECISION_AGENT') or 'jev').strip().lower()
        return bool(getenv('TEXT_MODEL_API_KEY') if decision=='llm' else getenv('TYPESAFE_API_KEY'))

    def replay_summary(self)->dict[str,Any]|None:
        if not self.protocol:return None
        summary={**self.protocol.replay,'policy':self.config.replay}
        if '{unique}' in json.dumps(self.execution_template)+json.dumps(self.config.test_case.get('checkpoints') or []):summary['unique_value']=self.unique_value
        return summary

    def healed_path(self)->dict[str,Any]:
        """The saved path repaired from this run: the actions that replayed, then the agent's steps as typed actions.
        A draft for a person to review and save; the saved case is never changed by a run."""
        from ..contracts.execution_contract import validate_execution
        from ..contracts.skill_import import draft_path
        replay=self.protocol.replay;template=self.execution_template
        review:list[str]=[]
        kept=list(template['actions'][:replay['replayed']])
        handoff=replay.get('handoff_index',len(self.history))
        draft=draft_path(self.history[handoff:],self.config.package)
        added=[]
        for number,action in enumerate(draft['execution']['actions'],1):
            added.append({**action,'id':f'healed_{number}'})
        review+=[f'Agent {line[0].lower()}{line[1:]}' for line in draft['review'] if not line.startswith('Add REQUIRE')]
        actions=kept+added
        ids={a['id'] for a in actions}
        temporals=[t for t in template['temporal_assertions'] if t['after_action'] in ids]
        if len(temporals)!=len(template['temporal_assertions']):review.append('Temporal assertions after actions that were replaced were left out; add them again.')
        needed=set(template['required_capabilities'])|set(draft['execution']['required_capabilities'])
        definition={**template,'actions':actions,'temporal_assertions':temporals,'required_capabilities':sorted(needed)}
        try:definition=validate_execution(definition)
        except ValueError as exc:return {'execution':None,'error':str(exc)[:500],'review':review,'unsupported':draft['unsupported']}
        review.append('Check the new actions against the screens in this run before saving them to the case.')
        return {'execution':definition,'review':review,'unsupported':draft['unsupported'],'replaced_from':replay.get('action_id')}

    # Model seams. Nodes call these so the model client stays swappable (and patchable in tests).
    def decide(self,*args:Any,**kwargs:Any)->dict[str,Any]:return choose(*args,**kwargs)

    def generate_text(self,*args:Any,**kwargs:Any)->str:return field_text(*args,**kwargs)

    def elapsed_ms(self)->int:return round((time.monotonic()-self.started)*1000)

    def device_timing_details(self,name:str)->dict[str,int]:
        value=getattr(self.device,name,{})
        return dict(value) if isinstance(value,dict) else {}

    def redact(self,value:str)->str:
        for secret in self.secrets:value=value.replace(secret,'<test credential>')
        return EMAIL_VALUE.sub('<email>',value)

    def redact_object(self,value:Any)->Any:
        if isinstance(value,str):return self.redact(value)
        if isinstance(value,list):return [self.redact_object(item) for item in value]
        if isinstance(value,dict):return {key:self.redact_object(item) for key,item in value.items()}
        return value

    def public_screen(self,screen:Screen)->dict[str,Any]:
        if known_credential_prompt(screen.text):
            return {'fingerprint':screen.fingerprint,'text':'Android credential prompt','elements':[]}
        text=self.redact(screen.text)
        return {'fingerprint':screen.fingerprint,'text':text,'elements':[{**e.public(),'label':self.redact(e.public()['label']),'value':self.redact(e.public()['value'])} for e in screen.elements]}

    def screenshot_path(self,screen:Screen,index:int)->Path|None:
        """Privacy policy for evidence capture: the destination path, or None when this screen must not be captured."""
        if self.platform!='Android' and not self.device.capture_safe(screen):return None
        # Once credentials are used, capture only screens with no input fields or visible account values.
        if known_credential_prompt(screen.text) or any(secret in screen.xml for secret in self.secrets):return None
        # A focused text field may show unrelated personal suggestions in the keyboard. Captured only once the device
        # says the keyboard is down; an unknown keyboard state still withholds the screen.
        if any(e.focused and e.sensitive for e in screen.elements) and getattr(self.device,'keyboard_shown',lambda:None)() is not False:return None
        # Avoid capturing transition/loading frames with an empty accessibility tree after login input.
        if self.credential_used and not screen.text.strip() and not screen.elements:return None
        if self.credential_used and (any(e.role=='textbox' for e in screen.elements) or EMAIL_VALUE.search(screen.text)):
            return None
        return self.output/f'{index:03d}.png'

    def screenshot(self,screen:Screen,index:int)->str|None:
        path=self.screenshot_path(screen,index)
        if path is None:return None
        self.device.screenshot(path)
        return path.name

    def screenshot_deferred(self,screen:Screen,index:int)->str|None:
        """Capture in the background; flush_screenshots() must run before the next device action.

        After a credential is used, capture stays synchronous so nothing can change between the
        privacy check and the capture.
        """
        if self.credential_used:return self.screenshot(screen,index)
        path=self.screenshot_path(screen,index)
        if path is None:return None
        if self._evidence_pool is None:self._evidence_pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix='scout-evidence')
        self._pending_screenshots.append((path.name,self._evidence_pool.submit(self._capture,path)))
        return path.name

    def _capture(self,path:Path)->None:
        # Write then rename so a live viewer never reads a partial PNG.
        partial=path.with_name(path.name+'.part')
        try:
            self.device.screenshot(partial)
            partial.replace(path)
        finally:
            partial.unlink(missing_ok=True)

    def flush_screenshots(self,raise_errors:bool=True)->list[str]:
        """Wait for deferred captures. Returns failures, or raises the first one."""
        pending,self._pending_screenshots=self._pending_screenshots,[]
        failures=[]
        for name,future in pending:
            try:future.result()
            except (DeviceError,OSError) as exc:
                if raise_errors:
                    self.flush_screenshots(raise_errors=False)
                    raise DeviceError(f'Screenshot {name} could not be captured: {exc}') from None
                failures.append(f'{name}: {exc}')
        return failures

    def close_evidence(self)->None:
        self.flush_screenshots(raise_errors=False)
        if self._evidence_pool is not None:
            self._evidence_pool.shutdown(wait=True)
            self._evidence_pool=None

    def credential_for(self,element:Element,screen:Screen)->tuple[str,str]|None:
        if element.password:return self.test_password,'password'
        label=f'{element.label} {element.resource_id} {element.class_name}'
        if PASSWORD_FIELD.search(label):return self.test_password,'password'
        if EMAIL_FIELD.search(label):return self.test_email,'email'
        # A field that already holds an email (e.g. prefilled after logout) is labeled by its value, not its purpose.
        if element.role=='textbox' and EMAIL_VALUE.fullmatch(element.value.strip()):return self.test_email,'email'
        if element.role=='textbox' and 'Enter your email address' in screen.text and not any(e.password for e in screen.elements):
            return self.test_email,'email'
        return None

    def wait(self,previous:Screen,seconds:float=4)->Screen:
        return self.device.wait_for_change(previous,min(seconds,5))

    @staticmethod
    def screen_cycle(fingerprints:list[str],max_period:int=4)->int|None:
        """Return a navigation cycle only after observing it three times in a row. A cycle moves between at least two
        screens: staying on one screen (a REQUIRE or repeated taps that do not navigate) is not a loop."""
        for period in range(2,min(max_period,len(fingerprints)//3)+1):
            last=fingerprints[-period:]
            if len(set(last))>1 and fingerprints[-2*period:-period]==last and fingerprints[-3*period:-2*period]==last:
                return period
        return None

    def recent_screen_cycle(self,screen:Screen)->int|None:
        fingerprints=[]
        # Only the decision agent's own navigation counts: saved-path and setup-block steps (they carry an action_id)
        # are verified replay, and a setup's Back/Close/Confirm sequence is not the agent looping.
        replayed=[index for index,entry in enumerate(self.history) if entry.get('action_id')]
        own=self.history[replayed[-1]+1:] if replayed else self.history
        # Keep enough observations to confirm the longest supported cycle three times.
        for entry in own[-12:]:
            fingerprint=entry.get('after_fingerprint') or entry.get('screen',{}).get('fingerprint')
            if fingerprint:fingerprints.append(fingerprint)
        if not fingerprints or fingerprints[-1]!=screen.fingerprint:
            fingerprints.append(screen.fingerprint)
        return self.screen_cycle(fingerprints)

    @staticmethod
    def focused_text_field(screen:Screen,previous:Element)->Element|None:
        focused=[element for element in screen.elements if element.role=='textbox' and element.focused]
        if previous.resource_id:
            same_id=[element for element in focused if element.resource_id==previous.resource_id]
            if len(same_id)==1:return same_id[0]
        if len(focused)==1:return focused[0]
        if not focused:return None
        px,py=previous.center
        nearest=min(focused,key=lambda element:abs(element.center[0]-px)+abs(element.center[1]-py))
        distance=abs(nearest.center[0]-px)+abs(nearest.center[1]-py)
        return nearest if distance<=screen.height*.4 else None

    @staticmethod
    def consent_confirmation_required(label:str,screen_text:str)->bool:
        """Do not accept consent/legal gates unless a user explicitly authorizes it."""
        if re.fullmatch(r'\s*i\s+agree\s*',label,re.I):
            return True
        if re.fullmatch(r'\s*save\s*',label,re.I) and re.search(r'by\s+saving.{0,80}\bi\s+agree\b',screen_text,re.I):
            return True
        return bool(CONSENT_GATE.search(screen_text) and CONSENT_ACTION.fullmatch(label))

    @staticmethod
    def _selected_date(screen:Screen)->date|None:
        for element in screen.elements:
            if not element.checked:
                continue
            match=SELECTED_DATE_LABEL.search(element.label)
            if not match:
                continue
            try:return datetime.strptime(match.group(1),'%B %d, %Y').date()
            except ValueError:continue
        return None

    def _base_date_gate_step(self,screen:Screen)->Screen|None:
        """Complete a date-of-birth gate with its already-selected value, once."""
        if self.platform=='iOS':return None  # Native picker values follow explicit case instructions.
        if self.date_gate_attempted:
            return None
        if not DATE_OF_BIRTH_GATE.search(screen.text) or not re.search(r'\b(?:save|continue|submit)\b',screen.text,re.I):
            return None
        submit_label=next((label for label in ('Save','Continue','Submit') if re.search(rf'\b{label}\b',screen.text,re.I)), 'Save')
        if self.consent_confirmation_required(submit_label,screen.text) and not self.config.allow_consent:
            return None
        self.flush_screenshots()
        self.date_gate_attempted=True

        def tap_and_wait(current:Screen,element:Element,stage:str)->Screen:
            before=current
            self.device.tap(element)
            following=self.wait(before,5)
            record={'step':len(self.history),'elapsed_ms':self.elapsed_ms(),'operation':'BASE_STEP_TAP','label':element.label,'target':element.index,'base_step':'Date gate: '+stage,'before_fingerprint':before.fingerprint,'after_fingerprint':following.fingerprint,'page_changed':before.fingerprint!=following.fingerprint,'screen':self.public_screen(following)}
            record['screenshot']=self.screenshot(following,len(self.history)+1)
            self.history.append(record)
            return following

        current=screen
        selected_date=None
        date_value=DATE_VALUE.search(current.text)
        if date_value:
            try:selected_date=date(*(int(part) for part in date_value.groups()))
            except ValueError:raise DeviceError('The displayed date is invalid; submit was not pressed.') from None
        else:
            field=next((e for e in current.elements if DATE_OF_BIRTH_GATE.search(e.label) and 'TAP' in e.operations),None)
            if not field:
                raise DeviceError('Date-of-birth gate is visible but its date field is not actionable; no date was entered.')
            picker=tap_and_wait(current,field,'open date picker')
            selected_date=self._selected_date(picker)
            if not selected_date:
                raise DeviceError('Date picker has no preselected date; Jev will not guess or scroll through dates.')
            confirm=next((e for e in picker.elements if e.label.casefold()=='confirm' and 'TAP' in e.operations),None)
            if not confirm:
                raise DeviceError('Birthday picker has no enabled Confirm action; no date was saved.')
            current=tap_and_wait(picker,confirm,f'confirm preselected date {selected_date.isoformat()}')

        visible_date=DATE_VALUE.search(current.text)
        if not visible_date or tuple(map(int,visible_date.groups()))!=(selected_date.year,selected_date.month,selected_date.day):
            raise DeviceError('The form did not show the confirmed date; no date was saved and submit was not pressed.')
        save=next((e for e in current.elements if e.label.casefold() in {'save','continue','submit'} and 'TAP' in e.operations),None)
        if not save:
            raise DeviceError('Date was selected, but submit is still disabled; stopping without repeating date entry.')
        if self.consent_confirmation_required(save.label,current.text) and not self.config.allow_consent:
            raise DeviceError('Submitting the date also accepts Terms/Privacy consent; this run is not authorized to continue.')
        return tap_and_wait(current,save,f'submit confirmed date {selected_date.isoformat()}')

    def repeated_without_progress(self,operation:str,selected:Element,screen:Screen)->bool:
        return any(
            prior.get('operation')==operation
            and prior.get('label')==selected.label
            and prior.get('resource_id')==selected.resource_id
            and prior.get('before_fingerprint')==screen.fingerprint
            and prior.get('after_fingerprint')==screen.fingerprint
            for prior in reversed(self.history[-5:])
        )

    def no_effect_count(self,operation:str,screen:Screen)->int:
        """How many times in a row, up to now, `operation` left this very screen unchanged (Back that a screen ignores,
        a swipe at the end of a list). Any other step in between resets the count."""
        count=0
        for prior in reversed(self.history):
            if prior.get('operation')!=operation or prior.get('before_fingerprint')!=screen.fingerprint or prior.get('after_fingerprint')!=screen.fingerprint:break
            count+=1
        return count

    def write_result(self,status:str,reason:str,screen:Screen|None)->dict[str,Any]:
        case=self.config.test_case
        if status=='Inconclusive':status,reason,screen=self.look_before_giving_up(status,reason,screen)
        missing=self.flush_screenshots(raise_errors=False)
        if missing:reason+=' Evidence: screenshot capture failed for '+'; '.join(missing)[:500]+'.'
        if self.checkpoints:
            if status not in {'Execution error','Blocked'} and (status=='Passed' or self.checkpoint_outcome()=='Failed'):status=self.checkpoint_outcome()
            reason=reason+' Checkpoints: '+', '.join(item['id']+'='+item['verdict'] for item in self.checkpoint_verdicts.values())
            self.history.append({'step':max((item['step'] for item in self.history),default=-1)+1,'elapsed_ms':self.elapsed_ms(),'operation':'VERIFY_CHECKPOINTS','checkpoint_results':list(self.checkpoint_verdicts.values()),'screenshot':None})
        if self.execution and status not in {'Blocked','Execution error'}:
            from ..contracts.media_verification import verify_metadata
            existing={r['id'] for r in self.protocol.results if r.get('verifier')}
            self.protocol.results.extend(verify_metadata(self.output,[r for r in self.execution['media_assertions'] if r['id'] not in existing]))
            temporal=self.protocol.outcome()
            media=[r for r in self.protocol.results if r.get('verifier') and r['required']]
            if temporal=='Failed' or any(r['verdict']=='violated' for r in media):status='Failed'
            elif status!='Failed' and (temporal=='Inconclusive' or any(r['verdict']!='satisfied' for r in media)):status='Inconclusive'
            self.protocol.save()
        if self.boundary and self.boundary.active and self.boundary.active['require_return'] and status not in {'Blocked','Execution error'}:
            status='Inconclusive';reason+=' Approved external flow has not returned to its expected target screen.'
        sandbox_report=None
        if self.sandbox_session:
            self.sandbox_session.stop()
            sandbox_report=self.sandbox_session.report()
            if sandbox_report['status']!='satisfied' and status not in {'Blocked','Execution error'}:
                status='Inconclusive'
                reason+=' Sandbox evidence incomplete: required rule hits missing or proxy requests blocked. This does not establish an app bug.'
        reason+=run_note(status,case.get('preconditions'))
        if not self.guards_on:
            reason+=(' Guards were off (SCOUT_GUARDS=off): the real-card store refusal, the ticket spend limit, the '
                     'credential-typing refusals and the app boundary were not applied.')
        replay=self.replay_summary()
        if replay and replay['mode']=='handed_off':
            reason+=f" Saved path: {replay['replayed']} of {replay['total']} actions replayed, then the decision agent took over ({replay['stop_reason']} at {replay['action_id']})."
        elif replay and replay['mode']=='stopped':
            reason+=f" Saved path stopped ({replay['stop_reason']}) at action {replay['stopped_at']} of {replay['total']} ({replay['action_id']})."
        failures=self.app_failures()
        if failures:reason+=' '+describe_failures(failures,self.failure_since or 0.0)
        reason_code=self.reason_code(status,reason)
        if self.verified_account:reason+=f" Verified account: {self.verified_account['username']} (from {self.verified_account['source']})."
        if status!='Passed':reason+=f' Reason code: {reason_code}.'
        device_info=self.capture_device_info()
        accessibility=merge_accessibility(self.accessibility_found+([self.accessibility(screen)] if screen else []))
        app_logs=self.capture_app_logs()
        if failures:app_logs=(app_logs.rstrip('\n')+'\n' if app_logs else '')+log_section(failures)
        result={'suite':self.redact(str(case.get('suite','Prompt runs'))),'ticket_key':self.redact(str(case.get('ticket_key',''))),'preconditions':self.redact(str(case.get('preconditions',''))),'starting_conditions':self.redact_object(self.starting_conditions),'starting_condition_results':self.redact_object(self.starting_condition_results),'checkpoints':self.checkpoints,'checkpoint_results':list(self.checkpoint_verdicts.values()),'schema_version':1,'source':f'Scout {self.platform} runner','case_id':case.get('id'),'revision':case.get('revision'),'project':self.redact(str(case.get('project','General'))),'case_title':self.redact(str(case.get('title',''))),'goal':self.redact(str(case.get('goal',''))),'case_steps':self.redact(str(case.get('steps',''))),'expected_result':self.redact(str(case.get('expected',''))),'package':self.config.package,'platform':self.platform,'device':self.config.serial,'build':device_info.get('app_version','unknown'),'device_info':device_info,'app_logs':app_logs,'status':status,'notes':self.redact(reason),'expected_text':self.redact(self.config.expected_text),'observed_text':self.redact(screen.text) if screen else '','verification':self.redact_object(self.verification),'elapsed_ms':self.elapsed_ms(),'steps':self.history,'created':datetime.now(timezone.utc).isoformat(),'credential_values_recorded':False,'guards':self.guards,'reason_code':reason_code,'verified_account':self.verified_account}
        if failures:result['app_failures']=failures
        if accessibility:result['accessibility']=accessibility
        if sandbox_report:
            result['sandbox']=sandbox_report
            result['sandbox_scenario']=self.sandbox_session.scenario
        if replay:
            if replay['mode']=='handed_off' and status=='Passed':
                replay['healed_path']=self.redact_object(self.healed_path())
                (self.output/'healed-path.json').write_text(json.dumps(replay['healed_path'],indent=2,ensure_ascii=False)+'\n',encoding='utf-8')
            result['replay']=replay
        if self.execution:
            result['execution']={'schema_version':2,'contract_fingerprint':fingerprint(self.execution_template),'definition':self.execution_template,'component':BUILD_IDENTITY,'assertions':self.protocol.results,'evidence':'execution-evidence.json','cleanup_failed':bool(self.lifecycle.failed)}
            expansion=case.get('block_expansion')
            if expansion:
                # definition stays the saved one (with its USE_BLOCK actions), so it still matches the case revision;
                # the fingerprint and evidence cover the expanded actions that ran, from the block revisions listed.
                result['execution'].update(definition=expansion['source_execution'],expanded_definition=self.execution_template,blocks=expansion['blocks'])
        if case.get('matrix'):
            result['matrix']=case['matrix']
        (self.output/'result.json').write_text(json.dumps(result,indent=2,ensure_ascii=False)+'\n',encoding='utf-8')
        (self.output/'trace.json').write_text(json.dumps(self.history,indent=2,ensure_ascii=False)+'\n',encoding='utf-8')
        jev_calls=[{'step':entry['step'],**entry['jev']} for entry in self.history if 'jev' in entry]
        (self.output/'jev-output.json').write_text(json.dumps({'schema_version':1,'source':'Jev decision audit','case_id':case.get('id'),'device':self.config.serial,'calls':jev_calls},indent=2,ensure_ascii=False)+'\n',encoding='utf-8')
        return result

    def look_before_giving_up(self,status:str,reason:str,screen:Screen|None)->tuple[str,str,Screen|None]:
        """Before a run ends Inconclusive, scroll every area of the final screen once (hidden content is the usual
        reason a check or a named control was never seen). A full checkpoint pass then passes the run; a control the
        case's steps name that no screen ever showed fails it (control_missing), once the run reached the case's start."""
        from ..engine import look_around
        if (self.config.should_stop and self.config.should_stop()) or screen is None or not hasattr(self,'device'):return status,reason,screen
        try:
            found=look_around.final_look(self,screen)
            if found is not None:screen=found
            if self.checkpoints and self.during_run_requirements_met():
                # As the cycle detector does: only a full pass changes the outcome, so an unmet final check is undone.
                before=copy.deepcopy(self.checkpoint_verdicts);verification=copy.deepcopy(self.verification)
                final=self.device.observe()
                if self.verify_result(final,max((e.get('step') or 0 for e in self.history),default=0)+1):
                    return 'Passed',reason+' A final look (scrolling the screen) found what the checkpoints expected.',final
                self.checkpoint_verdicts=before;self.verification=verification
            missing=look_around.missing_controls(self)
        except Exception as exc:  # The look is extra evidence; a device hiccup must not change why the run stopped.
            return status,reason+f' Final look skipped: {type(exc).__name__}.',screen
        if missing:
            self.stop_code='control_missing'
            return 'Failed',reason+(f' The case\'s steps name "{self.redact(missing[0])}", but no screen in the run showed it, even after '
                                    'scrolling every area of the final screen.'),screen
        return status,reason,screen

    def reason_code(self,status:str,reason:str)->str:
        """Why a run ended as it did, so a non-pass says what to fix instead of only that it did not pass."""
        if status=='Failed' and self.stop_code=='control_missing':return 'control_missing'
        if status in {'Blocked','Inconclusive'} and self.stop_code:return self.stop_code
        if status=='Inconclusive':
            pending=[value for value in self.checkpoint_verdicts.values() if value['required'] and value['verdict']!='satisfied']
            if any('Classifier proposed' in str(value.get('reason')) for value in pending):return 'model_unsure'
            if any(value['verdict']=='not_reached' for value in pending):return 'path_not_reached'
            if pending:return 'not_observable'
            return 'evidence_incomplete'
        return {'Passed':'verified','Failed':'assertion_violated','Blocked':'execution_blocked','Execution error':'runner_error'}.get(status,'unknown')

    def finalize_evidence(self, result: dict) -> dict:
        if self.lifecycle and self.lifecycle.failed:
            result['original_status']=result['status']
            result['status']='Blocked'
            result['notes']+='\nLifecycle cleanup failed; subsequent runs require reconciliation.'
            result['cleanup_failed']=True
            result['reason_code']='cleanup_failed'
            if result.get('execution'):result['execution']['cleanup_failed']=True
            (self.output/'result.json').write_text(json.dumps(result,indent=2,ensure_ascii=False)+'\n')
        error=getattr(self.device,'recording_error','')
        if error and result.get('status')!='awaiting_input':
            result['notes']=result.get('notes','')+'\nEvidence: '+error
            (self.output/'result.json').write_text(json.dumps(result,indent=2,ensure_ascii=False)+'\n',encoding='utf-8')
        return result

    def start_failure_watch(self)->None:
        """Note the device clock before the app is launched: crashes and ANRs are read from the log from here on."""
        if self.platform!='Android' or self.failure_since is not None:return
        try:self.failure_since=self.device.epoch()
        except Exception:self.failure_since=None

    def app_failure_suspected(self,screen:Screen,foreground:str)->bool:
        """A cheap trigger for a log read: the app is no longer in front, or a system crash or ANR dialog shows."""
        if self.platform!='Android' or self.failure_since is None:return False
        return foreground!=self.config.package or bool(SYSTEM_DIALOG.search(screen.text))

    def app_failures(self,new_only:bool=False)->list[dict[str,Any]]:
        """Crashes and ANRs of the app since start_failure_watch (Android); [] when unknown. new_only leaves out the
        ones an earlier call returned."""
        if self.platform!='Android' or self.failure_since is None:return []
        try:found=parse_failures(self.device.failure_log(self.failure_since),self.config.package,self.failure_since)
        except Exception:return []
        if new_only:found=[item for item in found if (item['kind'],item['pid']) not in self._failures_seen]
        self._failures_seen.update((item['kind'],item['pid']) for item in found)
        return self.redact_object(found)

    def accessibility(self,screen:Screen)->dict[str,Any]|None:
        """Accessibility lint of a native screen (unnamed controls, small touch targets); None when it passes."""
        if self.platform not in {'Android','iOS'} or not screen.xml:return None
        try:
            density=self.device.density() if self.platform=='Android' else 0
            found=accessibility_audit(self.platform,screen.xml,screen.width,screen.height,density,self.config.package)
        except Exception:return None  # the lint must never break a run
        return self.redact_object(found) if found else None

    def note_accessibility(self,screen:Screen)->dict[str,Any]|None:
        """The screen's findings when they differ from the last screen's (so one screen is reported once), else None."""
        found=self.accessibility(screen)
        new=found if found and found!=self.last_accessibility else None
        self.last_accessibility=found
        if new:self.accessibility_found.append(new)
        return new

    def capture_device_info(self)->dict[str,str]:
        if self.platform!='Android':
            try:return self.redact_object(self.device.metadata())
            except Exception:return {'package':self.config.package,'automation_backend':self.backend}
        info={'package':self.config.package,'automation_backend':self.backend}
        if self.backend=='appium':info['session_start_ms']=str(self.device.session_start_ms)
        for key,prop in [('manufacturer','ro.product.manufacturer'),('model','ro.product.model'),('android_version','ro.build.version.release'),('api_level','ro.build.version.sdk')]:
            try:info[key]=self.device.command('shell','getprop',prop,timeout=5,check=False).stdout.decode(errors='replace').strip()[:120]
            except Exception:pass
        try:info['screen_size']=self.device.command('shell','wm','size',timeout=5,check=False).stdout.decode(errors='replace').strip().splitlines()[-1][:80]
        except Exception:pass
        try:
            details=self.device.command('shell','dumpsys','package',self.config.package,timeout=10,check=False).stdout.decode(errors='replace')
            match=re.search(r'versionName=([^\s]+)',details)
            if match:info['app_version']=match.group(1)[:120]
        except Exception:pass
        return self.redact_object(info)

    def capture_app_logs(self,max_chars:int=20000)->str:
        """Capture a bounded tail for the app process only; logcat may be unavailable."""
        # Bounded in UTF-16 units with a truncation marker: the dashboard measures length that way.
        if self.platform!='Android':return bound_log_tail(self.redact(self.device.app_logs(max(max_chars*4,200000))),max_chars)
        try:
            pid=self.device.command('shell','pidof',self.config.package,timeout=5,check=False).stdout.decode(errors='replace').strip().split()
            if not pid or not pid[0].isdigit():return ''
            raw=self.device.command('shell','logcat','-d','-t','300',f'--pid={pid[0]}',timeout=10,check=False).stdout.decode(errors='replace')
            return bound_log_tail(self.redact(raw),max_chars)
        except Exception:return ''

    def capture_checkpoint_investigation(self)->dict[str,Any]:
        """Record diagnostics while a failed checkpoint's observed state still exists."""
        foreground='unknown'
        running=False
        try:foreground=self.device.foreground()[:240] or 'unknown'
        except Exception:pass
        try:running=self.device.running(self.config.package) if self.platform!='Android' else bool(self.device.command('shell','pidof',self.config.package,timeout=5,check=False).stdout.strip())
        except Exception:pass
        return {'captured_at':datetime.now(timezone.utc).isoformat(),'elapsed_ms':self.elapsed_ms(),'foreground':self.redact(foreground),'app_process_running':running,'app_logs':self.capture_app_logs(6000)}

    def assess_checkpoints(self,screen:Screen,step:int,final:bool=False)->None:
        if not self.checkpoints:return
        observation={'step':step,'text':self.redact(screen.text)[:8000], 'elements':self.public_screen(screen)['elements'][:MAX_ELEMENTS]}
        self.checkpoint_observations.append(observation)
        self.checkpoint_observations=self.checkpoint_observations[-8:]
        active=[item for item in self.checkpoints if not (item['scope']=='during_run' and self.checkpoint_verdicts[item['id']]['verdict'] in {'satisfied','violated'})]
        try:
            results=evaluate_checkpoints(active,self.checkpoint_observations,self.redact(str(self.config.test_case.get('goal',''))),final)
        except ModelError as exc:
            results=[{**item,'verdict':'not_observable','confidence':0.0,'reason':self.redact(str(exc)),'evidence_steps':[],'observed':''} for item in active if final or item['scope']=='during_run']
        investigation=None
        skipped=self.skipped_after_handoff() if final else []
        for result in results:
            # Only a positive exact check: a missed classification or text_absent already cites what the screen showed.
            if skipped and result['verdict']=='violated' and result['scope']=='during_run' and result['method'] in {'text_present','text_matches','control_state'}:
                result.update(verdict='not_reached',confidence=0.0,evidence_steps=[],reason='Not tested: after the saved path stopped, the decision agent did not perform '+', '.join(skipped[:5])+'. This does not establish an app failure.')
            if result['verdict']=='violated':
                if investigation is None:investigation=self.capture_checkpoint_investigation()
                result['investigation']=investigation
            self.checkpoint_verdicts[result['id']]=self.redact_object(result)

    def skipped_after_handoff(self)->list[str]:
        """Saved actions nobody performed after replay handed over, in path order; empty when the rest of the path was done.

        A check that was never seen is a failure only when its step was really performed. An action the agent did on a
        control with another label counts as skipped: that leaves the check unproven, never passed."""
        replay=self.protocol.replay if self.protocol else {}
        if replay.get('mode')!='handed_off':return []
        remaining=self.execution['actions'][replay['stopped_at']-1:]
        # The stopped action itself ran when only its expected result was missing.
        if replay['stop_reason']=='end_mismatch':remaining=remaining[1:]
        done=[entry for entry in self.history[replay['handoff_index']:] if not entry.get('error') and not entry.get('stale')]
        skipped,position,scrolls=[],0,[]
        for action in remaining:
            operation,selector=action['operation'],action.get('selector') or {}
            if operation in {'OBSERVE','REQUIRE'} or action.get('optional'):continue
            def performed(entry):
                if operation=='SWIPE':return entry.get('operation') in {'SWIPE','SWIPE_'+action['direction'].upper()}
                if entry.get('operation')!=operation:return False
                if operation not in {'TAP','LONG_PRESS','TAP_BURST','DRAG'}:return True
                label=str(entry.get('label') or '')
                return (not selector.get('resource_id') or selector['resource_id']==entry.get('resource_id')) and (not selector.get('text') or selector['text']==label) and label.startswith(selector.get('text_starts_with') or '')
            found=next((index for index in range(position,len(done)) if performed(done[index])),None)
            target=next((value for value in selector.values() if value),'')
            name=operation+(f' {target!r}' if target else '')
            if found is None:
                # A scroll only brings the next control into view, so it matters only when no later step was reached.
                (scrolls if operation=='SWIPE' else skipped).append(name)
            else:
                position=found+1
                if operation!='SWIPE':scrolls=[]
        return skipped+scrolls

    def during_run_requirements_met(self)->bool:
        """True when the case has required during-run checkpoints and every one of them is already satisfied."""
        during=[self.checkpoint_verdicts[item['id']]['verdict'] for item in self.checkpoints if item['required'] and item['scope']=='during_run']
        return bool(during) and all(verdict=='satisfied' for verdict in during)

    def checkpoint_outcome(self)->str:
        required=[value for value in self.checkpoint_verdicts.values() if value['required']]
        if any(value['verdict']=='violated' for value in required):return 'Failed'
        if required and all(value['verdict']=='satisfied' for value in required):return 'Passed'
        return 'Inconclusive'

    def verify_result(self,screen:Screen,step:int,timings_ms:dict[str,int]|None=None)->bool:
        if self.checkpoints:
            self.verify_checkpoint_final(screen,step)
            return self.checkpoint_outcome()=='Passed'
        expected=self.config.expected_text.strip()
        observed=self.redact(screen.text)[:8000]
        matched=bool(expected and expected.casefold() in screen.text.casefold())
        status='passed' if matched else 'failed' if expected else 'inconclusive'
        self.verification={'status':status,'method':'exact_visible_text','expected_text':self.redact(expected),'observed_text':observed}
        started=time.perf_counter()
        screenshot=self.screenshot(screen,step)
        phases=dict(timings_ms or {})
        phases['screenshot_ms']=round((time.perf_counter()-started)*1000)
        self.history.append({'step':step,'elapsed_ms':self.elapsed_ms(),'operation':'VERIFY_RESULT','verification':self.verification.copy(),'screen':self.public_screen(screen),'screenshot':screenshot,'timings_ms':phases})
        return matched

    def verify_checkpoint_final(self,screen:Screen,step:int)->None:
        self.history.append({'step':step,'elapsed_ms':self.elapsed_ms(),'operation':'VERIFY_RESULT','screen':self.public_screen(screen),'screenshot':self.screenshot(screen,step)})
        self.assess_checkpoints(screen,step,True)
        self.verification={'status':self.checkpoint_outcome().lower(),'method':'checkpoint_evidence','expected_text':'; '.join(item['expected'] for item in self.checkpoints if item['required'])[:8000],'observed_text':self.redact(screen.text)[:8000]}
        self.history[-1]['verification']=self.verification.copy()

    def run(self)->dict[str,Any]:
        if self._continuation is not None:
            raise ModelError('This Scout run is paused; continue it with resume_text().')
        self._continuation=self._run_loop()
        return self._advance(start=True)

    def resume_text(self,value:str)->dict[str,Any]:
        if self._continuation is None or not self._pending_text:
            raise ModelError('This Scout run is not waiting for text input.')
        if not isinstance(value,str) or not value.strip() or len(value)>INPUT_LIMIT:
            raise ModelError(f'Text input must contain 1–{INPUT_LIMIT} characters.')
        return self._advance(value)

    def _advance(self,value:str|None=None,start:bool=False)->dict[str,Any]:
        try:
            return next(self._continuation) if start else self._continuation.send(value)
        except StopIteration as finished:
            self._continuation=None
            self._pending_text=False
            return self.finalize_evidence(finished.value) if self.execution and not self.lease_managed else finished.value

    def _save_partial_trace(self,entries:list[dict[str,Any]]|None=None)->None:
        entries=entries if entries is not None else self.history
        (self.output/'trace.json').write_text(json.dumps(entries,indent=2,ensure_ascii=False)+'\n',encoding='utf-8')
        jev_calls=[{'step':entry['step'],**entry['jev']} for entry in entries if 'jev' in entry]
        (self.output/'jev-output.json').write_text(json.dumps({'schema_version':1,'source':'Jev decision audit','case_id':self.config.test_case.get('id'),'device':self.config.serial,'calls':jev_calls},indent=2,ensure_ascii=False)+'\n',encoding='utf-8')

    def _run_loop(self)->dict[str,Any]:
        ctx=RunContext(self)
        try:
            return (yield from self.pipeline.run(ctx))
        except ExecutionBlocked as exc:
            self.stop_code=getattr(exc,'code',None)
            return self.write_result('Blocked',str(exc),ctx.screen)
        except ObservationIncomplete as exc:
            self.stop_code=getattr(exc,'code',None)
            return self.write_result('Inconclusive',str(exc),ctx.screen)
        except (DeviceError,ModelError,OSError,ValueError) as exc:
            return self.write_result('Execution error',str(exc),ctx.screen)
        finally:
            self.pipeline.teardown(ctx)

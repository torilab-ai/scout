"""Step-stage guards: checks that run before or around each decision and may stop the run."""
from __future__ import annotations
import copy
import re
import time
from ...safety import (spend_refusal, CREDENTIAL_MANAGER, DATE_OF_BIRTH_GATE, GUARD_TEXT, STORE_PACKAGE, SWIPE_INSTRUCTION, known_credential_prompt,
                        money_refusal, store_payment_sheet, store_refusal, test_payment)
from ..node import NEXT_STEP, Node, RunContext

ELEMENT_OPS=frozenset({'TAP','TYPE_TEXT','SET_VALUE'})
# Actions with no element. Some screens ignore them (Back on a finished flow, a swipe at the end of a list).
SCREEN_OPS=frozenset({'BACK','SWIPE_UP','SWIPE_DOWN'})
SCREEN_OP_NO_EFFECT_LIMIT=2
TIP_FADE_SECONDS=3


def dismiss_credential_prompt(ctx:RunContext,prompt,check_boundary:bool=False):
    """Cancel a recognized Android save-password sheet and return the following screen, or None if unrecognized."""
    agent=ctx.agent
    cancel=next((e for e in prompt.elements if e.label.casefold()=='cancel' and 'TAP' in e.operations),None)
    if not known_credential_prompt(prompt.text) or not cancel:return None
    agent.flush_screenshots()
    if agent.boundary:
        if check_boundary:agent.boundary.check(agent.device.foreground(),prompt)
        agent.boundary.authorize('TAP',cancel)
    agent.device.tap(cancel)
    return agent.device.wait_for_change(prompt,4)


# ----- before the decision ---------------------------------------------------

class StopRequest(Node):
    name='stop_request';role='guard';locked=True
    summary='Honor a stop request from the dashboard or MCP host before the next action.'
    def run(self,ctx:RunContext):
        if ctx.config.should_stop and ctx.config.should_stop():
            return ctx.finish('Inconclusive','Stopped by the dashboard before the next action.')
        return None


class TimeLimit(Node):
    name='time_limit';role='guard';locked=True
    summary='Stop with an execution error once the run time limit is exceeded.'
    def run(self,ctx:RunContext):
        agent=ctx.agent
        limit=agent.execution['timeout_seconds'] if agent.execution else agent.config.timeout_seconds
        if time.monotonic()-agent.started>limit:
            return ctx.finish('Execution error','Runner time limit reached.')
        return None


class ObserveForeground(Node):
    name='foreground';role='perception';locked=True
    summary='Read the foreground app and, under a declared app boundary, re-observe and check it.'
    provides=('foreground',)
    def run(self,ctx:RunContext):
        agent=ctx.agent
        settled,ctx.settled_foreground=ctx.settled_foreground,None
        if settled is not None:
            # Settle read the app and the screen moments ago, before its screenshot started, and no device action
            # has run since. Reading again here would queue behind that screenshot (about 0.8 s on a Galaxy S22).
            ctx.foreground=settled
            if agent.boundary:agent.boundary.check(ctx.foreground,ctx.screen)
            return
        ctx.foreground=agent.device.foreground()
        if agent.boundary:
            ctx.screen=agent.device.observe()
            agent.boundary.check(ctx.foreground,ctx.screen)


LOADING_WAIT_SECONDS=30
# Progress copy an app shows while it works: a verb in -ing ending in an ellipsis ("Creating Mio's face…", "Refining…",
# "Writing Mio's story…", "Loading..."), or a stated wait ("Usually a few seconds", "This can take a few minutes").
PROGRESS_TEXT=re.compile(r"(?:^|·\s*)[A-Z][a-z]+ing\b[^·…\n]{0,40}(?:…|\.\.\.)\s*(?=·|$)|\b(?:usually a few seconds|can take a few (?:seconds|minutes)|please wait|just a moment)\b",re.I|re.M)


def loading(screen)->bool:
    """True while the app shows nothing at all, or shows progress copy, so acting now would interrupt it."""
    if screen is None:return False
    if not screen.elements and not screen.text.strip():return True
    return bool(PROGRESS_TEXT.search(screen.text))


class LoadingWait(Node):
    name='loading_wait';role='perception';locked=True
    summary='Wait out a loading screen (no text and no controls, or progress text such as "Creating…") before the decision agent acts.'
    requires=('foreground',)
    def run(self,ctx:RunContext):
        agent=ctx.agent;screen=ctx.screen
        if not loading(screen) or ctx.foreground!=agent.config.package:return None
        # A spinner over a dimmed screen (Twomi after "Bring Mio to life") hides the whole tree, and "Creating Mio's face…"
        # still shows Back: tapping it then abandons the work. Wait up to LOADING_WAIT_SECONDS for the screen to settle.
        started=time.monotonic()
        while time.monotonic()-started<LOADING_WAIT_SECONDS:
            if ctx.config.should_stop and ctx.config.should_stop():return None
            time.sleep(1)
            fresh=agent.device.observe()
            if not loading(fresh):
                ctx.screen=fresh
                if agent.boundary:agent.boundary.check(agent.device.foreground(),fresh)
                # The settled screen is the result of the work (the face previews, the story): record it and check it
                # against the checkpoints, or the next action replaces it and the run never shows what the app made.
                agent.history.append({'step':ctx.step,'operation':'WAIT','label':'Loading screen','note':'waited for content','waited_ms':int((time.monotonic()-started)*1000),'elapsed_ms':agent.elapsed_ms(),
                                      'screen':agent.public_screen(fresh),'screenshot':agent.screenshot(fresh,ctx.step)})
                agent.assess_checkpoints(fresh,ctx.step)
                return None
        return None


class RevealNamedControl(Node):
    name='reveal_named_control';role='perception'
    summary='When a control the case\'s steps name is not on screen and never was, scroll the screen\'s areas to find it.'
    requires=('foreground',)
    MAX_LOOKS=4
    def run(self,ctx:RunContext):
        from ..look_around import look, named_controls, screen_shows, seen_in_run
        agent=ctx.agent;screen=ctx.screen
        if screen is None or ctx.foreground!=agent.config.package:return None
        looked=agent.__dict__.setdefault('_looked_screens',set())
        if screen.fingerprint in looked or len(looked)>=self.MAX_LOOKS:return None
        # Only the next control the steps name: a later one belongs to a screen the run has not reached yet.
        unseen=[label for label in named_controls(agent.config.test_case) if not seen_in_run(agent,label)]
        labels=unseen[:1] if unseen and not screen_shows(screen,unseen[0]) else []
        if not labels:return None
        looked.add(screen.fingerprint)
        found,last=look(agent,screen,ctx.step,want=lambda view:any(screen_shows(view,label) for label in labels),why='look for '+', '.join(labels)[:80])
        ctx.screen=found or last
        return None


class CredentialPrompt(Node):
    name='credential_prompt';role='guard';locked=True
    summary='Dismiss a recognized Android save-password prompt; stop on an unrecognized one.'
    requires=('foreground',)
    def run(self,ctx:RunContext):
        if ctx.foreground!=CREDENTIAL_MANAGER:return None
        agent=ctx.agent
        prompt=agent.device.observe()
        following=dismiss_credential_prompt(ctx,prompt)
        if following is None:
            return ctx.finish('Execution error','An unrecognized Android credential prompt interrupted the app.',prompt)
        ctx.screen=following
        agent.history.append({'step':ctx.step,'elapsed_ms':agent.elapsed_ms(),'operation':'DISMISS_SAVED_PASSWORD','screen':agent.public_screen(following),'screenshot':agent.screenshot(following,ctx.step)})
        return NEXT_STEP


class AppBoundary(Node):
    name='app_boundary';role='guard';locked=True
    summary='Stop when the run has left the target app without an approved external flow.'
    requires=('foreground',)
    def run(self,ctx:RunContext):
        agent=ctx.agent;foreground=ctx.foreground
        if not getattr(agent,'guards_on',True):return None  # SCOUT_GUARDS=off: the run may act in any app
        store=agent.config.allow_store_checkout and ctx.screen is not None and test_payment(ctx.screen.text)
        if agent.platform=='iOS':
            ctx.screen=agent.device.observe()
            if not agent.device.permits_foreground(foreground,ctx.screen) and not (agent.config.allow_store_checkout and test_payment(ctx.screen.text)):
                return ctx.finish('Blocked',f'External iOS flow requires a configured app boundary: foreground is {foreground or "unknown"}. Return to the target app before resuming.')
        elif not agent.boundary and foreground and foreground!=agent.config.package and not (foreground==STORE_PACKAGE and store):
            return ctx.finish('Execution error',f'App left the allowed package; foreground is {foreground}.')
        return None


class DateGate(Node):
    name='date_gate';role='action'
    summary='Complete a date-of-birth gate once with its preselected value; never guess a date.'
    requires=('foreground',)
    def run(self,ctx:RunContext):
        agent=ctx.agent
        if agent.boundary and ctx.foreground!=agent.config.package:return None
        gate_screen=agent._base_date_gate_step(ctx.screen)
        if gate_screen is None:return None
        if DATE_OF_BIRTH_GATE.search(gate_screen.text):
            return ctx.finish('Inconclusive','Date submission did not leave the date gate; stopped without retrying.',gate_screen)
        ctx.screen=gate_screen
        return NEXT_STEP


class CycleDetector(Node):
    name='cycle_detector';role='guard'
    summary='Stop after a navigation cycle repeats three times without checkpoint progress.'
    def run(self,ctx:RunContext):
        agent=ctx.agent
        cycle=agent.recent_screen_cycle(ctx.screen)
        if not cycle:return None
        reason=f'Stopped after detecting a repeated {cycle}-screen navigation cycle without assertion progress.'
        if not (agent.checkpoints and agent.during_run_requirements_met()):
            return ctx.finish('Inconclusive',reason)
        # The model kept navigating after every required during-run checkpoint held. Assess the final-scope
        # checkpoints on the settled screen, as DONE would. Only a full pass changes the outcome: a stalled run must
        # never become Failed, so otherwise the earlier verdicts are restored and the run stays Inconclusive.
        before=copy.deepcopy(agent.checkpoint_verdicts)
        final=agent.device.observe()
        if agent.boundary:agent.boundary.check(agent.device.foreground(),final)
        if agent.verify_result(final,ctx.step):
            return ctx.finish('Passed',reason+' Every required during-run checkpoint had been satisfied and the final-scope checkpoints held on the settled screen.',final)
        pending=', '.join(f"{item['id']}={agent.checkpoint_verdicts[item['id']]['verdict']}" for item in agent.checkpoints if item['required'] and item['scope']=='final')
        agent.checkpoint_verdicts=before
        if agent.verification:agent.verification['status']='inconclusive'
        return ctx.finish('Inconclusive',reason+f' Final-scope checkpoints did not all hold on the settled screen ({pending}); not treated as a failure.',final)


class TutorialGuard(Node):
    name='tutorial_guard';role='guard';locked=True
    summary='Detect a visible swipe-up instruction; stop if the instructed swipe already failed.'
    provides=('tutorial_visible',)
    def run(self,ctx:RunContext):
        ctx.tutorial_visible=bool(SWIPE_INSTRUCTION.search(ctx.screen.text))
        if ctx.tutorial_visible and ctx.agent.instruction_swipe_attempted:
            # A tip can fade out after the swipe's settle budget, so judge a fresh read, not the one taken mid-fade.
            fresh=ctx.agent.wait(ctx.screen,TIP_FADE_SECONDS)
            if ctx.agent.boundary:ctx.agent.boundary.check(ctx.agent.device.foreground(),fresh)
            ctx.screen=fresh
            ctx.tutorial_visible=bool(SWIPE_INSTRUCTION.search(fresh.text))
        if ctx.tutorial_visible and ctx.agent.instruction_swipe_attempted:
            return ctx.finish('Inconclusive','The instructed upward swipe did not advance the screen; stopped before tapping covered controls.')
        return None


# ----- after the decision ----------------------------------------------------

class TutorialGesture(Node):
    name='tutorial_gesture';role='guard';locked=True
    summary='While a swipe-up instruction is visible, allow only the instructed gesture.'
    requires=('tutorial_visible','op')
    def run(self,ctx:RunContext):
        if not ctx.tutorial_visible:return None
        if ctx.op!='SWIPE_UP':
            return ctx.finish('Inconclusive','An upward-swipe instruction is visible; stopped before tapping covered controls because its required gesture was not selected.')
        ctx.agent.instruction_swipe_attempted=True
        return None


class AuthorizeGesture(Node):
    name='authorize_gesture';role='guard';locked=True
    summary='Under a declared app boundary, re-check and authorize non-element operations.'
    requires=('op','selected')
    def run(self,ctx:RunContext):
        agent=ctx.agent
        if agent.boundary and ctx.op not in ELEMENT_OPS:
            ctx.screen=agent.device.observe();agent.boundary.check(agent.device.foreground(),ctx.screen);agent.boundary.authorize(ctx.op,ctx.selected)


class IOSAlertGuard(Node):
    name='ios_alert_guard';role='guard';locked=True
    summary='On an iOS system alert, allow only deny-style choices unless consent is authorized.'
    requires=('entry','selected')
    def run(self,ctx:RunContext):
        agent=ctx.agent;selected=ctx.selected
        if agent.platform!='iOS' or not selected or agent.config.allow_consent or not agent.device.has_alert(ctx.screen):return None
        deny=re.fullmatch(r"(?:don[’']t allow|do not allow|deny|cancel|not now|later|許可しない|キャンセル)",selected.label.strip(),re.I)
        if deny:return None
        agent.history.append(ctx.entry)
        return ctx.finish('Blocked','iOS alert requires an explicit permission choice. Authorize this run before accepting the prompt.')


class ConsentGuard(Node):
    name='consent_guard';role='guard';locked=True
    summary='Stop before legal or consent actions unless the run explicitly authorizes consent.'
    requires=('entry','selected','public')
    def run(self,ctx:RunContext):
        agent=ctx.agent;selected=ctx.selected
        if ctx.op in ELEMENT_OPS and selected and agent.consent_confirmation_required(selected.label,ctx.public['text']) and not agent.config.allow_consent:
            ctx.entry['blocked_by_safety']='explicit user confirmation required for a legal or consent action'
            agent.history.append(ctx.entry)
            return ctx.finish('Inconclusive','Stopped before a legal or consent action. Explicit user confirmation is required to proceed.')
        return None


class ConsequentialControlGuard(Node):
    name='consequential_control_guard';role='guard';locked=True
    summary=('In-app purchase, account-deletion, transfer and withdrawal controls and the store payment sheet are allowed '
             'unless the run turns them off; the store sheet only with a test payment (sandbox or test card).')
    requires=('entry','selected')
    def run(self,ctx:RunContext):
        agent=ctx.agent;selected=ctx.selected
        if not selected:return None
        ios_alert=agent.platform=='iOS' and agent.device.has_alert(ctx.screen)
        if store_payment_sheet(ctx.screen.text,ios_alert,getattr(ctx,'foreground','') or ''):
            reason=store_refusal(selected.label,ctx.screen.text,agent.config.allow_store_checkout,getattr(agent,'guards_on',True))
            if reason:
                agent.history.append(ctx.entry)
                return ctx.finish('Execution error',f'Runner stopped on the store payment sheet ({reason}): {selected.label}')
            return None
        reason=money_refusal(selected.label,agent.config.allow_purchase,agent.config.allow_delete_account,agent.config.allow_transfer)
        if reason:
            agent.history.append(ctx.entry)
            return ctx.finish('Execution error',f'Runner stopped before a consequential control ({reason}): {selected.label}')
        reason=spend_refusal(selected.label,agent.history,agent.config.spend_labels,agent.config.spend_limit) if getattr(agent,'guards_on',True) else ''
        if reason:
            agent.history.append(ctx.entry|{'error':reason});agent.stop_code='spend_not_approved'
            return ctx.finish('Blocked',f'Runner stopped before a control that spends tickets. {reason}: {selected.label}')
        return None


class RepeatGuard(Node):
    name='repeat_guard';role='guard';locked=True
    summary='Stop before repeating an action that produced no screen change: an element action after one try, Back or a swipe after two.'
    requires=('entry','selected')
    def run(self,ctx:RunContext):
        agent=ctx.agent;selected=ctx.selected;op=ctx.op
        if op in ELEMENT_OPS and selected and agent.repeated_without_progress(op,selected,ctx.screen):
            ctx.entry['blocked_by_safety']='same action repeated without an observable screen change'
            agent.history.append(ctx.entry)
            return ctx.finish('Inconclusive',f'Stopped before repeating {op} on {selected.label!r}; the prior action produced no observable screen change.')
        if op in SCREEN_OPS and agent.no_effect_count(op,ctx.screen)>=SCREEN_OP_NO_EFFECT_LIMIT:
            ctx.entry['blocked_by_safety']='same action repeated without an observable screen change'
            agent.history.append(ctx.entry)
            return ctx.finish('Inconclusive',f'Stopped before pressing {op} again; it left this screen unchanged {SCREEN_OP_NO_EFFECT_LIMIT} times in a row, so the screen ignores it.')
        return None


class EmulatorGuard(Node):
    name='emulator_guard';role='guard';locked=True
    summary='Stop when the app rejects this device as an emulator after an action.'
    def run(self,ctx:RunContext):
        if GUARD_TEXT in ctx.screen.text:
            return ctx.finish('Execution error','The app rejected this emulator before authentication.')
        return None


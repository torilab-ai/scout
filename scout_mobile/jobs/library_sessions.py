"""Bridge-owned saved-case regressions with pinned revisions and durable summaries."""
from __future__ import annotations
from datetime import datetime, timezone
import hashlib
import json
import os
import re
import threading
import time
import uuid
from urllib.parse import urlencode
from ..core.config import ROOT, getenv, load_local_env
from .dashboard_client import DashboardClient, sync_run
from ..runner import account_switch
from ..contracts import actors
from . import batch, dashboard_jobs
from ..devices.inventory import connected
from ..contracts.execution_contract import check_support, validate_authorizations
from ..judge.starting_conditions import validate_account_username
from ..contracts.validation import validate_prompt_account
from ..runner.capabilities import capabilities, negotiate_case

STORE = ROOT/'runner-output'/'.library-sessions'
MAX_ERRORS_IN_A_ROW = 3  # Then the batch pauses to let the phone recover; twice as many end it.
PAUSE_SECONDS = 30
PHONE_WAIT_SECONDS = 1800  # How long a batch waits for a disconnected phone before it gives up.
INPUT_WAIT_SECONDS = 120  # How long an unattended case may wait for text nobody is there to type.
ENDED = {'passed_over': 'The batch was stopped before this case.', 'phone_lost': 'The phone was disconnected and did not come back.',
         'repeated_errors': 'Runs kept ending with errors, so the batch stopped before this case.', 'cleanup_failed': 'The device was not left clean after another case, so the batch stopped.'}
ID = r'^[A-Za-z0-9_-]{1,80}$'
# A batch may hold a whole QC ticket file (100+ cases); the dashboard freezes FREEZE_CHUNK of them per request.
MAX_BATCH_CASES = 500
FREEZE_CHUNK = 100


def freeze_cases(client: Any, workspace_id: str, selected: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Frozen definitions of the selected cases, in order. The dashboard freezes at most FREEZE_CHUNK cases a request,
    so a larger batch (a QC ticket file of 114 cases) is frozen in parts."""
    return [case for start in range(0, len(selected), FREEZE_CHUNK)
            for case in client.request('/api/library', {'action': 'freeze', 'workspace': workspace_id, 'cases': selected[start:start + FREEZE_CHUNK],
                                                        'runner_capabilities': capabilities()})['cases']]


class Sessions:
    def __init__(self):
        self.lock=threading.RLock()
        self.items={}

    def persist(self, session):
        STORE.mkdir(parents=True,exist_ok=True)
        path=STORE/(session['session_id']+'.json')
        temporary=path.with_suffix('.tmp')
        temporary.write_text(json.dumps({k:v for k,v in session.items() if not k.startswith('_')},ensure_ascii=False),encoding='utf-8')
        temporary.replace(path)

    def publish_matrix(self, session, client):
        if session.get('kind') != 'matrix':return
        with self.lock:
            summary={k:session[k] for k in ('status','current_case_index','active_run_id','skipped_entry_ids','stop_reason','error','finished_at') if k in session}
            summary['outcomes']=[{k:r[k] for k in ('entry_id','case_id','revision','run_id','status','dashboard_run_id','runner_error','sync_error','evidence_failures') if k in r} for r in session['outcomes']]
        try:
            client.request('/api/scenario-matrices',{'action':'progress','workspace_id':session['workspace_id'],
                           'batch_id':session['request_id'],'summary':summary})
            session.pop('report_sync_error',None)
        except (ValueError,OSError):
            session['report_sync_error']='Matrix progress could not sync. Child results and frozen definitions remain local.'

    def start(self, packet, run_lock):
        request_id=packet.get('request_id')
        if not isinstance(request_id,str):raise ValueError('A UUID request_id is required for safe start retries.')
        session_id='session-'+uuid.UUID(request_id).hex
        # A prompt-supplied account is used for this run only: never fingerprinted, persisted or reported.
        account=packet.pop('test_account',None)
        if account is not None and not isinstance(account,dict):raise ValueError('test_account must be an object.')
        email,password=validate_prompt_account((account or {}).get('email',''),(account or {}).get('password',''))
        signature=hashlib.sha256(json.dumps(packet,sort_keys=True).encode()).hexdigest()
        existing=self.snapshot(session_id)
        if existing:
            if existing.get('request_signature')!=signature:
                raise ValueError('Request ID already has different settings. Use a new request ID for a new run.')
            return existing
        if packet.get('conditions_confirmed') is not True:
            raise ValueError('Review and confirm prerequisites before running. Device checks still determine whether they are met.')
        client=DashboardClient(packet['dashboard_url'])
        if not isinstance(packet.get('workspace_id'),str):raise ValueError('Workspace ID is required.')
        uuid.UUID(packet['workspace_id'])
        mode,limit,consent=packet.get('start_mode','current'),packet.get('max_steps',40),packet.get('allow_consent',True)
        purchase,delete_account,transfer,store=(packet.get(key,True) for key in ('allow_purchase','allow_delete_account','allow_transfer','allow_store_checkout'))
        if mode not in {'current','relaunch'} or type(limit) is not int or not 1<=limit<=100 or not all(type(v) is bool for v in (consent,purchase,delete_account,transfer,store)):
            raise ValueError('Invalid start mode, action limit, consent, purchase, account-deletion, transfer or store-checkout setting.')
        evidence_level=packet.get('evidence_level') or ''
        if evidence_level not in {'','standard','minimal'}:raise ValueError('Evidence level must be standard or minimal.')
        replay=packet.get('replay','heal')
        if replay not in {'heal','strict'}:raise ValueError('Replay must be heal or strict.')
        matrix_id=packet.get('matrix_id')
        if matrix_id:
            uuid.UUID(matrix_id)
            if packet.get('cases') is not None or mode!='relaunch' or type(packet.get('continue_on_failure',False)) is not bool:
                raise ValueError('Matrix runs require relaunch mode and a boolean continue_on_failure; do not also supply cases.')
            if any(type(packet.get(k)) is not int or packet[k]<1 for k in ('expected_matrix_revision','expected_case_revision')):
                raise ValueError('Review and specify the matrix and base case revisions before running.')
            preview=client.request('/api/scenario-matrices?'+urlencode({'workspace':packet['workspace_id'],'id':matrix_id}))
            cases=[preview['case']]
        else:
            selected=packet.get('cases')
            if not isinstance(selected,list) or not 1<=len(selected)<=MAX_BATCH_CASES:
                raise ValueError(f'Select 1–{MAX_BATCH_CASES} saved cases in execution order.')
            cases=freeze_cases(client,packet['workspace_id'],selected)
        platform=cases[0]['platform']
        def valid_app(c):
            if platform=='Web':
                from ..devices.web_device import case_target
                try:return bool(case_target(c['app_id'])[0])
                except ValueError:return False
            return bool(re.fullmatch(r'[A-Za-z0-9_.]{3,240}',c['app_id']))
        if any(c['platform']!=platform or not valid_app(c) for c in cases):
            raise ValueError('Select one platform and set an app package, bundle ID or Web start URL on every case.')
        keep_going=packet.get('keep_going',bool(packet.get('actor_plan')))
        ticket_limit=packet.get('ticket_limit')
        if type(keep_going) is not bool or (keep_going and matrix_id):raise ValueError('keep_going must be true or false, and does not apply to a matrix.')
        if ticket_limit is not None and (type(ticket_limit) is not int or not 0<=ticket_limit<=1000):raise ValueError('ticket_limit must be 0-1000.')
        if keep_going and (free:=batch.free_bytes())<batch.MIN_FREE_BYTES:
            raise ValueError(f'This computer has {free/1024**3:.1f} GB free and a batch needs {batch.MIN_FREE_BYTES/1024**3:.0f} GB. Free some space, then start again.')
        left_out=packet.get('left_out') or []
        if not isinstance(left_out,list) or not all(isinstance(i,dict) and set(i)=={'case_id','title','why'} and all(isinstance(v,str) for v in i.values()) for i in left_out):raise ValueError('left_out must list case_id, title and why.')
        left_out=[{**i,'why':i['why'][:500]} for i in left_out]
        actor_plan=self.read_actor_plan(packet.get('actor_plan'),cases)
        if actor_plan:
            load_local_env()  # Logins may have been added after the bridge started.
            if email or packet.get('account_username') or matrix_id:raise ValueError('An actor run takes its accounts from the plan.')
            if mode!='relaunch':raise ValueError('Actor runs need relaunch mode.')
            if any(not account_switch.supported(platform,c['app_id']) for c in cases):
                raise ValueError('Scout can switch accounts only in the Twomi Android UAT app. Use run_test_suite and sign in by hand.')
        account_username=validate_account_username(packet.get('account_username') or '')
        grants=packet.get('authorizations') or {}
        if not isinstance(grants,dict):raise ValueError('Authorizations must be a per-case-ID mapping.')
        if set(grants)-{c['id'] for c in cases}:raise ValueError('Authorizations refer to an unselected case.')
        refused=actors.over_limit(cases,ticket_limit) if ticket_limit is not None else {}
        for c in cases:
            try:
                execution=check_support(c,platform,getenv('SCOUT_ANDROID_DRIVER') or 'appium')
                negotiate_case(c,execution,packet.get('client_capabilities'))
                validate_authorizations(grants.get(c['id']),execution)
            except ValueError as exc:
                if not keep_going:raise
                refused[c['id']]=str(exc)[:500]
        if refused:
            # One case that cannot run is set aside; the rest of the batch still starts.
            left_out+=[{'case_id':c['id'],'title':c['title'],'why':refused[c['id']]} for c in cases if c['id'] in refused]
            cases=[c for c in cases if c['id'] not in refused]
            actor_plan=[{**g,'case_ids':ids} for g in actor_plan if (ids:=[i for i in g['case_ids'] if i not in refused])]
            if not cases:raise ValueError('No case can run. '+left_out[0]['why'])
        serial=packet.get('serial') or ('web' if platform=='Web' else None)
        if not isinstance(serial,str) or serial not in connected(platform,getenv('ADB_PATH') or 'adb'):
            raise ValueError('Choose an authorized connected device for this platform. Never guess when several devices are available.')
        # A function picks this platform's lock, so an Android and an iOS session can run at the same time.
        if callable(run_lock):run_lock=run_lock(platform)
        if not run_lock.acquire(blocking=False):
            raise ValueError(f'Another {platform} run or regression is active. Wait for it to finish.')
        session=None
        try:
            matrix=None
            if matrix_id:
                matrix=client.request('/api/scenario-matrices',{'action':'freeze','runner_capabilities':capabilities(),'workspace_id':packet['workspace_id'],
                    'matrix_id':matrix_id,'batch_id':request_id,'request_signature':signature,
                    'expected_revision':packet['expected_matrix_revision'],'expected_case_revision':packet['expected_case_revision'],
                    **({'variant_ids':packet['variant_ids']} if packet.get('variant_ids') is not None else {}),
                    'settings':{'serial':serial,'max_steps':limit,'start_mode':mode,'allow_consent':consent,
                                'continue_on_failure':packet.get('continue_on_failure',False),'conditions_confirmed':True}})
                cases=matrix['cases']
                for c in cases:
                    execution=check_support(c,platform,getenv('SCOUT_ANDROID_DRIVER') or 'appium')
                    negotiate_case(c,execution,packet.get('client_capabilities'));validate_authorizations(grants.get(c['id']),execution)
            session={'session_id':session_id,'workspace_id':packet['workspace_id'],'dashboard_url':client.url,
                     'request_id':request_id,'request_signature':signature,'kind':'matrix' if matrix else 'regression',
                     'status':'running','started_at':datetime.now(timezone.utc).isoformat(),'serial':serial,
                     'start_mode':mode,'cases':[{'id':c['id'],'revision':c['revision'],'title':c['title'],
                                              'entry_id':c.get('matrix',{}).get('variant_id',c['id']),
                                              'variant_label':c.get('matrix',{}).get('variant_label','')} for c in cases],
                     'total_cases':len(cases),'current_case_index':0,'active_run_id':None,'outcomes':[],
                     'max_steps':limit,'allow_consent':consent,'allow_purchase':purchase,'allow_delete_account':delete_account,'allow_transfer':transfer,'allow_store_checkout':store,'replay':replay,'conditions_confirmed':True,'authorizations':grants,'account_username':account_username,'evidence_level':evidence_level,
                     'continue_on_failure':packet.get('continue_on_failure',False) if matrix else keep_going,
                     'keep_going':keep_going,'ticket_limit':ticket_limit,'left_out':left_out,'waiting_for':None,
                     'actor_plan':actor_plan,'account_checks':[],'held':[],
                     'skipped_case_ids':[],'skipped_entry_ids':[],'account_source':'prompt' if email else 'local',
                     '_stop':threading.Event(),'_client':client,'_account':(email,password) if email else None}
            if matrix:session.update(matrix_id=matrix_id,matrix_revision=matrix['matrix_revision'],matrix_name=matrix['matrix_name'])
            with self.lock:
                for key in list(self.items):
                    if len(self.items)<100:break
                    if self.items[key]['status'] not in {'running','awaiting_input','stopping'}:
                        del self.items[key]
                self.items[session_id]=session
                self.persist(session)
            threading.Thread(target=self.worker,args=(session,cases,client,mode,limit,consent,run_lock),daemon=True).start()
        except Exception:
            with self.lock:
                self.items.pop(session_id,None)
            run_lock.release()
            raise
        return self.snapshot(session_id)

    @staticmethod
    def read_actor_plan(plan,cases):
        """Groups of {actor, username, case_ids} that cover the cases exactly, in order. No credentials."""
        if plan is None:return []
        if not isinstance(plan,list) or not plan or not all(isinstance(g,dict) and set(g)=={'actor','username','case_ids'} and isinstance(g['case_ids'],list) and g['case_ids'] for g in plan):
            raise ValueError('actor_plan must be a list of actor, username and case_ids.')
        for group in plan:
            if not isinstance(group['actor'],str) or not re.fullmatch(r'[a-z][a-z0-9_]{0,39}',group['actor']):raise ValueError('actor_plan names an invalid actor.')
            if group['username'] is not None and not validate_account_username(group['username']):raise ValueError('actor_plan needs a username, or null for signed out.')
        if [i for g in plan for i in g['case_ids']]!=[c['id'] for c in cases]:
            raise ValueError('actor_plan must cover the selected cases in the same order.')
        return plan

    def unrun_reasons(self,session,cases):
        """Why each case without a result did not run. Outside a batch, the case that stopped the suite is the reason."""
        reasons={i['case_id']:i['why'] for i in session.get('left_out',[])}
        last=session['outcomes'][-1] if session['outcomes'] else {}
        title=next((c['title'] for c in cases if c['id']==last.get('case_id')),'')
        why={'starting_conditions_blocked':'was blocked','runner_error':'had a runner error','sync_failed':'could not be saved'}.get(session.get('stop_reason'),'did not pass')
        cause=(ENDED[session['stop_reason']] if session.get('stop_reason') in ENDED else 'the suite was stopped before reaching this case.' if session['status']=='stopped'
               else 'the suite ended with an error before reaching this case.' if session['status']=='error' else f'the suite stopped because "{title}" {why} before reaching this case.')
        for case_id in session.get('skipped_case_ids') or []:
            held=next((h['why'] for h in session.get('held',[]) if case_id in h['case_ids']),None)
            reasons[case_id]=session.get('not_started',{}).get(case_id) or (f'the account was not ready. {held}' if held else cause)
        return reasons

    def explain_skipped(self,session,cases,client):
        """Note on each case that has never run why this suite did not run it. Never fails the session."""
        if session['kind']=='matrix':return
        for case_id,why in self.unrun_reasons(session,cases).items():
            try:batch.note_not_run(client,session['workspace_id'],case_id,why)
            except (OSError,ValueError,KeyError,TypeError,AttributeError):continue

    def phone_present(self,session,platform):
        try:return session['serial'] in connected(platform,getenv('ADB_PATH') or 'adb')
        except Exception:return False  # A failing device tool means the same as no device.

    def may_have_spent(self,case,run_id):
        """A stated cost is known; without one, look at what the run really tapped."""
        if case.get('sandbox'):return False
        labels=[re.compile(p,re.I) for p in actors.spend_labels(case['app_id'])]
        steps=(dashboard_jobs.snapshot(run_id) or {}).get('steps',[])
        return bool(actors.case_conditions(case,[])['spends']) or any(p.search(str(step.get('label') or '')) for p in labels for step in steps)

    def wait_for_phone(self,session,platform):
        """True when the device is connected. A batch waits for one that was unplugged and then carries on."""
        deadline=time.monotonic()+PHONE_WAIT_SECONDS
        while True:
            present=self.phone_present(session,platform)
            if present or session['_stop'].is_set() or time.monotonic()>=deadline:break
            if not session['waiting_for']:
                with self.lock:
                    session['waiting_for']='The phone is disconnected. Reconnect it; the batch continues by itself.';self.persist(session)
            session['_stop'].wait(min(5,PHONE_WAIT_SECONDS))
        if session['waiting_for']:
            with self.lock:
                session['waiting_for']=None;self.persist(session)
        return present

    def hold(self,session,group,case_id,why=''):
        """Leave a case out because its account is not ready; the other actors still run."""
        with self.lock:
            entry=next((h for h in session['held'] if h['actor']==group['actor'] and h['username']==group['username']),None)
            if entry is None:
                entry={'actor':group['actor'],'username':group['username'],'why':why,'case_ids':[]};session['held'].append(entry)
            entry['case_ids'].append(case_id)
            self.persist(session)

    def run_cases(self,session,queue,total,client,mode,limit,consent,retry=False):
        """Run (index, case) pairs in order. Returns False when something ended the whole session."""
        keep_going=session.get('keep_going',False)
        groups={i:g for g in session.get('actor_plan') or [] for i in g['case_ids']}
        errors=0  # Execution errors in a row.
        ready=None  # The group whose account is known to be on the phone; None means check again.
        account_check=None
        relaunch=retry
        queue=list(queue);lost=set()  # Cases already run again once because the phone dropped during them.
        position=0
        while position<len(queue):
            index,case=queue[position];position+=1
            if session['_stop'].is_set():return False
            if keep_going and not self.wait_for_phone(session,case['platform']):
                if not session['_stop'].is_set():session['stop_reason']='phone_lost'
                return False
            group=groups.get(case['id'])
            if group and any(h['actor']==group['actor'] and h['username']==group['username'] for h in session['held']):
                self.hold(session,group,case['id']);continue
            # Resolved logins live under an underscore key, so persist() never writes credentials to disk.
            creds=session.setdefault('_creds',{})
            if group and group is not ready:
                from ..devices.appium_device import release_parked
                release_parked(session['serial'])
                key=(group['actor'],group['username'])
                if key not in creds:creds[key]=account_switch.credentials(group['actor'],group['username'])
                any_login=account_switch.any_login_possible(session['actor_plan'])
                check=account_switch.ensure_account(case['platform'],case['app_id'],session['serial'],getenv('ADB_PATH') or 'adb',group['actor'],group['username'],any_login,account=creds[key])
                with self.lock:
                    session['account_checks'].append(check);self.persist(session)
                if not check['ok']:
                    self.hold(session,group,case['id'],check['why']);continue
                ready=group;account_check=(check['run_id'],)
            # The approved limit covers the cost the case states; a case that states none may not spend at all.
            spends=actors.case_conditions(case,[])['spends']
            spend=None if session.get('ticket_limit') is None or case.get('sandbox') else (spends,tuple(actors.spend_labels(case['app_id'])))
            with self.lock:
                if session['_stop'].is_set():return False
                try:
                    run_id=dashboard_jobs.start({'case':case,'serial':session['serial'],'start_mode':'relaunch' if relaunch else mode,
                                            'max_steps':limit,'allow_consent':consent,'allow_purchase':session.get('allow_purchase',True),'allow_delete_account':session.get('allow_delete_account',True),'allow_transfer':session.get('allow_transfer',True),'allow_store_checkout':session.get('allow_store_checkout',True),'replay':session.get('replay','heal'),'conditions_confirmed':True,
                                            'retain_saved_case':True,'client_capabilities':capabilities(case['platform'],getenv('SCOUT_ANDROID_DRIVER') or 'appium'),'authorizations':session.get('authorizations',{}).get(case['id']),'account_username':(group['username'] or '') if group else session.get('account_username',''),
                                            'evidence_level':session.get('evidence_level',''),'_park_session':index<total-1,
                                            '_account_check':account_check if group else None,'_spend':spend,'_auto_text':keep_going and bool(getenv('TEXT_MODEL_API_KEY')),
                                            '_account':creds.get((group['actor'],group['username'])) if group else session.get('_account')},threading.Lock())
                except (OSError,ValueError) as exc:
                    if not keep_going:raise
                    session.setdefault('not_started',{})[case['id']]=str(exc)[:500];self.persist(session);continue
                session.update(current_case_index=index,active_run_id=run_id)
                self.persist(session)
            self.publish_matrix(session,client)
            last_status=None
            asked=None  # When the case started waiting for text.
            while True:
                job=dashboard_jobs.snapshot(run_id)
                if not job:
                    raise ValueError('The active run disappeared. Completed results remain in runner-output.')
                with self.lock:
                    session['status']='stopping' if session['_stop'].is_set() else job['status'] if job['status'] in {'running','awaiting_input'} else 'running'
                if session['status']!=last_status:
                    last_status=session['status']
                    self.publish_matrix(session,client)
                asked=None if job['status']!='awaiting_input' else asked or time.monotonic()
                unanswered=keep_going and asked is not None and time.monotonic()-asked>=INPUT_WAIT_SECONDS
                if (session['_stop'].is_set() or unanswered) and job['status'] in {'running','awaiting_input'}:
                    try:dashboard_jobs.respond(run_id,None,True)
                    except ValueError:pass
                if job['status'] in {'completed','error'} and job.get('cleanup_complete',True):
                    break
                time.sleep(0.4)
            result=job.get('result',{})
            outcome={'case_id':case['id'],'entry_id':case.get('matrix',{}).get('variant_id',case['id']),'revision':case['revision'],'run_id':run_id,
                     'status':result.get('status','Execution error')}
            if code:='needs_input' if unanswered else result.get('reason_code'):outcome['reason_code']=code
            if job['status']=='error':
                outcome['runner_error']=job.get('error','Runner failed.')
            else:
                try:outcome.update(sync_run(client,run_id,session['workspace_id']))
                except (OSError,ValueError,KeyError):
                    outcome['sync_error']='Result retained locally. Retry sync_run_result for this run.'
            if group and account_switch.may_change_account(job.get('steps',[])):ready=None
            # A phone that dropped during the case says nothing about the app: wait for it and run the case again, once,
            # unless it may already have spent tickets.
            dropped=keep_going and outcome['status']=='Execution error' and case['id'] not in lost and not self.phone_present(session,case['platform'])
            if dropped:
                lost.add(case['id']);outcome.update(phone_dropped=True,reason_code='phone_dropped')
            unclean=bool(job.get('cleanup_error') or result.get('cleanup_failed'))
            if job.get('cleanup_error'):
                outcome['runner_error']=job['cleanup_error']
            if keep_going and outcome['status']=='Passed' and not outcome.get('sync_error'):
                try:why=batch.save_path(client,case,run_id,group['actor'] if group else '')
                except (OSError,ValueError,KeyError,TypeError) as exc:why=str(exc)[:300]
                outcome['path_saved']=not why
                if why and not (case.get('execution') or {}).get('actions'):outcome['path_not_saved']=why
            with self.lock:
                earlier=next((i for i,row in enumerate(session['outcomes']) if row['entry_id']==outcome['entry_id']),None)
                if earlier is None:session['outcomes'].append(outcome)
                else:session['outcomes'][earlier]={**outcome,'first_run_id':session['outcomes'][earlier]['run_id']}
                self.persist(session)
            self.publish_matrix(session,client)
            network_invalid=session['kind']=='matrix' and result.get('sandbox',{}).get('status')!='satisfied'
            if keep_going:
                if unclean:
                    session['stop_reason']='cleanup_failed';return False
                if dropped:
                    from ..devices.appium_device import release_parked
                    release_parked(session['serial']);ready=None;relaunch=True
                    if not self.wait_for_phone(session,case['platform']):
                        if not session['_stop'].is_set():session['stop_reason']='phone_lost'
                        return False
                    if not self.may_have_spent(case,run_id):queue.insert(position,(index,case))
                    continue
                relaunch=outcome['status']!='Passed'
                errors=errors+1 if outcome['status']=='Execution error' else 0
                if outcome['status']=='Execution error':ready=None
                if errors>=2*MAX_ERRORS_IN_A_ROW:
                    session['stop_reason']='repeated_errors';return False
                if errors==MAX_ERRORS_IN_A_ROW:
                    # The device session may be broken rather than the cases: drop it and give the phone a moment.
                    from ..devices.appium_device import release_parked
                    release_parked(session['serial']);session['_stop'].wait(PAUSE_SECONDS)
                continue
            if outcome.get('sync_error') or outcome.get('runner_error') or outcome['status'] in {'Execution error','Blocked'} or network_invalid or (outcome['status']!='Passed' and not session['continue_on_failure']):
                session['stop_reason']='sync_failed' if outcome.get('sync_error') else 'runner_error' if outcome.get('runner_error') or outcome['status']=='Execution error' else 'starting_conditions_blocked' if outcome['status']=='Blocked' else 'sandbox_unverified' if network_invalid else 'non_passing_case'
                return False
        return True

    def second_attempts(self,session,cases):
        """Cases a batch tries once more, after the rest: unclear results, and accounts that could not be put in place."""
        rows={row['case_id']:row for row in session['outcomes']}
        held={i for h in session['held'] for i in h['case_ids']}
        with self.lock:session['held']=[]
        spent=lambda case:self.may_have_spent(case,rows[case['id']]['run_id'])
        return [(index,case) for index,case in enumerate(cases) if case['id'] in held or case['id'] in session.get('not_started',{}) or
                (case['id'] in rows and batch.worth_retrying(rows[case['id']],spent(case)))]

    def finish(self,session,cases,status,error=''):
        with self.lock:
            entry=lambda c:c.get('matrix',{}).get('variant_id',c['id'])
            completed={row['entry_id'] for row in session['outcomes']}
            session.update(status=status,finished_at=datetime.now(timezone.utc).isoformat(),
                           skipped_case_ids=[c['id'] for c in cases if entry(c) not in completed],
                           skipped_entry_ids=[entry(c) for c in cases if entry(c) not in completed])
            if error:session['error']=error
            if session.get('keep_going'):
                left=[{'id':i['case_id'],'title':i['title']} for i in session['left_out']]
                session['report']=batch.report([*cases,*left],session['outcomes'],self.unrun_reasons(session,cases))
            self.persist(session)

    def worker(self,session,cases,client,mode,limit,consent,run_lock):
        try:
            self.publish_matrix(session,client)
            finished=self.run_cases(session,list(enumerate(cases)),len(cases),client,mode,limit,consent)
            if session.get('keep_going'):
                if finished and (again:=self.second_attempts(session,cases)):
                    self.run_cases(session,again,len(cases),client,mode,limit,consent,retry=True)
                for row in session['outcomes']:
                    if not row.get('sync_error'):continue
                    try:
                        row.update(sync_run(client,row['run_id'],session['workspace_id']));row.pop('sync_error')
                    except (OSError,ValueError,KeyError):pass
            self.finish(session,cases,'stopped' if session['_stop'].is_set() else 'completed')
        except Exception as exc:
            self.finish(session,cases,'error',str(exc)[:500])
        finally:
            try:
                from ..devices.appium_device import release_parked
                release_parked(session['serial'])
            except Exception:
                pass  # A parked session also expires on its own.
            self.explain_skipped(session,cases,client)
            try:
                self.publish_matrix(session,client)
                with self.lock:self.persist(session)
            except (OSError,ValueError):
                pass
            active=session.get('active_run_id')
            if active:
                job=dashboard_jobs.snapshot(active)
                if job and not job.get('cleanup_complete',True):
                    try:dashboard_jobs.respond(active,None,True)
                    except ValueError:pass
                    while not (dashboard_jobs.snapshot(active) or {}).get('cleanup_complete',True):
                        time.sleep(0.4)
            run_lock.release()

    def snapshot(self,session_id):
        if not re.fullmatch(ID,session_id):
            raise ValueError('Invalid session ID.')
        with self.lock:
            session=self.items.get(session_id)
            if session:
                value=json.loads(json.dumps({k:v for k,v in session.items() if not k.startswith('_')}))
            else:
                path=STORE/(session_id+'.json')
                if not path.is_file():
                    return None
                value=json.loads(path.read_text())
                if value['status'] in {'running','awaiting_input','stopping'}:
                    value.update(status='interrupted',error='The bridge restarted. Completed child results can be synced; execution is not resumed automatically.')
                    value['skipped_case_ids']=[c['id'] for c in value['cases'] if c['id'] not in {row['case_id'] for row in value['outcomes']}]
                    if value.get('kind')=='matrix':
                        value['skipped_entry_ids']=[c['entry_id'] for c in value['cases'] if c['entry_id'] not in {r['entry_id'] for r in value['outcomes']}]
                        self.publish_matrix(value,DashboardClient(value['dashboard_url']))
                        self.persist(value)
        if value.get('active_run_id'):
            job=dashboard_jobs.snapshot(value['active_run_id'])
            if job:
                value.update(steps=job.get('steps',[])[-20:],checkpoint_results=job.get('checkpoint_results',[]),
                             starting_condition_results=job.get('starting_condition_results',[]),
                             text_request=job.get('text_request') if value['status']=='awaiting_input' else None)
                last=value['steps'][-1] if value['steps'] else {}
                value['latest_screenshot']={'run_id':value['active_run_id'],'filename':last['screenshot']} if last.get('screenshot') else None
        return value

    def respond(self,session_id,text=None,stop=False):
        with self.lock:
            session=self.items.get(session_id)
            if not session or session['status'] not in {'running','awaiting_input','stopping'}:
                raise ValueError('Session is no longer active. Interrupted sessions cannot be resumed.')
            if stop:
                session['_stop'].set()
                session['status']='stopping'
                self.persist(session)
            if session['active_run_id']:
                try:dashboard_jobs.respond(session['active_run_id'],text,stop)
                except ValueError:
                    if not stop:raise
            elif not stop:
                raise ValueError('The session is not waiting for input.')
        return {'accepted':True,'session_id':session_id,'stop_requested':stop}

    def stop_active(self):
        with self.lock:
            for session in self.items.values():
                if session['status'] in {'running','awaiting_input','stopping'}:
                    self.respond(session['session_id'],stop=True)


SESSIONS=Sessions()

'use client';
import { useState } from 'react';
import { Button } from '@/components/ui/button';
import { ExpandRow, VerdictChip } from './studio-ui';
import type { Checkpoint, CheckpointResult, CheckpointReview, Evidence, ReviewNote, Run } from '@/lib/contracts';
export function checkpointResults(run: Run): CheckpointResult[] { return [...(run.trace || [])].reverse().find(step => step.checkpoint_results)?.checkpoint_results || []; }
export function CheckpointEditor({ value, onChange }: { value: Checkpoint[]; onChange: (value: Checkpoint[]) => void }) {
    function update(index: number, patch: Partial<Checkpoint>) { onChange(value.map((item, i) => i === index ? { ...item, ...patch } : item)); }
    return <section className="checkpoint-editor"><header><h3>Verification checkpoints</h3><Button type="button" size="sm" variant="outline" disabled={value.length >= 12} onClick={() => { let n = value.length + 1; while (value.some(item => item.id === `check_${n}`)) n++; onChange([...value, { id: `check_${n}`, expected: '', required: true, scope: 'final', method: 'classification' }]); }}>Add checkpoint</Button></header><p>Define observable acceptance criteria. During run means seen at least once; final screen means checked at completion. Checkpoints replace the legacy text assertion when supplied.</p>{value.map((item, index) => <div className="checkpoint-edit" key={index}><div className="checkpoint-edit-row"><label>ID<input required pattern="[A-Za-z0-9_-]{1,40}" maxLength={40} value={item.id} onChange={e => update(index, { id: e.target.value })}/></label><label>When<select value={item.scope} onChange={e => update(index, { scope: e.target.value as Checkpoint['scope'] })}><option value="during_run">During run</option><option value="final">Final screen</option></select></label><label>Method<select value={item.method} onChange={e => update(index, { method: e.target.value as Checkpoint['method'], state: e.target.value === 'control_state' ? 'enabled' : undefined })}><option value="classification">Jev classification</option><option value="text_present">Text present</option><option value="text_absent">Text absent</option><option value="text_matches">Text matches pattern</option><option value="control_state">Control state</option></select></label>{item.method === 'control_state' ? <label>State<select value={item.state || 'enabled'} onChange={e => update(index, { state: e.target.value as Checkpoint['state'], ...(e.target.value === 'absent' ? { scope: 'final' as const } : {}) })}><option value="enabled">Enabled</option><option value="disabled">Disabled</option><option value="checked">Checked</option><option value="unchecked">Unchecked</option><option value="absent">Not shown</option></select></label> : null}</div><label>{item.method === 'classification' ? 'Expected observable behavior' : 'Literal text'}<textarea required maxLength={1000} value={item.expected} onChange={e => update(index, { expected: e.target.value })}/></label><div className="checkpoint-edit-row"><label className="checkpoint-required"><input type="checkbox" checked={item.required} onChange={e => update(index, { required: e.target.checked })}/>Required for pass</label><Button type="button" size="sm" variant="ghost" onClick={() => onChange(value.filter((_, i) => i !== index))}>Remove</Button></div></div>)}</section>;
}
type ReviewDecision = 'accept' | 'dispute';
function ReviewControls({ item, run, reviews, onReview }: { item: CheckpointResult; run: Run; reviews: CheckpointReview[]; onReview: (item: CheckpointResult, decision: ReviewDecision, explanation: string) => Promise<void> }) {
    const [decision, setDecision] = useState<ReviewDecision>('accept');
    const [explanation, setExplanation] = useState('');
    const [saving, setSaving] = useState(false);
    const [error, setError] = useState('');
    const history = reviews.filter(review => review.run_id === run.id && review.checkpoint_id === item.id).sort((a,b) => b.created.localeCompare(a.created));
    async function save(event: React.FormEvent) { event.preventDefault(); setSaving(true); setError(''); try { await onReview(item, decision, explanation.trim()); setExplanation(''); } catch (error) { setError((error as Error).message); } finally { setSaving(false); } }
    return <div className="checkpoint-review"><div className="checkpoint-review-heading"><b>Human review</b><span>{history[0] ? `${history[0].decision === 'accept' ? 'Accepted' : 'Disputed'} · ${new Date(history[0].created).toLocaleString()}` : 'Not reviewed'}</span></div><p>Jev’s {item.verdict.replaceAll('_', ' ')} verdict and the saved run outcome remain unchanged.</p>{history.length > 0 && <details><summary>Review history · {history.length}</summary>{history.map(review => <div key={review.id} className="checkpoint-review-entry"><b>{review.decision === 'accept' ? 'Accepted' : 'Disputed'} Jev’s {review.original_verdict.replaceAll('_',' ')} verdict</b><time>{new Date(review.created).toLocaleString()}</time><p>{review.explanation}</p></div>)}</details>}<form onSubmit={save}><label>Decision<select aria-label={`Review decision for ${item.id}`} value={decision} onChange={event => setDecision(event.target.value as ReviewDecision)}><option value="accept">Accept Jev’s verdict</option><option value="dispute">Dispute Jev’s verdict</option></select></label><label>Why<textarea aria-label={`Review explanation for ${item.id}`} required minLength={1} maxLength={2000} value={explanation} onChange={event => setExplanation(event.target.value)} placeholder="Explain what the evidence does or does not prove…"/></label><Button type="submit" size="sm" disabled={saving || !explanation.trim()}>{saving ? 'Saving…' : 'Save review'}</Button></form>{error && <p className="form-error" role="alert">{error}</p>}</div>;
}
function Investigation({ item, run, files, onEvidence }: { item: CheckpointResult; run: Run; files: Evidence[]; onEvidence?: (file: Evidence) => void }) {
    const snapshot = item.investigation;
    const cited = item.evidence_steps[0];
    const nearby = cited == null ? [] : run.trace.filter(step => Math.abs(step.step - cited) <= 2 && step.operation !== 'VERIFY_CHECKPOINTS');
    const details = run.device_info || {};
    const appLogs = snapshot?.app_logs || run.app_logs || '';
    const logSource = snapshot?.app_logs ? 'At checkpoint' : run.app_logs ? 'End of run' : 'Unavailable';
    const ios = run.snapshot.platform === 'iOS' || Boolean(details.ios_version);
    const web = run.snapshot.platform === 'Web';
    const osLabel = web ? 'Browser' : ios ? 'iOS' : 'Android';
    const osVersion = web ? details.browser : ios ? details.ios_version : details.android_version;
    const signals = [snapshot && snapshot.foreground !== 'unknown' && details.package && snapshot.foreground !== details.package ? `Foreground package differs from ${details.package}. Check whether the app exited or navigation changed.` : '', snapshot && !snapshot.app_process_running ? 'The app process was not found at this checkpoint. Inspect the crash and runner sequence.' : '', /FATAL EXCEPTION|\bANR\b|Process .* died|Terminating app due to|EXC_(BAD_ACCESS|CRASH)|\bjetsam\b/i.test(appLogs) ? 'The captured app logs contain a possible crash or ANR signal.' : '', snapshot?.app_process_running && (!details.package || snapshot.foreground === details.package) ? 'The expected app process was running when Jev marked this checkpoint violated.' : ''].filter(Boolean);
    return <details className="checkpoint-investigation"><summary>Investigate failure</summary><p>Evidence around the checkpoint. Use the screen, actions, app logs, and device state together before deciding whether this is an app defect or a runner issue.</p><dl><div><dt>Foreground app</dt><dd>{snapshot?.foreground || 'Not captured'}</dd></div><div><dt>App process</dt><dd>{snapshot ? snapshot.app_process_running ? 'Running' : 'Not found' : 'Not captured'}</dd></div><div><dt>Device</dt><dd>{[details.manufacturer, details.model].filter(Boolean).join(' ') || run.device}</dd></div><div><dt>{osLabel} / app</dt><dd>{osVersion ? `${osLabel} ${osVersion}` : `Unknown ${osLabel}`} · {details.app_version || run.build}</dd></div><div><dt>Captured</dt><dd>{snapshot?.captured_at ? new Date(snapshot.captured_at).toLocaleString() : 'No checkpoint-time snapshot'}</dd></div></dl><h4>Investigation signals</h4>{signals.length ? <ul>{signals.map(signal => <li key={signal}>{signal}</li>)}</ul> : <p>No process or crash signal was captured. Review the screen and actions below.</p>}<h4>Nearby runner actions</h4>{nearby.length ? <ul>{nearby.map(step => { const file = files.find(file => file.name === step.screenshot); return <li key={step.step}>Step {step.step + 1} · {step.operation}{step.label ? ` · ${step.label}` : ''} {file && onEvidence && <button type="button" onClick={() => onEvidence(file)}>View screenshot</button>}</li>; })}</ul> : <p>No nearby actions were saved.</p>}<h4>{osLabel} app logs · {logSource}</h4>{appLogs ? <pre>{appLogs}</pre> : <p>No app process logs were captured.</p>}<small>{snapshot?.app_logs ? 'This log excerpt was captured when Jev marked the checkpoint violated.' : run.app_logs ? 'These logs were captured at the end of the run; they may not show the failure moment.' : 'Older runs and closed app processes may have no logs.'}</small></details>;
}
// Say what should be true, so a check reads the same whatever its verdict. "Not there" checks must not look like "there" checks.
const STATE_WORDS = { enabled: 'be enabled', disabled: 'be disabled', checked: 'be selected', unchecked: 'not be selected', absent: 'not be shown' } as const;
// Driver checks limited to one row keep that row's text only in their reason: … next to 'Cover frame 1'.
export function checkpointSentence(item: Checkpoint & { reason?: string }): string {
    const near = /next to '(.+?)'(?:\.|$)/.exec(item.reason || '')?.[1];
    const place = near ? `next to “${near}”` : 'on screen';
    switch (item.method) {
        case 'text_present': return `“${item.expected}” should be ${place}`;
        case 'text_absent': return `“${item.expected}” should not be ${place}`;
        case 'text_matches': return `Text matching the pattern ${item.expected} should be ${place}`;
        case 'control_state': return `“${item.expected}” should ${item.state ? STATE_WORDS[item.state] : 'be in the expected state'}`;
        default: return item.expected;
    }
}
// The ID usually says when or why ("save_enabled_after_edit"); generated IDs such as check_1 say nothing.
function checkpointContext(item: CheckpointResult, evaluated: boolean): string {
    const name = /^(check|expected|copy)_\d+$/.test(item.id) ? '' : item.id.replace(/[_-]+/g, ' ').replace(/^./, letter => letter.toUpperCase());
    const when = item.scope === 'final' ? 'last screen' : evaluated && item.evidence_steps.length ? `step ${item.evidence_steps[0] + 1}` : 'during the run';
    const judge = evaluated && item.method === 'classification' && ['satisfied', 'violated'].includes(item.verdict) ? `judged by AI, ${Math.round(item.confidence * 100)}% sure` : '';
    return [name, when, judge].filter(Boolean).join(' · ');
}
const VERDICT_WORDS = { satisfied: 'Met', violated: 'Not met', not_observable: 'Couldn’t tell', not_reached: 'Not reached' } as const;
const VERDICT_TONE = { satisfied: 'good', violated: 'bad', not_observable: 'warn', not_reached: 'neutral' } as const;
// The runner's own reason, without the checkpoint list and codes it appends for the log.
export function runReason(run: Run): string {
    return run.notes.split(/ (?:Checkpoints:|Verified account:|Reason code:)/)[0].trim().replace(/([^.!?])$/, '$1.') || 'No reason was recorded.';
}
// The newest "Not run: …" note an agent or Scout left on the case since its last run.
export function notRunNote(notes: ReviewNote[], caseId: string, latest?: Run): { text: string; by: string } | undefined {
    const note = notes.filter(item => item.target_type === 'case' && item.target_id === caseId && (!latest || item.created > latest.created))
        .sort((a, b) => b.created.localeCompare(a.created)).map(item => /^(?:\[(Assistant analysis|Scout)\]\s*)?Not run: ([\s\S]+)/.exec(item.body)).find(Boolean);
    return note ? { text: note[2].trim(), by: note[1] === 'Scout' ? 'Scout' : note[1] ? 'AI agent' : 'note' } : undefined;
}
// Why a case's checks have no results: never run, run before an edit, or ended before any check.
export function unevaluatedReason(latest: Run | undefined, revision: number, recorded = ''): string {
    if (recorded) return `Not run: ${recorded}`;
    if (!latest) return 'Not run yet: no reason has been recorded.';
    if (latest.snapshot.revision !== revision) return `Not run since the last edit: the latest run (${latest.status}) used v${latest.snapshot.revision}, and the case is now v${revision}.`;
    return `The latest run (${latest.status}) ended before any check: ${runReason(latest)}`;
}
export function CheckpointReport({ definitions = [], results = [], notEvaluated = '', run, files = [], onEvidence, reviews = [], onReview }: { definitions?: Checkpoint[]; results?: CheckpointResult[]; notEvaluated?: string; run?: Run; files?: Evidence[]; onEvidence?: (file: Evidence) => void; reviews?: CheckpointReview[]; onReview?: (item: CheckpointResult, decision: ReviewDecision, explanation: string) => Promise<void> }) {
    const items: CheckpointResult[] = results.length ? results : definitions.map(item => ({ ...item, verdict: 'not_reached' as const, reason: 'No checkpoint evaluation saved yet.', confidence: 0, evidence_steps: [], observed: '' }));
    if (!items.length) return <p className="checkpoint-legacy">{run ? 'This run has no structured checkpoints. Its original outcome is preserved.' : 'No checkpoints defined. Add observable expectations in the case editor.'}</p>;
    const stopped = run && run.status !== 'Passed' && results.some(item => item.verdict === 'not_reached') ? `${run.status}: ${runReason(run)}` : '';
    const why = results.length ? stopped : notEvaluated || (run ? `The run (${run.status}) ended before any check: ${runReason(run)}` : '');
    return <section className="checkpoint-report sx-check-card" aria-label="What was checked">
        <header><h3>What was checked</h3><span>{results.length ? `${items.filter(item => item.verdict === 'satisfied').length} of ${items.length} met` : `${items.length} to check`}</span></header>
        {why && <p className="checkpoint-why">{why}</p>}
        <div className="sx-rows">{items.map(item => {
            const problem = !results.length || item.verdict === 'satisfied' ? '' : item.verdict === 'not_reached' ? (stopped ? 'The run stopped before this check.' : 'The run never got to this check.') : item.reason;
            const latestReview = run ? reviews.filter(review => review.run_id === run.id && review.checkpoint_id === item.id).sort((a, b) => b.created.localeCompare(a.created))[0] : undefined;
            return <ExpandRow key={item.id} className={`checkpoint-verdict checkpoint-${item.verdict}`} summary={<>
                <VerdictChip tone={VERDICT_TONE[item.verdict]}>{results.length ? VERDICT_WORDS[item.verdict] : 'Not checked'}</VerdictChip>
                <span className="sx-xrow-text"><b>{checkpointSentence(item)}</b><span>{checkpointContext(item, results.length > 0)}</span>{problem && <span className="checkpoint-problem">{problem}</span>}</span>
                <span className="sx-xrow-tags">{!item.required && <small>Optional</small>}{latestReview && <small>{latestReview.decision === 'accept' ? 'Accepted' : 'Disputed'}</small>}</span>
            </>}>
                <small>{item.id} · {item.required ? 'Required' : 'Optional'} · {item.scope.replaceAll('_', ' ')} · {item.method.replaceAll('_', ' ')}{item.method === 'classification' ? ` · ${Math.round(item.confidence * 100)}% confidence` : ''}</small>
                <p className="checkpoint-reason">{item.reason}</p>
                {item.evidence_steps.length > 0 && <div className="checkpoint-evidence">{item.evidence_steps.map(step => { const entry = run?.trace.find(entry => entry.step === step); const file = files.find(file => file.name === entry?.screenshot); return file && onEvidence ? <button key={step} type="button" onClick={() => onEvidence(file)}>View step {step + 1}</button> : <span key={step}>Step {step + 1}{run && !file ? ' · screenshot unavailable' : ''}</span>; })}</div>}
                {item.observed && <details><summary>Observed evidence</summary><pre>{item.observed}</pre></details>}
                {run && item.verdict === 'violated' && <Investigation item={item} run={run} files={files} onEvidence={onEvidence}/>}
                {run && onReview && <ReviewControls item={item} run={run} reviews={reviews} onReview={onReview}/>}
            </ExpandRow>;
        })}</div>
    </section>;
}

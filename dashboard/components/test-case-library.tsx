'use client';

import { useId, useMemo, useState } from 'react';
import { ArrowUpRight, Download, FileText, Film, Image as ImageIcon, Eraser, Pencil, Play, Plus, Trash2, Workflow } from 'lucide-react';
import { CheckpointReport, checkpointResults, notRunNote, unevaluatedReason } from './checkpoints';
import { NotesPanel } from './run-diagnostics';
import { StartingConditionsReport } from './starting-conditions';
import { DesignBadge, useDesignOutcomes } from './design-comparison';
import { Chevron, ProportionBar, STATUS_ORDER, StatusChip, runStartedAt, useCountUp } from './studio-ui';
import { Button } from '@/components/ui/button';
import type { Evidence, Run, TestCase, ReviewNote } from '@/lib/contracts';
import { Mascot } from './mascot';

type Props = {
    cases: TestCase[];
    allCases: TestCase[];
    onAssignSuite: (cases: TestCase[], suite: string) => Promise<void>;
    onRunSuite: (cases: TestCase[]) => void;
    onCreate: (suite: string, project: string) => void;
    runs: Run[];
    evidence: Evidence[];
    notes: ReviewNote[];
    onCreateNote: (type: 'case' | 'run', id: string, body: string) => Promise<void>;
    onUpdateNote: (note: ReviewNote, body: string) => Promise<void>;
    onDeleteNote: (note: ReviewNote) => Promise<void>;
    runnerReady: boolean;
    runningCaseId: string | null;
    saving: boolean;
    projectName: (test: TestCase) => string;
    onEdit: (test: TestCase) => void;
    onDelete: (test: TestCase) => void;
    onClearRuns: (test: TestCase) => void;
    onExport: (test: TestCase) => void;
    onRun: (test: TestCase) => void;
    onMatrix: (test: TestCase) => void;
    onRecord: (test: TestCase) => void;
    onOpenRun: (run: Run, file?: Evidence) => void;
    onCanvas: (test: TestCase) => void;
};
const filters = ['All cases', 'Needs attention', 'Passed', 'Not run', 'Design deviation'] as const;
type Filter = typeof filters[number];
const FILTER_DOT: Record<Filter, string> = { 'All cases': 'all', 'Needs attention': 'bad', 'Passed': 'good', 'Not run': 'neutral', 'Design deviation': 'design' };
const STATUS_TONE: Record<string, string> = { 'Passed': 'good', 'Failed': 'bad', 'Inconclusive': 'warn', 'Execution error': 'error', 'Blocked': 'blocked', 'Not run': 'neutral' };
const ROW_LIMIT = 8;
const date = (value: string) => new Date(value).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`;
const byNewest = (a: Run, b: Run) => runStartedAt(b) - runStartedAt(a) || b.created.localeCompare(a.created);

type Row = { test: TestCase; runs: Run[]; latest: Run | undefined; files: Evidence[] };

export function TestCaseLibrary(props: Props) {
    const [filter, setFilter] = useState<Filter>('All cases');
    const [sort, setSort] = useState('updated');
    const [grouping, setGrouping] = useState('suite');
    const [organizing, setOrganizing] = useState(false), [selected, setSelected] = useState<string[]>([]);
    const [suiteName, setSuiteName] = useState(''), [assigning, setAssigning] = useState(false), [error, setError] = useState('');
    const [openGroups, setOpenGroups] = useState<Record<string, boolean>>({});
    const [showAll, setShowAll] = useState<Record<string, boolean>>({});
    const [openCases, setOpenCases] = useState<Record<string, boolean>>({});
    const count = useCountUp();
    const busy = assigning || props.saving || !!props.runningCaseId;
    const design = useDesignOutcomes(props.evidence);
    const chosen = props.allCases.filter(test => selected.includes(test.id));
    async function assignSuite() {
        setAssigning(true); setError('');
        try { await props.onAssignSuite(chosen, suiteName.trim()); setSelected([]); setSuiteName(''); }
        catch (error) { setError((error as Error).message); }
        finally { setAssigning(false); }
    }
    const rows: Row[] = useMemo(() => props.cases.map(test => {
        const runs = props.runs.filter(run => run.case_id === test.id).sort(byNewest);
        const ids = new Set(runs.map(run => run.id));
        return { test, runs, latest: runs[0] as Run | undefined, files: props.evidence.filter(file => ids.has(file.run_id)) };
    }), [props.cases, props.runs, props.evidence]);
    const matches = (latest: Run | undefined, value: Filter) => value === 'All cases'
        || (value === 'Not run' ? !latest
            : value === 'Passed' ? latest?.status === 'Passed'
                : value === 'Design deviation' ? !!latest && design[latest.id]?.overall === 'deviation'
                    : !!latest && latest.status !== 'Passed');
    const sorter = (a: Row, b: Row) => sort === 'title' ? a.test.title.localeCompare(b.test.title) : sort === 'run' ? (b.latest ? runStartedAt(b.latest) : 0) - (a.latest ? runStartedAt(a.latest) : 0) : b.test.updated.localeCompare(a.test.updated);
    const visible = rows.filter(row => matches(row.latest, filter)).sort(sorter);
    const ticketKey = (test: TestCase) => test.ticket_key?.trim().toUpperCase() || test.title.match(/\b[A-Z][A-Z0-9]+-\d+\b/i)?.[0].toUpperCase() || 'No ticket';
    const groupKey = (test: TestCase) => grouping === 'suite' ? test.suite || 'Unsorted' : ticketKey(test);
    const suiteCases = (project: string, suite: string) => props.allCases.filter(test => props.projectName(test) === project && (test.suite || 'Unsorted') === suite).sort((a, b) => a.title.localeCompare(b.title));
    const multiProject = new Set(rows.map(row => props.projectName(row.test))).size > 1;

    // Suites (or tickets) as cards. Summaries cover every case in the group; the rows inside follow the filter.
    const groups = Array.from(rows.reduce((map, row) => {
        const project = props.projectName(row.test), name = groupKey(row.test), key = `${project}\u0000${name}`;
        const group = map.get(key) || { key, project, name, rows: [] as Row[] };
        group.rows.push(row);
        return map.set(key, group);
    }, new Map<string, { key: string; project: string; name: string; rows: Row[] }>()).values()).map(group => {
        const tally = Object.fromEntries(STATUS_ORDER.map(status => [status, group.rows.filter(row => (row.latest?.status || 'Not run') === status).length])) as Record<string, number>;
        const attention = group.rows.filter(row => row.latest && row.latest.status !== 'Passed').length;
        const newest = group.rows.reduce((max, row) => Math.max(max, row.latest ? runStartedAt(row.latest) : 0), 0);
        // Severity: the worst latest outcome in the suite (Failed first), as an index into STATUS_ORDER.
        const worst = STATUS_ORDER.findIndex(status => status !== 'Not run' && tally[status] > 0);
        return { ...group, tally, attention, newest, worst: worst < 0 ? STATUS_ORDER.length : worst, shown: visible.filter(row => group.rows.includes(row)) };
    }).filter(group => filter === 'All cases' || group.shown.length > 0)
        // Needs attention first: the worst outcome decides (Failed, then Execution error, Blocked, Inconclusive),
        // then how many cases have it, then the most recent run, then the name.
        .sort((a, b) => a.worst - b.worst || (b.tally[STATUS_ORDER[b.worst]] || 0) - (a.tally[STATUS_ORDER[a.worst]] || 0)
            || b.newest - a.newest || a.name.localeCompare(b.name));

    // The newest suite run: the suite of the most recent run, summarised from each of its cases' latest runs.
    const latestStrip = (() => {
        const known = new Map(props.allCases.map(test => [test.id, test]));
        const newest = props.runs.filter(run => known.has(run.case_id)).sort(byNewest)[0];
        if (!newest) return null;
        const test = known.get(newest.case_id)!;
        const suite = test.suite || 'Unsorted';
        const latestRuns = suiteCases(props.projectName(test), suite).map(item => props.runs.filter(run => run.case_id === item.id).sort(byNewest)[0]).filter(Boolean) as Run[];
        const counts = STATUS_ORDER.filter(status => status !== 'Not run').map(status => [status, latestRuns.filter(run => run.status === status).length] as const).filter(([, n]) => n > 0);
        const deviations = latestRuns.filter(run => design[run.id]?.overall === 'deviation').length;
        return {
            title: `Latest: ${suite} on ${newest.snapshot.platform} ${newest.build}`,
            text: `${counts.map(([status, n]) => `${n} ${status.toLowerCase()}`).join(', ')}.${deviations ? ` ${plural(deviations, 'design comparison')} deviate${deviations === 1 ? 's' : ''} from the prototype.` : ''}`,
            attention: latestRuns.some(run => run.status !== 'Passed'),
            when: new Date(runStartedAt(newest)).toISOString(),
        };
    })();

    function pickFilter(value: Filter) { setFilter(value); setOpenGroups({}); }
    const isGroupOpen = (key: string, index: number) => openGroups[key] ?? (filter !== 'All cases' || index < 2);

    return <div className="studio-library sx-library">
        {latestStrip && <section className="sx-card sx-latest sx-rise" aria-label="Latest suite run">
            <Mascot pose="highfive" className="sx-mascot"/>
            <div className="sx-latest-text"><b>{latestStrip.title}</b><span>{latestStrip.text} <time dateTime={latestStrip.when}>{date(latestStrip.when)}</time></span></div>
            {latestStrip.attention && <button type="button" className="sx-btn sx-btn-ghost sx-btn-pill" onClick={() => pickFilter('Needs attention')}>Show what needs attention</button>}
        </section>}

        <div className="sx-filter-row sx-rise">
            <div className="sx-filters" role="group" aria-label="Filter by latest outcome">
                {filters.map(value => <button type="button" key={value} className="sx-filter" aria-pressed={filter === value} onClick={() => pickFilter(value)}>
                    <span className={`sx-dot sx-dot-${FILTER_DOT[value]}`} aria-hidden="true"/>{value}<b>{count(rows.filter(row => matches(row.latest, value)).length)}</b>
                </button>)}
            </div>
            <div className="sx-list-tools">
                <label className="case-sort">Group by<select value={grouping} onChange={event => { setGrouping(event.target.value); setOpenGroups({}); }}><option value="suite">Suite</option><option value="ticket">Jira ticket</option></select></label>
                <label className="case-sort">Sort by<select value={sort} onChange={event => setSort(event.target.value)}><option value="updated">Last updated</option><option value="run">Latest run</option><option value="title">Name</option></select></label>
                <Button size="sm" variant="outline" aria-pressed={organizing} onClick={() => { setOrganizing(!organizing); setSelected([]); setError(''); }}>{organizing ? 'Done organizing' : 'Organize suites'}</Button>
            </div>
        </div>

        {organizing && <div className="case-suite-organizer sx-card sx-open"><div><Button variant="outline" size="sm" disabled={busy || !visible.length} onClick={() => setSelected(old => Array.from(new Set([...old, ...visible.map(row => row.test.id)])))}>Select shown</Button><span>{chosen.length} selected (including hidden cases)</span><Button variant="ghost" size="sm" onClick={() => setSelected([])}>Clear</Button></div><div><input aria-label="Destination suite name" list="library-suite-names" placeholder="Choose or create a suite…" maxLength={80} value={suiteName} onChange={event => setSuiteName(event.target.value)}/><datalist id="library-suite-names">{Array.from(new Set(['Authentication', 'Profile', 'Livestream', 'Subscriptions', ...props.allCases.map(test => test.suite)])).map(name => <option value={name} key={name}/>)}</datalist><Button size="sm" disabled={busy || !chosen.length || !suiteName.trim()} onClick={() => void assignSuite()}>{assigning ? 'Moving…' : 'Move to suite'}</Button></div><p>Select cases and choose a suite name. New names create a group; Jira tickets remain optional.</p>{error && <p className="form-error" role="alert">{error}</p>}</div>}

        <p className="sx-caption">{plural(visible.length, 'case')} shown · outcomes from each case’s latest run · open a case for steps, history and evidence</p>

        <div className="sx-suites">
            {groups.map((group, index) => {
                const open = isGroupOpen(group.key, index);
                const all = showAll[group.key] || filter !== 'All cases';
                const shown = all ? group.shown : group.shown.slice(0, ROW_LIMIT);
                const summary = [plural(group.rows.length, 'case'), ...STATUS_ORDER.filter(status => group.tally[status]).map(status => `${group.tally[status]} ${status.toLowerCase()}`)].join(' · ');
                const suiteAll = grouping === 'suite' ? suiteCases(group.project, group.name) : [];
                return <section className="sx-card sx-suite sx-rise" key={group.key} style={{ animationDelay: `${0.18 + Math.min(index, 8) * 0.05}s` }} aria-label={`${group.name} ${grouping === 'suite' ? 'suite' : 'ticket'}`}>
                    <div className="sx-suite-head">
                        <button type="button" className="sx-suite-toggle" aria-expanded={open} aria-controls={`suite-${index}`} onClick={() => setOpenGroups(old => ({ ...old, [group.key]: !open }))}>
                            <Chevron open={open}/>
                            <span className="sx-suite-name">{multiProject && <small>{group.project}</small>}<b>{group.name}</b><span>{summary}</span></span>
                            <ProportionBar className="sx-suite-bar" parts={STATUS_ORDER.map(status => ({ key: status, value: group.tally[status], tone: STATUS_TONE[status] }))}/>
                        </button>
                        {grouping === 'suite' && <div className="sx-suite-actions">
                            <Button variant="ghost" size="sm" onClick={() => props.onCreate(group.name, group.project)}><Plus size={13} aria-hidden="true"/>Add case</Button>
                            <Button variant="outline" size="sm" disabled={busy || !props.runnerReady} onClick={() => props.onRunSuite(suiteAll)}><Play size={13} aria-hidden="true"/>Run suite · {suiteAll.length}</Button>
                        </div>}
                    </div>
                    <div id={`suite-${index}`} className="sx-suite-body sx-open" hidden={!open}>
                        {shown.map((row, rowIndex) => <CaseRow key={row.test.id} row={row} index={rowIndex} props={props} design={design} busy={busy} organizing={organizing}
                            selected={selected.includes(row.test.id)} onSelect={checked => setSelected(old => checked ? [...old, row.test.id] : old.filter(id => id !== row.test.id))}
                            open={!!openCases[row.test.id]} onToggle={() => setOpenCases(old => ({ ...old, [row.test.id]: !old[row.test.id] }))}
                            detail={grouping === 'suite' ? ticketKey(row.test) : row.test.suite}/>)}
                        {!all && group.shown.length > ROW_LIMIT && <div className="sx-suite-more"><button type="button" onClick={() => setShowAll(old => ({ ...old, [group.key]: true }))}>Show all {group.shown.length} cases</button></div>}
                        {group.shown.length === 0 && <p className="sx-suite-empty">No cases here match this filter.</p>}
                    </div>
                </section>;
            })}
        </div>
        {!visible.length && <div className="case-filter-empty sx-empty sx-open">
            <Mascot pose="clipboard" className="sx-mascot"/>
            <h3>No cases with this outcome</h3>
            <p>Choose another outcome to see cases matching your search and project filters.</p>
            <Button variant="outline" onClick={() => pickFilter('All cases')}>Show all outcomes</Button>
        </div>}
    </div>;
}

function CaseRow({ row, index, props, design, busy, organizing, selected, onSelect, open, onToggle, detail }: {
    row: Row; index: number; props: Props; design: ReturnType<typeof useDesignOutcomes>; busy: boolean; organizing: boolean;
    selected: boolean; onSelect: (checked: boolean) => void; open: boolean; onToggle: () => void; detail: string;
}) {
    const { test, runs, latest, files } = row;
    const checkedRun = latest?.snapshot.revision === test.revision ? latest : undefined;
    const bodyId = useId();
    const why = checkedRun ? undefined : notRunNote(props.notes, test.id, latest);
    const byDriver = (run: Run) => run.source === 'Driver session' && test.suite !== 'Driver sessions' && 'driver session';
    const meta = latest ? [latest.snapshot.platform, latest.build, latest.device, byDriver(latest), !checkedRun && `edited since this run (now v${test.revision})`].filter(Boolean).join(' · ') : `${test.platform} · ${detail} · v${test.revision}`;
    const runnable = ['Android', 'iOS', 'Web'].includes(test.platform);
    const images = files.filter(file => file.mime.startsWith('image/')).length, videos = files.filter(file => file.mime.startsWith('video/')).length;
    return <div className={`sx-case sx-rise${open ? ' is-open' : ''}`} style={{ animationDelay: `${0.05 * (index % 8)}s` }}>
        <div className="sx-case-line">
            {organizing && <input type="checkbox" aria-label={`Select ${test.title}`} checked={selected} disabled={busy} onChange={event => onSelect(event.target.checked)}/>}
            <button type="button" className="sx-case-toggle" aria-expanded={open} aria-controls={bodyId} onClick={onToggle}>
                <StatusChip value={latest?.status || 'Not run'} className="sx-chip-fixed"/>
                <span className="sx-case-text"><b>{test.title}</b><span>{meta}</span>{!checkedRun && (why || !latest) && <span className="sx-case-why">{why ? `Not run: ${why.text} (${why.by})` : 'Not run: no reason recorded yet'}</span>}</span>
                {latest && <DesignBadge outcome={design[latest.id]}/>}
                <span className="sx-case-when">{latest ? date(new Date(runStartedAt(latest)).toISOString()) : 'Never run'}</span>
            </button>
            {runnable && <button type="button" className="sx-btn sx-btn-ghost sx-run-btn" aria-label={`Run ${test.title}`} onClick={() => props.onRun(test)} disabled={!props.runnerReady || !!props.runningCaseId || props.saving} title={!props.runnerReady ? 'Connect the local runner to execute this case' : undefined}>
                <Play size={11} aria-hidden="true"/>{props.runningCaseId === test.id ? 'Running…' : 'Run'}
            </button>}
        </div>
        <div id={bodyId} className="sx-case-body studio-case-expanded sx-open" hidden={!open}>
            <p className="sx-case-facts">{test.platform} · {detail} · v{test.revision} · {plural(runs.length, 'run')} · <ImageIcon size={13} aria-label="Screenshots"/> {images} <Film size={13} aria-label="Recordings"/> {videos}{latest?.snapshot.matrix && ` · Scenario: ${latest.snapshot.matrix.variant_label}`}</p>
            <div className="case-actions"><Button size="sm" variant="outline" onClick={() => props.onEdit(test)}><Pencil size={13}/>Edit case</Button><Button size="sm" variant="ghost" onClick={() => props.onExport(test)}><Download size={13}/>Export</Button><Button size="sm" variant="ghost" onClick={() => props.onCanvas(test)}><Workflow size={13}/>Canvas</Button><Button size="sm" variant="outline" onClick={() => props.onMatrix(test)}>Scenario matrix</Button><Button size="sm" variant="ghost" onClick={() => props.onDelete(test)} disabled={busy} aria-label={`Delete test case ${test.title}`}><Trash2 size={13} aria-hidden="true"/>Delete test case</Button><Button size="sm" variant="ghost" onClick={() => props.onClearRuns(test)} disabled={busy || !runs.length} aria-label={`Clear runs of ${test.title}`}><Eraser size={13} aria-hidden="true"/>Clear runs</Button><span className="case-action-spacer"/><Button size="sm" variant="outline" onClick={() => props.onRecord(test)}>Record run</Button>{runnable && <Button size="sm" onClick={() => props.onRun(test)} disabled={!props.runnerReady || !!props.runningCaseId || props.saving} title={!props.runnerReady ? 'Connect the local runner to execute this case' : undefined}><Play size={13}/>{props.runningCaseId === test.id ? 'Running…' : 'Run'}</Button>}</div>
            <div className="case-definition"><section><h4>Goal</h4><p>{test.goal}</p><h4>Expected result</h4><p>{test.expected}</p></section><section><h4>Steps</h4><ol>{test.steps.split('\n').filter(Boolean).map((step, i) => <li key={i}>{step}</li>)}</ol>{test.preconditions && <><h4>Preconditions</h4><p>{test.preconditions}</p></>}</section></div>
            <StartingConditionsReport defined={test.starting_conditions}/><CheckpointReport definitions={test.checkpoints} results={checkedRun ? checkpointResults(checkedRun) : []} notEvaluated={unevaluatedReason(latest, test.revision, why?.text)} run={checkedRun} files={files}/><NotesPanel targetType="case" targetId={test.id} notes={props.notes} onCreate={props.onCreateNote} onUpdate={props.onUpdateNote} onDelete={props.onDeleteNote}/>
            <div className="case-history-heading"><h4>Run history</h4><span>{runs.length} runs · {files.length} evidence files</span></div>
            {runs.length ? runs.map(run => {
                const artifacts = files.filter(file => file.run_id === run.id);
                return <div className="case-history-item" key={run.id}><button type="button" className="case-history-open" onClick={() => props.onOpenRun(run)}><Play size={14} aria-hidden="true"/><span><b>{date(new Date(runStartedAt(run)).toISOString())}</b><small>{run.device} · Build {run.build} · v{run.snapshot.revision}{byDriver(run) && ' · driver session'}{run.snapshot.matrix && ` · ${run.snapshot.matrix.variant_label}`}</small></span><span className="status-stack"><StatusChip value={run.status}/><DesignBadge outcome={design[run.id]}/></span><ArrowUpRight size={15} aria-hidden="true"/></button>{run.status !== 'Passed' && <p className="case-run-reason">{run.notes || 'No reason was recorded.'}</p>}{artifacts.length > 0 && <details className="case-artifacts"><summary>{artifacts.length} evidence files</summary><div>{artifacts.map(file => <button type="button" key={file.id} onClick={() => props.onOpenRun(run, file)}>{file.mime.startsWith('video/') ? <Film size={14}/> : file.mime.startsWith('image/') ? <ImageIcon size={14}/> : <FileText size={14}/>}<span>{file.name}</span><ArrowUpRight size={12}/></button>)}</div></details>}</div>;
            }) : <div className="case-history-empty"><Play size={20}/><div><b>Ready for its first run</b><p>Run or record a manual result. Screenshots and recordings will stay with the run.</p></div></div>}
        </div>
    </div>;
}

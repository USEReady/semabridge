/**
 * BI-Truth for a Databricks project (shown instead of the Snowflake view when the
 * selected project targets Databricks; the Snowflake view is unchanged).
 *
 * Per model: questions (drafted from the deployed metric views, or written by
 * hand), expected answers from Power BI Desktop, from values a user entered, or
 * from approved baselines, and runs (in the background) that compare
 *   - the metric view's own SQL  -> semantic parity (or "matches baseline")
 *   - Genie's answer             -> Genie parity
 *   - Genie vs the metric view   -> Genie consistency (not Power BI parity)
 *   - the metric view vs the approved baseline -> changed since baseline
 * "SQL produced" is shown apart and never counted as correctness.
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { authFetch } from '../../utils/api';
import {
  KIND_LABEL,
  OUTCOME_LABEL,
  OUTCOME_TONE,
  REFERENCES,
  REGRESSION_LABEL,
  RUN_STATUS_LABEL,
  casesByStatus,
  draftIds,
  isOlderDeploy,
  portLabel,
  referenceText,
  scoreBreakdown,
  scoreText,
  staleIds,
  testableModels,
} from '../../utils/biTruthDatabricks';
import { ManualValuesForm, QuestionForm } from './DatabricksTruthForms';

const CARD = { background: 'var(--bg-surface)', border: '1px solid var(--border-main)', borderRadius: 12, padding: 16, display: 'flex', flexDirection: 'column', gap: 10 };
const BTN = { display: 'inline-flex', alignItems: 'center', gap: 6, padding: '6px 12px', borderRadius: 8, border: '1px solid var(--border-main)', background: 'var(--bg-surface-raised)', color: 'var(--text-primary)', fontSize: 12, fontWeight: 600, cursor: 'pointer' };
const BTN_SMALL = { ...BTN, padding: '2px 8px', fontWeight: 500 };
const BTN_PRIMARY = { ...BTN, borderColor: 'var(--accent-blue)', background: 'var(--accent-blue)', color: '#fff' };
const INPUT = { padding: '6px 9px', borderRadius: 8, background: 'var(--bg-input)', border: '1px solid var(--border-main)', color: 'var(--text-primary)', fontSize: 12.5 };
const MUTED = { fontSize: 12, color: 'var(--text-secondary)' };
const CODE = { display: 'block', whiteSpace: 'pre-wrap', wordBreak: 'break-word', fontSize: 11.5, padding: '6px 8px', borderRadius: 6, background: 'var(--bg-surface-raised)', border: '1px solid var(--border-main)' };
const TONES = {
  ok: { bg: 'rgba(34,197,94,0.15)', fg: 'var(--color-success)' },
  err: { bg: 'rgba(239,68,68,0.15)', fg: 'var(--color-error)' },
  warn: { bg: 'rgba(234,179,8,0.15)', fg: 'var(--color-warning)' },
  n: { bg: 'var(--bg-surface-raised)', fg: 'var(--text-secondary)' },
};
const JSON_POST = (body, extra = {}) => ({ method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), ...extra });

function Pill({ tone = 'n', children, title }) {
  const t = TONES[tone] || TONES.n;
  return <span title={title} style={{ display: 'inline-flex', padding: '2px 8px', borderRadius: 999, fontSize: 11, fontWeight: 600, background: t.bg, color: t.fg, whiteSpace: 'nowrap' }}>{children}</span>;
}

function Outcome({ value, labels = OUTCOME_LABEL }) {
  const o = value?.outcome || 'not_run';
  return <Pill tone={OUTCOME_TONE[o]} title={value?.reason || ''}>{labels[o] || OUTCOME_LABEL[o] || o}</Pill>;
}

async function getJson(url, init) {
  const res = await authFetch(url, init);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = new Error(data?.detail || `Request failed (${res.status})`);
    err.status = res.status;
    throw err;
  }
  return data;
}

function Comparison({ title, refTitle = 'Expected', value, labels }) {
  const rows = value?.rows || [];
  if (!value) return null;
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
      <span style={{ fontSize: 12, fontWeight: 600 }}>{title}: <Outcome value={value} labels={labels} /> {value.reason && <span style={MUTED}>{value.reason}</span>}</span>
      {rows.length > 0 && (
        <table style={{ borderCollapse: 'collapse', fontSize: 11.5 }}>
          <thead><tr>{['Group', refTitle, 'Compared', ''].map((h) => <th key={h} style={{ textAlign: 'left', padding: '3px 8px', borderBottom: '1px solid var(--border-main)', color: 'var(--text-secondary)' }}>{h}</th>)}</tr></thead>
          <tbody>
            {rows.slice(0, 25).map((r) => (
              <tr key={r.key} style={{ background: r.match ? 'transparent' : 'rgba(239,68,68,0.06)' }}>
                <td style={{ padding: '3px 8px' }}>{r.key === '__GLOBAL__' ? 'Total' : r.key}</td>
                <td style={{ padding: '3px 8px' }}>{String(r.reference ?? '—')}</td>
                <td style={{ padding: '3px 8px' }}>{String(r.candidate ?? '—')}</td>
                <td style={{ padding: '3px 8px' }}>{r.match ? '✓' : '✕'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

export default function DatabricksTruthView({ projectId }) {
  const [models, setModels] = useState(null);
  const [modelKey, setModelKey] = useState(null);
  const [ready, setReady] = useState(null);
  const [port, setPort] = useState('');
  const [reference, setReference] = useState('desktop');
  const [cases, setCases] = useState([]);
  const [runs, setRuns] = useState([]);
  const [catalog, setCatalog] = useState(null);
  const [tab, setTab] = useState('draft');
  const [open, setOpen] = useState({});
  const [picked, setPicked] = useState({});          // questions chosen to run
  const [forBaseline, setForBaseline] = useState({}); // results chosen to approve as baseline
  const [snapshot, setSnapshot] = useState(false);
  const [editing, setEditing] = useState(null);       // {mode: 'add' | 'edit' | 'values', c?}
  const [job, setJob] = useState(null);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [info, setInfo] = useState('');
  const poll = useRef(null);

  useEffect(() => {
    let alive = true;
    getJson(`/api/projects/${encodeURIComponent(projectId)}/databricks/plans`)
      .then((d) => {
        if (!alive) return;
        const list = testableModels(d.models);
        setModels(list);
        setModelKey(list.length ? list[0].model_key : null);
      })
      .catch((e) => alive && (setModels([]), setError(e.message)));
    return () => { alive = false; };
  }, [projectId]);

  const qs = useMemo(() => (modelKey == null ? '' : `project_id=${encodeURIComponent(projectId)}&model_key=${encodeURIComponent(modelKey)}`), [projectId, modelKey]);

  const loadAll = useCallback(() => {
    const portQs = port ? `&port=${encodeURIComponent(port)}` : '';
    return Promise.all([
      getJson(`/api/bi-truth/databricks/readiness?${qs}${portQs}`).catch((e) => ({ error: e.message })),
      getJson(`/api/bi-truth/databricks/cases?${qs}`).catch(() => ({ cases: [] })),
      getJson(`/api/bi-truth/databricks/runs?${qs}`).catch(() => ({ runs: [] })),
    ]);
  }, [qs, port]);

  const apply = ([r, c, h]) => {
    setReady(r);
    if (r?.power_bi?.suggested_port) setPort((p) => p || String(r.power_bi.suggested_port));
    setCases(c.cases || []);
    setRuns(h.runs || []);
  };

  const refresh = useCallback(async () => {
    if (qs) apply(await loadAll());
  }, [qs, loadAll]);

  useEffect(() => {
    let alive = true;
    if (qs) {
      loadAll().then((data) => { if (alive) apply(data); }).catch((e) => { if (alive) setError(e.message); });
    }
    return () => { alive = false; };
  }, [qs, loadAll]);

  useEffect(() => () => clearInterval(poll.current), []);

  // A run started earlier (another tab, before a reload) is still going: check back on it.
  useEffect(() => {
    if (job || runs[0]?.status !== 'running') return undefined;
    const t = setTimeout(() => { refresh(); }, 5000);
    return () => clearTimeout(t);
  }, [runs, job, refresh]);

  const act = async (label, fn) => {
    setBusy(label);
    setError('');
    setInfo('');
    try {
      await fn();
      await refresh();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy('');
    }
  };

  const base = () => ({ project_id: projectId, model_key: modelKey || '' });
  const generate = () => act('generate', async () => {
    const d = await getJson('/api/bi-truth/databricks/generate', JSON_POST({ ...base(), port: port ? Number(port) : null }));
    const s = d.synced || {};
    setInfo(`Added ${d.added_count} draft question(s).${s.repointed ? ` ${s.repointed} moved to the current deploy.` : ''}${s.stale ? ` ${s.stale} need review.` : ''}`);
    setTab('draft');
  });
  const setStatus = (ids, status) => act('status', async () => {
    const d = await getJson('/api/bi-truth/databricks/cases/status', JSON_POST({ ...base(), case_ids: ids, status }));
    if (d.refused?.length) setError(`${d.refused.length} not changed: ${d.refused[0].reason}`);
  });
  const approveAll = () => {
    const ids = draftIds(cases);
    if (ids.length) setStatus(ids, 'approved').then(() => setTab('approved'));
  };

  const watch = (jobId) => {
    clearInterval(poll.current);
    poll.current = setInterval(async () => {
      try {
        const d = await getJson(`/api/bi-truth/databricks/jobs/${encodeURIComponent(jobId)}?project_id=${encodeURIComponent(projectId)}`);
        setJob(d.job);
        if (d.job.status !== 'running') {
          clearInterval(poll.current);
          setJob(null);
          setInfo(d.job.status === 'finished' ? 'Run finished.' : `Run failed: ${d.job.error}`);
          refresh();
        }
      } catch (e) {
        clearInterval(poll.current);
        setJob(null);
        setError(e.status === 404 ? 'The run was interrupted (the server restarted).' : e.message);
        refresh();
      }
    }, 2000);
  };
  const runSuite = (ids) => act('run', async () => {
    const d = await getJson('/api/bi-truth/databricks/run', JSON_POST({ ...base(), port: port ? Number(port) : null, reference, case_ids: ids || null }));
    setJob(d.job);
    watch(d.job.id);
  });

  const openForm = async (mode, c) => {
    setError('');
    if (mode !== 'values' && !catalog) {
      try {
        setCatalog((await getJson(`/api/bi-truth/databricks/catalog?${qs}`)).views || []);
      } catch (e) {
        setError(e.message);
        return;
      }
    }
    setEditing({ mode, c });
  };
  const saveQuestion = (spec, question) => act('save', async () => {
    if (editing.mode === 'add') {
      await getJson('/api/bi-truth/databricks/cases', JSON_POST({ ...base(), spec }));
      setInfo('Question added as a draft.');
      setTab('draft');
    } else {
      await getJson(`/api/bi-truth/databricks/cases/${encodeURIComponent(editing.c.id)}`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ...base(), spec, question }) });
      setInfo('Question saved.');
    }
    setEditing(null);
  });
  const saveValues = (rows, note) => act('values', async () => {
    await getJson(`/api/bi-truth/databricks/cases/${encodeURIComponent(editing.c.id)}/manual`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ...base(), rows, note }) });
    setEditing(null);
  });
  const clearValues = () => act('values', async () => {
    await getJson(`/api/bi-truth/databricks/cases/${encodeURIComponent(editing.c.id)}/manual?${qs}`, { method: 'DELETE' });
    setEditing(null);
  });
  // Certify one passed question as a trusted example query (reaches Genie only through
  // the space preview and confirmation, and only while its measure is unchanged).
  const certify = (runId, r) => {
    if (!window.confirm(`Certify "${r.question}" as a trusted query? Its SQL matched Power BI in this run.`)) return;
    act('certify', async () => {
      await getJson('/api/bi-truth/databricks/certify', JSON_POST({ ...base(), run_id: runId, case_id: r.case_id, confirm: true }));
      setInfo('Certified. It is offered to Genie in the next space preview while the measure is unchanged.');
      await refresh();
    });
  };
  const uncertify = (caseId) => act('certify', async () => {
    await getJson(`/api/bi-truth/databricks/certify/${encodeURIComponent(caseId)}?${qs}`, { method: 'DELETE' });
    await refresh();
  });
  const certifiedOf = (caseId) => (cases.find((c) => c.id === caseId) || {}).certified || null;
  // Only a direct-SQL match against a real Power BI reference (not a baseline) can certify.
  const canCertify = (run, r) => r.semantic?.outcome === 'pass' && run?.reference?.power_bi === true
    && run?.reference?.kind !== 'baseline';
  const approveBaselines = (runId) => act('baseline', async () => {
    const ids = Object.keys(forBaseline).filter((k) => forBaseline[k]);
    const d = await getJson('/api/bi-truth/databricks/baselines', JSON_POST({ ...base(), run_id: runId, case_ids: ids, allow_target_snapshot: snapshot }));
    setForBaseline({});
    setInfo(`${d.approved.length} baseline(s) approved.${d.skipped.length ? ` ${d.skipped.length} skipped: ${d.skipped[0].reason}.` : ''}`);
  });

  if (models === null) return <div style={MUTED}>Loading…</div>;
  if (!models.length) {
    return <div style={CARD}><strong>BI-Truth (Databricks)</strong><span style={MUTED}>Nothing is deployed and verified for this project yet. Deploy its metric views from the project's Databricks tab first.</span>{error && <span style={{ ...MUTED, color: 'var(--color-error)' }}>{error}</span>}</div>;
  }

  const ctx = ready?.context || {};
  const refs = ready?.references || {};
  const latest = runs[0];
  const approved = casesByStatus(cases, 'approved');
  const shown = casesByStatus(cases, tab);
  const chosen = approved.filter((c) => picked[c.id]).map((c) => c.id);
  const stale = staleIds(cases);
  const latestDone = latest && (latest.status || 'finished') === 'finished';
  const parity = latest?.reference?.power_bi !== false;
  const refUsable = refs[reference]?.usable !== false;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <div style={CARD}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          <strong>BI-Truth · Databricks</strong>
          {models.length > 1 && (
            <select style={INPUT} value={modelKey || ''} onChange={(e) => setModelKey(e.target.value)} aria-label="Power BI model">
              {models.map((m) => <option key={m.model_key || '_'} value={m.model_key}>{m.display_name}</option>)}
            </select>
          )}
          <span style={MUTED}>Testing deployed revision <code>{ctx.plan_revision ?? '—'}</code></span>
        </div>
        <span style={MUTED}>Each question's expected answer (from Power BI) is compared with the metric view's own SQL (<strong>semantic parity</strong>: is the conversion right?) and with Genie's answer (<strong>Genie parity</strong>). Genie is also compared with the metric view (<strong>consistency</strong>), and the metric view with the approved <strong>baseline</strong> (did anything change?).</span>

        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
          <span style={MUTED}>Expected answers from</span>
          <select style={INPUT} value={reference} onChange={(e) => setReference(e.target.value)} aria-label="Expected answers from">
            {REFERENCES.map((r) => <option key={r.key} value={r.key} disabled={refs[r.key]?.usable === false}>{r.label}{refs[r.key]?.count != null ? ` (${refs[r.key].count})` : ''}{refs[r.key]?.usable === false ? ' — not available' : ''}</option>)}
          </select>
          {reference === 'desktop' && (ready?.power_bi?.ports || []).length > 1 && (
            <select style={INPUT} value={port} onChange={(e) => setPort(e.target.value)} aria-label="Power BI Desktop port">
              <option value="">first open file</option>
              {ready.power_bi.ports.map((p) => <option key={p} value={p}>{portLabel(p, ready.power_bi.port_matches)}</option>)}
            </select>
          )}
        </div>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
          {ready?.error ? <Pill tone="err">{ready.error}</Pill> : (
            <>
              <Pill tone={ready?.power_bi?.usable ? 'ok' : 'warn'} title={ready?.power_bi?.detail}>Power BI Desktop: {ready?.power_bi?.usable ? 'reachable' : 'not reachable'}</Pill>
              <Pill tone={ready?.ai?.has_space ? 'ok' : 'warn'}>Genie space: {ready?.ai?.has_space ? 'yes' : 'none'}</Pill>
              <Pill tone={ready?.ai?.allowed ? 'ok' : 'warn'} title={ready?.ai?.reason}>Genie: {ready?.ai?.allowed ? 'allowed' : 'not permitted'}</Pill>
              <Pill tone={ctx.security === 'none' ? 'ok' : 'warn'}>Security roles: {ctx.security || '—'}</Pill>
            </>
          )}
        </div>
        {reference === 'desktop' && ready?.power_bi && !ready.power_bi.usable && <span style={MUTED}>{ready.power_bi.detail}. Use entered Power BI values or a baseline instead.</span>}
        {(ctx.problems || []).length > 0 && <span style={{ ...MUTED, color: 'var(--color-warning)' }}>{ctx.problems.join(' · ')}</span>}

        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          <button type="button" style={BTN} disabled={!!busy || !!job} onClick={generate}>{busy === 'generate' ? 'Generating…' : 'Generate draft questions'}</button>
          <button type="button" style={BTN} disabled={!!busy || !!job} onClick={() => openForm('add')}>Write a question</button>
          <button type="button" style={BTN} disabled={!!busy || !draftIds(cases).length} onClick={approveAll}>Approve all drafts ({draftIds(cases).length})</button>
          {stale.length > 0 && <button type="button" style={BTN} disabled={!!busy} onClick={() => setStatus(stale, 'retired')}>Retire questions no longer deployed ({stale.length})</button>}
          <button type="button" style={BTN_PRIMARY} disabled={!!busy || !!job || !approved.length || !refUsable} onClick={() => runSuite(null)}>{`Run approved (${approved.length})`}</button>
          {chosen.length > 0 && <button type="button" style={BTN_PRIMARY} disabled={!!busy || !!job || !refUsable} onClick={() => runSuite(chosen)}>Run selected ({chosen.length})</button>}
        </div>
        {job && <span style={MUTED}>Running {job.done} / {job.total || '…'}{job.current ? ` — ${job.current}` : ''} (you can leave this page; the run continues)</span>}
        {info && <span style={{ ...MUTED, color: 'var(--color-success)' }}>{info}</span>}
        {error && <span style={{ ...MUTED, color: 'var(--color-error)' }}>{error}</span>}
        {editing && editing.mode !== 'values' && <QuestionForm views={catalog} initial={editing.c} busy={!!busy} onSubmit={saveQuestion} onCancel={() => setEditing(null)} />}
      </div>

      {latest && (
        <div style={CARD}>
          <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
            <strong>Latest run</strong>
            <span style={MUTED}>{new Date(latest.ran_at).toLocaleString()}</span>
            {latest.status && latest.status !== 'finished' && <Pill tone={latest.status === 'running' ? 'n' : 'err'}>{RUN_STATUS_LABEL[latest.status] || latest.status}</Pill>}
            {isOlderDeploy(latest, ctx.plan_revision) && <Pill tone="warn">older deploy (revision {latest.context?.plan_revision})</Pill>}
          </div>
          {latest.error && <span style={{ ...MUTED, color: 'var(--color-error)' }}>{latest.error}</span>}
          {latestDone && (
            <>
              <div style={{ display: 'flex', gap: 18, flexWrap: 'wrap', fontSize: 13 }}>
                <span><strong>{parity ? 'Semantic parity' : 'Matches baseline'}:</strong> {scoreText(latest.summary?.semantic)} <span style={MUTED}>{scoreBreakdown(latest.summary?.semantic)}</span></span>
                <span><strong>Genie {parity ? 'parity' : 'vs baseline'}:</strong> {scoreText(latest.summary?.ai)} <span style={MUTED}>{scoreBreakdown(latest.summary?.ai)}</span></span>
                <span><strong>Genie consistency:</strong> {scoreText(latest.summary?.consistency)}</span>
                <span><strong>Same as baseline:</strong> {scoreText(latest.summary?.regression)} <span style={MUTED}>{latest.summary?.regression?.no_baseline ? `${latest.summary.regression.no_baseline} without baseline` : ''}</span></span>
                <span><strong>SQL produced:</strong> {latest.summary?.sql_produced ?? 0} / {latest.summary?.ai_asked ?? 0} asked</span>
              </div>
              <span style={MUTED}>
                Expected answers: {referenceText(latest)}
                {' · '}coverage: {latest.summary?.coverage?.measures_tested ?? 0} of {latest.summary?.coverage?.measures_total ?? 0} measures
                {' · '}{latest.summary?.coverage?.approximate_tested ?? 0} of {latest.summary?.coverage?.approximate_total ?? 0} approximate
                {' · '}data: {latest.data_equivalence?.status || 'unknown'}
              </span>
              <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                <button type="button" style={BTN} disabled={!!busy || !Object.values(forBaseline).some(Boolean)} onClick={() => approveBaselines(latest.id)}>Approve selected as baseline ({Object.values(forBaseline).filter(Boolean).length})</button>
                <label style={MUTED}><input type="checkbox" checked={snapshot} onChange={(e) => setSnapshot(e.target.checked)} /> when there is no Power BI answer, freeze the metric view's answer (target snapshot, not Power BI)</label>
              </div>
            </>
          )}
          {(latest.results || []).map((r) => (
            <div key={r.case_id} style={{ borderTop: '1px solid var(--border-main)', paddingTop: 8, display: 'flex', flexDirection: 'column', gap: 6 }}>
              <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', fontSize: 12.5 }}>
                <input type="checkbox" title="Select for baseline approval" checked={!!forBaseline[r.case_id]} onChange={(e) => setForBaseline((s) => ({ ...s, [r.case_id]: e.target.checked }))} />
                <button type="button" style={BTN_SMALL} onClick={() => setOpen((o) => ({ ...o, [`r-${r.case_id}`]: !o[`r-${r.case_id}`] }))}>{open[`r-${r.case_id}`] ? '▾' : '▸'}</button>
                <span style={{ flex: 1, minWidth: 200 }}>{r.question}</span>
                {r.approximate && <Pill tone="warn" title={r.approx_reason}>approximate</Pill>}
                <span style={MUTED}>Semantic</span><Outcome value={r.semantic} />
                <span style={MUTED}>Genie</span><Outcome value={r.ai} />
                <span style={MUTED}>Consistency</span><Outcome value={r.consistency} />
                <span style={MUTED}>Baseline</span><Outcome value={r.regression} labels={REGRESSION_LABEL} />
                <span style={MUTED}>SQL {r.ai_sql_produced ? '✓' : '—'}</span>
                {certifiedOf(r.case_id)
                  ? <span title={`Certified ${certifiedOf(r.case_id).certified_at || ''}`}><Pill tone="ok">certified</Pill> <button type="button" style={BTN_SMALL} disabled={!!busy} onClick={() => uncertify(r.case_id)}>Undo</button></span>
                  : (canCertify(latest, r) && <button type="button" style={BTN_SMALL} disabled={!!busy} onClick={() => certify(latest.id, r)}>Certify…</button>)}
              </div>
              {open[`r-${r.case_id}`] && (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 8, paddingLeft: 30 }}>
                  {r.reference_label && <span style={MUTED}>Expected answer: {r.reference_label}</span>}
                  {(r.notes || []).map((n) => <span key={n} style={MUTED}>• {n}</span>)}
                  <Comparison title="Metric view" value={r.semantic} />
                  <Comparison title="Genie" value={r.ai} />
                  <Comparison title="Genie vs metric view" refTitle="Metric view" value={r.consistency} />
                  {r.regression?.outcome !== 'no_baseline' && <Comparison title={`Baseline v${r.regression?.version} (${r.regression?.source_label})`} refTitle="Baseline" value={r.regression} labels={REGRESSION_LABEL} />}
                  {r.ai_sql && <code style={CODE}>{r.ai_sql}</code>}
                </div>
              )}
            </div>
          ))}
        </div>
      )}

      <div style={CARD}>
        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
          {['draft', 'approved', 'rejected', 'retired'].map((s) => (
            <button key={s} type="button" style={{ ...BTN, ...(tab === s ? { borderColor: 'var(--accent-blue)' } : {}) }} onClick={() => setTab(s)}>
              {s[0].toUpperCase() + s.slice(1)} ({casesByStatus(cases, s).length})
            </button>
          ))}
        </div>
        {tab === 'approved' && approved.length > 0 && <span style={MUTED}>Tick questions to run only those.</span>}
        {shown.length === 0 && <span style={MUTED}>No questions here. Use “Generate draft questions” or “Write a question”.</span>}
        {shown.map((c) => (
          <div key={c.id} style={{ borderTop: '1px solid var(--border-main)', paddingTop: 8, display: 'flex', flexDirection: 'column', gap: 6 }}>
            <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', fontSize: 12.5 }}>
              {tab === 'approved' && <input type="checkbox" title="Run this question" checked={!!picked[c.id]} onChange={(e) => setPicked((p) => ({ ...p, [c.id]: e.target.checked }))} />}
              <button type="button" style={BTN_SMALL} onClick={() => setOpen((o) => ({ ...o, [c.id]: !o[c.id] }))}>{open[c.id] ? '▾' : '▸'}</button>
              <span style={{ flex: 1, minWidth: 200 }}>{c.question}</span>
              <Pill>{KIND_LABEL[c.kind] || c.kind}</Pill>
              {c.period && <Pill title={`${c.period.column}: ${c.period.start} to ${c.period.end}`}>fixed period</Pill>}
              {c.approximate && <Pill tone="warn" title={c.approx_reason}>approximate</Pill>}
              {c.source === 'manual_spec' && <Pill>written</Pill>}
              {c.manual_reference && <Pill tone="ok" title={`entered by ${c.manual_reference.entered_by || '?'}`}>Power BI value entered</Pill>}
              {c.stale && <Pill tone="err" title={c.stale}>not deployed</Pill>}
              {!c.stale && c.review_reason && <Pill tone="warn" title={c.review_reason}>needs review</Pill>}
              {c.repointed_from && <Pill title={`was ${c.repointed_from.view_fqn} · ${c.repointed_from.measure}`}>moved to current deploy</Pill>}
              <span style={MUTED}><code>{c.view}</code> · <code>{c.measure}</code></span>
              {c.status !== 'approved' && c.status !== 'retired' && <button type="button" style={BTN_SMALL} disabled={!!busy || !!c.stale} onClick={() => setStatus([c.id], 'approved')}>Approve</button>}
              {c.status !== 'rejected' && c.status !== 'retired' && <button type="button" style={BTN_SMALL} disabled={!!busy} onClick={() => setStatus([c.id], 'rejected')}>Reject</button>}
              {c.status !== 'retired' && <button type="button" style={BTN_SMALL} disabled={!!busy} onClick={() => setStatus([c.id], 'retired')}>Retire</button>}
              {c.status === 'retired' && <button type="button" style={BTN_SMALL} disabled={!!busy} onClick={() => setStatus([c.id], 'draft')}>Reopen</button>}
              {c.status !== 'retired' && <button type="button" style={BTN_SMALL} disabled={!!busy} onClick={() => openForm('edit', c)}>Edit</button>}
              {c.status !== 'retired' && <button type="button" style={BTN_SMALL} disabled={!!busy} onClick={() => openForm('values', c)}>Power BI value</button>}
            </div>
            {editing?.c?.id === c.id && editing.mode === 'values' && <ManualValuesForm c={c} busy={!!busy} onSave={saveValues} onClear={clearValues} onCancel={() => setEditing(null)} />}
            {open[c.id] && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 6, paddingLeft: 30 }}>
                {c.review_reason && <span style={{ ...MUTED, color: 'var(--color-warning)' }}>Needs review: {c.review_reason}</span>}
                {(c.notes || []).map((n) => <span key={n} style={MUTED}>• {n}</span>)}
                {c.manual_reference && <span style={MUTED}>Entered Power BI value{c.kind !== 'total' ? 's' : ''}: {c.manual_reference.rows.length} row(s){c.manual_reference.note ? ` from ${c.manual_reference.note}` : ''}</span>}
                <span style={MUTED}>Expected SQL (metric view)</span><code style={CODE}>{c.expected_sql}</code>
                <span style={MUTED}>Expected DAX (Power BI)</span><code style={CODE}>{c.expected_dax}</code>
              </div>
            )}
          </div>
        ))}
      </div>

      {runs.length > 1 && (
        <div style={CARD}>
          <strong>Run history</strong>
          {runs.slice(1, 10).map((r) => (
            <div key={r.id} style={{ display: 'flex', gap: 10, fontSize: 12, flexWrap: 'wrap', alignItems: 'center' }}>
              <span style={MUTED}>{new Date(r.ran_at).toLocaleString()}</span>
              {r.status && r.status !== 'finished' ? <Pill tone="err">{RUN_STATUS_LABEL[r.status] || r.status}</Pill> : (
                <>
                  <span>{r.reference?.power_bi === false ? 'Matches baseline' : 'Semantic'} {scoreText(r.summary?.semantic)}</span>
                  <span>Genie {scoreText(r.summary?.ai)}</span>
                  <span>Same as baseline {scoreText(r.summary?.regression)}</span>
                </>
              )}
              <span style={MUTED}>{referenceText(r)} · revision {r.context?.plan_revision ?? '—'}</span>
              {isOlderDeploy(r, ctx.plan_revision) && <Pill tone="warn">older deploy</Pill>}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

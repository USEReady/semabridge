/**
 * DatabricksPlanPanel -- the backend's Databricks metric-view plan on wizard
 * step 5 (the planner is authoritative for final names and clashes).
 *
 * Layout: one summary line; a "Needs attention" box with three visibly
 * different groups (publication blockers, decisions, information); and the
 * detail behind one "Details" toggle as tabs (Views, Tables, Left out,
 * YAML, Saved names, About). Deploy and the Genie space are NOT here: they are
 * operations, on the project page's Databricks tab (as Snowflake deploys after
 * the wizard).
 *
 * Re-planning reruns only the planner from the dry run's cached inputs (no new
 * dry run, no Unity Catalog read). Responses are ordered by revision: an older
 * response never replaces a newer plan.
 *
 * Props:
 *   plan           : databricks_view_plan from the dry run (or a re-plan)
 *   bindingPlan    : the dry run's table_binding_plan (merged into the Tables tab)
 *   projectId      : real project id, or 'preview' / 'preview-…' in the wizard
 *   deployProjectId: the saved project the plan belongs to (for the project-page link)
 *   rows | sections: the dry-run rows (their saved names go to the planner)
 *   plannerOptions : { calculate_mode, excluded_measures } chosen on screen (optional)
 *   onPlanChange(plan)            : a newer plan arrived
 *   onPlannerOptionsChange(opts)  : options changed (the wizard writes them to the project config)
 *   saveOptions    : true for a real project (options are saved to its config)
 */
import { useMemo, useRef, useState } from 'react';
import { AlertTriangle, CheckCircle, ChevronRight, Info, RefreshCw } from 'lucide-react';
import { api } from '../utils/api';
import {
  buildReplanBody,
  classifyPlanFindings,
  excludedDependents,
  mergedTableRows,
  planRequestProjectId,
  strictModeLeftOut,
  planStatus,
} from '../utils/databricksPlan.js';

const BOX = {
  border: '1px solid var(--border-main)', borderRadius: 10, background: 'var(--bg-surface)',
  marginBottom: 12, fontSize: 12, color: 'var(--text-secondary)',
};
const ROW = { display: 'flex', gap: 8, alignItems: 'flex-start', padding: '8px 14px', borderTop: '1px solid var(--border-subtle)' };
const BTN = {
  display: 'inline-flex', alignItems: 'center', gap: 5, padding: '4px 10px', borderRadius: 6,
  border: '1px solid var(--border-main)', background: 'var(--bg-surface-raised)', color: 'var(--text-secondary)',
  fontSize: 11, fontWeight: 600, cursor: 'pointer',
};
const RED = '#f87171';
const AMBER = '#fbbf24';
const GROUP_TITLE = { fontWeight: 700, fontSize: 12, display: 'inline-flex', gap: 6, alignItems: 'center' };

const TABLE_STATUS = {
  bound: 'exists (bound)',
  proposed_not_created: 'proposed — not created',
  unchecked: 'proposed — not checked (no Databricks connection)',
};

const MATCHED_BY = {
  mapping: 'explicit mapping',
  'exact name': 'same name and columns',
  columns: 'matching columns',
  'model namespace': "this model's table",
  saved: 'saved binding',
};

const ACTION_LABEL = { bind: 'bound to an existing table', stub: 'empty placeholder table', skip: 'skipped (no source)' };

const PRE = {
  margin: 0, padding: '8px 10px', background: 'var(--bg-surface-raised)', border: '1px solid var(--border-subtle)',
  borderRadius: 6, fontSize: 11, lineHeight: 1.45, overflowX: 'auto', whiteSpace: 'pre', color: 'var(--text-primary)',
};

const REQUEST_LABEL = {
  kept: 'kept', changed: 'could not be kept', conflict: 'conflict (blocks publishing)',
  not_placed: 'not in any view', not_applicable: 'not applicable on Databricks',
};

const TABS = [
  { key: 'views', label: 'Views' },
  { key: 'tables', label: 'Tables' },
  { key: 'left_out', label: 'Left out' },
  { key: 'yaml', label: 'YAML' },
  { key: 'names', label: 'Saved names' },
  { key: 'about', label: 'About' },
];

function TablesTab({ plan, bindingPlan }) {
  const rows = mergedTableRows(plan, bindingPlan);
  const sources = Array.isArray(bindingPlan?.source_schemas) ? bindingPlan.source_schemas.join(', ') : '';
  const stubs = rows.filter((r) => r.action === 'stub');
  return (
    <>
      {sources && <div style={ROW}><span>Searched: <code>{sources}</code></span></div>}
      {bindingPlan?.error && (
        <div style={{ ...ROW, color: AMBER }}><AlertTriangle size={13} /><span>Could not check Unity Catalog: {String(bindingPlan.error)}</span></div>
      )}
      {stubs.length > 0 && (
        <div style={{ ...ROW, color: 'var(--text-tertiary)' }}>
          <Info size={13} style={{ flexShrink: 0, marginTop: 1 }} />
          <span>
            Tables with no matching source get an empty table at deploy, or reuse one SemaBridge created earlier (nothing is
            created during a dry run). To use real data, point Source Schemas at your real tables; a later sync then uses them.
          </span>
        </div>
      )}
      {rows.length === 0 && <div style={ROW}><span>No tables in this plan.</span></div>}
      {rows.map((r) => (
        <div key={r.dataset} style={{ ...ROW, flexWrap: 'wrap' }}>
          <span style={{ flex: '0 0 24%', overflowWrap: 'anywhere' }}><strong>{r.dataset}</strong></span>
          <code style={{ flex: '1 1 34%', overflowWrap: 'anywhere' }}>{r.location || r.boundTo || '(no location)'}</code>
          <span style={{ flex: '0 0 22%', color: r.planStatus && r.planStatus !== 'bound' ? AMBER : 'inherit' }}>
            {TABLE_STATUS[r.planStatus] || r.planStatus || '—'}
          </span>
          <span style={{ flex: '1 1 18%', color: 'var(--text-tertiary)', overflowWrap: 'anywhere' }}>
            {ACTION_LABEL[r.action] || r.action || ''}
            {r.action === 'bind' ? ` (${MATCHED_BY[r.matchedBy] || r.matchedBy || 'matched'})` : ''}
            {r.stubColumns != null && r.action === 'stub' ? ` · ${r.stubColumns} columns` : ''}
            {r.missingColumns?.length ? ` · missing columns: ${r.missingColumns.join(', ')}` : ''}
          </span>
        </div>
      ))}
    </>
  );
}

function Details({ plan, bindingPlan, requests }) {
  const [tab, setTab] = useState('views');
  const { basis } = planStatus(plan);
  const settings = plan.settings || {};
  const counts = {
    views: (plan.views || []).length, tables: mergedTableRows(plan, bindingPlan).length,
    left_out: (plan.left_out || []).length, yaml: (plan.definitions || []).length, names: requests.length,
  };
  return (
    <div style={{ borderTop: '1px solid var(--border-subtle)' }}>
      <div role="tablist" style={{ display: 'flex', gap: 2, padding: '6px 10px 0', flexWrap: 'wrap' }}>
        {TABS.map((t) => (
          <button key={t.key} type="button" role="tab" aria-selected={tab === t.key} onClick={() => setTab(t.key)}
            style={{ padding: '6px 10px', border: 'none', background: 'none', cursor: 'pointer', fontSize: 12,
              borderBottom: `2px solid ${tab === t.key ? 'var(--accent-blue)' : 'transparent'}`,
              color: tab === t.key ? 'var(--text-primary)' : 'var(--text-secondary)', fontWeight: tab === t.key ? 600 : 500 }}>
            {t.label}{counts[t.key] != null ? <span style={{ color: 'var(--text-tertiary)', fontWeight: 400 }}> {counts[t.key]}</span> : null}
          </button>
        ))}
      </div>

      {tab === 'views' && (plan.views || []).map((v) => (
        <div key={v.name} style={{ ...ROW, flexDirection: 'column' }}>
          <div style={{ display: 'flex', gap: 8 }}>
            <code style={{ color: 'var(--text-primary)', flexShrink: 0 }}>{v.name}</code>
            <span style={{ overflowWrap: 'anywhere' }}>
              {v.measures.length} measure{v.measures.length === 1 ? '' : 's'} · {v.fields.length} field{v.fields.length === 1 ? '' : 's'}
            </span>
          </div>
          {v.measures.length > 0 && (
            <details>
              <summary style={{ cursor: 'pointer', fontSize: 11 }}>Measures with their final Databricks SQL</summary>
              {v.measures.map((m) => (
                <div key={m.name} style={{ fontSize: 11, padding: '3px 0', overflowWrap: 'anywhere' }}>
                  <code style={{ color: 'var(--text-primary)' }}>{m.name}</code>
                  <span style={{ color: 'var(--text-tertiary)' }}> ({m.source_name}) = </span>
                  <code>{m.expr}</code>
                </div>
              ))}
            </details>
          )}
        </div>
      ))}

      {tab === 'tables' && <TablesTab plan={plan} bindingPlan={bindingPlan} />}

      {tab === 'left_out' && (
        (plan.left_out || []).length === 0
          ? <div style={ROW}><span>No measures were left out.</span></div>
          : (plan.left_out || []).map((lo) => (
            <div key={lo.measure} style={ROW}>
              <span style={{ flex: '0 0 30%', overflowWrap: 'anywhere' }}><strong>{lo.measure}</strong></span>
              <span style={{ flex: 1, overflowWrap: 'anywhere' }}>
                {String(lo.reason || '').replace(/_/g, ' ')}{lo.detail ? ` — ${lo.detail}` : ''}
              </span>
            </div>
          ))
      )}

      {tab === 'yaml' && (
        <>
          {plan.meta?.definitions?.status && plan.meta.definitions.status !== 'written' ? (
            <div style={{ ...ROW, color: '#fca5a5' }}>
              <AlertTriangle size={13} style={{ flexShrink: 0, marginTop: 1 }} />
              <span>Not written: {plan.meta.definitions.error}</span>
            </div>
          ) : (
            <div style={{ ...ROW, color: 'var(--text-tertiary)' }}>
              <Info size={13} style={{ flexShrink: 0, marginTop: 1 }} />
              <span>Exactly what would be sent to Databricks. Nothing is created until deploy.</span>
            </div>
          )}
          {(plan.definitions || []).map((d) => (
            <div key={d.view} style={{ ...ROW, flexDirection: 'column' }}>
              <details>
                <summary style={{ cursor: 'pointer' }}>
                  <code style={{ color: 'var(--text-primary)' }}>{d.fqn}</code>
                  {d.warnings?.length ? <span style={{ color: AMBER }}> · {d.warnings.length} note(s)</span> : null}
                </summary>
                {d.warnings?.length > 0 && (
                  <ul style={{ margin: '6px 0', paddingLeft: 18, fontSize: 11 }}>
                    {d.warnings.map((w) => <li key={w}>{w}</li>)}
                  </ul>
                )}
                <pre style={PRE}>{d.create_sql}</pre>
              </details>
            </div>
          ))}
        </>
      )}

      {tab === 'names' && (
        requests.length === 0
          ? <div style={ROW}><span>No saved names needed attention.</span></div>
          : requests.map((r) => (
            <div key={r.source_path} style={ROW}>
              <span style={{ overflowWrap: 'anywhere', flex: '1 1 40%' }}>
                {r.source_path.replace(/^datasets\./, '').replace('.columns.', '[').replace(/^metrics\./, '')}
                {r.source_path.includes('.columns.') ? ']' : ''} → <code>{r.requested}</code>
                <span style={{ color: 'var(--text-tertiary)' }}>{r.origin === 'user' ? ' (your edit)' : ' (saved earlier)'}</span>
              </span>
              <span style={{ flex: '1 1 60%', color: r.status === 'conflict' ? RED : r.status === 'changed' ? AMBER : 'inherit' }}>
                {REQUEST_LABEL[r.status] || r.status}
                {r.views?.length ? `: ${r.views.map((v) => `${v.view} → ${v.final}`).join(', ')}` : ''}
                {r.reason ? ` — ${r.reason}` : ''}
              </span>
            </div>
          ))
      )}

      {tab === 'about' && (
        <>
          <div style={{ ...ROW, color: 'var(--text-tertiary)' }}>
            <Info size={14} style={{ flexShrink: 0, marginTop: 1 }} />
            <span>
              The planner decides the final Databricks names per metric view; the original Power BI names stay as display names.
              {basis?.table_check_at ? ` Based on the Unity Catalog table check of ${new Date(basis.table_check_at).toLocaleString()}` : ''}
              {basis?.table_check === 'no_connection' ? ' (no Databricks connection: tables not checked)' : ''}
              {basis?.table_check_at ? '; tables are checked again before deploying.' : ''}
            </span>
          </div>
          <div style={{ ...ROW, color: 'var(--text-tertiary)' }}>
            <Info size={14} style={{ flexShrink: 0, marginTop: 1 }} />
            <span>
              Optional Databricks features in this plan:{' '}
              {(settings.capabilities || []).length
                ? settings.capabilities.map((c) => c.replace(/_/g, ' ')).join(', ')
                : 'none'}
              {settings.evidence?.status === 'valid'
                ? ` — capability proof from ${String(settings.evidence.completed_at || '').slice(0, 10)}`
                  + (settings.evidence.dbsql_version ? `, DBSQL ${settings.evidence.dbsql_version}` : '')
                  + ' (not re-checked during preview; checked again before deploying)'
                  + (settings.evidence.not_enabled_by_admin?.length
                    ? `; proven but not enabled by the admin: ${settings.evidence.not_enabled_by_admin.join(', ')}` : '')
                : settings.evidence?.reason ? ` — ${settings.evidence.reason}` : ''}
            </span>
          </div>
        </>
      )}
    </div>
  );
}

export default function DatabricksPlanPanel({
  plan,
  bindingPlan = null,
  projectId = 'preview',
  rows = [],
  sections = null,
  plannerOptions = null,
  onPlanChange,
  onPlannerOptionsChange,
  saveOptions = false,
  deployProjectId = '',
  // Project page (Check & plan): options are saved, then the server re-plans from the
  // saved names and options -- on-screen rows are never sent.
  savedChoicesOnly = false,
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [failedRevision, setFailedRevision] = useState(0);
  const [showDetails, setShowDetails] = useState(false);
  const [showInfo, setShowInfo] = useState(false);
  const latestSent = useRef(0);

  const settings = plan?.settings || {};
  const [mode, setMode] = useState(plannerOptions?.calculate_mode || settings.calculate_mode || 'approximate');
  const [excluded, setExcluded] = useState(() => new Set(plannerOptions?.excluded_measures || settings.excluded_measures || []));
  const findings = useMemo(() => classifyPlanFindings(plan, bindingPlan), [plan, bindingPlan]);
  const dependents = useMemo(() => excludedDependents(plan), [plan]);
  if (!plan) return null;

  const { status, revision } = planStatus(plan);
  // The saved project the plan belongs to (the plan itself may sit under the dry run's preview id).
  const projectTarget = planRequestProjectId(deployProjectId) !== 'preview'
    ? planRequestProjectId(deployProjectId) : planRequestProjectId(projectId);
  const stale = status === 'stale' || (failedRevision > revision);
  const summary = plan.summary || {};
  const requests = (plan.name_requests || []).filter((r) => r.status !== 'kept' || r.origin === 'user');
  const optionsChanged = mode !== (settings.calculate_mode || 'approximate')
    || [...excluded].sort().join('|') !== [...(settings.excluded_measures || [])].sort().join('|');
  const { blockers, decisions, info } = findings;
  const choices = decisions.approximate;
  const planMode = settings.calculate_mode || 'approximate';
  // The radio changed but the plan was not re-planned yet: the ticks would not show what
  // the chosen mode does, so they are greyed out until "Apply and re-plan".
  const modePending = mode !== planMode;
  const strictLeftOut = strictModeLeftOut(plan);
  const showModeBox = choices.length > 0 || planMode === 'strict' || modePending;

  const replan = async () => {
    const options = { calculate_mode: mode, excluded_measures: [...excluded].sort() };
    const revisionSent = Date.now();
    latestSent.current = revisionSent;
    setBusy(true);
    setError('');
    try {
      onPlannerOptionsChange?.(options);
      const target = savedChoicesOnly ? planRequestProjectId(deployProjectId) : planRequestProjectId(projectId);
      if ((saveOptions || savedChoicesOnly) && target !== 'preview') {
        await api.saveDatabricksPlannerOptions(target, options);
      }
      const res = await api.replanDatabricks(target, buildReplanBody({
        plan, rows, sections, planner: savedChoicesOnly ? null : options, revision: revisionSent, savedOnly: savedChoicesOnly,
      }));
      if (revisionSent !== latestSent.current) return;          // a newer request is in flight
      if (res?.status === 'valid' && res.plan) {
        if (!res.superseded) onPlanChange?.(res.plan);
      } else {
        setFailedRevision(revisionSent);
        setError(res?.error || 'Re-planning failed; the plan shown is out of date.');
      }
    } catch (err) {
      if (revisionSent === latestSent.current) {
        setFailedRevision(revisionSent);
        setError(err?.message || 'Re-planning failed; the plan shown is out of date.');
      }
    } finally {
      if (revisionSent === latestSent.current) setBusy(false);
    }
  };

  const toggle = (name) => setExcluded((prev) => {
    const next = new Set(prev);
    if (next.has(name)) next.delete(name); else next.add(name);
    return next;
  });

  const nothingToDo = blockers.length === 0 && decisions.missingTables.length === 0 && choices.length === 0;

  return (
    <div style={BOX} data-testid="databricks-plan-panel">
      {/* Summary line */}
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '10px 14px', flexWrap: 'wrap' }}>
        <span style={{ fontWeight: 700, fontSize: 13, color: 'var(--text-primary)' }}>Databricks plan</span>
        <span>
          {summary.views} view{summary.views === 1 ? '' : 's'} · {summary.measures_placed} measures
          {' '}({summary.approximate} approximate) · {summary.measures_left_out} left out
        </span>
        {stale ? (
          <span style={{ display: 'inline-flex', gap: 4, alignItems: 'center', color: RED, fontWeight: 700 }}>
            <AlertTriangle size={13} /> Out of date
          </span>
        ) : (
          <span style={{ display: 'inline-flex', gap: 4, alignItems: 'center', color: '#4ade80', fontWeight: 600 }}>
            <CheckCircle size={13} /> Current
          </span>
        )}
        <button type="button" aria-expanded={showDetails} onClick={() => setShowDetails((v) => !v)}
          style={{ ...BTN, marginLeft: 'auto' }}>
          <ChevronRight size={12} style={{ transform: showDetails ? 'rotate(90deg)' : 'none', transition: 'transform 0.15s' }} />
          Details
        </button>
      </div>
      {stale && (
        <div role="alert" style={{ ...ROW, color: '#fca5a5' }}>
          <AlertTriangle size={14} style={{ flexShrink: 0, marginTop: 1 }} />
          <span>
            {error || plan?.meta?.error || 'The last re-plan failed.'} The names below are from the last successful plan and
            do not reflect your latest changes. Fix the issue and re-plan, or run the dry run again.
          </span>
        </div>
      )}

      {/* Needs attention: blockers / decisions / information */}
      {nothingToDo && (
        <div style={{ ...ROW, color: '#4ade80' }}><CheckCircle size={13} /><span>Nothing needs your decision in this plan.</span></div>
      )}

      {blockers.length > 0 && (
        <div style={{ ...ROW, flexDirection: 'column', borderLeft: `3px solid ${RED}` }}>
          <span style={{ ...GROUP_TITLE, color: RED }}><AlertTriangle size={13} /> Publication blockers ({blockers.length}) — must be fixed before deploying</span>
          {blockers.map((b, i) => (
            <span key={`${b.code}-${i}`} style={{ overflowWrap: 'anywhere' }}>
              <strong style={{ color: 'var(--text-primary)' }}>{b.code.replace(/_/g, ' ')}</strong>
              {b.scope === 'table' && b.views?.length ? ` (table ${b.table}; views: ${b.views.join(', ')})`
                : b.view ? ` (${b.view})` : b.scope === 'model' ? ' (whole plan)' : ''}: {b.message}
            </span>
          ))}
        </div>
      )}

      {decisions.missingTables.length > 0 && (
        <div style={{ ...ROW, flexDirection: 'column', borderLeft: `3px solid ${AMBER}` }}>
          <span style={{ ...GROUP_TITLE, color: AMBER }}>
            Decision: {decisions.missingTables.length} table{decisions.missingTables.length === 1 ? '' : 's'} with no source in Unity Catalog
          </span>
          <span>
            Their views can only be deployed if empty placeholder tables are created (results are then not real data).
            You decide this when deploying, on the project page ("Create empty tables for missing sources").
            Or point Source Schemas at the real tables and run the check again.
          </span>
          <span style={{ color: 'var(--text-tertiary)', overflowWrap: 'anywhere' }}>
            {decisions.missingTables.map((t) => t.table).filter(Boolean).join(', ')}
          </span>
        </div>
      )}

      {showModeBox && (
        <div style={{ ...ROW, flexDirection: 'column', borderLeft: `3px solid ${AMBER}` }}>
          <span style={{ ...GROUP_TITLE, color: AMBER }}>
            {choices.length > 0
              ? `Decision: ${choices.length} approximate measure${choices.length === 1 ? '' : 's'} — keep or leave out`
              : 'Decision: approximate measures'}
          </span>
          <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', alignItems: 'center' }}>
            <span style={{ fontWeight: 600, color: 'var(--text-primary)' }}>CALCULATE mode:</span>
            {['approximate', 'strict'].map((m) => (
              <label key={m} style={{ display: 'inline-flex', gap: 4, alignItems: 'center', cursor: 'pointer' }}>
                <input type="radio" name="calc-mode" checked={mode === m} onChange={() => setMode(m)} />
                {m === 'approximate' ? 'Approximate (publish with a warning)' : 'Strict (leave approximate measures out)'}
              </label>
            ))}
          </div>
          {modePending && (
            <span style={{ color: AMBER }}>
              {mode === 'strict'
                ? 'Apply and re-plan to see what Strict leaves out: measures with CALCULATE filters, constants that would return NULL on empty data, and measures built on them. Time-intelligence-only measures stay (approximate) and can still be unticked.'
                : 'Apply and re-plan to bring back the measures Strict left out; then tick or untick them one by one.'}
            </span>
          )}
          {!modePending && planMode === 'strict' && strictLeftOut.length > 0 && (
            <span style={{ color: 'var(--text-tertiary)' }}>
              Left out by Strict mode ({strictLeftOut.length}): {strictLeftOut.join(', ')}
            </span>
          )}
          {choices.map((c) => (
            <label key={c.source_name} style={{ display: 'flex', gap: 8, cursor: modePending ? 'not-allowed' : 'pointer', opacity: modePending ? 0.5 : 1 }}>
              <input type="checkbox" disabled={modePending} checked={!excluded.has(c.source_name)} onChange={() => toggle(c.source_name)} />
              <span style={{ overflowWrap: 'anywhere' }}>
                <strong style={{ color: 'var(--text-primary)' }}>{c.source_name}</strong>
                {c.name ? <> → <code>{c.name}</code> ({c.view})</> : ' (unticked)'}
                {c.comment ? <span style={{ color: 'var(--text-tertiary)' }}> — {c.comment}</span> : null}
              </span>
            </label>
          ))}
          {dependents.length > 0 && (
            <span style={{ color: 'var(--text-tertiary)' }}>
              Also left out because they are built on an unticked measure: {dependents.map((d) => d.measure).join(', ')}
            </span>
          )}
          <div style={{ display: 'flex', justifyContent: 'flex-end', width: '100%', gap: 8, alignItems: 'center' }}>
            {error && !stale && <span style={{ color: RED, marginRight: 'auto' }}>{error}</span>}
            <button type="button" onClick={replan} disabled={busy} style={{ ...BTN, opacity: busy ? 0.6 : 1 }}>
              <RefreshCw size={11} /> {busy ? 'Re-planning…' : optionsChanged ? 'Apply and re-plan' : 'Re-plan'}
            </button>
          </div>
        </div>
      )}

      {info.length > 0 && (
        <div style={{ ...ROW, flexDirection: 'column' }}>
          <button type="button" aria-expanded={showInfo} onClick={() => setShowInfo((v) => !v)}
            style={{ ...GROUP_TITLE, background: 'none', border: 'none', padding: 0, cursor: 'pointer', color: 'var(--text-secondary)' }}>
            <ChevronRight size={12} style={{ transform: showInfo ? 'rotate(90deg)' : 'none', transition: 'transform 0.15s' }} />
            <Info size={13} /> Information ({info.length}) — notes only, nothing to decide
          </button>
          {showInfo && (
            <div style={{ maxHeight: 300, overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: 4 }}>
              {info.map((n, i) => (
                <span key={i} style={{ color: 'var(--text-tertiary)', overflowWrap: 'anywhere' }}>
                  <code>{n.source}</code>: {n.text}
                </span>
              ))}
            </div>
          )}
        </div>
      )}

      {showDetails && <Details plan={plan} bindingPlan={bindingPlan} requests={requests} />}

      {/* Operations live on the project page */}
      <div style={{ ...ROW, color: 'var(--text-tertiary)' }}>
        <Info size={13} style={{ flexShrink: 0, marginTop: 1 }} />
        <span>
          Deploy and the Genie space are on the project page after you finish
          {projectTarget !== 'preview' ? (
            <> — <a href={`/projects/${encodeURIComponent(projectTarget)}?tab=databricks`} style={{ color: 'var(--accent-blue)' }}>open the Deploy and Genie tab</a></>
          ) : null}.
        </span>
      </div>
    </div>
  );
}

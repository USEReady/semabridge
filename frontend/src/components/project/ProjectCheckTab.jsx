/**
 * Check & plan (Databricks projects only): run the check from the SAVED settings, per
 * model or for all, and review what it found -- readiness, table matches, the plan
 * (untick, view mode, re-plan from the saved names) and the field rows -- then go to
 * deploy. The plan shown is the model's ACTIVE plan (latest valid plan from the saved
 * settings), never an unsaved wizard check. The wizard is unchanged.
 */
import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { AlertTriangle, ArrowRight, Info, Loader2, Play, RotateCw } from 'lucide-react';
import { api } from '../../utils/api';
import { canProjectUpsert, normalizeSyncMode } from '../../utils/syncMode';
import {
  checkBanners, checkedWhen, isConfigConflict, jobFileForModel, modelStatus, setYamlOption, statusLabel, yamlOption,
} from '../../utils/projectCheck';
import PanelBoundary from '../common/PanelBoundary';
import TableBindingPlan from '../TableBindingPlan';
import DatabricksPlanPanel from '../DatabricksPlanPanel';
import CheckFieldList from './CheckFieldList';
import ChangeSummary from './ChangeSummary';
import CheckSqlPanel from './CheckSqlPanel';
import { cleanModelName } from '../../utils/checkSql';
import { Pill } from './projectUi';
import { btn, btnPrimary, btnSmall, card, faint, lbl, muted } from './projectStyles';
import { useProjectCheck } from './useProjectCheck';

const BANNER_TONE = {
  warn: { color: 'var(--color-warning)', bg: 'var(--color-warning-muted)', Icon: AlertTriangle },
  info: { color: 'var(--accent-blue)', bg: 'var(--color-accent-faint)', Icon: Info },
  n: { color: 'var(--text-secondary)', bg: 'var(--bg-surface-raised)', Icon: Info },
};

function Banner({ tone = 'n', children }) {
  const t = BANNER_TONE[tone] || BANNER_TONE.n;
  return (
    <div style={{ display: 'flex', gap: 8, alignItems: 'center', padding: '8px 12px', borderRadius: 8, background: t.bg, color: t.color, fontSize: 12 }}>
      <t.Icon size={14} style={{ flexShrink: 0 }} /> <span>{children}</span>
    </div>
  );
}

/** Copy / Upsert (kept on this tab): the project's sync mode, saved on the project. */
function SyncModeSwitch({ project, projectId }) {
  const [mode, setMode] = useState(() => normalizeSyncMode(project?.sync_mode || 'copy'));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const upsertAllowed = canProjectUpsert(project);
  const choose = async (next) => {
    if (next === mode || busy || (next === 'upsert' && !upsertAllowed)) return;
    setBusy(true);
    setError('');
    try {
      await api.updateProject(projectId, { sync_mode: next });
      try { localStorage.setItem(`project_${projectId}_syncMode`, next); } catch { /* storage unavailable */ }
      setMode(next);
    } catch (err) {
      setError(err?.message || 'The sync mode could not be saved.');
    } finally {
      setBusy(false);
    }
  };
  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
      <span style={faint}>Mode</span>
      <div style={{ display: 'inline-flex', border: '1px solid var(--border-main)', borderRadius: 8, overflow: 'hidden' }}>
        {['copy', 'upsert'].map((opt) => {
          const disabled = opt === 'upsert' && !upsertAllowed;
          return (
            <button key={opt} type="button" disabled={busy || disabled} onClick={() => choose(opt)}
              title={disabled ? 'Upsert needs a first deployment' : undefined}
              style={{
                padding: '4px 12px', fontSize: 12, border: 'none', cursor: disabled ? 'not-allowed' : 'pointer',
                background: mode === opt ? 'var(--accent-blue)' : 'transparent',
                color: mode === opt ? '#fff' : disabled ? 'var(--text-tertiary)' : 'var(--text-secondary)',
              }}>
              {opt === 'copy' ? 'Copy' : 'Upsert'}
            </button>
          );
        })}
      </div>
      {error && <span style={{ ...faint, color: 'var(--color-error)' }}>{error}</span>}
    </div>
  );
}

/** AI assistance: the project's options.auto_relationships / generate_descriptions,
 *  saved with the version loaded (a save elsewhere meanwhile asks to reload). */
function AiAssistance({ projectId }) {
  const [cfg, setCfg] = useState(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const load = () => api.getProjectConfig(projectId, { noCache: true })
    .then((c) => { setCfg(c); setError(''); })
    .catch((err) => setError(err?.message || 'The settings could not be read.'));
  useEffect(() => { load(); }, [projectId]); // eslint-disable-line react-hooks/exhaustive-deps
  const toggle = async (key) => {
    if (!cfg || busy) return;
    setBusy(true);
    setError('');
    try {
      const text = setYamlOption(cfg.config_yaml, key, !yamlOption(cfg.config_yaml, key, true));
      const saved = await api.saveProjectConfig(projectId, text, { baseVersion: cfg.version });
      setCfg({ ...cfg, config_yaml: text, version: saved?.version ?? cfg.version });
    } catch (err) {
      setError(isConfigConflict(err)
        ? 'The settings were saved elsewhere since this page loaded. Reloaded them: try again.'
        : (err?.message || 'The setting could not be saved.'));
      if (isConfigConflict(err)) load();
    } finally {
      setBusy(false);
    }
  };
  const row = (key, label, description) => (
    <label style={{ display: 'flex', gap: 8, alignItems: 'flex-start', fontSize: 12, cursor: cfg ? 'pointer' : 'default' }}>
      <input type="checkbox" disabled={!cfg || busy} checked={yamlOption(cfg?.config_yaml, key, true)} onChange={() => toggle(key)} />
      <span><b>{label}</b><br /><span style={faint}>{description} Applies to the next check.</span></span>
    </label>
  );
  return (
    <div style={card}>
      <span style={lbl}>AI assistance</span>
      {row('auto_relationships', 'Find missing relationships', 'Suggests relationships the model does not declare.')}
      {row('generate_descriptions', 'Write descriptions', 'Fills in missing field descriptions.')}
      {error && <span style={{ ...faint, color: 'var(--color-error)' }}>{error}</span>}
    </div>
  );
}

const LEGEND = [
  { group: 'Model status', items: [
    ['var(--color-success)', 'Ready', 'Checked; nothing blocks publishing'],
    ['var(--color-warning)', 'Ready (placeholders)', 'Some tables have no source yet: deploy creates them empty (no real data)'],
    ['var(--color-warning)', 'Needs attention', 'Something blocks publishing, the settings changed, or a re-plan is needed'],
    ['var(--accent-blue)', 'Checking…', 'A check is running'],
    ['var(--text-tertiary)', 'Not checked', 'No current plan: run the check'],
  ] },
  { group: 'Field dots', items: [
    ['var(--color-success)', 'In a view', ''],
    ['var(--accent-blue)', 'In a view, approximate', 'May differ from Power BI under some slicers'],
    ['var(--accent-purple)', 'Written by you', 'Your own expression: checked for safety, staged before publishing, not verified until BI-Truth matches'],
    ['var(--color-warning)', 'Left out', 'Measure not in any view; the reason is shown'],
    ['var(--text-tertiary)', 'Not a field / not checked', 'Column in no view (reason shown), or not in the last check'],
  ] },
  { group: 'Plan panel stripes', items: [
    ['#f87171', 'Blocker', 'The view cannot be published until this is fixed'],
    ['#fbbf24', 'Decision', 'Your choice: approximate measures, or empty placeholder tables'],
    ['var(--text-tertiary)', 'Information', 'Notes only, nothing to do'],
  ] },
];

function ColourLegend() {
  return (
    <details style={{ fontSize: 12 }}>
      <summary style={{ cursor: 'pointer', color: 'var(--text-secondary)' }}>What the colours mean</summary>
      <div style={{ ...card, marginTop: 6, gap: 8 }}>
        {LEGEND.map((g) => (
          <div key={g.group} style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            <span style={lbl}>{g.group}</span>
            {g.items.map(([color, name, meaning]) => (
              <div key={name} style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <span style={{ width: 10, height: 10, borderRadius: 999, background: color, flexShrink: 0 }} />
                <span style={{ fontWeight: 600, minWidth: 170 }}>{name}</span>
                {meaning && <span style={faint}>{meaning}</span>}
              </div>
            ))}
          </div>
        ))}
      </div>
    </details>
  );
}

function ModelList({ status, selectedKey, onSelect, onRun, running, job }) {
  return (
    <div style={{ ...card, padding: 0, gap: 0, maxHeight: 260, overflowY: 'auto' }}>
      {status.models.map((m) => {
        const st = modelStatus(m);
        const file = jobFileForModel(job, m);
        const busy = running && file && ['pending', 'running'].includes(file.status);
        const selected = m.model_key === selectedKey;
        return (
          <div key={m.model_key || '_'} role="button" tabIndex={0} onClick={() => onSelect(m.model_key)}
            onKeyDown={(e) => { if (e.key === 'Enter') onSelect(m.model_key); }}
            style={{
              display: 'flex', alignItems: 'center', gap: 10, padding: '10px 14px', cursor: 'pointer',
              borderBottom: '1px solid var(--border-light)', background: selected ? 'var(--bg-surface-raised)' : 'transparent',
            }}>
            <span style={{ fontWeight: 600, fontSize: 13, minWidth: 160 }} title={m.label}>{cleanModelName(m.label)}</span>
            <Pill tone={busy ? 'info' : st.tone === 'placeholder' ? 'warn' : st.tone}>{busy ? 'Checking…' : statusLabel(st)}</Pill>
            <span style={{ ...faint, flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{checkedWhen(m)}</span>
            {file?.status === 'failed' && <Pill tone="err" title={file.error_message || ''}>Last check failed</Pill>}
            <button type="button" style={btnSmall} disabled={running}
              onClick={(e) => { e.stopPropagation(); onRun([m.model_key]); }}>
              <RotateCw size={11} /> Re-run
            </button>
          </div>
        );
      })}
    </div>
  );
}

/** Stays at the top while scrolling: which model the page shows, and a one-click switch. */
function ModelSwitcher({ status, selectedKey, onSelect, hasPlan }) {
  return (
    <div style={{
      position: 'sticky', top: 0, zIndex: 5, display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap',
      padding: '8px 12px', borderRadius: 8, border: '1px solid var(--accent-blue)',
      background: 'var(--bg-surface, var(--bg-main))', boxShadow: '0 4px 12px rgba(0,0,0,0.25)',
    }}>
      <span style={{ ...lbl, marginRight: 4 }}>Showing model</span>
      <div role="tablist" aria-label="Model" style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
        {status.models.map((m) => {
          const on = m.model_key === selectedKey;
          const st = modelStatus(m);
          return (
            <button key={m.model_key || '_'} type="button" role="tab" aria-selected={on} title={m.label}
              onClick={() => onSelect(m.model_key)}
              style={{
                display: 'inline-flex', alignItems: 'center', gap: 6, cursor: 'pointer', fontSize: 12.5, padding: '5px 12px',
                borderRadius: 999, border: `1px solid ${on ? 'var(--accent-blue)' : 'var(--border-main)'}`,
                background: on ? 'color-mix(in srgb, var(--accent-blue) 22%, transparent)' : 'transparent',
                color: on ? 'var(--text-primary)' : 'var(--text-secondary)', fontWeight: on ? 700 : 500,
              }}>
              {cleanModelName(m.label)}
              <span style={{ fontSize: 10.5, color: 'var(--text-tertiary)', fontWeight: 400 }}>{statusLabel(st)}</span>
            </button>
          );
        })}
      </div>
      <span style={{ flex: 1 }} />
      {hasPlan && (
        <a href="#databricks-sql" style={{ fontSize: 12, color: 'var(--accent-blue)', textDecoration: 'none' }}
          onClick={(e) => { e.preventDefault(); document.getElementById('databricks-sql')?.scrollIntoView({ behavior: 'smooth', block: 'start' }); }}>
          Databricks SQL ↓
        </a>
      )}
    </div>
  );
}

export default function ProjectCheckTab({ projectId, project, initialModel = null }) {
  const check = useProjectCheck(projectId, initialModel);
  const { status, statusError, detail, progress, job, jobError, starting, start, selectedKey, setSelectedKey } = check;
  const running = Boolean(progress?.running) || starting;

  if (statusError) return <div style={{ ...card, color: 'var(--color-error)' }}>{statusError}</div>;
  if (!status) return <div style={{ ...card, ...muted }}><Loader2 size={14} className="animate-spin" /> Loading the check…</div>;

  const model = status.models.find((m) => m.model_key === selectedKey) || status.models[0];
  const st = model ? modelStatus(model) : null;
  const failedFile = jobFileForModel(job, model);
  const result = detail.key === model?.model_key ? detail.result : null;
  const plan = detail.key === model?.model_key ? detail.plan : null;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
        <button type="button" style={btnPrimary} disabled={running} onClick={() => start(null)}>
          {running ? <Loader2 size={13} className="animate-spin" /> : <Play size={13} />}
          {status.single ? ' Run the check' : ' Run check for all'}
        </button>
        {progress && <span style={muted}>{progress.text}</span>}
        {jobError && <span style={{ ...muted, color: 'var(--color-error)' }}>{jobError}</span>}
        <span style={{ flex: 1 }} />
        <SyncModeSwitch project={project} projectId={projectId} />
      </div>

      {checkBanners(status).map((b) => <Banner key={b.text} tone={b.tone}>{b.text}</Banner>)}
      <ColourLegend />

      {!status.single && (
        <ModelList status={status} selectedKey={model?.model_key} onSelect={setSelectedKey} onRun={start}
          running={running} job={job} />
      )}

      {model && (
        <>
          {!status.single && (
            <ModelSwitcher status={status} selectedKey={model.model_key} onSelect={setSelectedKey} hasPlan={Boolean(plan)} />
          )}
          <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap' }}>
            <div style={card}>
              <span style={lbl}>Readiness{status.single ? '' : ` · ${cleanModelName(model.label)}`}</span>
              <span style={{ fontSize: 13, color: st.tone === 'warn' || st.tone === 'placeholder' ? 'var(--color-warning)' : 'var(--text-primary)' }}>{st.text}</span>
              {failedFile?.status === 'failed' && (
                <span style={{ ...muted, color: 'var(--color-error)' }}>Last check failed: {failedFile.error_message || 'see the run log'}</span>
              )}
              <span style={faint} title={status.destination || ''}>Target: {status.destination || '<catalog>.<schema>'}</span>
              <span style={faint}>{(model.files || []).map((f) => String(f).split(/[\\/]/).pop()).join(', ')}{checkedWhen(model) ? ` · ${checkedWhen(model)}` : ''}</span>
              {status.single && (
                <button type="button" style={{ ...btnSmall, alignSelf: 'flex-start' }} disabled={running} onClick={() => start([model.model_key])}>
                  <RotateCw size={11} /> Re-run
                </button>
              )}
            </div>
            <AiAssistance projectId={projectId} />
          </div>

          {detail.loading && <div style={{ ...muted }}><Loader2 size={13} className="animate-spin" /> Loading the plan…</div>}
          {detail.error && <div style={{ ...muted, color: 'var(--color-error)' }}>{detail.error}</div>}

          {plan && (
            <PanelBoundary name="Changes">
              <ChangeSummary projectId={projectId} modelKey={model.model_key} refreshKey={plan?.meta?.revision || 0} />
            </PanelBoundary>
          )}

          {result?.table_binding_plan && (
            <PanelBoundary name="Table matches">
              <div style={{ maxHeight: 320, overflowY: 'auto', borderRadius: 6 }}>
                <TableBindingPlan plan={result.table_binding_plan} style={{ marginTop: 0 }} />
              </div>
            </PanelBoundary>
          )}

          {plan && (
            <PanelBoundary name="Databricks plan">
              <DatabricksPlanPanel
                plan={plan}
                bindingPlan={result?.table_binding_plan}
                projectId={detail.cacheProjectId || projectId}
                deployProjectId={projectId}
                plannerOptions={plan.settings ? { calculate_mode: plan.settings.calculate_mode, excluded_measures: plan.settings.excluded_measures } : null}
                onPlanChange={check.onPlanChange}
                savedChoicesOnly
              />
            </PanelBoundary>
          )}

          {plan && (
            <PanelBoundary name="Field mappings">
              <CheckFieldList projectId={projectId} plan={plan} result={result} model={model}
                columnReasons={detail.columnReasons} renames={detail.renames}
                onSaved={() => { check.reload(); check.reloadDetail(); }} />
            </PanelBoundary>
          )}

          {plan && (
            <PanelBoundary name="Databricks SQL">
              <CheckSqlPanel key={model.model_key || '_'} plan={plan} result={result} />
            </PanelBoundary>
          )}

          {plan && (
            <Link to={`/projects/${projectId}?tab=databricks${model.model_key ? `&model=${encodeURIComponent(model.model_key)}` : ''}`}
              style={{ ...btn, alignSelf: 'flex-end', textDecoration: 'none', display: 'inline-flex', gap: 6, alignItems: 'center' }}>
              Go to deploy <ArrowRight size={13} />
            </Link>
          )}
        </>
      )}
    </div>
  );
}

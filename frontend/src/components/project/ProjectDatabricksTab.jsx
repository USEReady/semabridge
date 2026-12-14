/**
 * Project page, Databricks tab: the operations that used to live in wizard
 * step 5 -- deploy (preview -> confirm -> results, reconcile, re-verify) and the
 * Genie space -- plus an Ask AI summary.
 *
 * Works without any wizard state: GET /projects/{id}/databricks/plans finds each
 * model's newest plan (wherever the wizard stored it) and, separately, its last
 * verified deployment. The selected model scopes every operation below it.
 * The deploy and Genie components are reused unchanged, with the same
 * confirmation steps and server-side authorization.
 */
import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { AlertTriangle, ArrowRight, Info } from 'lucide-react';
import { api } from '../../utils/api';
import DatabricksDeploySection from '../DatabricksDeploySection';
import GenieSpacePanel from '../GenieSpacePanel';
import ChangeSummary from './ChangeSummary';
import DriftCheck from './DriftCheck';
import DeployAllModels from './DeployAllModels';
import GenieBatchUpdate from './GenieBatchUpdate';
import { modelName } from '../../utils/deployBatch';
import { claimForModel, claimLine } from '../../utils/modelClaims';
import { Pill } from './projectUi';
import { btnSmall, card, faint, lbl, muted } from './projectStyles';

// The deploy and Genie components are styled for a 12px panel (as in the wizard).
const PANEL = { ...card, padding: 0, gap: 0, fontSize: 12, color: 'var(--text-secondary)' };
const PRIMARY_SMALL = { background: 'var(--accent-blue)', borderColor: 'var(--accent-blue)', color: '#fff' };

function revisionText(rev) {
  return rev ? String(rev) : '—';
}

function Row({ label, children }) {
  return (
    <div style={{ display: 'grid', gridTemplateColumns: '170px minmax(0,1fr)', gap: 10, alignItems: 'baseline', fontSize: 13 }}>
      <span style={faint}>{label}</span>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center', minWidth: 0 }}>{children}</div>
    </div>
  );
}

/** "Held by this project in catalog.schema" (one model, one project, one schema). */
function ModelClaim({ projectId, modelKey }) {
  const [claims, setClaims] = useState(null);
  useEffect(() => {
    let alive = true;
    api.listDatabricksClaims(projectId)
      .then((d) => alive && setClaims(d?.claims || []))
      .catch(() => alive && setClaims(null));
    return () => { alive = false; };
  }, [projectId]);
  const claim = claimForModel(claims, modelKey);
  if (!claim) return null;
  return (
    <Row label="Model held">
      <Pill tone={claim.state === 'conflict' ? 'err' : 'n'}>{claim.state === 'conflict' ? 'conflict' : 'held here'}</Pill>
      <span style={muted}>{claimLine(claim)}</span>
    </Row>
  );
}

function ModelStatus({ projectId, model }) {
  const plan = model.plan;
  const dep = model.deployed;
  const differs = plan && dep && dep.revision && plan.plan_revision !== dep.revision;
  return (
    <div style={card}>
      <span style={lbl}>Plan and deployment</span>
      <Row label="Planned (latest plan)">
        {plan ? (
          <>
            <code>{revisionText(plan.plan_revision)}</code>
            <Pill tone={plan.plan_status === 'stale' ? 'warn' : 'ok'}>{plan.plan_status}</Pill>
            {plan.publication_blocked && <Pill tone="err">publication blocked</Pill>}
            <span style={muted}>{plan.views} views · {plan.measures_placed} measures · {plan.measures_left_out} left out</span>
          </>
        ) : (
          <span style={muted}>No plan yet</span>
        )}
      </Row>
      <Row label="Deployed (last verified)">
        {dep ? (
          <>
            <code>{revisionText(dep.revision)}</code>
            <Pill tone="ok">{dep.views_verified} views verified</Pill>
            {dep.views_latest_unverified > 0 && <Pill tone="warn">{dep.views_latest_unverified} latest change not verified</Pill>}
            {dep.verified_at && <span style={faint}>{new Date(dep.verified_at).toLocaleString()}</span>}
          </>
        ) : (
          <span style={muted}>{model.deploy_error || 'Nothing deployed and verified yet'}</span>
        )}
      </Row>
      <ModelClaim projectId={projectId} modelKey={model.model_key || ''} />
      {differs && (
        <div style={{ ...muted, display: 'flex', gap: 6, alignItems: 'center' }}>
          <Info size={13} /> The latest plan differs from what is deployed. Deploy to bring Databricks up to date.
        </div>
      )}
      {plan && <ChangeSummary projectId={projectId} modelKey={model.model_key || ''} refreshKey={plan.plan_revision || 0} />}
      {dep && <DriftCheck projectId={projectId} modelKey={model.model_key || ''} />}
      {plan?.plan_status === 'stale' && (
        <div style={{ ...muted, display: 'flex', gap: 6, alignItems: 'center', color: 'var(--color-warning)' }}>
          <AlertTriangle size={13} /> The plan is out of date{plan.plan_error ? `: ${plan.plan_error}` : ''}. Re-plan or run the check in Check & plan.
        </div>
      )}
      <Link to={`/projects/${projectId}?tab=check${model.model_key ? `&model=${encodeURIComponent(model.model_key)}` : ''}`} style={{ fontSize: 12, color: 'var(--accent-blue)', textDecoration: 'none', display: 'inline-flex', gap: 4, alignItems: 'center' }}>
        Review or change the plan in Check and plan <ArrowRight size={12} />
      </Link>
    </div>
  );
}

const GATE_LABELS = {
  baseline: 'Basic metric views',
  one_to_many_joins: 'One-to-many joins',
  mixed_root_views: 'Views mixing several tables',
  constant_coalesce: 'Constants and COALESCE',
};

function proofText(proof) {
  if (!proof) return '';
  if (proof.status === 'valid') {
    const when = proof.completed_at ? new Date(proof.completed_at).toLocaleString() : '';
    return [when && `proven ${when}`, proof.dbsql_version && `Databricks SQL ${proof.dbsql_version}`].filter(Boolean).join(' · ');
  }
  return proof.reason || proof.status;
}

/** Capability probes: a one-time proof per workspace and warehouse that deploy requires.
 *  Status is read-only; running creates and drops only its own test views, after a confirm. */
function ProbesPanel({ projectId }) {
  const [status, setStatus] = useState(null);
  const [error, setError] = useState('');
  const [target, setTarget] = useState(null);
  const [confirming, setConfirming] = useState(false);
  const [running, setRunning] = useState(false);
  const [report, setReport] = useState(null);

  const load = () => api.getDatabricksProbeStatus(projectId)
    .then((d) => {
      setStatus(d);
      setTarget((t) => t ?? (d.default_probe_schema ? `${d.default_probe_schema.catalog}.${d.default_probe_schema.schema}` : ''));
    })
    .catch((err) => setError(err?.message || 'The probe status could not be read.'));

  useEffect(() => {
    let alive = true;
    api.getDatabricksProbeStatus(projectId)
      .then((d) => {
        if (!alive) return;
        setStatus(d);
        setTarget(d.default_probe_schema ? `${d.default_probe_schema.catalog}.${d.default_probe_schema.schema}` : '');
      })
      .catch((err) => alive && setError(err?.message || 'The probe status could not be read.'));
    return () => {
      alive = false;
    };
  }, [projectId]);

  const parts = String(target || '').trim().split('.');
  const validTarget = parts.length === 2 && parts.every(Boolean);

  const run = async () => {
    setRunning(true);
    setError('');
    setReport(null);
    try {
      const out = await api.runDatabricksProbes(projectId, { catalog: parts[0], schema: parts[1] });
      setReport(out);
      setConfirming(false);
      await load();
    } catch (err) {
      setError(err?.message || 'The probes could not run.');
    } finally {
      setRunning(false);
    }
  };

  if (!status && !error) return null;
  const proof = status?.proof;
  const valid = proof?.status === 'valid';
  const cleanupErrors = report?.cleanup?.errors || [];
  const leftOver = report?.cleanup?.left_untouched || [];

  return (
    <div style={card}>
      <span style={lbl}>Capability probes</span>
      <Row label="Proof for this warehouse">
        {status && <Pill tone={valid ? 'ok' : 'warn'}>{valid ? 'valid' : 'needed'}</Pill>}
        <span style={muted}>{proofText(proof)}</span>
      </Row>
      {valid && proof.gates && (
        <Row label="Proven">
          {Object.entries(proof.gates).map(([g, outcome]) => (
            <Pill key={g} tone={outcome === 'proven' ? 'ok' : 'n'} title={outcome || 'not run'}>{GATE_LABELS[g] || g}</Pill>
          ))}
        </Row>
      )}
      <span style={faint}>
        Deploy needs a proof that this warehouse handles metric views the way SemaBridge writes them. Run the probes once per
        workspace and warehouse, and again if the warehouse or Databricks version changes.
      </span>
      {status?.connected === false ? (
        <span style={{ ...muted, color: 'var(--color-warning)' }}>No Databricks connection is configured for this project.</span>
      ) : (
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
          <span style={faint}>Test schema</span>
          <input value={target || ''} onChange={(e) => { setTarget(e.target.value); setConfirming(false); }}
            placeholder="catalog.schema (an existing schema)" disabled={running}
            style={{ padding: '5px 8px', borderRadius: 8, border: '1px solid var(--border-main)', background: 'var(--bg-input)', color: 'var(--text-primary)', fontSize: 12, minWidth: 260 }} />
          {!confirming ? (
            <button type="button" style={btnSmall} disabled={!validTarget || running} onClick={() => setConfirming(true)}>
              {valid ? 'Run probes again…' : 'Run probes…'}
            </button>
          ) : (
            <>
              <button type="button" style={{ ...btnSmall, ...PRIMARY_SMALL }} disabled={running} onClick={run}>
                {running ? 'Running… (about a minute)' : 'Confirm and run'}
              </button>
              {!running && <button type="button" style={btnSmall} onClick={() => setConfirming(false)}>Cancel</button>}
            </>
          )}
        </div>
      )}
      {confirming && !running && (
        <span style={muted}>
          This creates about 11 small test metric views named <code>semabridge_probe_…</code> in <code>{target}</code>, queries them,
          and drops them again. Nothing else is created, changed or dropped. The warehouse will start if it is stopped.
        </span>
      )}
      {error && <span style={{ ...muted, color: 'var(--color-error)' }}>{error}</span>}
      {report && (
        <span style={muted}>
          Finished: {Object.entries(report.gates || {}).map(([g, v]) => `${GATE_LABELS[g] || g} ${v?.outcome || '?'}`).join(' · ')}.
          {' '}Cleaned up {report.cleanup?.dropped?.length || 0} test view(s)
          {cleanupErrors.length ? `; ${cleanupErrors.length} cleanup error(s)` : ''}
          {leftOver.length ? `; left untouched: ${leftOver.join(', ')}` : ''}. Preview the deploy again to use the new proof.
        </span>
      )}
    </div>
  );
}

function AskAiSummary({ projectId, modelKey }) {
  const [info, setInfo] = useState(null);
  useEffect(() => {
    let alive = true;
    api.listGenieSpaces(projectId)
      .then((d) => alive && setInfo(d))
      .catch(() => alive && setInfo({ error: true }));
    return () => {
      alive = false;
    };
  }, [projectId]);
  if (!info) return null;
  const settings = info.ask_ai || {};
  const row = (info.models || []).find((m) => (m.model_key || '') === (modelKey || ''));
  const space = row?.status?.state;
  const hasSpace = Boolean(row?.status?.space_id) && space !== 'missing_in_genie';
  const manual = (settings.manual_space_ids || []).includes(modelKey || '');
  const available = (hasSpace || manual) && settings.allowed_users > 0;
  return (
    <div style={card}>
      <span style={lbl}>Ask AI (Genie)</span>
      <Row label="Enabled (project setting)">
        <Pill tone={settings.enabled ? 'ok' : 'n'}>{settings.enabled ? 'on' : 'off'}</Pill>
        <span style={faint}>Changed in Settings</span>
      </Row>
      <Row label="Available for this model">
        <Pill tone={available ? 'ok' : 'warn'}>{available ? 'yes' : 'not yet'}</Pill>
        <span style={muted}>
          {hasSpace || manual ? 'Genie space ✓' : 'no Genie space'}
          {' · '}
          {settings.allowed_users > 0 ? `${settings.allowed_users} allowed user(s)` : 'allowed users: none (nobody can ask)'}
        </span>
      </Row>
      {settings.enabled && available && (
        <Link to={`/ask?project=${encodeURIComponent(projectId)}`} style={{ fontSize: 12, color: 'var(--accent-blue)', textDecoration: 'none' }}>Open Ask AI →</Link>
      )}
    </div>
  );
}

export default function ProjectDatabricksTab({ projectId, initialModel = null, justFinished = false }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState('');
  const [selected, setSelected] = useState(initialModel);
  const [refresh, setRefresh] = useState(0);

  useEffect(() => {
    let alive = true;
    api.listDatabricksPlans(projectId)
      .then((d) => alive && setData(d))
      .catch((err) => alive && setError(err?.message || 'The Databricks plans could not be read.'));
    return () => {
      alive = false;
    };
  }, [projectId, refresh]);

  if (error) return <div style={{ ...card, color: 'var(--color-error)' }}>{error}</div>;
  if (!data) return <div style={faint}>Loading…</div>;
  const models = data.models || [];
  if (!models.length) {
    return (
      <div style={card}>
        <span style={lbl}>Databricks</span>
        <span style={muted}>No Databricks plan for this project yet. Run the check in step 5 of the project setup first.</span>
        <Link to={`/projects/${projectId}/edit`} style={{ fontSize: 12, color: 'var(--accent-blue)', textDecoration: 'none' }}>Open step 5 →</Link>
      </div>
    );
  }
  const modelKey = selected ?? models[0].model_key;
  const model = models.find((m) => m.model_key === modelKey) || models[0];
  const plan = model.plan;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      {justFinished && (
        <div style={{ ...card, flexDirection: 'row', alignItems: 'center', gap: 8, borderColor: 'var(--accent-blue)' }}>
          <Info size={15} color="var(--accent-blue)" />
          <span style={{ fontSize: 13 }}>
            Project setup is finished. <strong>Next:</strong> preview and deploy the metric views below, then create the Genie space.
          </span>
        </div>
      )}

      {models.length > 1 && <DeployAllModels projectId={projectId} models={models} onDeployed={() => setRefresh((r) => r + 1)} />}

      {models.length > 1 && (
        <div style={card}>
          <span style={lbl}>Update all Genie spaces</span>
          <GenieBatchUpdate key={`genie-all-${refresh}`} projectId={projectId} standalone
            nameOf={Object.fromEntries(models.map((m) => [m.model_key || '', modelName(m)]))} />
        </div>
      )}

      {models.length > 1 && (
        <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13 }}>
          <span style={faint}>Power BI model</span>
          <select value={model.model_key} onChange={(e) => setSelected(e.target.value)}
            style={{ padding: '5px 8px', borderRadius: 8, border: '1px solid var(--border-main)', background: 'var(--bg-input)', color: 'var(--text-primary)', fontSize: 13 }}>
            {models.map((m) => <option key={m.model_key || '_'} value={m.model_key}>{modelName(m)}</option>)}
          </select>
          <span style={faint}>Deploy, reconcile and the Genie space below apply to this model only.</span>
        </label>
      )}

      {/* side by side when there is room; stacked on narrow screens */}
      <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap', alignItems: 'stretch' }}>
        <div style={{ flex: '1 1 460px', minWidth: 0, display: 'flex' }}>
          <ModelStatus projectId={projectId} model={model} />
        </div>
        <div style={{ flex: '1 1 460px', minWidth: 0, display: 'flex' }}>
          <ProbesPanel projectId={projectId} />
        </div>
      </div>

      <div style={PANEL}>
        <div style={{ padding: '12px 16px 4px' }}>
          <span style={lbl}>Deploy{models.length > 1 ? ` · ${modelName(model)}` : ''}</span>
        </div>
        {plan && plan.plan_status !== 'stale' ? (
          <div style={{ maxHeight: '70vh', overflowY: 'auto' }}>
            <DatabricksDeploySection key={`deploy-${model.model_key}`} projectId={projectId}
              modelSubdir={plan.model_subdir || ''} cacheProjectId={plan.cache_project_id || ''} />
          </div>
        ) : (
          <div style={{ padding: '8px 16px 14px', ...muted }}>
            {plan ? 'Re-plan in step 5 before deploying: the plan is out of date.' : 'Run the check in step 5 to make a plan first.'}
          </div>
        )}
      </div>

      <div style={PANEL}>
        <div style={{ padding: '12px 16px 4px' }}>
          <span style={lbl}>Genie space{models.length > 1 ? ` · ${modelName(model)}` : ''}</span>
        </div>
        <div style={{ maxHeight: '70vh', overflowY: 'auto' }}>
          <GenieSpacePanel key={`genie-${model.model_key}`} projectId={projectId} modelKey={model.model_key} />
        </div>
      </div>

      <AskAiSummary projectId={projectId} modelKey={model.model_key} />
    </div>
  );
}

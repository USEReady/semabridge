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
import { Pill } from './projectUi';
import { card, faint, lbl, muted } from './projectStyles';

// The deploy and Genie components are styled for a 12px panel (as in the wizard).
const PANEL = { ...card, padding: 0, gap: 0, fontSize: 12, color: 'var(--text-secondary)' };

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
      {differs && (
        <div style={{ ...muted, display: 'flex', gap: 6, alignItems: 'center' }}>
          <Info size={13} /> The latest plan differs from what is deployed. Deploy to bring Databricks up to date.
        </div>
      )}
      {plan?.plan_status === 'stale' && (
        <div style={{ ...muted, display: 'flex', gap: 6, alignItems: 'center', color: 'var(--color-warning)' }}>
          <AlertTriangle size={13} /> The plan is out of date{plan.plan_error ? `: ${plan.plan_error}` : ''}. Re-plan in step 5.
        </div>
      )}
      <Link to={`/projects/${projectId}/edit`} style={{ fontSize: 12, color: 'var(--accent-blue)', textDecoration: 'none', display: 'inline-flex', gap: 4, alignItems: 'center' }}>
        Review or change the plan in step 5 <ArrowRight size={12} />
      </Link>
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

  useEffect(() => {
    let alive = true;
    api.listDatabricksPlans(projectId)
      .then((d) => alive && setData(d))
      .catch((err) => alive && setError(err?.message || 'The Databricks plans could not be read.'));
    return () => {
      alive = false;
    };
  }, [projectId]);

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

      {models.length > 1 && (
        <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13 }}>
          <span style={faint}>Power BI model</span>
          <select value={model.model_key} onChange={(e) => setSelected(e.target.value)}
            style={{ padding: '5px 8px', borderRadius: 8, border: '1px solid var(--border-main)', background: 'var(--bg-input)', color: 'var(--text-primary)', fontSize: 13 }}>
            {models.map((m) => <option key={m.model_key || '_'} value={m.model_key}>{m.display_name}</option>)}
          </select>
          <span style={faint}>Deploy, reconcile and the Genie space below apply to this model only.</span>
        </label>
      )}

      <ModelStatus projectId={projectId} model={model} />

      <div style={PANEL}>
        <div style={{ padding: '12px 16px 4px' }}>
          <span style={lbl}>Deploy{models.length > 1 ? ` · ${model.display_name}` : ''}</span>
        </div>
        {plan && plan.plan_status !== 'stale' ? (
          <DatabricksDeploySection key={`deploy-${model.model_key}`} projectId={projectId}
            modelSubdir={plan.model_subdir || ''} cacheProjectId={plan.cache_project_id || ''} />
        ) : (
          <div style={{ padding: '8px 16px 14px', ...muted }}>
            {plan ? 'Re-plan in step 5 before deploying: the plan is out of date.' : 'Run the check in step 5 to make a plan first.'}
          </div>
        )}
      </div>

      <div style={PANEL}>
        <div style={{ padding: '12px 16px 4px' }}>
          <span style={lbl}>Genie space{models.length > 1 ? ` · ${model.display_name}` : ''}</span>
        </div>
        <GenieSpacePanel key={`genie-${model.model_key}`} projectId={projectId} modelKey={model.model_key} />
      </div>

      <AskAiSummary projectId={projectId} modelKey={model.model_key} />
    </div>
  );
}

import { authFetch } from '../../utils/api';

/** Engines the Ask AI page can run on (values are what /api/ai/* expects). */
export const ENGINES = [
  { id: 'SNOWFLAKE', label: 'Snowflake Cortex' },
  { id: 'DATABRICKS', label: 'Databricks Genie' },
  { id: 'LOCAL', label: 'Local' },
];

async function readError(res, fallback) {
  try {
    const data = await res.json();
    const detail = data?.detail ?? data?.error ?? data?.message;
    if (typeof detail === 'string') return detail;
    if (detail) return JSON.stringify(detail);
  } catch {
    /* body was not JSON */
  }
  return `${fallback} (HTTP ${res.status})`;
}

function postJson(url, body) {
  return authFetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
}

/**
 * Compile a question into governed SQL, then run it. Throws an Error with a
 * `stage` ('compile' | 'run') so the UI can say which step failed.
 */
export async function askQuestion({ question, target, projectId, allowOfflineDraft = false, semanticView = null }) {
  let plan;
  try {
    const res = await postJson('/api/ai/nl-query', {
      prompt: question,
      dialect: target,
      target,
      project_id: projectId || undefined,
      // Multi-model projects: the view the user picked after an ambiguous question.
      semantic_view: semanticView || undefined,
      allow_offline_draft: Boolean(allowOfflineDraft),
    });
    if (!res.ok) throw new Error(await readError(res, 'Could not interpret the question'));
    plan = await res.json();
  } catch (err) {
    err.stage = 'compile';
    throw err;
  }

  if (!plan?.generated_sql) {
    const reason = (plan?.warnings || []).find(Boolean) || plan?.explanation;
    const isCortexUnavailable = /cortex unavailable/i.test(`${reason || ''} ${plan?.explanation || ''}`);
    const err = new Error(reason || 'No SQL was generated for this question.');
    err.stage = 'compile';
    err.plan = plan;
    err.cortexUnavailable = isCortexUnavailable;
    // The question matched metrics in several semantic views (one per model).
    err.candidateViews = Array.isArray(plan?.candidate_views) ? plan.candidate_views : [];
    if (err.candidateViews.length) err.message = plan?.explanation || err.message;
    throw err;
  }

  let result;
  try {
    const res = await postJson('/api/ai/execute-query', {
      sql: plan.generated_sql,
      target,
      project_id: projectId || undefined,
      question,
      view_name: plan.answered_by_view || undefined,
      limit: 25,
    });
    if (!res.ok) throw new Error(await readError(res, 'Query execution failed'));
    result = await res.json();
    if (result && result.success === false) throw new Error(result.error || result.message || 'Query execution failed');
  } catch (err) {
    err.stage = 'run';
    err.plan = plan;
    throw err;
  }

  return { plan, result };
}

/** Save the question + SQL as a verified query after real execution and user confirmation. */
export async function certifyAnswer({ question, sql, target, projectId, viewName = null }) {
  const res = await postJson('/api/ai/save-verified-query', {
    question,
    sql,
    target,
    project_id: projectId || undefined,
    view_name: viewName || undefined,
    confirmed: true,
  });
  if (!res.ok) throw new Error(await readError(res, 'Could not certify this answer'));
  return res.json();
}

export async function fetchVerifiedQueries(projectId) {
  if (!projectId) return [];
  try {
    const res = await authFetch(`/api/ai/verified-queries?project_id=${encodeURIComponent(projectId)}`);
    if (!res.ok) return [];
    const data = await res.json();
    return Array.isArray(data?.queries) ? data.queries : [];
  } catch {
    return [];
  }
}

export async function fetchProjects() {
  const res = await authFetch('/api/projects?limit=50');
  if (!res.ok) return [];
  const data = await res.json();
  return Array.isArray(data) ? data : data.projects || [];
}

/**
 * Build sample questions dynamically from the selected project's domain ontology
 * (or all loaded domains when no project is chosen). Never hardcodes model terms.
 */
export async function fetchDynamicSuggestedQuestions(projectId) {
  try {
    let targetDomainNames = [];
    if (projectId) {
      const pRes = await authFetch(`/api/ontology/projects/${encodeURIComponent(projectId)}/domains`);
      if (pRes.ok) {
        const pData = await pRes.json();
        targetDomainNames = (pData?.domains || []).map((d) => d.domain || d.id).filter(Boolean);
      }
    }
    if (!targetDomainNames.length) {
      const dRes = await authFetch('/api/ontology/domains');
      if (!dRes.ok) return [];
      const dData = await dRes.json();
      const allDoms = dData?.domains || [];
      const projKey = (v) => String(v || '').trim().toLowerCase().replace(/^proj-/, '');
      // A project's own domains only; never another project's terms.
      const matching = projectId
        ? allDoms.filter((d) => projKey(d.source_project_id) === projKey(projectId))
        : allDoms;
      targetDomainNames = matching.slice(0, 3).map((d) => d.domain);
    }

    const suggestions = [];
    for (const domName of targetDomainNames.slice(0, 2)) {
      const detRes = await authFetch(`/api/ontology/domains/${encodeURIComponent(domName)}`);
      if (!detRes.ok) continue;
      const det = await detRes.json();
      const parsed = det?.parsed || {};
      const metrics = (parsed.metrics || []).filter((m) => !m.stale && !m.is_hidden);
      const concepts = parsed.concepts || [];
      const textAttrs = concepts
        .flatMap((c) => c.attributes || [])
        .filter((a) => !a.is_hidden && !/INT|DEC|FLOAT|NUM/i.test(a.data_type || ''))
        .map((a) => a.label || a.name);

      for (const m of metrics.slice(0, 3)) {
        const mLabel = m.label || m.name;
        const dim = textAttrs[suggestions.length % Math.max(1, textAttrs.length)];
        suggestions.push(dim ? `What is ${mLabel} by ${dim}?` : `What is ${mLabel}?`);
        if (suggestions.length >= 4) break;
      }
      if (suggestions.length >= 4) break;
    }
    return [...new Set(suggestions)].slice(0, 4);
  } catch {
    return [];
  }
}

/** Parse "$145,000", "42.5%", 120 → number; returns null when not numeric. */
export function toNumber(value) {
  if (typeof value === 'number') return Number.isFinite(value) ? value : null;
  if (typeof value !== 'string') return null;
  const cleaned = value.trim().replace(/[$€£,%\s]/g, '');
  if (!cleaned || !/^-?\d+(\.\d+)?$/.test(cleaned)) return null;
  return Number(cleaned);
}

const humanize = (name) =>
  String(name)
    .replace(/[_.]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
    .replace(/\b\w/g, (c) => c.toUpperCase());

/** Short answer title from the resolution plan. */
export function answerTitle(plan, question) {
  const metrics = plan?.detected_metrics || [];
  if (!metrics.length) return question;
  let title = metrics.slice(0, 2).map(humanize).join(' and ');
  if (metrics.length > 2) title += ` +${metrics.length - 2}`;
  const dims = plan?.detected_dimensions || [];
  if (dims.length) title += ` by ${dims.slice(0, 2).map(humanize).join(', ')}`;
  const year = (plan?.filters || []).join(' ').match(/\b(20\d\d)\b/);
  if (year) title += `, ${year[1]}`;
  return title;
}

// ---------------------------------------------------------------------------
// Registered Ask AI platforms (Databricks: Genie). Snowflake projects never use
// these: /api/ai/ask/capabilities answers `registered: false` for them and the
// page keeps today's behaviour.
// ---------------------------------------------------------------------------

/** {registered, platform, capabilities} or null when unknown (then: today's behaviour). */
export async function fetchAskCapabilities(projectId) {
  if (!projectId) return null;
  try {
    const res = await authFetch(`/api/ai/ask/capabilities?project_id=${encodeURIComponent(projectId)}`);
    if (!res.ok) return null;
    return await res.json();
  } catch {
    return null;
  }
}

async function platformCall(url, body, fallback) {
  const res = await postJson(url, body);
  if (!res.ok) {
    let data = null;
    try {
      data = await res.json();
    } catch {
      /* not JSON */
    }
    const detail = data?.detail;
    const message = typeof detail === 'string' ? detail : detail?.message || data?.message;
    const err = new Error(message || `${fallback} (HTTP ${res.status})`);
    err.status = res.status;
    err.code = typeof detail === 'object' ? detail?.code : undefined;
    throw err;
  }
  return res.json();
}

/** Ask a new question. Returns {status: pending|completed|needs_choice|refused, token?, ...}. */
export function askPlatform({ projectId, question, modelKey = null, confirmModel = false }) {
  return platformCall('/api/ai/ask', {
    project_id: projectId,
    question,
    model_key: modelKey ?? undefined,
    confirm_model: confirmModel || undefined,
  }, 'Could not ask the question');
}

export function pollPlatform({ projectId, token }) {
  return platformCall('/api/ai/ask/poll', { project_id: projectId, token }, 'Could not check the answer');
}

export function followUpPlatform({ projectId, token, question }) {
  return platformCall('/api/ai/ask/follow-up', { project_id: projectId, token, question }, 'Could not ask the follow-up');
}

/** Poll until the answer is no longer pending (or `signal` aborts). */
export async function waitForAnswer({ projectId, answer, onUpdate, signal, intervalMs = 2000, maxPolls = 150 }) {
  let current = answer;
  for (let i = 0; current?.status === 'pending' && i < maxPolls; i += 1) {
    if (signal?.aborted) return current;
    await new Promise((r) => setTimeout(r, Math.min(intervalMs * (1 + i / 10), 6000)));
    if (signal?.aborted) return current;
    current = await pollPlatform({ projectId, token: current.token });
    onUpdate?.(current);
  }
  if (current?.status === 'pending') {
    const err = new Error('Genie is still working after several minutes. Try asking again later.');
    err.code = 'poll_timeout';
    throw err;
  }
  return current;
}

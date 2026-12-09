/**
 * Genie space for one Power BI model (Databricks deploy screen).
 *
 * Status -> Preview (read-only: shows exactly what would be sent) -> explicit
 * confirmation -> create or update. The server only writes the definition whose
 * checksum the preview showed, never overwrites a space edited in Genie, and
 * builds the space from verified deployed metric views only.
 */
import { useCallback, useEffect, useState } from 'react';
import { AlertTriangle, ExternalLink, Eye, Sparkles } from 'lucide-react';
import { api } from '../utils/api';

const ROW = { display: 'flex', gap: 8, alignItems: 'flex-start', padding: '6px 14px', borderTop: '1px solid var(--border-subtle)' };
const BTN = {
  display: 'inline-flex', alignItems: 'center', gap: 6, padding: '5px 10px', borderRadius: 6,
  border: '1px solid var(--border-default)', background: 'var(--bg-elevated)', color: 'var(--text-primary)',
  fontSize: 12, cursor: 'pointer',
};
const PRIMARY = { ...BTN, background: '#2563eb', borderColor: '#2563eb', color: '#fff' };
const PRE = { margin: '4px 0 0', padding: 8, background: 'var(--bg-base)', borderRadius: 6, fontSize: 11,
  whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', maxHeight: 240, overflow: 'auto' };
const AMBER = '#fbbf24';
const RED = '#f87171';

const STATE_LABEL = {
  not_created: 'Not created',
  up_to_date: 'Up to date',
  needs_update: 'Needs update',
  edited_in_genie: 'Edited in Genie (skipped)',
  missing_in_genie: 'Missing in Genie',
  unreachable: "Can't reach Databricks",
};

const WRITABLE = new Set(['not_created', 'needs_update', 'missing_in_genie']);

/** The model's dictionary in this preview (project switch on): what is sent, what is
 *  held back and why. Business notes are advice for Genie, never rules. */
function DictionaryReport({ report }) {
  const held = [...(report.rules_held || []).map((r) => `${r.item}: "${r.rule}" (${r.reason})`),
    ...(report.examples_held || []).map((e) => `${e.question} (${e.reason})`)];
  return (
    <div style={{ ...ROW, flexDirection: 'column', alignItems: 'flex-start', gap: 4 }}>
      <span style={{ fontWeight: 600 }}>From the ontology</span>
      <span style={{ color: 'var(--text-secondary)' }}>
        {(report.rules_sent || []).length} business note{(report.rules_sent || []).length === 1 ? '' : 's'} (advice, not rules)
        {' · '}{(report.terms_sent || []).length} term{(report.terms_sent || []).length === 1 ? '' : 's'}
        {' · '}{(report.examples || []).length} certified quer{(report.examples || []).length === 1 ? 'y' : 'ies'}
        {report.truncated ? ' · notes shortened to fit' : ''}
      </span>
      {held.length > 0 && (
        <details>
          <summary style={{ cursor: 'pointer', color: 'var(--color-warning)' }}>Held back ({held.length})</summary>
          {held.map((h) => <div key={h} style={{ color: 'var(--text-secondary)' }}>{h}</div>)}
        </details>
      )}
    </div>
  );
}

export default function GenieSpacePanel({ projectId, modelKey = '' }) {
  const [includeIncomplete, setIncludeIncomplete] = useState(false);
  const [row, setRow] = useState(null);
  const [preview, setPreview] = useState(null);
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [note, setNote] = useState('');

  const load = useCallback(async () => {
    setBusy('load'); setError('');
    try {
      const data = await api.listGenieSpaces(projectId, includeIncomplete);
      setRow((data?.models || []).find((m) => (m.model_key || '') === (modelKey || '')) || null);
    } catch (err) {
      setRow(null);
      setError(err?.message || 'The Genie space status could not be read.');
    } finally {
      setBusy('');
    }
  }, [projectId, modelKey, includeIncomplete]);

  useEffect(() => {
    let alive = true;
    api.listGenieSpaces(projectId, includeIncomplete)
      .then((data) => {
        if (!alive) return;
        setRow((data?.models || []).find((m) => (m.model_key || '') === (modelKey || '')) || null);
        setPreview(null); setConfirming(false);
      })
      .catch((err) => alive && setError(err?.message || 'The Genie space status could not be read.'));
    return () => {
      alive = false;
    };
  }, [projectId, modelKey, includeIncomplete]);

  const doPreview = async () => {
    setBusy('preview'); setError(''); setNote(''); setConfirming(false);
    try {
      const out = await api.previewGenieSpace(projectId, { model_key: modelKey, include_incomplete: includeIncomplete });
      setPreview(out); setRow(out);
    } catch (err) {
      setPreview(null);
      setError(err?.message || 'The Genie space preview failed.');
    } finally {
      setBusy('');
    }
  };

  const doSync = async () => {
    setBusy('sync'); setError(''); setNote('');
    try {
      const out = await api.syncGenieSpace(projectId, {
        model_key: modelKey, include_incomplete: includeIncomplete, confirm: true,
        expected_checksum: preview?.checksum,
      });
      setNote(out?.outcome === 'skipped' ? 'Skipped: the space was edited in Genie.'
        : out?.outcome === 'no_op' ? 'Already up to date.' : `Genie space ${out?.outcome || 'synced'}.`);
      setPreview(null); setConfirming(false);
      await load();
    } catch (err) {
      setError(err?.message || 'Creating or updating the Genie space failed.');
    } finally {
      setBusy('');
    }
  };

  const state = row?.status?.state;
  const canWrite = preview && WRITABLE.has(preview?.status?.state) && (preview?.included || []).length > 0;

  return (
    <div style={{ borderTop: '1px solid var(--border-subtle)' }}>
      <div style={{ ...ROW, borderTop: 'none', alignItems: 'center', flexWrap: 'wrap' }}>
        <Sparkles size={13} />
        <strong style={{ color: 'var(--text-primary)' }}>Genie space</strong>
        {state && <span style={{ color: state === 'up_to_date' ? '#34d399' : state === 'edited_in_genie' || state === 'unreachable' ? AMBER : 'inherit' }}>
          {STATE_LABEL[state] || state}
        </span>}
        <label style={{ display: 'inline-flex', gap: 4, alignItems: 'center' }}>
          <input type="checkbox" checked={includeIncomplete} onChange={(e) => setIncludeIncomplete(e.target.checked)} />
          Include incomplete views (placeholder tables)
        </label>
        <span style={{ marginLeft: 'auto', display: 'inline-flex', gap: 6 }}>
          {row?.status?.url && (
            <a href={row.status.url} target="_blank" rel="noreferrer" style={{ ...BTN, textDecoration: 'none' }}>
              <ExternalLink size={11} /> Open in Databricks
            </a>
          )}
          <button type="button" style={{ ...BTN, opacity: busy ? 0.5 : 1 }} disabled={!!busy} onClick={doPreview}>
            <Eye size={11} /> {busy === 'preview' ? 'Previewing…' : 'Preview'}
          </button>
        </span>
      </div>

      {row?.status?.message && <div style={{ ...ROW, color: AMBER }}><span>{row.status.message}</span></div>}
      {error && <div style={{ ...ROW, color: RED }}><AlertTriangle size={13} /><span>{error}</span></div>}
      {note && <div style={ROW}><span>{note}</span></div>}

      {row && (
        <>
          <div style={ROW}>
            <span style={{ flex: '0 0 120px', color: 'var(--text-tertiary)' }}>Views in the space</span>
            <span style={{ flex: 1 }}>{(row.included || []).length ? row.included.join(', ') : 'none'}</span>
          </div>
          {(row.left_out || []).map((x) => (
            <div key={x.fqn} style={ROW}>
              <span style={{ flex: '0 0 120px', color: 'var(--text-tertiary)' }}>Left out</span>
              <span style={{ flex: 1 }}><code>{x.fqn}</code> — {x.reason}</span>
            </div>
          ))}
          {(row.approximate || []).length > 0 && (
            <div style={ROW}>
              <span style={{ flex: '0 0 120px', color: 'var(--text-tertiary)' }}>Approximate</span>
              <span style={{ flex: 1 }}>{row.approximate.join(', ')} (labelled in the space instruction)</span>
            </div>
          )}
          {(row.labels_unknown || []).length > 0 && (
            <div style={{ ...ROW, color: AMBER }}>
              <span>Approximate measures cannot be labelled for {row.labels_unknown.join(', ')}: their plan is no longer on disk.</span>
            </div>
          )}
        </>
      )}
      {!row && !error && busy !== 'load' && (
        <div style={{ ...ROW, color: 'var(--text-tertiary)' }}><span>Deploy this model's metric views first: a Genie space is built from verified deployed views.</span></div>
      )}

      {preview && (
        <>
          <div style={ROW}>
            <details style={{ flex: 1 }}>
              <summary style={{ cursor: 'pointer' }}>Definition that would be sent ({preview.title})</summary>
              <pre style={PRE}>{JSON.stringify(preview.definition?.serialized_space, null, 2)}</pre>
            </details>
          </div>
          {preview.definition?.dictionary && <DictionaryReport report={preview.definition.dictionary} />}
          {canWrite && (
            <div style={{ ...ROW, alignItems: 'center' }}>
              {!confirming ? (
                <button type="button" style={PRIMARY} disabled={!!busy} onClick={() => setConfirming(true)}>
                  {preview.status?.state === 'needs_update' ? 'Update space…' : 'Create space…'}
                </button>
              ) : (
                <>
                  <span>
                    This {preview.status?.state === 'needs_update' ? 'updates the Genie space' : 'creates a Genie space'} in
                    Databricks with the definition above.
                  </span>
                  <button type="button" style={{ ...PRIMARY, opacity: busy ? 0.5 : 1 }} disabled={!!busy} onClick={doSync}>
                    {busy === 'sync' ? 'Working…' : 'Confirm'}
                  </button>
                  <button type="button" style={BTN} disabled={!!busy} onClick={() => setConfirming(false)}>Cancel</button>
                </>
              )}
            </div>
          )}
        </>
      )}
    </div>
  );
}

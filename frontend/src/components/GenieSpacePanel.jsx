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

import { AMBER, BTN, PRIMARY, RED, ROW } from './deployPanelStyles';
import GeniePreviewDetails from './GeniePreviewDetails';

const STATE_LABEL = {
  not_created: 'Not created',
  up_to_date: 'Up to date',
  needs_update: 'Needs update',
  edited_in_genie: 'Edited in Genie (skipped)',
  missing_in_genie: 'Missing in Genie',
  unreachable: "Can't reach Databricks",
};

const WRITABLE = new Set(['not_created', 'needs_update', 'missing_in_genie']);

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

      <GeniePreviewDetails row={row} preview={preview} />
      {!row && !error && busy !== 'load' && (
        <div style={{ ...ROW, color: 'var(--text-tertiary)' }}><span>Deploy this model's metric views first: a Genie space is built from verified deployed views.</span></div>
      )}

      {preview && (
        <>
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

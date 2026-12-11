/**
 * Project Ontology tab, DATABRICKS projects only: dictionaries this user saved in the
 * New Project wizard (step 4) that are not linked to a model yet -- because linking
 * failed when the project was created, or because the model could not be told (several
 * models, none named). Nothing is shared silently: the user picks the model and links.
 * Renders nothing when there is nothing to link.
 */
import React, { useCallback, useEffect, useState } from 'react';
import { api } from '../../utils/api';
import { unlinkedClaims } from '../../utils/reviewModels';

const box = {
  border: '1px solid var(--color-warning, #f59e0b)', borderRadius: 10, padding: '12px 14px',
  background: 'var(--bg-secondary)', display: 'flex', flexDirection: 'column', gap: 8,
};

export default function UnlinkedDictionaries({ projectId, onLinked }) {
  const [drafts, setDrafts] = useState([]);
  const [models, setModels] = useState([]);
  const [choice, setChoice] = useState({});
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');

  const [tick, setTick] = useState(0);
  const reload = useCallback(() => setTick((t) => t + 1), []);

  useEffect(() => {
    let alive = true;
    api.getUnlinkedOntologyDrafts(projectId)
      .then((res) => {
        if (!alive) return;
        setDrafts(res?.drafts || []);
        setModels(res?.models || []);
      })
      .catch(() => { if (alive) setDrafts([]); });
    return () => { alive = false; };
  }, [projectId, tick]);

  if (!drafts.length) return null;

  const link = async (draft) => {
    const model = draft.model_id || choice[draft.id] || (models.length === 1 ? models[0].id : '');
    setBusy(draft.id);
    setError('');
    try {
      const res = await api.claimOntologyReview(projectId, [draft.id], model ? { [draft.id]: model } : {});
      const failed = unlinkedClaims(res?.results);
      if (failed.length) setError(`${draft.domain}: ${failed[0].message || failed[0].status}`);
      reload();
      if (!failed.length && onLinked) onLinked();
    } catch (err) {
      setError(err?.message || 'Linking failed; try again.');
    } finally {
      setBusy('');
    }
  };

  return (
    <div style={box}>
      <b style={{ fontSize: 13 }}>Dictionaries from the wizard, not linked to a model yet</b>
      <span style={{ fontSize: 12, color: 'var(--text-secondary)' }}>
        They are not used by deploys or Genie until linked. Choose the model each belongs to.
      </span>
      {drafts.map((d) => (
        <div key={d.id} style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap', fontSize: 12.5 }}>
          <span style={{ flex: 1, minWidth: 200 }}>{d.domain}</span>
          {d.model_id ? (
            <span style={{ color: 'var(--text-secondary)' }}>model: {d.model_id}</span>
          ) : (
            <select value={choice[d.id] || (models.length === 1 ? models[0].id : '')}
              onChange={(e) => setChoice((c) => ({ ...c, [d.id]: e.target.value }))}
              aria-label={`Model for ${d.domain}`}>
              <option value="">Choose a model…</option>
              {models.map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}
            </select>
          )}
          <button type="button" className="btn btn-secondary" disabled={busy === d.id
            || !(d.model_id || choice[d.id] || models.length === 1)} onClick={() => link(d)}>
            {busy === d.id ? 'Linking…' : 'Link to this project'}
          </button>
        </div>
      ))}
      {error && <span role="alert" style={{ fontSize: 12, color: 'var(--color-error, #ef4444)' }}>{error}</span>}
    </div>
  );
}

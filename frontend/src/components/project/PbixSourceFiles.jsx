/**
 * The pbix files of a project with several pbix models (project Settings), with a
 * Replace on each row. Replacing keeps the model: same file name required (another
 * name would be a different model, with new views and a new Genie space). After a
 * replace the page reloads the saved configuration, so a later Save never writes the
 * old file back.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '../../utils/api';
import { pbixFileRows } from '../../utils/pbixSourceFiles';

const ROW = { display: 'flex', alignItems: 'center', gap: 10, padding: '8px 0', borderTop: '1px solid var(--border-subtle)' };
const BTN = {
  background: 'none', border: 'none', color: 'var(--accent-blue)', cursor: 'pointer', fontSize: 12, fontWeight: 600,
  padding: 0, whiteSpace: 'nowrap',
};

export default function PbixSourceFiles({ projectId, onReplaced }) {
  const [files, setFiles] = useState(null);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [note, setNote] = useState('');
  const inputs = useRef({});

  const load = useCallback(async () => {
    try {
      const res = await api.listProjectPbixFiles(projectId);
      setFiles(res?.files || []);
    } catch (err) {
      setError(err?.message || 'Could not read the pbix files.');
    }
  }, [projectId]);

  // Reads the project's files when the page opens (a fetch, not derived state).
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { if (projectId) load(); }, [projectId, load]);

  const replace = async (row, file) => {
    if (!file) return;
    setBusy(row.modelKey); setError(''); setNote('');
    try {
      const res = await api.replaceProjectPbixFile(projectId, row.modelKey, file);
      setNote(`${row.fileName} replaced for model ${row.modelKey}. ${res?.next || ''}`);
      if (onReplaced && res?.config_yaml) onReplaced(res.config_yaml);
      await load();
    } catch (err) {
      setError(err?.message || 'The file could not be replaced.');
    } finally {
      setBusy('');
      if (inputs.current[row.modelKey]) inputs.current[row.modelKey].value = '';
    }
  };

  const rows = pbixFileRows(files);
  return (
    <div>
      <div style={{ fontSize: 11, color: 'var(--text-tertiary)', marginBottom: 6 }}>
        Each file is its own model with its own metric views and Genie space. Replace a file with an edited copy of the
        <strong> same name</strong> to keep its model; then run the check (step 5) and deploy that model.
      </div>
      {files === null && !error && <div style={{ fontSize: 12, color: 'var(--text-tertiary)' }}>Loading…</div>}
      {rows.map((row) => (
        <div key={row.modelKey} style={ROW}>
          <span style={{ flex: '1 1 40%', minWidth: 0, overflowWrap: 'anywhere', fontWeight: 600 }}>{row.fileName}</span>
          <code style={{ flex: '1 1 35%', minWidth: 0, overflowWrap: 'anywhere', color: 'var(--text-tertiary)', fontSize: 11 }}>
            {row.modelKey}
          </code>
          <span style={{ flex: '0 0 auto', fontSize: 11, color: row.missing ? '#f87171' : 'var(--text-tertiary)' }}>
            {row.missing ? 'file missing on disk' : row.uploaded}
          </span>
          <input type="file" accept=".pbix" style={{ display: 'none' }}
            ref={(el) => { inputs.current[row.modelKey] = el; }}
            onChange={(e) => replace(row, e.target.files?.[0])} />
          <button type="button" style={{ ...BTN, opacity: busy ? 0.5 : 1 }} disabled={!!busy}
            title={`Upload an edited ${row.fileName} (same name)`}
            onClick={() => inputs.current[row.modelKey]?.click()}>
            {busy === row.modelKey ? 'Replacing…' : 'Replace…'}
          </button>
        </div>
      ))}
      {error && <div style={{ fontSize: 12, color: '#f87171', marginTop: 6 }}>{error}</div>}
      {note && <div style={{ fontSize: 12, color: '#34d399', marginTop: 6 }}>{note}</div>}
    </div>
  );
}

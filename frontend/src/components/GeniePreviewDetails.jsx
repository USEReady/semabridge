/**
 * What a Genie space preview shows for one model -- display only. Used by the
 * single-model Genie panel and by the rows of "Update all Genie spaces", so both
 * always show the same details: why it needs an update, the views in the space, the
 * views left out and why, approximate measures, the exact definition that would be
 * sent, and the dictionary report.
 *
 * ``row``      -- the space summary (status, included, left_out, approximate, ...);
 * ``preview``  -- the preview (adds the definition and the change reason); optional.
 */
import { AMBER, PRE, ROW } from './deployPanelStyles';

/** The model's dictionary in this preview (project switch on): what is sent, what is
 *  held back and why. Business notes are advice for Genie, never rules. */
export function DictionaryReport({ report }) {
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

export default function GeniePreviewDetails({ row, preview = null }) {
  return (
    <>
      {preview?.change_reason && (
        <div style={ROW}>
          <span style={{ flex: '0 0 120px', color: 'var(--text-tertiary)' }}>Why</span>
          <span style={{ flex: 1 }}>{preview.change_reason}</span>
        </div>
      )}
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
      {preview && (
        <>
          <div style={ROW}>
            <details style={{ flex: 1 }}>
              <summary style={{ cursor: 'pointer' }}>Definition that would be sent ({preview.title})</summary>
              <pre style={PRE}>{JSON.stringify(preview.definition?.serialized_space, null, 2)}</pre>
            </details>
          </div>
          {preview.definition?.dictionary && <DictionaryReport report={preview.definition.dictionary} />}
        </>
      )}
    </>
  );
}

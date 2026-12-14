/**
 * What a deploy preview shows for one model -- display only. Used by the single-model
 * deploy panel and by the rows of "Deploy all models", so both always show the same
 * details, in the same order: plan revision and counts, model blockers, warnings, each
 * view with its action and reasons, other blocked items, breaking changes, missing
 * grants, views no longer used, and the exact SQL.
 *
 * The two interactive parts are passed in by the caller and shown where they belong:
 * ``placeholders`` (filled placeholder tables, with their actions) after the views, and
 * ``access`` (who can read incomplete views, with its confirmation) before the SQL.
 */
import { AlertTriangle, Info } from 'lucide-react';
import {
  ACTION_LABEL, blockingReasons, otherBlockedItems, previewCounts, viewReasonLines,
} from '../utils/databricksDeploy';
import { AMBER, PRE, RED, ROW } from './deployPanelStyles';

export default function DeployPreviewDetails({ preview, placeholders = null, access = null }) {
  if (!preview) return null;
  const counts = previewCounts(preview);
  const blocks = blockingReasons(preview);
  return (
    <>
          <div style={ROW}>
            <span>
              Plan revision {preview.plan_revision} → <code>{preview.destination?.catalog}.{preview.destination?.schema}</code>
              {' · '}{counts.create} to create · {counts.update} to update · {counts.unchanged} unchanged
              {' · '}<span style={{ color: counts.blocked ? AMBER : 'inherit' }}>{counts.blocked} blocked</span>
              {counts.stubs ? ` · ${counts.stubs} empty table(s) to create` : ''}
            </span>
          </div>

          {blocks.model.map((b) => (
            <div key={b.code} style={{ ...ROW, color: RED }}>
              <AlertTriangle size={13} style={{ flexShrink: 0 }} /><span><strong>{b.code}</strong>: {b.message}</span>
            </div>
          ))}
          {(preview.warnings || []).map((w) => (
            <div key={w} style={{ ...ROW, color: 'var(--text-tertiary)' }}><Info size={13} /><span>{w}</span></div>
          ))}

          {(preview.views || []).map((v) => (
            <div key={v.name} style={ROW}>
              <code style={{ flex: '0 0 30%', overflowWrap: 'anywhere' }}>{v.name}</code>
              <span style={{ flex: 1, color: v.action === 'blocked' ? AMBER : 'inherit' }}>
                {ACTION_LABEL[v.action] || v.action}
                {v.readiness === 'incomplete_unverified' && <strong style={{ color: AMBER }}> · INCOMPLETE — not verified for business use</strong>}
                {viewReasonLines(v, preview).map((line) => <div key={line} style={{ color: 'var(--text-tertiary)' }}>{line}</div>)}
              </span>
            </div>
          ))}

          {placeholders}

          {otherBlockedItems(preview, blocks.items).filter((b) => !(preview.views || []).some((v) => v.name === b.scope)).map((b) => (
            <div key={`${b.scope}-${b.code}`} style={{ ...ROW, color: AMBER }}>
              <span><strong>{b.scope}</strong>: {b.message}</span>
            </div>
          ))}

          {(preview.breaking_changes || []).length > 0 && (
            <div style={ROW}>
              <span><strong style={{ color: AMBER }}>Breaking changes for consumers:</strong>{' '}
                {preview.breaking_changes.map((c) => (c.from ? `${c.kind}: ${c.from} → ${c.to}` : `${c.kind}: ${c.name || c.view}`)).join('; ')}
              </span>
            </div>
          )}

          {(preview.missing_grants || []).length > 0 && (
            <div style={ROW}>
              <span style={{ flex: 1 }}>Ask an admin to run:
                <pre style={PRE}>{preview.missing_grants.join('\n')}</pre>
              </span>
            </div>
          )}

          {(preview.unused || []).length > 0 && (
            <div style={{ ...ROW, color: 'var(--text-tertiary)' }}>
              <span>Not used any more (reported only, never deleted): {preview.unused.map((u) => u.fqn).join(', ')}</span>
            </div>
          )}

          {access}

          {(preview.statements || []).length > 0 && (
            <div style={ROW}>
              <details style={{ flex: 1 }}>
                <summary style={{ cursor: 'pointer' }}>Exact SQL, in order ({preview.statements.length} statements)</summary>
                {preview.statements.map((s, i) => (
                  <div key={s.sha256}>
                    <div style={{ marginTop: 6, color: 'var(--text-tertiary)' }}>{i + 1}. {s.kind} — {s.target}</div>
                    <pre style={PRE}>{s.sql}</pre>
                  </div>
                ))}
              </details>
            </div>
          )}

    </>
  );
}

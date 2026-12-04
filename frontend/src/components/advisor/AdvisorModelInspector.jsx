import { useState } from 'react';
import { CheckCircle2, AlertTriangle, XCircle, ChevronDown, ChevronRight, Search } from 'lucide-react';
import { PLATFORM_LABELS } from './AdvisorSetupStep';

function extractPeerLabel(detail) {
  const match = String(detail || '').match(/Also defined with different DAX logic in:\s*(.+?)\.?$/i);
  const peer = match?.[1]?.trim();
  return peer ? `Peer (${peer})` : 'Peer';
}

export default function AdvisorModelInspector({
  model,
  sourcePlatform = '',
  targetPlatform = '',
  usageWindowDays = 90,
  onSyncSingle,
  onToggleConflict,
  syncing,
}) {
  const sourceLabel = PLATFORM_LABELS[sourcePlatform] || sourcePlatform || 'Source';
  const targetLabel = PLATFORM_LABELS[targetPlatform] || targetPlatform || 'Target';
  const [tab, setTab] = useState('data');
  const [measureFilter, setMeasureFilter] = useState('all'); // 'all' | 'pending' | 'synced'
  const [measureQuery, setMeasureQuery] = useState('');
  const [expandedMeasure, setExpandedMeasure] = useState(null);
  const [expandedTable, setExpandedTable] = useState(null);

  if (!model) {
    return (
      <div
        className="rounded-xl p-8 text-center text-xs"
        style={{ background: 'var(--bg-surface)', border: '1px solid var(--border-main)', color: 'var(--text-secondary)' }}
      >
        Select a model on the left to inspect its {targetLabel} tables, columns, measures, and conflicts.
      </div>
    );
  }

  const missingTables = model.missing_tables || [];
  const missingCols = model.missing_columns || [];
  const tables = model.tables || [];
  const allMeasures = model.all_measures || [];
  const conflicts = model.conflicts || [];
  const openConflicts = conflicts.filter((c) => !c.resolved).length;
  const blocked = !model.ready_to_sync;

  const q = measureQuery.trim().toLowerCase();
  const filteredMeasures = allMeasures.filter((ms) => {
    if (measureFilter === 'pending' && ms.status !== 'pending') return false;
    if (measureFilter === 'synced' && ms.status !== 'synced') return false;
    if (q && !ms.name.toLowerCase().includes(q) && !(ms.table || '').toLowerCase().includes(q)) return false;
    return true;
  });

  const pendingCount = allMeasures.filter((ms) => ms.status === 'pending').length;
  const syncedCount = allMeasures.filter((ms) => ms.status === 'synced').length;

  const verdictStyle = blocked
    ? { bg: 'var(--color-error-bg)', border: 'var(--color-error)', color: 'var(--color-error)' }
    : openConflicts > 0
      ? { bg: 'var(--color-warning-bg)', border: 'var(--color-warning)', color: 'var(--color-warning)' }
      : { bg: 'var(--color-success-bg)', border: 'var(--color-success)', color: 'var(--color-success)' };

  return (
    <div
      className="rounded-xl p-5 space-y-4 text-xs"
      style={{ background: 'var(--bg-surface)', border: '1px solid var(--border-main)' }}
    >
      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 className="text-base font-semibold truncate" style={{ color: 'var(--text-primary)' }}>
            {model.name}
          </h2>
          <div className="font-mono text-[11px] mt-0.5 break-all" style={{ color: 'var(--text-tertiary)' }}>
            {model.target_view_name}
          </div>
          <div className="flex flex-wrap items-center gap-2 mt-2 text-[11px]">
            <span
              className="px-2 py-0.5 rounded-md font-mono"
              style={{ background: 'var(--bg-app)', border: '1px solid var(--border-main)', color: 'var(--text-primary)' }}
            >
              Views ({usageWindowDays}d): <strong>{(model.views_window ?? 0).toLocaleString()}</strong>
            </span>
            <span
              className="px-2 py-0.5 rounded-md font-mono"
              style={{ background: 'var(--bg-app)', border: '1px solid var(--border-main)', color: 'var(--text-primary)' }}
            >
              Users: <strong>{(model.users_window ?? 0).toLocaleString()}</strong>
            </span>
            <span
              className="px-2 py-0.5 rounded-md font-mono"
              style={{ background: 'var(--bg-app)', border: '1px solid var(--border-main)', color: 'var(--text-secondary)' }}
            >
              Last Activity: <strong style={{ color: 'var(--text-primary)' }}>{model.last_viewed || 'Unknown'}</strong>
            </span>
            <span
              className="px-2 py-0.5 rounded-md"
              style={{ background: 'var(--bg-app)', border: '1px solid var(--border-main)', color: 'var(--text-tertiary)' }}
            >
              {model.usage_source === 'fabric_reports_and_refresh' ? 'Fabric Reports & Refresh' : 'Metadata Signal'}
            </span>
          </div>
        </div>
        <button
          type="button"
          disabled={blocked || syncing}
          onClick={() => onSyncSingle(model.id)}
          className="px-4 py-2 rounded-lg font-semibold shrink-0"
          style={{
            background: blocked ? 'var(--bg-button)' : 'var(--accent-blue)',
            color: blocked ? 'var(--text-tertiary)' : '#ffffff',
            border: `1px solid ${blocked ? 'var(--border-main)' : 'var(--accent-blue)'}`,
            opacity: blocked ? 0.65 : 1,
            cursor: blocked || syncing ? 'not-allowed' : 'pointer',
          }}
        >
          {blocked ? 'Blocked by Missing Data' : model.sync_pct > 0 ? 'Re-Sync Model →' : 'Sync Model →'}
        </button>
      </div>

      {/* Verdict Banner */}
      <div
        className="p-3.5 rounded-xl flex items-start gap-2.5"
        style={{ background: verdictStyle.bg, border: `1px solid ${verdictStyle.border}` }}
      >
        {blocked ? (
          <XCircle size={15} className="shrink-0 mt-0.5" style={{ color: verdictStyle.color }} />
        ) : openConflicts > 0 ? (
          <AlertTriangle size={15} className="shrink-0 mt-0.5" style={{ color: verdictStyle.color }} />
        ) : (
          <CheckCircle2 size={15} className="shrink-0 mt-0.5" style={{ color: verdictStyle.color }} />
        )}
        <div style={{ color: 'var(--text-primary)' }}>
          {model.definition_error ? (
            <>
              <strong style={{ color: verdictStyle.color }}>Definition Error: </strong>
              {model.definition_error}
            </>
          ) : blocked ? (
            <>
              <strong style={{ color: verdictStyle.color }}>Action Needed Before Sync: </strong>
              {missingTables.length} missing table{missingTables.length === 1 ? '' : 's'} and {missingCols.length} missing column{missingCols.length === 1 ? '' : 's'} in {targetLabel}.
            </>
          ) : openConflicts > 0 ? (
            <>
              <strong style={{ color: verdictStyle.color }}>Data Layer Ready · {openConflicts} Conflict{openConflicts === 1 ? '' : 's'} to Review: </strong>
              All {targetLabel} tables and columns exist. Review and approve target conflicts below.
            </>
          ) : (
            <>
              <strong style={{ color: verdictStyle.color }}>Ready for Clean Sync: </strong>
              All {tables.length} required tables and columns are present in {targetLabel} with zero open conflicts.
            </>
          )}
        </div>
      </div>

      {/* 3-Tab Switcher */}
      <div className="flex flex-wrap gap-1.5 pb-2.5" style={{ borderBottom: '1px solid var(--border-main)' }}>
        {[
          ['data', `Tables & Columns (${missingTables.length + missingCols.length} missing)`],
          ['measures', `All Measures (${allMeasures.length} · ${model.sync_pct}%)`],
          ['conflicts', `Conflicts (${openConflicts})`],
        ].map(([id, label]) => {
          const active = tab === id;
          return (
            <button
              key={id}
              type="button"
              onClick={() => setTab(id)}
              className="px-3 py-1.5 rounded-lg font-medium transition-colors"
              style={{
                background: active ? 'var(--color-accent-faint)' : 'transparent',
                color: active ? 'var(--accent-blue)' : 'var(--text-secondary)',
              }}
            >
              {label}
            </button>
          );
        })}
      </div>

      {/* TAB 1: TABLES & COLUMNS */}
      {tab === 'data' && (
        <div className="space-y-4">
          {missingTables.length > 0 && (
            <div className="space-y-2">
              <div className="font-semibold" style={{ color: 'var(--color-error)' }}>
                Missing Tables in Target Schema ({missingTables.length})
              </div>
              {missingTables.map((t) => (
                <div
                  key={t}
                  className="p-2.5 rounded-lg flex items-center justify-between"
                  style={{ background: 'var(--bg-app)', border: '1px solid var(--color-error)' }}
                >
                  <span className="font-mono font-semibold" style={{ color: 'var(--text-primary)' }}>{t}</span>
                  <span className="font-mono text-[11px]" style={{ color: 'var(--color-error)' }}>Table Missing</span>
                </div>
              ))}
            </div>
          )}

          {missingCols.length > 0 && (
            <div className="space-y-2">
              <div className="font-semibold" style={{ color: 'var(--color-warning)' }}>
                Missing Columns in Target Schema ({missingCols.length})
              </div>
              {missingCols.map((c, idx) => (
                <div
                  key={`${c.table}.${c.column}-${idx}`}
                  className="p-2.5 rounded-lg space-y-1"
                  style={{ background: 'var(--bg-app)', border: '1px solid var(--border-main)' }}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-mono font-semibold" style={{ color: 'var(--text-primary)' }}>
                      {c.table}.{c.column}
                    </span>
                    <span className="font-mono text-[11px]" style={{ color: 'var(--color-warning)' }}>Column Missing</span>
                  </div>
                  {c.required_by?.length > 0 && (
                    <div className="text-[11px]" style={{ color: 'var(--text-tertiary)' }}>
                      Required by: {c.required_by.join(', ')}
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}

          <div className="space-y-2">
            <div className="font-semibold" style={{ color: 'var(--text-primary)' }}>
              Model Tables ({tables.length})
            </div>
            <div className="space-y-1.5 max-h-80 overflow-y-auto pr-1">
              {tables.map((t) => {
                const isOpen = expandedTable === t.name;
                return (
                  <div
                    key={t.name}
                    className="rounded-lg overflow-hidden"
                    style={{ background: 'var(--bg-app)', border: '1px solid var(--border-main)' }}
                  >
                    <button
                      type="button"
                      onClick={() => setExpandedTable(isOpen ? null : t.name)}
                      className="w-full px-3 py-2 flex items-center justify-between gap-2 text-left"
                    >
                      <div className="flex items-center gap-2 min-w-0">
                        {isOpen ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                        <span className="font-mono font-medium truncate" style={{ color: 'var(--text-primary)' }}>
                          {t.name}
                        </span>
                      </div>
                      <span
                        className="font-mono text-[11px] shrink-0"
                        style={{
                          color: t.status === 'missing'
                            ? 'var(--color-error)'
                            : t.missing_columns?.length
                              ? 'var(--color-warning)'
                              : 'var(--color-success)',
                        }}
                      >
                        {t.status === 'missing'
                          ? 'Missing'
                          : t.missing_columns?.length
                            ? `${t.present_columns.length}/${t.column_count} cols`
                            : `✓ ${t.column_count} cols`}
                      </span>
                    </button>
                    {isOpen && (
                      <div className="px-3 pb-3 pt-1 flex flex-wrap gap-1.5" style={{ borderTop: '1px solid var(--border-main)' }}>
                        {(t.present_columns || []).map((col) => (
                          <span
                            key={`p-${col}`}
                            className="px-2 py-0.5 rounded font-mono text-[11px]"
                            style={{ background: 'var(--color-success-bg)', color: 'var(--color-success)' }}
                          >
                            ✓ {col}
                          </span>
                        ))}
                        {(t.missing_columns || []).map((col) => (
                          <span
                            key={`m-${col}`}
                            className="px-2 py-0.5 rounded font-mono text-[11px]"
                            style={{ background: 'var(--color-error-bg)', color: 'var(--color-error)' }}
                          >
                            ✕ {col}
                          </span>
                        ))}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          </div>
        </div>
      )}

      {/* TAB 2: ALL MEASURES (ZERO TRUNCATION — EVERY MEASURE VIEWABLE & SEARCHABLE) */}
      {tab === 'measures' && (
        <div className="space-y-3">
          <div
            className="p-3.5 rounded-lg space-y-2"
            style={{ background: 'var(--bg-app)', border: '1px solid var(--border-main)' }}
          >
            <div className="flex justify-between font-mono">
              <span style={{ color: 'var(--text-primary)' }}>
                Synced: <strong>{model.deployed_measures} / {model.total_measures} measures</strong>
              </span>
              <span className="font-bold" style={{ color: 'var(--accent-blue)' }}>{model.sync_pct}%</span>
            </div>
            <div className="w-full h-2 rounded-full overflow-hidden" style={{ background: 'var(--border-main)' }}>
              <div
                className="h-full"
                style={{
                  width: `${model.sync_pct}%`,
                  background: model.sync_pct === 100 ? 'var(--color-success)' : 'var(--accent-blue)',
                }}
              />
            </div>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex gap-1">
              {[
                ['all', `All (${allMeasures.length})`],
                ['pending', `Pending (${pendingCount})`],
                ['synced', `Synced (${syncedCount})`],
              ].map(([id, lbl]) => (
                <button
                  key={id}
                  type="button"
                  onClick={() => setMeasureFilter(id)}
                  className="px-2.5 py-1 rounded-md text-[11px] font-medium"
                  style={{
                    background: measureFilter === id ? 'var(--color-accent-faint)' : 'var(--bg-app)',
                    color: measureFilter === id ? 'var(--accent-blue)' : 'var(--text-secondary)',
                    border: '1px solid var(--border-main)',
                  }}
                >
                  {lbl}
                </button>
              ))}
            </div>
            <div className="relative">
              <Search size={12} className="absolute left-2.5 top-2" style={{ color: 'var(--text-tertiary)' }} />
              <input
                type="text"
                value={measureQuery}
                onChange={(e) => setMeasureQuery(e.target.value)}
                placeholder="Filter measures…"
                className="pl-7 pr-2.5 py-1 rounded-md text-xs"
                style={{
                  background: 'var(--bg-app)',
                  border: '1px solid var(--border-main)',
                  color: 'var(--text-primary)',
                  outline: 'none',
                }}
              />
            </div>
          </div>

          <div className="space-y-1.5 max-h-96 overflow-y-auto pr-1">
            {filteredMeasures.length === 0 ? (
              <div className="p-4 text-center rounded-lg" style={{ background: 'var(--bg-app)', color: 'var(--text-secondary)' }}>
                No measures match this filter.
              </div>
            ) : (
              filteredMeasures.map((ms) => {
                const key = `${ms.table}.${ms.name}`;
                const isOpen = expandedMeasure === key;
                return (
                  <div
                    key={key}
                    className="rounded-lg overflow-hidden"
                    style={{ background: 'var(--bg-app)', border: '1px solid var(--border-main)' }}
                  >
                    <button
                      type="button"
                      onClick={() => setExpandedMeasure(isOpen ? null : key)}
                      className="w-full px-3 py-2 flex items-center justify-between gap-2 text-left"
                    >
                      <div className="flex items-center gap-2 min-w-0">
                        {isOpen ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                        <span className="font-mono font-medium truncate" style={{ color: 'var(--text-primary)' }}>
                          {ms.name}
                        </span>
                        {ms.table && (
                          <span className="text-[11px] truncate" style={{ color: 'var(--text-tertiary)' }}>
                            ({ms.table})
                          </span>
                        )}
                      </div>
                      <span
                        className="px-2 py-0.5 rounded-full text-[11px] font-medium shrink-0"
                        style={{
                          background: ms.status === 'synced' ? 'var(--color-success-bg)' : 'var(--color-warning-bg)',
                          color: ms.status === 'synced' ? 'var(--color-success)' : 'var(--color-warning)',
                        }}
                      >
                        {ms.status === 'synced' ? 'Synced' : 'Pending'}
                      </span>
                    </button>
                    {isOpen && (
                      <div className="px-3 pb-3 pt-2 space-y-2" style={{ borderTop: '1px solid var(--border-main)' }}>
                        <div>
                          <div className="text-[10px] uppercase tracking-wide mb-1" style={{ color: 'var(--text-tertiary)' }}>
                            Source DAX Expression
                          </div>
                          <pre
                            className="p-2 rounded text-[11px] font-mono overflow-x-auto whitespace-pre-wrap"
                            style={{ background: 'var(--bg-surface)', color: 'var(--text-primary)' }}
                          >
                            {ms.expression || '—'}
                          </pre>
                        </div>
                        {ms.target_expression && (
                          <div>
                            <div className="text-[10px] uppercase tracking-wide mb-1" style={{ color: 'var(--text-tertiary)' }}>
                              Deployed Target SQL
                            </div>
                            <pre
                              className="p-2 rounded text-[11px] font-mono overflow-x-auto whitespace-pre-wrap"
                              style={{ background: 'var(--bg-surface)', color: 'var(--color-success)' }}
                            >
                              {ms.target_expression}
                            </pre>
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                );
              })
            )}
          </div>
        </div>
      )}

      {/* TAB 3: TARGET CONFLICTS */}
      {tab === 'conflicts' && (
        <div className="space-y-2.5">
          {conflicts.length === 0 ? (
            <div
              className="p-3.5 rounded-lg"
              style={{ background: 'var(--bg-app)', border: '1px solid var(--border-main)', color: 'var(--color-success)' }}
            >
              ✓ Zero formula drift, cross-model overlap, or schema conflicts detected.
            </div>
          ) : (
            conflicts.map((cf) => (
              <div
                key={cf.id}
                className="p-3.5 rounded-lg space-y-2.5"
                style={{
                  background: 'var(--bg-app)',
                  border: `1px solid ${cf.resolved ? 'var(--color-success)' : 'var(--color-warning)'}`,
                }}
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span
                      className="px-2 py-0.5 rounded font-mono font-semibold text-[11px]"
                      style={{ background: 'var(--color-warning-bg)', color: 'var(--color-warning)' }}
                    >
                      {cf.type}
                    </span>
                    <strong style={{ color: 'var(--text-primary)' }}>{cf.item}</strong>
                  </div>
                  <button
                    type="button"
                    onClick={() => onToggleConflict(cf.id, !cf.resolved)}
                    className="px-3 py-1.5 rounded-lg font-semibold text-[11px]"
                    style={{
                      background: cf.resolved ? 'var(--color-success-bg)' : 'var(--bg-surface)',
                      color: cf.resolved ? 'var(--color-success)' : 'var(--text-primary)',
                      border: `1px solid ${cf.resolved ? 'var(--color-success)' : 'var(--border-main)'}`,
                    }}
                  >
                    {cf.resolved ? '✓ Approved Canonical' : 'Approve Canonical'}
                  </button>
                </div>
                <div style={{ color: 'var(--text-secondary)' }}>{cf.detail}</div>
                {(cf.source_expression || cf.target_expression) && (
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-2 font-mono text-[11px]">
                    <div className="p-2 rounded" style={{ background: 'var(--bg-surface)' }}>
                      <div className="text-[10px] mb-1" style={{ color: 'var(--text-tertiary)' }}>
                        Source ({sourceLabel})
                      </div>
                      <div className="break-all" style={{ color: 'var(--text-primary)' }}>{cf.source_expression || '—'}</div>
                    </div>
                    <div className="p-2 rounded" style={{ background: 'var(--bg-surface)' }}>
                      <div className="text-[10px] mb-1" style={{ color: 'var(--text-tertiary)' }}>
                        {cf.type === 'Cross-Model Overlap' ? extractPeerLabel(cf.detail) : `Target (${targetLabel})`}
                      </div>
                      <div className="break-all" style={{ color: 'var(--text-primary)' }}>{cf.target_expression || '—'}</div>
                    </div>
                  </div>
                )}
              </div>
            ))
          )}
        </div>
      )}
    </div>
  );
}


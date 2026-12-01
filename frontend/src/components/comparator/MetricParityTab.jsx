import React, { useState, useMemo } from 'react';
import { Play, RefreshCw, Sliders, ChevronDown, ChevronRight, Shield, CheckCircle2, AlertCircle } from 'lucide-react';
import MetricComparisonResults from '../bitruth/comparison/MetricComparisonResults';
import GroupedSearchablePicker from './GroupedSearchablePicker';
import { buildGroupedMetricItems, extractViewName, SELECT_STYLE, INPUT_STYLE, LABEL_STYLE, BTN_PRIMARY } from './comparatorUtils';

export default function MetricParityTab({
  projectMetrics = [],
  selectedMetric,
  setSelectedMetric,
  sourcePlatform,
  setSourcePlatform,
  targetPlatform,
  setTargetPlatform,
  targetView,
  setTargetView,
  views = [],
  tolerancePct,
  setTolerancePct,
  nullPolicy,
  setNullPolicy,
  timeoutSeconds,
  setTimeoutSeconds,
  running,
  onRun,
  currentResult,
  readiness,
  error,
}) {
  const [showAdvanced, setShowAdvanced] = useState(false);
  const canRunLive = Boolean(readiness?.can_run_live);
  const isRunnable = Boolean(selectedMetric);
  const groupedMetricItems = useMemo(() => buildGroupedMetricItems(projectMetrics), [projectMetrics]);

  return (
    <div style={{
      display: 'grid',
      gridTemplateColumns: 'minmax(330px, 380px) 1fr',
      gap: 16,
      alignItems: 'start',
    }}>
      {/* Configuration Panel */}
      <div style={{
        background: 'var(--bg-surface)',
        borderRadius: 8,
        border: '1px solid var(--border-main)',
        padding: 16,
        display: 'flex',
        flexDirection: 'column',
        gap: 14,
      }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', borderBottom: '1px solid var(--border-main)', paddingBottom: 8 }}>
          <span style={{ fontSize: 13, fontWeight: 700, color: 'var(--text-primary)' }}>
            Metric Parity Configuration
          </span>
          <span style={{ fontSize: 11, color: 'var(--text-tertiary)' }}>
            DAX vs SQL
          </span>
        </div>

        <form onSubmit={onRun} style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          {/* Metric Selector */}
          <div>
            <label style={LABEL_STYLE}>Metric / Measure</label>
            <GroupedSearchablePicker
              items={groupedMetricItems}
              value={selectedMetric}
              onChange={setSelectedMetric}
              placeholder="-- Choose Measure --"
              searchPlaceholder="Search measures or concepts…"
              emptyText="No matching measures"
              allowCustomInput
              customPlaceholder="e.g. TOTAL_SALES, HEADCOUNT"
              ariaLabel="Metric or measure picker"
            />
          </div>

          {/* Platforms Side by Side */}
          <div style={{ display: 'grid', gridTemplateColumns: '1.35fr 1fr', gap: 8 }}>
            <div>
              <label style={LABEL_STYLE}>Source</label>
              <div style={{ display: 'flex', borderRadius: 6, overflow: 'hidden', border: '1px solid var(--border-main)' }}>
                {[
                  { id: 'fabric', label: 'Fabric' },
                  { id: 'power_bi', label: 'Power BI' },
                  { id: 'pbi_desktop', label: 'PBI Desktop' },
                ].map((opt) => {
                  const active = sourcePlatform === opt.id;
                  return (
                    <button
                      key={opt.id}
                      type="button"
                      onClick={() => setSourcePlatform(opt.id)}
                      title={
                        opt.id === 'pbi_desktop'
                          ? (readiness?.source?.live_desktop_active
                              ? `Connected: ${readiness.source.live_file_name || 'Local .pbix'} (:${readiness.source.live_port})`
                              : 'Local Power BI Desktop XMLA (no Azure credentials needed)')
                          : undefined
                      }
                      style={{
                        flex: 1,
                        padding: '5px 4px',
                        fontSize: 10.5,
                        fontWeight: 600,
                        whiteSpace: 'nowrap',
                        background: active ? 'var(--accent-blue)' : 'var(--bg-surface-raised)',
                        color: active ? '#fff' : 'var(--text-secondary)',
                        border: 'none',
                        cursor: 'pointer',
                      }}
                    >
                      {opt.label}
                    </button>
                  );
                })}
              </div>
              {sourcePlatform === 'pbi_desktop' && (
                <div
                  style={{
                    marginTop: 5,
                    fontSize: 10.5,
                    display: 'flex',
                    alignItems: 'center',
                    gap: 4,
                    color: readiness?.source?.live_desktop_active ? '#22c55e' : '#eab308',
                  }}
                >
                  <span
                    style={{
                      width: 6,
                      height: 6,
                      borderRadius: '50%',
                      background: readiness?.source?.live_desktop_active ? '#22c55e' : '#eab308',
                      flexShrink: 0,
                    }}
                  />
                  {readiness?.source?.live_desktop_active
                    ? `Live: ${readiness.source.live_file_name || 'Local .pbix'} (:${readiness.source.live_port})`
                    : 'Not detected — open a .pbix in Power BI Desktop'}
                </div>
              )}
            </div>

            <div>
              <label style={LABEL_STYLE}>Target</label>
              <div style={{ display: 'flex', borderRadius: 6, overflow: 'hidden', border: '1px solid var(--border-main)' }}>
                <button
                  type="button"
                  onClick={() => setTargetPlatform('SNOWFLAKE')}
                  style={{
                    flex: 1,
                    padding: '5px 4px',
                    fontSize: 11,
                    fontWeight: 600,
                    background: targetPlatform === 'SNOWFLAKE' ? 'var(--accent-blue)' : 'var(--bg-surface-raised)',
                    color: targetPlatform === 'SNOWFLAKE' ? '#fff' : 'var(--text-secondary)',
                    border: 'none',
                    cursor: 'pointer',
                  }}
                >
                  Snowflake
                </button>
                <button
                  type="button"
                  onClick={() => setTargetPlatform('DATABRICKS')}
                  style={{
                    flex: 1,
                    padding: '5px 4px',
                    fontSize: 11,
                    fontWeight: 600,
                    background: targetPlatform === 'DATABRICKS' ? 'var(--accent-blue)' : 'var(--bg-surface-raised)',
                    color: targetPlatform === 'DATABRICKS' ? '#fff' : 'var(--text-secondary)',
                    border: 'none',
                    cursor: 'pointer',
                  }}
                >
                  Databricks
                </button>
              </div>
            </div>
          </div>

          {/* Target View */}
          <div>
            <label style={LABEL_STYLE}>Target View / Metric View</label>
            {views.length > 0 ? (
              <select
                value={extractViewName(targetView)}
                onChange={(e) => setTargetView(extractViewName(e.target.value))}
                style={{ ...SELECT_STYLE, fontFamily: 'monospace' }}
              >
                <option value="">-- Choose Target View ({views.length} found) --</option>
                {views.map((v, idx) => {
                  const vName = extractViewName(v);
                  if (!vName) return null;
                  return <option key={idx} value={vName}>{vName}</option>;
                })}
              </select>
            ) : (
              <input
                type="text"
                placeholder="e.g. DB.SCHEMA.VIEW or catalog.schema.view"
                value={extractViewName(targetView)}
                onChange={(e) => setTargetView(extractViewName(e.target.value))}
                style={{ ...INPUT_STYLE, fontFamily: 'monospace' }}
              />
            )}
          </div>

          {/* Tolerance */}
          <div>
            <label style={LABEL_STYLE}>Acceptable Tolerance (%)</label>
            <div style={{ display: 'flex', gap: 6, marginBottom: 4 }}>
              {[
                { label: '0.00% Exact', val: '0.00' },
                { label: '0.01% Standard', val: '0.01' },
                { label: '0.10% Relaxed', val: '0.10' },
              ].map((item) => (
                <button
                  key={item.val}
                  type="button"
                  onClick={() => setTolerancePct(item.val)}
                  style={{
                    flex: 1,
                    padding: '4px 6px',
                    borderRadius: 4,
                    fontSize: 10.5,
                    fontWeight: 600,
                    border: tolerancePct === item.val ? '1px solid var(--accent-blue)' : '1px solid var(--border-main)',
                    background: tolerancePct === item.val ? 'rgba(99, 102, 241, 0.15)' : 'var(--bg-surface-raised)',
                    color: tolerancePct === item.val ? 'var(--accent-blue)' : 'var(--text-secondary)',
                    cursor: 'pointer',
                  }}
                >
                  {item.label}
                </button>
              ))}
            </div>
            <input
              type="number"
              step="0.001"
              min="0"
              value={tolerancePct}
              onChange={(e) => setTolerancePct(e.target.value)}
              style={INPUT_STYLE}
            />
          </div>

          {/* NULL Policy */}
          <div>
            <label style={LABEL_STYLE}>NULL Handling Policy</label>
            <div style={{ display: 'flex', borderRadius: 6, overflow: 'hidden', border: '1px solid var(--border-main)' }}>
              <button
                type="button"
                onClick={() => setNullPolicy('STRICT_NULL')}
                style={{
                  flex: 1,
                  padding: '5px 8px',
                  fontSize: 11,
                  fontWeight: 600,
                  background: nullPolicy === 'STRICT_NULL' ? 'var(--accent-blue)' : 'var(--bg-surface-raised)',
                  color: nullPolicy === 'STRICT_NULL' ? '#fff' : 'var(--text-secondary)',
                  border: 'none',
                  cursor: 'pointer',
                }}
              >
                STRICT_NULL
              </button>
              <button
                type="button"
                onClick={() => setNullPolicy('NULL_EQUALS_ZERO')}
                style={{
                  flex: 1,
                  padding: '5px 8px',
                  fontSize: 11,
                  fontWeight: 600,
                  background: nullPolicy === 'NULL_EQUALS_ZERO' ? 'var(--accent-blue)' : 'var(--bg-surface-raised)',
                  color: nullPolicy === 'NULL_EQUALS_ZERO' ? '#fff' : 'var(--text-secondary)',
                  border: 'none',
                  cursor: 'pointer',
                }}
              >
                NULL = 0
              </button>
            </div>
          </div>

          {/* Collapsible Advanced Settings */}
          <div style={{ borderTop: '1px solid var(--border-main)', paddingTop: 8 }}>
            <button
              type="button"
              onClick={() => setShowAdvanced(!showAdvanced)}
              style={{
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                width: '100%',
                background: 'transparent',
                border: 'none',
                color: 'var(--text-secondary)',
                fontSize: 11,
                fontWeight: 600,
                cursor: 'pointer',
                padding: '2px 0',
              }}
            >
              <span style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                <Sliders size={12} /> Advanced Settings
              </span>
              {showAdvanced ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
            </button>

            {showAdvanced && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 10, marginTop: 8, padding: 8, borderRadius: 6, background: 'var(--bg-surface-raised)' }}>
                <div>
                  <label style={{ ...LABEL_STYLE, fontSize: 10 }}>Query Execution Timeout</label>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                    <input
                      type="number"
                      min={10}
                      max={300}
                      value={timeoutSeconds}
                      onChange={(e) => setTimeoutSeconds?.(Number(e.target.value) || 60)}
                      style={{ ...INPUT_STYLE, padding: '4px 8px', fontSize: 11.5, width: 80 }}
                    />
                    <span style={{ fontSize: 11, color: 'var(--text-tertiary)' }}>seconds</span>
                  </div>
                </div>
              </div>
            )}
          </div>

          {/* Prerequisites notice when not fully connected */}
          {!canRunLive && (
            <div style={{
              fontSize: 11,
              color: '#eab308',
              display: 'flex',
              alignItems: 'center',
              gap: 6,
              padding: '6px 10px',
              borderRadius: 6,
              background: 'rgba(234, 179, 8, 0.08)',
              border: '1px solid rgba(234, 179, 8, 0.25)',
            }}>
              <Shield size={13} style={{ flexShrink: 0 }} />
              <span>Deployment gate active: Fabric &amp; warehouse credentials needed for live execution.</span>
            </div>
          )}

          {/* Run Button */}
          <button
            type="submit"
            disabled={running || !isRunnable}
            style={{
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              gap: 8,
              padding: '10px 16px',
              borderRadius: 6,
              background: !isRunnable ? 'var(--bg-surface-raised)' : 'var(--accent-blue)',
              color: !isRunnable ? 'var(--text-tertiary)' : '#fff',
              border: !isRunnable ? '1px solid var(--border-main)' : 'none',
              fontSize: 12.5,
              fontWeight: 700,
              cursor: running || !isRunnable ? 'not-allowed' : 'pointer',
              opacity: running ? 0.7 : 1,
              marginTop: 4,
            }}
          >
            {running ? (
              <>
                <RefreshCw size={14} className="animate-spin" />
                Executing Live Comparison…
              </>
            ) : (
              <>
                <Play size={14} />
                Run Metric Parity (Live DAX vs SQL)
              </>
            )}
          </button>
        </form>
      </div>

      {/* Results Workspace */}
      <div style={{
        background: 'var(--bg-surface)',
        borderRadius: 8,
        border: '1px solid var(--border-main)',
        minHeight: 480,
        display: 'flex',
        flexDirection: 'column',
        overflow: 'hidden',
      }}>
        {currentResult ? (
          <MetricComparisonResults
            result={currentResult}
            activeTab="results"
            setActiveTab={() => { }}
            loading={running}
            error={error}
          />
        ) : (
          <div style={{
            display: 'flex',
            flexDirection: 'column',
            alignItems: 'center',
            justifyContent: 'center',
            height: '100%',
            minHeight: 400,
            color: 'var(--text-tertiary)',
            textAlign: 'center',
            padding: 32,
          }}>
            <Play size={36} style={{ opacity: 0.25, marginBottom: 12 }} />
            <div style={{ fontSize: 13, fontWeight: 600, color: 'var(--text-secondary)' }}>
              No Active Metric Execution
            </div>
            <div style={{ fontSize: 11.5, marginTop: 4, maxWidth: 360 }}>
              Select a measure and click <strong>Run Metric Parity</strong> to execute the source DAX and warehouse SQL queries concurrently.
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

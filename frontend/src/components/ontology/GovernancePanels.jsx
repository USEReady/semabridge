// Detail panels for the Health & Governance view: Blast Radius Impact,
// "What if…" simulator, Golden Parity Reconciliation, RLS Access Policy,
// Grouped Quality Linter Issues, and Collision Details.
import React from 'react';
import {
  Play,
  CheckCheck,
  Lock,
  Copy,
  Download,
  Upload,
  AlertTriangle,
  CheckCircle2,
  RotateCcw,
  Edit3,
  SlidersHorizontal,
  ChevronDown,
  ChevronRight,
  Check,
  Info,
} from 'lucide-react';
import { BTN_SM, BTN_PRIMARY, INPUT_STYLE, SELECT_STYLE, MONO, plural } from './styles';
import { Pill } from './ui';
import ImpactDependencyGraph from '../governance/ImpactDependencyGraph';
import MetricComparisonPanel from '../bitruth/comparison/MetricComparisonPanel';

const PANEL = {
  padding: 16,
  borderRadius: 10,
  background: 'var(--bg-app)',
  border: '1px solid var(--border-main)',
  display: 'flex',
  flexDirection: 'column',
  gap: 12,
  minWidth: 0,
  overflow: 'hidden',
};

const itemLabel = (x) => (x && typeof x === 'object' ? x.name || x.object_name || String(x) : String(x));

function ImpactGroup({ title, subtitle, items = [], tone, emptyText, onOpenParity }) {
  const isMetrics = title === 'Metrics' || title === 'Downstream Metrics';
  return (
    <div style={{
      padding: 12,
      borderRadius: 10,
      background: 'var(--bg-surface)',
      border: '1px solid var(--border-main)',
      minWidth: 0,
      overflow: 'hidden',
      display: 'flex',
      flexDirection: 'column',
    }}>
      <div style={{ display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between', gap: 8 }}>
        <div style={{ minWidth: 0 }}>
          <div style={{ fontSize: 12, fontWeight: 700, color: 'var(--text-primary)', textTransform: 'uppercase', letterSpacing: '0.04em' }}>
            {title}
          </div>
          {subtitle && (
            <div style={{ fontSize: 11, color: 'var(--text-tertiary)', marginTop: 2 }}>
              {subtitle}
            </div>
          )}
        </div>
        <div style={{ fontSize: 22, fontWeight: 800, color: items.length ? tone : 'var(--text-tertiary)', flexShrink: 0, lineHeight: 1 }}>
          {items.length}
        </div>
      </div>

      {items.length === 0 ? (
        <div style={{
          marginTop: 10,
          padding: '14px 10px',
          borderRadius: 6,
          background: 'var(--bg-app)',
          border: '1px dashed var(--border-main)',
          color: 'var(--text-tertiary)',
          fontSize: 11,
          fontStyle: 'italic',
          textAlign: 'center',
        }}>
          {emptyText || `No downstream ${title.toLowerCase()} affected`}
        </div>
      ) : (
        <div style={{
          display: 'flex',
          flexDirection: 'column',
          gap: 6,
          marginTop: 10,
          maxHeight: 150,
          overflowY: 'auto',
          overflowX: 'hidden',
          minWidth: 0,
        }}>
          {items.slice(0, 15).map((it, i) => {
            const obj = it && typeof it === 'object' ? it : null;
            const hop = obj?.hop_level || (obj?.impact_level === 'TRANSITIVE' ? 'TRANSITIVE' : 'DIRECT');
            const src = obj?.source || obj?.dependency_source;
            const recert = Boolean(obj?.re_certify || obj?.re_certification_required);
            const mName = itemLabel(it);
            return (
              <div
                key={i}
                title={isMetrics && onOpenParity ? `${obj?.details || ''} (Click to test in Golden Query Verifier)` : (obj?.details || mName)}
                onClick={isMetrics && onOpenParity ? () => onOpenParity(mName) : undefined}
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  gap: 8,
                  fontFamily: MONO,
                  fontSize: 10.5,
                  padding: '4px 8px',
                  borderRadius: 6,
                  border: '1px solid var(--border-main)',
                  background: 'var(--bg-app)',
                  minWidth: 0,
                  maxWidth: '100%',
                  boxSizing: 'border-box',
                  cursor: isMetrics && onOpenParity ? 'pointer' : 'default',
                  overflow: 'hidden',
                }}
              >
                <span
                  title={mName}
                  style={{
                    whiteSpace: 'nowrap',
                    overflow: 'hidden',
                    textOverflow: 'ellipsis',
                    minWidth: 100,
                    flex: '1 1 auto',
                    color: 'var(--text-primary)',
                    fontWeight: 600,
                  }}
                >
                  {mName}
                </span>
                <div style={{ display: 'inline-flex', alignItems: 'center', gap: 4, flexShrink: 0 }}>
                  {obj?.risk && (
                    <span style={{
                      fontSize: 9,
                      fontWeight: 700,
                      padding: '1px 5px',
                      borderRadius: 4,
                      background: obj.risk === 'BREAKING' ? 'rgba(239, 68, 68, 0.15)' : obj.risk === 'ADVISORY' ? 'rgba(245, 158, 11, 0.15)' : 'rgba(59, 130, 246, 0.15)',
                      color: obj.risk === 'BREAKING' ? 'var(--color-error)' : obj.risk === 'ADVISORY' ? 'var(--color-warning)' : 'var(--accent-blue)',
                      border: `1px solid ${obj.risk === 'BREAKING' ? 'rgba(239, 68, 68, 0.3)' : obj.risk === 'ADVISORY' ? 'rgba(245, 158, 11, 0.3)' : 'rgba(59, 130, 246, 0.3)'}`
                    }}>
                      {obj.risk}
                    </span>
                  )}
                  {obj && (
                    <span style={{ fontSize: 9, fontWeight: 700, color: hop === 'TRANSITIVE' ? 'var(--color-warning)' : 'var(--accent-blue)' }}>
                      [{hop}]
                    </span>
                  )}
                  {src && <span style={{ fontSize: 9, color: 'var(--text-tertiary)' }}>[{src}]</span>}
                  {recert && (
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        onOpenParity && onOpenParity(mName);
                      }}
                      style={{ fontSize: 9, fontWeight: 700, color: 'var(--color-error)', background: 'none', border: 'none', cursor: 'pointer', padding: 0, textDecoration: 'underline' }}
                    >
                      [Re-certify]
                    </button>
                  )}
                </div>
              </div>
            );
          })}
          {items.length > 15 && (
            <div style={{ fontSize: 10.5, color: 'var(--text-tertiary)', textAlign: 'center', padding: '2px 0' }}>
              +{items.length - 15} more
            </div>
          )}
        </div>
      )}
    </div>
  );
}

export function ImpactReport({ report, onOpenParity, onEvaluateAddition, isFinding = false, style: customStyle }) {
  if (!report) return null;
  const sev = report.severity;
  const sevTone = sev === 'BREAKING' ? 'bad' : sev === 'SAFE' ? 'ok' : sev === 'NOT_FOUND' ? 'n' : 'warn';
  const sevLabel = sev === 'SAFE' ? 'Safe' : sev === 'BREAKING' ? 'Breaking' : sev === 'NOT_FOUND' ? 'NOT_FOUND' : 'Degraded';
  return (
    <div style={{ ...PANEL, ...customStyle }}>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, flexWrap: 'wrap' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
          <Pill tone={sevTone}>{sevLabel}</Pill>
          {report.risk && (
            <Pill tone={report.risk === 'BREAKING' ? 'bad' : report.risk === 'ADVISORY' ? 'warn' : 'ok'}>
              Risk: {report.risk}
            </Pill>
          )}
          <strong style={{ fontSize: 13 }}>
            {report.change_type?.replace('_', ' ').toLowerCase()} {report.target_object}
          </strong>
        </div>
        <span style={{ fontSize: 12, color: 'var(--text-secondary)' }}>
          {sev === 'NOT_FOUND'
            ? (report.not_found_reason || `No such object '${report.target_object}' in this project.`)
            : (report.total_impacted_items === 0
              ? `Found in scope — 0 downstream dependants`
              : `${plural(report.total_impacted_items || 0, 'downstream item')} affected`)}
        </span>
      </div>

      {/* Trace Scope & Warehouse Context */}
      <div style={{
        display: 'flex',
        flexWrap: 'wrap',
        gap: '6px 14px',
        fontSize: 11.5,
        color: 'var(--text-secondary)',
        padding: '6px 10px',
        borderRadius: 6,
        background: 'var(--bg-app)',
        border: '1px solid var(--border-subtle)',
      }}>
        <span><strong>Object:</strong> <code>{report.target_object}</code> ({report.target_type})</span>
        <span>
          <strong>Scope:</strong>{' '}
          {report.scope === 'project' || report.project_id
            ? `Project (${report.project_id})`
            : `Federated (${report.domain_count ? `${report.domain_count} loaded domains` : 'All loaded domains'})`}
        </span>
        <span>
          <strong>Source:</strong>{' '}
          {report.view
            ? 'Extracted model (ontology) + Deployed view'
            : 'Extracted model (ontology) — warehouse not checked (no deployed view)'}
        </span>
        {report.platform && <span><strong>Warehouse:</strong> {String(report.platform).toUpperCase()}</span>}
        {report.view && <span><strong>Deployed View:</strong> <code style={{ fontSize: 11 }}>{report.view}</code></span>}
      </div>

      {sev === 'NOT_FOUND' && (
        <div style={{
          padding: '10px 12px',
          borderRadius: 8,
          background: 'rgba(239, 68, 68, 0.08)',
          border: '1px solid rgba(239, 68, 68, 0.25)',
          color: 'var(--text-primary)',
          fontSize: 12,
          display: 'flex',
          flexDirection: 'column',
          gap: 6,
        }}>
          <div>
            <strong>Status:</strong> {report.not_found_reason || `Object '${report.target_object}' is not deployed in the baseline.`}
          </div>
          {report.empty_messages?.warehouse_references && (
            <div style={{ color: 'var(--text-secondary)', fontSize: 11.5 }}>
              {report.empty_messages.warehouse_references}
            </div>
          )}
          {!isFinding && onEvaluateAddition && (
            <div style={{ marginTop: 4 }}>
              <button
                type="button"
                style={{
                  ...BTN_SM,
                  background: 'var(--accent-purple, #a855f7)',
                  color: '#fff',
                  borderColor: 'var(--accent-purple, #a855f7)',
                  fontWeight: 600,
                  cursor: 'pointer',
                }}
                onClick={() => onEvaluateAddition(report.target_object)}
              >
                + Evaluate as Warehouse Addition (ADD)
              </button>
            </div>
          )}
        </div>
      )}

      {sev !== 'NOT_FOUND' && report.total_impacted_items === 0 && (
        <div style={{
          padding: '12px 14px',
          borderRadius: 8,
          background: 'rgba(34, 197, 94, 0.08)',
          border: '1px solid rgba(34, 197, 94, 0.25)',
          color: 'var(--text-primary)',
          fontSize: 12,
          display: 'flex',
          flexDirection: 'column',
          gap: 6,
        }}>
          <div>
            <strong>Status:</strong> {report.empty_messages?.summary || `Nothing depends on '${report.target_object}'. No downstream metrics, BI dashboards, or AI queries are affected.`}
          </div>
          {report.empty_messages?.warehouse_references && (
            <div style={{ color: 'var(--text-secondary)', fontSize: 11.5 }}>
              <strong>Warehouse:</strong> {report.empty_messages.warehouse_references}
            </div>
          )}
        </div>
      )}

      {sev !== 'NOT_FOUND' && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 6, flexShrink: 0 }}>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 10, minWidth: 0 }}>
            <ImpactGroup
              title="Downstream Metrics"
              subtitle="Derived measures & calculation items"
              items={report.affected_metrics || []}
              tone="var(--color-warning)"
              emptyText="No downstream metrics affected"
              onOpenParity={onOpenParity}
            />
            <ImpactGroup
              title="BI Reports & Dashboards"
              subtitle="Reports consuming affected metrics"
              items={report.affected_bi_reports || []}
              tone="var(--color-error)"
              emptyText={report.empty_messages?.consumers || (!report.view ? 'Not checked — no deployed view' : 'No downstream BI reports affected')}
            />
            <ImpactGroup
              title="AI Agents & Semantic Tools"
              subtitle="Cortex & Genie tools using this view"
              items={report.affected_ai_tools || []}
              tone="var(--accent-purple)"
              emptyText={report.empty_messages?.consumers || (!report.view ? 'Not checked — no deployed view' : 'No downstream AI tools or agents affected')}
            />
          </div>
          <div style={{ fontSize: 11, color: 'var(--text-tertiary)', lineHeight: 1.4 }}>
            <strong>Discovery scope:</strong> Checks SemaBridge verified/certified queries, Snowflake outbound shares &amp; staged Cortex YAML, and Databricks Unity Catalog table lineage &amp; Genie spaces. Cannot see external BI dashboards (Power BI/Tableau/Looker) built directly on the warehouse, Databricks Lakeview dashboards, materialized tables outside UC lineage, or ad-hoc queries.
          </div>
        </div>
      )}

      {/* Interactive Dependency Graph View */}
      {sev !== 'NOT_FOUND' && (
        <div style={{ flex: 1, minHeight: 460, display: 'flex', flexDirection: 'column' }}>
          <ImpactDependencyGraph report={report} />
        </div>
      )}

      {/* Stated Dimension Constraints in Comment */}
      {Array.isArray(report.stated_dimension_constraints) && report.stated_dimension_constraints.length > 0 && (
        <div style={{ padding: '10px 12px', borderRadius: 8, background: 'var(--bg-surface)', border: '1px solid var(--border-main)', fontSize: 11.5 }}>
          <strong style={{ color: 'var(--accent-purple)', display: 'block', marginBottom: 4 }}>
            Stated Query Dimension Constraints (from comment)
          </strong>
          <ul style={{ margin: 0, paddingLeft: 18, color: 'var(--text-secondary)' }}>
            {report.stated_dimension_constraints.map((c, i) => (
              <li key={i}>
                <code style={{ color: 'var(--text-primary)', fontWeight: 700 }}>{c.dimension}</code>: {c.details}
              </li>
            ))}
          </ul>
        </div>
      )}

      {/* Referencing Metrics */}
      {Array.isArray(report.referencing_metrics) && report.referencing_metrics.length > 0 && (
        <div style={{ padding: '10px 12px', borderRadius: 8, background: 'var(--bg-surface)', border: '1px solid var(--border-main)', fontSize: 11.5 }}>
          <strong style={{ color: 'var(--accent-blue)', display: 'block', marginBottom: 4 }}>
            Referencing Metrics (in comments or expressions)
          </strong>
          <ul style={{ margin: 0, paddingLeft: 18, color: 'var(--text-secondary)' }}>
            {report.referencing_metrics.map((m, i) => (
              <li key={i}>
                <code style={{ color: 'var(--text-primary)', fontWeight: 700 }}>{m.name}</code> ({m.reference_type}): {m.details}
              </li>
            ))}
          </ul>
        </div>
      )}

      {/* Certified Queries & BI-Truth Cases */}
      {((report.certified_queries?.length > 0) || (report.bi_truth_cases?.length > 0)) && (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 10 }}>
          {report.certified_queries?.length > 0 && (
            <div style={{ padding: '8px 12px', borderRadius: 6, background: 'var(--bg-surface)', border: '1px solid var(--border-main)', fontSize: 11.5 }}>
              <strong style={{ color: 'var(--text-primary)', display: 'block', marginBottom: 4 }}>Certified Queries</strong>
              <ul style={{ margin: 0, paddingLeft: 16, color: 'var(--text-secondary)' }}>
                {report.certified_queries.map((q, i) => (
                  <li key={i}>{q.name}: {q.details}</li>
                ))}
              </ul>
            </div>
          )}
          {report.bi_truth_cases?.length > 0 && (
            <div style={{ padding: '8px 12px', borderRadius: 6, background: 'var(--bg-surface)', border: '1px solid var(--border-main)', fontSize: 11.5 }}>
              <strong style={{ color: 'var(--color-success)', display: 'block', marginBottom: 4 }}>BI-Truth Cases</strong>
              <ul style={{ margin: 0, paddingLeft: 16, color: 'var(--text-secondary)' }}>
                {report.bi_truth_cases.map((c, i) => (
                  <li key={i}>{c.name}: {c.details}</li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}

      {/* Source Model Parity */}
      {report.source_model_difference && (
        <div style={{
          padding: '8px 12px',
          borderRadius: 6,
          background: report.source_model_difference.differs ? 'rgba(234, 179, 8, 0.08)' : 'rgba(34, 197, 94, 0.08)',
          border: '1px solid var(--border-main)',
          fontSize: 11.5,
          color: 'var(--text-secondary)',
        }}>
          <strong>Source Model Comparison:</strong>{' '}
          {report.source_model_difference.details === 'No source model description found to compare.'
            ? 'No descriptions present in this synced model (nothing to compare).'
            : report.source_model_difference.details}
        </div>
      )}

      {report.remediation_steps?.length > 0 && (
        <div style={{ fontSize: 12, color: 'var(--text-secondary)', lineHeight: 1.6 }}>
          <strong style={{ color: 'var(--text-primary)' }}>What to do</strong>
          <ul style={{ margin: '4px 0 0', paddingLeft: 18 }}>
            {report.remediation_steps.map((s, i) => (
              <li key={i}>{s}</li>
            ))}
          </ul>
          {onOpenParity && (
            <div style={{ marginTop: 10, display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
              <button
                type="button"
                disabled={!report.view}
                style={{
                  ...BTN_SM,
                  background: 'var(--accent-blue, #2563eb)',
                  color: '#ffffff',
                  border: 'none',
                  fontWeight: 600,
                  padding: '5px 12px',
                  borderRadius: 6,
                  cursor: report.view ? 'pointer' : 'not-allowed',
                  opacity: report.view ? 1 : 0.45,
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: 6,
                  boxShadow: '0 1px 2px rgba(0,0,0,0.2)',
                }}
                onClick={() => {
                  if (!report.view) return;
                  const firstMetric = report.affected_metrics?.[0];
                  const mName = typeof firstMetric === 'object' ? (firstMetric.name || firstMetric.object_name) : firstMetric;
                  onOpenParity(mName || report.target_object);
                }}
                title={report.view ? 'Open Golden Query Verifier (Parity check) with this metric prefilled' : 'Disabled: no deployed view to compare against'}
              >
                Run Golden Query Verifier (Parity) →
              </button>
              {!report.view && (
                <span style={{ fontSize: 11, color: 'var(--text-tertiary)' }}>
                  Disabled — deploy a semantic view first to run parity verification.
                </span>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

export function WhatIfSimulator({ gov, metricOptions, onOpenParity }) {
  const {
    blastTarget,
    setBlastTarget,
    blastType,
    setBlastType,
    blastChangeType,
    setBlastChangeType,
    blastTableContext,
    setBlastTableContext,
    govProjectId,
    setGovProjectId,
    projectsList,
    runningBlast,
    onRunBlast,
    blastReport,
  } = gov;

  const effectiveOpenParity = onOpenParity || gov?.onOpenParity;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between', gap: 10 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          <span style={{ fontSize: 12, color: 'var(--text-secondary)' }}>
            Check a schema or metric change across direct and transitive dependencies.
          </span>
          <span style={{ fontSize: 10.5, padding: '2px 7px', borderRadius: 4, background: 'rgba(59, 130, 246, 0.12)', color: 'var(--accent-blue)', border: '1px solid rgba(59, 130, 246, 0.25)', fontWeight: 600 }}>
            Downstream BI & AI Active
          </span>
        </div>
        {setGovProjectId && (
          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 12, color: 'var(--text-secondary)' }}>
            Governance scope:
            <select
              value={govProjectId || ''}
              onChange={(e) => setGovProjectId(e.target.value)}
              style={{ ...SELECT_STYLE, fontSize: 12 }}
              aria-label="Governance scope"
            >
              <option value="">All loaded domains (Federated)</option>
              {(projectsList || [])
                .filter((p) => (p.ontology_domain_count > 0) || (p.domain_names && p.domain_names.length > 0))
                .map((p) => {
                  const pid = p.id || p.project_id || p.name;
                  const domStr = p.domain_names?.length ? ` · ${p.domain_names.join(', ')}` : '';
                  return (
                    <option key={pid} value={pid}>
                      {p.name || pid} ({pid}){domStr}
                    </option>
                  );
                })}
            </select>
          </label>
        )}
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 10 }}>
        <input
          type="text"
          list="ontology-whatif-metrics"
          value={blastTarget}
          onChange={(e) => setBlastTarget(e.target.value)}
          placeholder="Metric, column or table name"
          style={INPUT_STYLE}
        />
        <datalist id="ontology-whatif-metrics">
          {(metricOptions || []).map((n) => (
            <option key={n} value={n} />
          ))}
        </datalist>
        <input
          type="text"
          value={blastTableContext || ''}
          onChange={(e) => setBlastTableContext?.(e.target.value)}
          placeholder="Table context (optional)"
          style={INPUT_STYLE}
        />
        <select value={blastType} onChange={(e) => setBlastType(e.target.value)} style={SELECT_STYLE}>
          <option value="METRIC">Metric</option>
          <option value="COLUMN">Column</option>
          <option value="TABLE">Table</option>
        </select>
        <select value={blastChangeType} onChange={(e) => setBlastChangeType(e.target.value)} style={SELECT_STYLE}>
          <option value="MODIFY_EXPRESSION">MODIFY_EXPRESSION</option>
          <option value="MODIFY_TYPE">MODIFY_TYPE</option>
          <option value="RENAME">RENAME</option>
          <option value="DROP">DROP</option>
        </select>
        <button
          type="button"
          disabled={runningBlast || !blastTarget.trim()}
          onClick={() => onRunBlast()}
          style={{ ...BTN_PRIMARY, opacity: runningBlast || !blastTarget.trim() ? 0.6 : 1 }}
        >
          <Play size={13} /> {runningBlast ? 'Checking…' : 'Check impact'}
        </button>
      </div>
      <ImpactReport
        report={blastReport}
        onOpenParity={effectiveOpenParity}
        onPickSuggestion={(sug) => {
          setBlastTarget(sug);
          onRunBlast(sug);
        }}
      />
    </div>
  );
}

export function ParityPanel({ gov = {}, metricOptions = [], dimensionOptions = [], semanticViewOptions = [] }) {
  const {
    govProjectId = '',
    setGovProjectId,
    projectsList = [],
    reconMetric,
    setReconMetric,
    reconExpr,
    setReconExpr,
    reconDaxExpr,
    setReconDaxExpr,
    reconTable,
    setReconTable,
    reconTargetKind,
    setReconTargetKind,
    reconDims,
    setReconDims,
    reconDaxText,
    setReconDaxText,
    reconSqlText,
    setReconSqlText: _setReconSqlText,
    reconAbsTol,
    setReconAbsTol,
    reconRelTol,
    setReconRelTol,
    reconMaxMismatchPct,
    setReconMaxMismatchPct,
    reconRegisterVerified,
    setReconRegisterVerified,
    runningRecon,
    onGenerateReconQueries: _onGenerateReconQueries,
    onRunLiveSql,
    onRunAutoDaxCertify,
    onRunRecon: _onRunRecon,
    onResetRecon,
    reconResult,
    reconSliceRows,
    reconQueries,
    reconError,
    parityProjectMetrics = [],
    allMetrics = [],
    prefillParity,
    onUpdateMetricSql,
  } = gov || {};

  const [showQueries, setShowQueries] = React.useState(true);
  const [showAdvanced, setShowAdvanced] = React.useState(false);
  const [isEditingSql, setIsEditingSql] = React.useState(false);
  const [parityMode, setParityMode] = React.useState('sliced');

  const availableMetrics = React.useMemo(() => {
    if (parityProjectMetrics?.length > 0) return parityProjectMetrics;
    if (allMetrics?.length > 0) {
      if (govProjectId) {
        const want = String(govProjectId).toLowerCase().replace(/^proj-/, '');
        return allMetrics.filter((m) => {
          const mPid = String(m.source_project_id || '').toLowerCase().replace(/^proj-/, '');
          return mPid === want;
        });
      }
      return allMetrics;
    }
    return (metricOptions || []).map((name) => ({ name, logical_name: name }));
  }, [parityProjectMetrics, allMetrics, govProjectId, metricOptions]);

  const effectiveSqlExpr = React.useMemo(() => {
    if (reconExpr) {
      const cleanExpr = String(reconExpr).trim().replace(/["'`]/g, '').toLowerCase();
      const cleanMetric = String(reconMetric || '').trim().replace(/["'`]/g, '').toLowerCase();
      const leafMetric = cleanMetric.split('.').pop();
      if (cleanExpr !== cleanMetric && cleanExpr !== leafMetric) {
        return reconExpr;
      }
    }
    const match = availableMetrics.find(
      (m) => m.name === reconMetric || m.logical_name === reconMetric || `${m.concept}.${m.logical_name}` === reconMetric
    );
    if (match?.sql_expression) {
      const cleanMatch = match.sql_expression.trim().replace(/["'`]/g, '').toLowerCase();
      const cleanMetric = String(reconMetric || '').trim().replace(/["'`]/g, '').toLowerCase();
      const leafMetric = cleanMetric.split('.').pop();
      if (cleanMatch !== cleanMetric && cleanMatch !== leafMetric) {
        return match.sql_expression;
      }
    }
    return '';
  }, [reconExpr, reconMetric, availableMetrics]);

  const [prevEffectiveSql, setPrevEffectiveSql] = React.useState(effectiveSqlExpr);
  const [userEditableSql, setUserEditableSql] = React.useState(null);

  if (prevEffectiveSql !== effectiveSqlExpr) {
    setPrevEffectiveSql(effectiveSqlExpr);
    setUserEditableSql(null);
  }
  const editableSql = userEditableSql !== null ? userEditableSql : (effectiveSqlExpr || reconExpr || '');
  const setEditableSql = setUserEditableSql;

  const metricSqlDisplay = React.useMemo(() => {
    if (effectiveSqlExpr) return effectiveSqlExpr;
    if (reconMetric) return '(No SQL expression in deployed view)';
    return 'Select a DAX measure from the dropdown above';
  }, [effectiveSqlExpr, reconMetric]);

  const [copiedKey, setCopiedKey] = React.useState(null);
  const [expectedPbiTotal, setExpectedPbiTotal] = React.useState('');
  const [showPbiWebHelp, setShowPbiWebHelp] = React.useState(false);

  const copyToClipboard = (text, key) => {
    if (!text) return;
    navigator.clipboard?.writeText(text);
    setCopiedKey(key);
    setTimeout(() => setCopiedKey(null), 2000);
  };

  const handleSelectMetric = (val) => {
    if (!val) return;
    const match = availableMetrics.find(
      (m) => m.name === val || m.logical_name === val || `${m.concept}.${m.logical_name}` === val
    );
    if (match && prefillParity) {
      prefillParity(match);
    } else {
      setReconMetric(val);
      if (match?.sql_expression) setReconExpr(match.sql_expression);
      if (match?.dax_expression) setReconDaxExpr?.(match.dax_expression);
    }
  };

  // Robust CSV / TSV parser that supports quotes, commas within numbers ("1,234.50"), and copy-paste from Power BI Web
  const parsePowerBiCsv = (text) => {
    if (!text || !text.trim()) return [];
    const lines = text.trim().split(/\r?\n/).filter((l) => l.trim());
    if (lines.length < 2) return [];
    const delim = lines[0].includes('\t') ? '\t' : ',';

    const parseRow = (line) => {
      const res = [];
      let cur = '';
      let inQuotes = false;
      for (let i = 0; i < line.length; i++) {
        const c = line[i];
        if (c === '"') {
          if (inQuotes && line[i + 1] === '"') {
            cur += '"';
            i++;
          } else {
            inQuotes = !inQuotes;
          }
        } else if (c === delim && !inQuotes) {
          res.push(cur.trim());
          cur = '';
        } else {
          cur += c;
        }
      }
      res.push(cur.trim());
      return res;
    };

    const headers = parseRow(lines[0]).map((h) => h.replace(/^["']|["']$/g, '').trim());
    const rows = [];
    for (let r = 1; r < lines.length; r++) {
      const vals = parseRow(lines[r]);
      const obj = {};
      headers.forEach((h, idx) => {
        let raw = vals[idx] ?? '';
        raw = raw.replace(/^["']|["']$/g, '').trim();
        const cleanNum = raw.replace(/[$€£%,]/g, '').trim();
        const num = Number(cleanNum);
        if (cleanNum !== '' && Number.isFinite(num)) {
          obj[h] = num;
        } else {
          obj[h] = raw;
        }
      });
      rows.push(obj);
    }
    return rows;
  };

  const handleDaxFile = (file) => {
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      const content = String(reader.result || '').trim();
      if (!content) return;
      let rows = [];
      if (file.name.toLowerCase().endsWith('.json')) {
        try {
          const parsed = JSON.parse(content);
          rows = Array.isArray(parsed) ? parsed : [parsed];
        } catch {
          return;
        }
      } else {
        rows = parsePowerBiCsv(content);
      }
      if (rows.length > 0) {
        const jsonStr = JSON.stringify(rows, null, 2);
        setReconDaxText(jsonStr);
        // Automatically run live parity certification using these uploaded Power BI Web rows!
        if (onRunAutoDaxCertify && reconMetric.trim() && reconTable.trim()) {
          onRunAutoDaxCertify({ daxResults: rows });
        }
      }
    };
    reader.readAsText(file);
  };

  const handlePastedText = (text) => {
    if (!text || !text.trim()) return;
    let rows = [];
    try {
      const parsed = JSON.parse(text);
      if (Array.isArray(parsed)) rows = parsed;
    } catch {
      rows = parsePowerBiCsv(text);
    }
    if (rows.length > 0) {
      setReconDaxText(JSON.stringify(rows, null, 2));
      if (onRunAutoDaxCertify && reconMetric.trim() && reconTable.trim()) {
        onRunAutoDaxCertify({ daxResults: rows });
      }
    } else {
      setReconDaxText(text);
    }
  };

  const exportDaxCsv = () => {
    if (!reconSliceRows.length) return;
    const header = 'Slice,PowerBI_DAX,Warehouse_SQL,Abs_Delta,Delta_Pct,Matched';
    const body = reconSliceRows
      .map((r) => `"${String(r.slice).replace(/"/g, '""')}",${r.daxValue},${r.sqlValue},${r.absDiff ?? ''},${r.deltaPct},${r.matched}`)
      .join('\n');
    const blob = new Blob([`${header}\n${body}\n`], { type: 'text/csv;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `${reconMetric || 'parity'}_reconciliation.csv`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const parsedSqlRows = React.useMemo(() => {
    if (!reconSqlText) return [];
    try {
      const parsed = JSON.parse(reconSqlText);
      return Array.isArray(parsed) ? parsed : [];
    } catch {
      return [];
    }
  }, [reconSqlText]);

  const sqlColumns = React.useMemo(() => {
    if (!parsedSqlRows.length) return [];
    return Object.keys(parsedSqlRows[0]);
  }, [parsedSqlRows]);

  const numericCol = React.useMemo(() => {
    if (!parsedSqlRows.length) return null;
    return sqlColumns.find((c) => {
      const v = parsedSqlRows[0][c];
      return typeof v === 'number' || (!isNaN(Number(v)) && v !== '' && v !== null);
    }) || sqlColumns[sqlColumns.length - 1];
  }, [sqlColumns, parsedSqlRows]);

  const sfTotalSum = React.useMemo(() => {
    if (!parsedSqlRows.length || !numericCol) return null;
    return parsedSqlRows.reduce((acc, row) => {
      const n = Number(row[numericCol]);
      return acc + (isNaN(n) ? 0 : n);
    }, 0);
  }, [parsedSqlRows, numericCol]);

  const benchmarkComparison = React.useMemo(() => {
    if (!expectedPbiTotal.trim() || sfTotalSum === null) return null;
    const pbiNum = Number(expectedPbiTotal.replace(/,/g, '').trim());
    if (isNaN(pbiNum)) return null;
    const delta = sfTotalSum - pbiNum;
    const absDelta = Math.abs(delta);
    const driftPct = pbiNum !== 0 ? (absDelta / Math.abs(pbiNum)) * 100 : 0;
    const isMatched = driftPct <= (Number(reconMaxMismatchPct) || 0.01) || absDelta <= (Number(reconAbsTol) || 0.01);
    return {
      sfTotal: sfTotalSum,
      pbiTotal: pbiNum,
      delta,
      absDelta,
      driftPct: driftPct.toFixed(2),
      isMatched,
    };
  }, [expectedPbiTotal, sfTotalSum, reconMaxMismatchPct, reconAbsTol]);

  const isSimulated = Boolean(
    reconResult && (
      reconResult.status === 'SIMULATED' ||
      reconResult.certification_badge === 'SIMULATED' ||
      reconResult.is_simulated
    )
  );
  const isPbiNeeded = Boolean(
    reconResult && (
      reconResult.status === 'PBI_VALUES_NEEDED' ||
      reconResult.certification_badge?.toLowerCase().includes('values needed')
    )
  );
  const totalRows = reconResult
    ? (reconResult.total_rows ?? reconResult.total_rows_compared ?? ((reconResult.matched_rows || 0) + (reconResult.mismatched_rows || 0)))
    : 0;
  const hasMismatches = reconResult ? (reconResult.mismatched_rows || 0) > 0 : false;
  const isAllMatched = Boolean(
    reconResult && !isPbiNeeded && (
      reconResult.status === 'CERTIFIED' ||
      (totalRows > 0 && reconResult.matched_rows === totalRows && !hasMismatches)
    )
  );
  const isMismatch = Boolean(reconResult && !isSimulated && !isPbiNeeded && (hasMismatches || reconResult.status === 'FAILED'));

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      {/* ── SUB-MODE TOGGLE BAR: REAL-TIME COMPARATOR vs MANUAL CSV ── */}
      <div style={{
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'space-between',
        padding: '10px 14px',
        borderRadius: 8,
        background: 'var(--bg-surface-raised)',
        border: '1px solid var(--border-main)',
        flexWrap: 'wrap',
        gap: 8,
      }}>
        <div style={{ display: 'flex', gap: 8 }}>
          <button
            type="button"
            onClick={() => setParityMode('sliced')}
            style={{
              padding: '7px 16px',
              borderRadius: 6,
              fontSize: 12,
              fontWeight: 700,
              display: 'flex',
              alignItems: 'center',
              gap: 6,
              background: parityMode === 'sliced' ? 'var(--accent-blue, #2563eb)' : 'transparent',
              color: parityMode === 'sliced' ? '#ffffff' : 'var(--text-secondary)',
              border: parityMode === 'sliced' ? '1px solid var(--accent-blue, #2563eb)' : '1px solid var(--border-main)',
              cursor: 'pointer',
              boxShadow: parityMode === 'sliced' ? '0 1px 3px rgba(0,0,0,0.2)' : 'none',
              transition: 'all 0.15s ease',
            }}
          >
            📊 Slice-by-Slice Golden Parity (Dimensions &amp; Evidence)
          </button>
          <button
            type="button"
            onClick={() => setParityMode('realtime')}
            style={{
              padding: '7px 16px',
              borderRadius: 6,
              fontSize: 12,
              fontWeight: 600,
              display: 'flex',
              alignItems: 'center',
              gap: 6,
              background: parityMode === 'realtime' ? 'var(--accent-blue, #2563eb)' : 'transparent',
              color: parityMode === 'realtime' ? '#ffffff' : 'var(--text-secondary)',
              border: parityMode === 'realtime' ? '1px solid var(--accent-blue, #2563eb)' : '1px solid var(--border-main)',
              cursor: 'pointer',
              boxShadow: parityMode === 'realtime' ? '0 1px 3px rgba(0,0,0,0.2)' : 'none',
              transition: 'all 0.15s ease',
            }}
          >
            ⚡ Single-Metric Quick Execution
          </button>
        </div>
        <div style={{ fontSize: 11.5, color: 'var(--text-secondary)', display: 'flex', alignItems: 'center', gap: 6 }}>
          <span style={{
            display: 'inline-block',
            width: 7,
            height: 7,
            borderRadius: '50%',
            background: parityMode === 'sliced' ? '#10b981' : '#64748b',
          }} />
          {parityMode === 'sliced' ? 'Multi-dimensional slice reconciliation & audit evidence' : 'Live single-measure comparator'}
        </div>
      </div>

      {parityMode === 'realtime' ? (() => {
        const activeProj = (projectsList || []).find((p) => (p.id || p.project_id || p.name) === govProjectId);
        const projPlat = String(activeProj?.platform || activeProj?.target_warehouse || '').toUpperCase();
        const resolvedTargetPlatform = projPlat === 'DATABRICKS' ? 'DATABRICKS' : 'SNOWFLAKE';
        return (
          <div style={{
            background: 'var(--bg-surface)',
            borderRadius: 10,
            border: '1px solid var(--border-main)',
            overflow: 'hidden',
          }}>
            <MetricComparisonPanel
              projectId={govProjectId || 'default'}
              availableMetrics={availableMetrics.map((m) => m.name || m.logical_name || String(m))}
              initialMetric={reconMetric || ''}
              currentView={semanticViewOptions?.[0] || reconTable || ''}
              targetPlatform={resolvedTargetPlatform}
            />
          </div>
        );
      })() : (
        <>
      {/* ── 1. PROJECT & DAX SELECTION CARD ─────────────────────────────── */}
      <div style={{
        display: 'grid',
        gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))',
        gap: 12,
        padding: 16,
        borderRadius: 10,
        background: 'var(--bg-surface-raised)',
        border: '1px solid var(--border-main)',
      }}>
        <div>
          <label style={{ display: 'block', fontSize: 11.5, fontWeight: 700, color: 'var(--text-secondary)', marginBottom: 6 }}>
            1. Select Project
          </label>
          <select
            value={govProjectId || ''}
            onChange={(e) => setGovProjectId?.(e.target.value)}
            style={{ ...SELECT_STYLE, width: '100%', fontSize: 12.5 }}
          >
            <option value="">All loaded domains</option>
            {(projectsList || [])
              .filter((p) => (p.ontology_domain_count > 0) || (p.domain_names && p.domain_names.length > 0))
              .map((p) => {
                const pid = p.id || p.project_id || p.name;
                const domStr = p.domain_names?.length ? ` · ${p.domain_names.join(', ')}` : '';
                return (
                  <option key={pid} value={pid}>
                    {p.name || pid} ({pid}){domStr}
                  </option>
                );
              })}
          </select>
        </div>

        <div>
          <label style={{ display: 'block', fontSize: 11.5, fontWeight: 700, color: 'var(--text-secondary)', marginBottom: 6 }}>
            2. Choose DAX Measure / Metric
          </label>
          <select
            value={reconMetric || ''}
            onChange={(e) => handleSelectMetric(e.target.value)}
            style={{ ...SELECT_STYLE, width: '100%', fontSize: 12.5, fontFamily: MONO }}
          >
            <option value="">
              {availableMetrics.length === 0
                ? '-- No metrics found for this project --'
                : '-- Choose DAX Measure from Project --'}
            </option>
            {availableMetrics.map((m, idx) => {
              const val = m.name || m.logical_name;
              const formulaPreview = m.dax_expression ? ` = ${m.dax_expression.slice(0, 32)}…` : '';
              return (
                <option key={`${val}-${idx}`} value={val}>
                  {val}{formulaPreview}
                </option>
              );
            })}
          </select>
          {availableMetrics.length === 0 && (
            <div style={{ fontSize: 11, color: 'var(--text-tertiary)', marginTop: 4 }}>
              No metrics found for this project yet. Run sync or generate ontology first.
            </div>
          )}
        </div>
      </div>

      {/* ── 2. SIDE-BY-SIDE POWER BI DAX vs SNOWFLAKE SQL DISPLAY ──────── */}
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(320px, 1fr))', gap: 12 }}>
        {/* Left: Power BI DAX */}
        <div style={{
          ...PANEL,
          padding: 14,
          border: '1px solid var(--border-main)',
          background: 'var(--bg-surface)',
        }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 6 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
              <span style={{ fontSize: 12, fontWeight: 700, color: 'var(--text-primary)' }}>Power BI DAX</span>
              {reconMetric && <Pill tone="n">[{reconMetric}]</Pill>}
            </div>
            {reconQueries?.dax_query && (
              <button
                type="button"
                onClick={() => copyToClipboard(reconQueries.dax_query, 'dax')}
                style={{ ...BTN_SM, padding: '2px 8px', fontSize: 11 }}
                title="Copy DAX Query"
              >
                {copiedKey === 'dax' ? <Check size={11} color="var(--color-success)" /> : <Copy size={11} />}
                {copiedKey === 'dax' ? 'Copied' : 'Copy'}
              </button>
            )}
          </div>

          <div style={{ fontSize: 11, color: 'var(--text-secondary)', marginBottom: 4 }}>
            Original DAX Measure Definition:
          </div>
          <div style={{
            padding: '8px 10px',
            borderRadius: 6,
            background: 'var(--bg-app)',
            border: '1px solid var(--border-main)',
            fontFamily: MONO,
            fontSize: 11.5,
            color: 'var(--accent-blue)',
            overflowX: 'auto',
            whiteSpace: 'pre-wrap',
            minHeight: 38,
          }}>
            {reconDaxExpr ? `[${reconMetric || 'Measure'}] = ${reconDaxExpr}` : (reconMetric ? `[${reconMetric}]` : 'Select a DAX measure from the dropdown above')}
          </div>

          {showQueries && reconQueries?.dax_query && (
            <div style={{ marginTop: 8 }}>
              <div style={{ fontSize: 11, color: 'var(--text-secondary)', marginBottom: 4 }}>
                Compiled DAX Execution Query:
              </div>
              <pre style={{
                margin: 0,
                padding: '8px 10px',
                borderRadius: 6,
                background: 'var(--bg-app)',
                border: '1px solid var(--border-main)',
                fontFamily: MONO,
                fontSize: 11,
                lineHeight: 1.45,
                whiteSpace: 'pre-wrap',
                maxHeight: 140,
                overflowY: 'auto',
              }}>
                {reconQueries.dax_query}
              </pre>
            </div>
          )}
        </div>

        {/* Right: Snowflake SQL */}
        <div style={{
          ...PANEL,
          padding: 14,
          border: '1px solid var(--border-main)',
          background: 'var(--bg-surface)',
        }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 6 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
              <span style={{ fontSize: 12, fontWeight: 700, color: 'var(--text-primary)' }}>Generated Snowflake SQL</span>
              {reconTable && <Pill tone="ok">{reconTable}</Pill>}
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
              <button
                type="button"
                onClick={() => setIsEditingSql((v) => !v)}
                style={{ ...BTN_SM, padding: '2px 8px', fontSize: 11, ...(isEditingSql ? { borderColor: 'var(--accent-blue)', color: 'var(--accent-blue)' } : {}) }}
                title="Edit Snowflake SQL expression"
              >
                <Edit3 size={11} /> {isEditingSql ? 'Close Editor' : 'Edit SQL'}
              </button>
              {reconQueries?.sql_query && (
                <button
                  type="button"
                  onClick={() => copyToClipboard(reconQueries.sql_query, 'sql')}
                  style={{ ...BTN_SM, padding: '2px 8px', fontSize: 11 }}
                  title="Copy Snowflake SQL Query"
                >
                  {copiedKey === 'sql' ? <Check size={11} color="var(--color-success)" /> : <Copy size={11} />}
                  {copiedKey === 'sql' ? 'Copied' : 'Copy'}
                </button>
              )}
            </div>
          </div>

          <div style={{ fontSize: 11, color: 'var(--text-secondary)', marginBottom: 4 }}>
            Compiled Snowflake SQL Expression:
          </div>
          <div style={{
            padding: '8px 10px',
            borderRadius: 6,
            background: 'var(--bg-app)',
            border: '1px solid var(--border-main)',
            fontFamily: MONO,
            fontSize: 11.5,
            color: 'var(--color-success)',
            overflowX: 'auto',
            whiteSpace: 'pre-wrap',
            minHeight: 38,
          }}>
            {metricSqlDisplay}
          </div>

          {showQueries && reconQueries?.sql_query && (
            <div style={{ marginTop: 8 }}>
              <div style={{ fontSize: 11, color: 'var(--text-secondary)', marginBottom: 4 }}>
                Compiled Snowflake Execution Query:
              </div>
              <pre style={{
                margin: 0,
                padding: '8px 10px',
                borderRadius: 6,
                background: 'var(--bg-app)',
                border: '1px solid var(--border-main)',
                fontFamily: MONO,
                fontSize: 11,
                lineHeight: 1.45,
                whiteSpace: 'pre-wrap',
                maxHeight: 140,
                overflowY: 'auto',
              }}>
                {reconQueries.sql_query}
              </pre>
            </div>
          )}
        </div>
      </div>

      {/* ── 3. INLINE EDIT & UPDATE SNOWFLAKE SQL WORKFLOW ───────────────── */}
      {(isEditingSql || (isMismatch && reconMetric)) && (
        <div style={{
          padding: 14,
          borderRadius: 10,
          background: isMismatch ? 'rgba(239, 68, 68, 0.04)' : 'var(--bg-surface-raised)',
          border: `1px solid ${isMismatch ? 'rgba(239, 68, 68, 0.35)' : 'var(--accent-blue)'}`,
          display: 'flex',
          flexDirection: 'column',
          gap: 10,
        }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, flexWrap: 'wrap' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              <Edit3 size={15} style={{ color: isMismatch ? 'var(--color-error)' : 'var(--accent-blue)' }} />
              <strong style={{ fontSize: 12.5 }}>
                {isMismatch ? 'Drift Detected — Tune Snowflake SQL Expression' : 'Edit Snowflake SQL Expression'}
              </strong>
            </div>
            <span style={{ fontSize: 11.5, color: 'var(--text-secondary)' }}>
              Updates the metric translation directly in the semantic model.
            </span>
          </div>

          {isMismatch && (
            <div style={{ fontSize: 12, color: 'var(--color-error)', lineHeight: 1.4 }}>
              Power BI DAX and Snowflake SQL values do not match. You can tune the SQL formula below (e.g. adjust rounding, COALESCE, or column casting) and click <strong>Update SQL &amp; Re-Check</strong> to re-verify parity.
            </div>
          )}

          <div>
            <textarea
              rows={3}
              value={editableSql}
              onChange={(e) => setEditableSql(e.target.value)}
              placeholder="e.g. SUM(COALESCE(SALES.AMOUNT, 0))"
              style={{
                ...INPUT_STYLE,
                width: '100%',
                boxSizing: 'border-box',
                fontFamily: MONO,
                fontSize: 12,
                padding: '8px 10px',
              }}
            />
          </div>

          <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8 }}>
            <button
              type="button"
              disabled={runningRecon || !editableSql.trim()}
              onClick={() => {
                const cleanSql = editableSql.trim().replace(/["'`]/g, '').toLowerCase();
                const cleanTarget = String(reconMetric || '').trim().replace(/["'`]/g, '').toLowerCase();
                const leafTarget = cleanTarget.split('.').pop();
                const hasOperators = /[().+\-*/=<>[\]]|\b(case|when|then|else|end|sum|count|avg|min|max|div0|coalesce|iff)\b/i.test(editableSql);
                if (!hasOperators && (cleanSql === cleanTarget || cleanSql === leafTarget || cleanSql.endsWith(`.${leafTarget}`))) {
                  alert(`Self-referencing expression not allowed: '${editableSql.trim()}' only references the metric itself. Provide a real SQL expression (e.g. COUNT(BU.BU)).`);
                  return;
                }
                onUpdateMetricSql?.(editableSql, true);
              }}
              style={{ ...BTN_PRIMARY, opacity: runningRecon || !editableSql.trim() ? 0.6 : 1 }}
            >
              <CheckCheck size={13} /> {runningRecon ? 'Updating & Verifying…' : 'Update SQL & Re-Check Parity'}
            </button>
            <button
              type="button"
              disabled={runningRecon || !editableSql.trim()}
              onClick={() => {
                const cleanSql = editableSql.trim().replace(/["'`]/g, '').toLowerCase();
                const cleanTarget = String(reconMetric || '').trim().replace(/["'`]/g, '').toLowerCase();
                const leafTarget = cleanTarget.split('.').pop();
                const hasOperators = /[().+\-*/=<>[\]]|\b(case|when|then|else|end|sum|count|avg|min|max|div0|coalesce|iff)\b/i.test(editableSql);
                if (!hasOperators && (cleanSql === cleanTarget || cleanSql === leafTarget || cleanSql.endsWith(`.${leafTarget}`))) {
                  alert(`Self-referencing expression not allowed: '${editableSql.trim()}' only references the metric itself. Provide a real SQL expression (e.g. COUNT(BU.BU)).`);
                  return;
                }
                onUpdateMetricSql?.(editableSql, false);
              }}
              style={BTN_SM}
            >
              Save SQL to Model Only
            </button>
            <button
              type="button"
              disabled={runningRecon}
              onClick={() => setEditableSql(reconExpr || '')}
              style={{ ...BTN_SM, display: 'inline-flex', alignItems: 'center', gap: 4 }}
            >
              <RotateCcw size={12} /> Reset to Generated
            </button>
            <button
              type="button"
              onClick={() => setIsEditingSql(false)}
              style={BTN_SM}
            >
              Cancel
            </button>
          </div>
        </div>
      )}

      {/* ── 4. PRIMARY CONTROLS & PARITY RUN BUTTONS ───────────────────── */}
      <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between', gap: 10 }}>
        <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8 }}>
          <button
            type="button"
            disabled={runningRecon || !reconMetric.trim() || !reconTable.trim()}
            onClick={() => onRunAutoDaxCertify()}
            style={{
              ...BTN_PRIMARY,
              padding: '8px 16px',
              fontSize: 13,
              fontWeight: 700,
              opacity: runningRecon || !reconMetric.trim() || !reconTable.trim() ? 0.6 : 1,
            }}
          >
            <CheckCheck size={15} /> {runningRecon ? 'Checking Parity…' : 'Run Live Parity Check'}
          </button>

          <button
            type="button"
            style={BTN_SM}
            disabled={runningRecon || !reconMetric.trim() || !reconTable.trim()}
            onClick={onRunLiveSql}
          >
            Run Live Snowflake SQL
          </button>

          <label
            style={{ ...BTN_SM, cursor: 'pointer', display: 'inline-flex', alignItems: 'center', gap: 4, background: 'var(--bg-surface-raised)', borderColor: 'var(--accent-blue)' }}
            title="Upload CSV exported from Power BI Web (app.powerbi.com)"
          >
            <Upload size={12} color="var(--accent-blue)" /> <strong>Upload Power BI Web CSV</strong>
            <input type="file" accept=".json,.csv,.tsv" style={{ display: 'none' }} onChange={(e) => handleDaxFile(e.target.files?.[0])} />
          </label>

          <button
            type="button"
            style={{ ...BTN_SM, fontSize: 11 }}
            onClick={() => setShowPbiWebHelp((v) => !v)}
          >
            How to export from Power BI Web?
          </button>

          <button
            type="button"
            style={BTN_SM}
            onClick={() => setShowAdvanced((v) => !v)}
          >
            <SlidersHorizontal size={12} /> {showAdvanced ? 'Hide Settings' : 'Settings & Tolerances'}
          </button>

          {reconQueries && (
            <button type="button" style={BTN_SM} onClick={() => setShowQueries((v) => !v)}>
              {showQueries ? 'Hide Queries' : 'Show Queries'}
            </button>
          )}

          {onResetRecon && (reconResult || reconQueries || reconSliceRows.length > 0 || reconError || reconDaxText || reconSqlText) && (
            <button type="button" style={BTN_SM} disabled={runningRecon} onClick={onResetRecon}>
              Reset
            </button>
          )}
        </div>

        <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6 }}>
          {reconSliceRows.length > 0 && (
            <button type="button" style={BTN_SM} onClick={exportDaxCsv}>
              <Download size={12} /> Export CSV
            </button>
          )}
          <a
            href={`/api/reconciliation/evidence-pack?format=pdf${govProjectId ? `&project_id=${encodeURIComponent(govProjectId)}` : ''}`}
            target="_blank"
            rel="noreferrer"
            style={{ ...BTN_SM, textDecoration: 'none' }}
          >
            <Download size={12} /> Evidence PDF
          </a>
          <a
            href={`/api/reconciliation/evidence-pack?format=xlsx${govProjectId ? `&project_id=${encodeURIComponent(govProjectId)}` : ''}`}
            target="_blank"
            rel="noreferrer"
            style={{ ...BTN_SM, textDecoration: 'none' }}
          >
            <Download size={12} /> Evidence Excel
          </a>
        </div>
      </div>

      {/* ── POWER BI WEB EXPORT INSTRUCTIONS CALLOUT ──────────────────── */}
      {showPbiWebHelp && (
        <div style={{
          padding: 14,
          borderRadius: 8,
          background: 'rgba(59, 130, 246, 0.05)',
          border: '1px solid rgba(59, 130, 246, 0.25)',
          fontSize: 12,
          lineHeight: 1.5,
          color: 'var(--text-secondary)',
        }}>
          <strong style={{ color: 'var(--text-primary)', display: 'block', marginBottom: 4 }}>
            How to export and verify data from Power BI Web (app.powerbi.com):
          </strong>
          <ol style={{ margin: 0, paddingLeft: 18 }}>
            <li>Open your report on <strong>Power BI Service (app.powerbi.com)</strong>.</li>
            <li>On the visual displaying this measure, click <strong>`...` (More options) &rarr; Export data</strong>.</li>
            <li>Select <strong>Summarized data &rarr; .csv</strong> (or copy the visual data directly to clipboard).</li>
            <li>Click <strong>Upload Power BI Web CSV</strong> above (or paste the data below). SemaBridge will automatically execute the Snowflake SQL live on your warehouse and compare the slices!</li>
          </ol>
        </div>
      )}

      {/* ── 5. ADVANCED CONFIGURATION (COLLAPSIBLE) ────────────────────── */}
      {showAdvanced && (
        <div style={{
          padding: 14,
          borderRadius: 8,
          background: 'var(--bg-app)',
          border: '1px solid var(--border-main)',
          display: 'flex',
          flexDirection: 'column',
          gap: 10,
        }}>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 10 }}>
            <div>
              <label style={{ display: 'block', fontSize: 11, color: 'var(--text-secondary)', marginBottom: 4 }}>Deployed View / Table</label>
              <input
                type="text"
                list="parity-view-list"
                value={reconTable}
                onChange={(e) => setReconTable(e.target.value)}
                placeholder="Deployed view or table"
                style={INPUT_STYLE}
              />
              <datalist id="parity-view-list">
                {semanticViewOptions.map((v) => (
                  <option key={v} value={v} />
                ))}
              </datalist>
            </div>

            <div>
              <label style={{ display: 'block', fontSize: 11, color: 'var(--text-secondary)', marginBottom: 4 }}>Target Kind</label>
              <select value={reconTargetKind || 'semantic_view'} onChange={(e) => setReconTargetKind?.(e.target.value)} style={SELECT_STYLE}>
                <option value="semantic_view">Target: SEMANTIC_VIEW</option>
                <option value="table">Target: Table / View</option>
              </select>
            </div>

            <div>
              <label style={{ display: 'block', fontSize: 11, color: 'var(--text-secondary)', marginBottom: 4 }}>Dimensions (Slices)</label>
              <input
                type="text"
                list="parity-dim-list"
                value={reconDims}
                onChange={(e) => setReconDims(e.target.value)}
                placeholder="Dimensions (e.g. Sales.Region)"
                style={INPUT_STYLE}
              />
              <datalist id="parity-dim-list">
                {dimensionOptions.map((d) => (
                  <option key={d} value={d} />
                ))}
              </datalist>
            </div>
          </div>

          <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 12, fontSize: 12 }}>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
              Abs tolerance:
              <input
                type="number"
                min="0"
                step="0.01"
                value={reconAbsTol}
                onChange={(e) => setReconAbsTol(e.target.value)}
                style={{ ...INPUT_STYLE, width: 72 }}
              />
            </label>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
              Rel tolerance:
              <input
                type="number"
                min="0"
                step="0.0001"
                value={reconRelTol}
                onChange={(e) => setReconRelTol(e.target.value)}
                style={{ ...INPUT_STYLE, width: 80 }}
              />
            </label>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
              Max mismatch %:
              <input
                type="number"
                min="0"
                max="100"
                step="0.1"
                value={reconMaxMismatchPct}
                onChange={(e) => setReconMaxMismatchPct(e.target.value)}
                style={{ ...INPUT_STYLE, width: 68 }}
              />
            </label>
            {!isSimulated && (
              <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4, color: 'var(--text-secondary)' }}>
                <input
                  type="checkbox"
                  checked={Boolean(reconRegisterVerified)}
                  onChange={(e) => setReconRegisterVerified?.(e.target.checked)}
                />
                Register verified query when certified
              </label>
            )}
          </div>

          <div>
            <label style={{ display: 'block', fontSize: 11, color: 'var(--text-secondary)', marginBottom: 4 }}>
              Paste Power BI Web CSV / Table rows directly:
            </label>
            <textarea
              rows={3}
              value={reconDaxText}
              onChange={(e) => handlePastedText(e.target.value)}
              placeholder="Paste comma-separated or tab-separated data copied from Power BI Web..."
              style={{ ...INPUT_STYLE, width: '100%', boxSizing: 'border-box', fontFamily: MONO, fontSize: 11.5 }}
            />
          </div>
        </div>
      )}

      {/* ── 6. ERROR DISPLAY ────────────────────────────────────────────── */}
      {reconError && (
        <div style={{
          padding: '10px 14px',
          borderRadius: 8,
          background: 'rgba(239, 68, 68, 0.1)',
          border: '1px solid rgba(239, 68, 68, 0.3)',
          color: 'var(--color-error)',
          fontSize: 12.5,
          display: 'flex',
          alignItems: 'center',
          gap: 8,
        }}>
          <AlertTriangle size={15} style={{ flexShrink: 0 }} />
          <span>{reconError}</span>
        </div>
      )}

      {/* ── 7. PARITY & DRIFT KPI SUMMARY BANNER ────────────────────────── */}
      {reconResult && isPbiNeeded && (
        <div style={{
          ...PANEL,
          padding: 16,
          background: 'rgba(245, 158, 11, 0.06)',
          border: '1px solid rgba(245, 158, 11, 0.4)',
          gap: 12,
        }}>
          <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between', gap: 10 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
              <AlertTriangle size={22} style={{ color: 'var(--color-warning, #f59e0b)' }} />
              <div>
                <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                  <Pill tone="warning">Power BI values needed</Pill>
                  <strong style={{ fontSize: 13.5 }}>Power BI Values Required</strong>
                </div>
                <div style={{ fontSize: 12, color: 'var(--text-secondary)', marginTop: 2 }}>
                  {reconResult.message || 'SemaBridge executed the warehouse query, but Power BI DAX values are needed to verify mathematical parity.'}
                </div>
              </div>
            </div>
            <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
              <label
                style={{ ...BTN_PRIMARY, cursor: 'pointer', display: 'inline-flex', alignItems: 'center', gap: 4, padding: '6px 12px', fontSize: 12 }}
                title="Upload CSV exported from Power BI Web"
              >
                <Upload size={13} /> <strong>Upload CSV</strong>
                <input type="file" accept=".json,.csv,.tsv" style={{ display: 'none' }} onChange={(e) => handleDaxFile(e.target.files?.[0])} />
              </label>
              <button
                type="button"
                style={{ ...BTN_SM, padding: '6px 12px', fontSize: 12 }}
                onClick={() => setShowPbiWebHelp(true)}
              >
                Connect Power BI
              </button>
            </div>
          </div>
        </div>
      )}

      {reconResult && !isPbiNeeded && (
        <div style={{
          ...PANEL,
          padding: 16,
          background: isSimulated
            ? 'rgba(59, 130, 246, 0.05)'
            : (isAllMatched ? 'rgba(34, 197, 94, 0.05)' : 'rgba(239, 68, 68, 0.05)'),
          border: `1px solid ${isSimulated
            ? 'rgba(59, 130, 246, 0.35)'
            : (isAllMatched ? 'rgba(34, 197, 94, 0.35)' : 'rgba(239, 68, 68, 0.35)')}`,
          gap: 12,
        }}>
          <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between', gap: 10 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
              {isSimulated ? (
                <Info size={22} style={{ color: 'var(--accent-blue)' }} />
              ) : isAllMatched ? (
                <CheckCircle2 size={22} style={{ color: 'var(--color-success)' }} />
              ) : (
                <AlertTriangle size={22} style={{ color: 'var(--color-error)' }} />
              )}
              <div>
                <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                  <Pill tone={isSimulated ? 'info' : (isAllMatched ? 'ok' : 'bad')}>
                    {isSimulated ? 'SIMULATED' : (isAllMatched ? 'Match' : 'Drift detected')}
                  </Pill>
                  <strong style={{ fontSize: 13.5 }}>
                    {isSimulated ? 'SIMULATED' : (reconResult.certification_badge || (isAllMatched ? 'Certified Match' : 'Drift detected'))}
                  </strong>
                </div>
                <div style={{ fontSize: 12, color: 'var(--text-secondary)', marginTop: 2 }}>
                  {isSimulated
                    ? 'Simulated comparative check (SEMABRIDGE_MOCK_PARITY active). Certification is disabled.'
                    : (isAllMatched
                      ? 'Values in Snowflake match Power BI within specified tolerances.'
                      : 'Mathematical discrepancy identified between Power BI and Snowflake.')}
                </div>
              </div>
            </div>

            <div style={{ display: 'flex', gap: 16 }}>
              <div style={{ textAlign: 'right' }}>
                <div style={{ fontSize: 11, color: 'var(--text-secondary)' }}>Matched Rows</div>
                <div style={{
                  fontSize: 16,
                  fontWeight: 700,
                  fontFamily: MONO,
                  color: isAllMatched ? 'var(--color-success)' : 'var(--color-error)',
                }}>
                  {reconResult.matched_rows} / {totalRows}
                </div>
              </div>
              <div style={{ textAlign: 'right' }}>
                <div style={{ fontSize: 11, color: 'var(--text-secondary)' }}>Max Drift %</div>
                <div style={{ fontSize: 16, fontWeight: 700, fontFamily: MONO, color: Number(reconResult.max_percentage_delta || 0) === 0 ? 'var(--color-success)' : 'var(--color-error)' }}>
                  {Number(reconResult.max_percentage_delta || 0).toFixed(2)}%
                </div>
              </div>
              <div style={{ textAlign: 'right' }}>
                <div style={{ fontSize: 11, color: 'var(--text-secondary)' }}>Max Abs Delta</div>
                <div style={{ fontSize: 16, fontWeight: 700, fontFamily: MONO }}>
                  {Number(reconResult.max_absolute_delta || 0).toLocaleString()}
                </div>
              </div>
            </div>
          </div>

          {reconResult.column_mapping && Object.keys(reconResult.column_mapping).length > 0 && (() => {
            const mappingEntries = [];
            if (reconResult.column_mapping.metric) {
              const m = reconResult.column_mapping.metric;
              const fromCol = typeof m === 'object' ? (m.dax_column || m.requested) : m;
              const toCol = typeof m === 'object' ? (m.sql_column || m.requested) : m;
              if (fromCol || toCol) {
                mappingEntries.push(`metric (${fromCol} ↔ ${toCol})`);
              }
            }
            if (Array.isArray(reconResult.column_mapping.dimensions)) {
              reconResult.column_mapping.dimensions.forEach((d) => {
                const fromCol = typeof d === 'object' ? (d.dax_column || d.requested) : d;
                const toCol = typeof d === 'object' ? (d.sql_column || d.requested) : d;
                if (fromCol || toCol) {
                  mappingEntries.push(`${fromCol} ↔ ${toCol}`);
                }
              });
            } else if (reconResult.column_mapping.dimensions && typeof reconResult.column_mapping.dimensions === 'object') {
              Object.entries(reconResult.column_mapping.dimensions).forEach(([k, v]) => {
                const vStr = typeof v === 'object' ? (v.sql_column || v.requested || k) : v;
                mappingEntries.push(`${k} ↔ ${vStr}`);
              });
            } else {
              Object.entries(reconResult.column_mapping).forEach(([k, v]) => {
                if (k !== 'metric' && k !== 'dimensions') {
                  const vStr = typeof v === 'object' ? (v.sql_column || v.requested || JSON.stringify(v)) : String(v);
                  mappingEntries.push(`${k} ↔ ${vStr}`);
                }
              });
            }
            return mappingEntries.length > 0 ? (
              <div style={{ fontSize: 11.5, color: 'var(--text-secondary)', fontFamily: MONO }}>
                Dimension mapping: {mappingEntries.join(', ')}
              </div>
            ) : null;
          })()}
          {Array.isArray(reconResult.errors) && reconResult.errors.length > 0 && (
            <div style={{ fontSize: 12, color: 'var(--color-error)' }}>{reconResult.errors.join('; ')}</div>
          )}
        </div>
      )}

      {/* ── 8. SLICE-BY-SLICE COMPARISON & DRIFT TABLE ─────────────────── */}
      {reconSliceRows.length > 0 && (
        <div style={{ borderRadius: 10, border: '1px solid var(--border-main)', overflow: 'hidden' }}>
          <div style={{
            padding: '10px 14px',
            background: 'var(--bg-surface-raised)',
            borderBottom: '1px solid var(--border-main)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
          }}>
            <strong style={{ fontSize: 12.5 }}>Slice-by-Slice Parity &amp; Drift Comparison (Power BI vs Snowflake)</strong>
            <span style={{ fontSize: 11.5, color: 'var(--text-secondary)' }}>
              {reconSliceRows.length} slice{reconSliceRows.length === 1 ? '' : 's'} evaluated
            </span>
          </div>
          <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12, background: 'var(--bg-surface)' }}>
            <thead>
              <tr style={{ background: 'var(--bg-app)', textAlign: 'left', color: 'var(--text-secondary)' }}>
                <th style={{ padding: '8px 12px', fontWeight: 600 }}>Slice Dimension</th>
                <th style={{ padding: '8px 12px', textAlign: 'right', fontWeight: 600 }}>Power BI Value</th>
                <th style={{ padding: '8px 12px', textAlign: 'right', fontWeight: 600 }}>Snowflake SQL</th>
                <th style={{ padding: '8px 12px', textAlign: 'right', fontWeight: 600 }}>Difference (Δ)</th>
                <th style={{ padding: '8px 12px', textAlign: 'right', fontWeight: 600 }}>Drift % (Δ%)</th>
                <th style={{ padding: '8px 12px', textAlign: 'center', fontWeight: 600 }}>Status</th>
              </tr>
            </thead>
            <tbody>
              {reconSliceRows.map((r, i) => (
                <tr key={i} style={{ borderTop: '1px solid var(--border-main)' }}>
                  <td style={{ padding: '8px 12px', fontWeight: 600 }}>{r.slice}</td>
                  <td style={{ padding: '8px 12px', textAlign: 'right', fontFamily: MONO }}>
                    {typeof r.daxValue === 'number' ? r.daxValue.toLocaleString(undefined, { maximumFractionDigits: 4 }) : String(r.daxValue)}
                  </td>
                  <td style={{ padding: '8px 12px', textAlign: 'right', fontFamily: MONO }}>
                    {typeof r.sqlValue === 'number' ? r.sqlValue.toLocaleString(undefined, { maximumFractionDigits: 4 }) : String(r.sqlValue)}
                  </td>
                  <td style={{ padding: '8px 12px', textAlign: 'right', fontFamily: MONO }}>
                    {r.absDiff !== undefined ? Number(r.absDiff).toLocaleString(undefined, { maximumFractionDigits: 4 }) : (Number(r.sqlValue) - Number(r.daxValue)).toFixed(2)}
                  </td>
                  <td style={{ padding: '8px 12px', textAlign: 'right', fontFamily: MONO, fontWeight: 700, color: r.matched ? 'var(--color-success)' : 'var(--color-error)' }}>
                    {r.deltaPct}%
                  </td>
                  <td style={{ padding: '8px 12px', textAlign: 'center' }}>
                    <Pill tone={r.matched ? 'ok' : 'bad'}>
                      {r.matched ? 'MATCH' : 'DRIFT'}
                    </Pill>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* ── 9. LIVE SNOWFLAKE RESULTS & QUICK PBI BENCHMARK (OPTION 2) ─ */}
      {parsedSqlRows.length > 0 && (
        <div style={{ borderRadius: 10, border: '1px solid var(--border-main)', overflow: 'hidden', background: 'var(--bg-surface)' }}>
          <div style={{
            padding: '12px 16px',
            background: 'var(--bg-surface-raised)',
            borderBottom: '1px solid var(--border-main)',
            display: 'flex',
            flexWrap: 'wrap',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: 10,
          }}>
            <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8 }}>
              <strong style={{ fontSize: 13 }}>Live Snowflake Warehouse Execution Results</strong>
              <Pill tone="ok">{parsedSqlRows.length} rows returned</Pill>
              {sfTotalSum !== null && (
                <span style={{ fontSize: 12, color: 'var(--text-secondary)' }}>
                  Sum of {numericCol}: <strong style={{ color: 'var(--color-success)', fontFamily: MONO }}>{sfTotalSum.toLocaleString(undefined, { maximumFractionDigits: 2 })}</strong>
                </span>
              )}
            </div>

            {/* Quick Benchmark Comparison with Power BI screen */}
            <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
              <label style={{ fontSize: 11.5, color: 'var(--text-secondary)' }}>
                Compare with Power BI visual total:
              </label>
              <input
                type="text"
                value={expectedPbiTotal}
                onChange={(e) => setExpectedPbiTotal(e.target.value)}
                placeholder="e.g. 150000 or 150,000"
                style={{ ...INPUT_STYLE, width: 150, fontSize: 11.5, padding: '4px 8px', fontFamily: MONO }}
              />
            </div>
          </div>

          {/* If user typed an expected benchmark total, show live comparison banner */}
          {benchmarkComparison && (
            <div style={{
              padding: '10px 16px',
              background: benchmarkComparison.isMatched ? 'rgba(34, 197, 94, 0.08)' : 'rgba(239, 68, 68, 0.08)',
              borderBottom: '1px solid var(--border-main)',
              display: 'flex',
              flexWrap: 'wrap',
              alignItems: 'center',
              justifyContent: 'space-between',
              gap: 12,
            }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                {benchmarkComparison.isMatched ? (
                  <CheckCircle2 size={18} style={{ color: 'var(--color-success)' }} />
                ) : (
                  <AlertTriangle size={18} style={{ color: 'var(--color-error)' }} />
                )}
                <span style={{ fontSize: 12.5, fontWeight: 700 }}>
                  {benchmarkComparison.isMatched ? 'Values Match Benchmark!' : 'Discrepancy with Power BI Benchmark'}
                </span>
                <Pill tone={benchmarkComparison.isMatched ? 'ok' : 'bad'}>
                  {benchmarkComparison.isMatched ? 'MATCH' : 'DRIFT'}
                </Pill>
              </div>

              <div style={{ display: 'flex', alignItems: 'center', gap: 16, fontSize: 12 }}>
                <div>
                  <span style={{ color: 'var(--text-secondary)' }}>Power BI: </span>
                  <strong style={{ fontFamily: MONO }}>{benchmarkComparison.pbiTotal.toLocaleString()}</strong>
                </div>
                <div>
                  <span style={{ color: 'var(--text-secondary)' }}>Snowflake: </span>
                  <strong style={{ fontFamily: MONO }}>{benchmarkComparison.sfTotal.toLocaleString(undefined, { maximumFractionDigits: 2 })}</strong>
                </div>
                <div>
                  <span style={{ color: 'var(--text-secondary)' }}>Difference (Δ): </span>
                  <strong style={{ fontFamily: MONO }}>{benchmarkComparison.delta.toLocaleString(undefined, { maximumFractionDigits: 2 })}</strong>
                </div>
                <div>
                  <span style={{ color: 'var(--text-secondary)' }}>Drift: </span>
                  <strong style={{ fontFamily: MONO, color: benchmarkComparison.isMatched ? 'var(--color-success)' : 'var(--color-error)' }}>
                    {benchmarkComparison.driftPct}%
                  </strong>
                </div>
              </div>
            </div>
          )}

          <div style={{ maxHeight: 320, overflowY: 'auto' }}>
            <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12 }}>
              <thead>
                <tr style={{ background: 'var(--bg-app)', textAlign: 'left', color: 'var(--text-secondary)', position: 'sticky', top: 0, zIndex: 1 }}>
                  {sqlColumns.map((c) => (
                    <th key={c} style={{ padding: '8px 12px', fontWeight: 600, borderBottom: '1px solid var(--border-main)' }}>{c}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {parsedSqlRows.slice(0, 100).map((row, i) => (
                  <tr key={i} style={{ borderTop: '1px solid var(--border-main)' }}>
                    {sqlColumns.map((col) => {
                      const val = row[col];
                      const isNum = typeof val === 'number';
                      return (
                        <td
                          key={col}
                          style={{
                            padding: '7px 12px',
                            fontFamily: isNum ? MONO : 'inherit',
                            textAlign: isNum ? 'right' : 'left',
                          }}
                        >
                          {isNum ? val.toLocaleString(undefined, { maximumFractionDigits: 4 }) : String(val ?? '')}
                        </td>
                      );
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {parsedSqlRows.length > 100 && (
            <div style={{ padding: '6px 12px', fontSize: 11, color: 'var(--text-tertiary)', background: 'var(--bg-app)' }}>
              Showing first 100 of {parsedSqlRows.length} rows
            </div>
          )}
        </div>
      )}
        </>
      )}
    </div>
  );
}

export function AccessPanel({ gov }) {
  const {
    rlsRoleName,
    setRlsRoleName,
    rlsTableName,
    setRlsTableName,
    rlsDaxExpr,
    setRlsDaxExpr,
    rlsTargetDb,
    setRlsTargetDb,
    rlsTargetSchema,
    setRlsTargetSchema,
    runningRls,
    onTranslateRls,
    rlsDdl,
    rlsStatus,
    rlsReason,
  } = gov;
  const ready = rlsRoleName.trim() && rlsTableName.trim() && rlsDaxExpr.trim() && rlsTargetDb.trim() && rlsTargetSchema.trim();
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div style={{ fontSize: 12, color: 'var(--text-secondary)' }}>
        Translate exact Power BI column comparison rules (combined with AND / OR) into Snowflake ROW ACCESS POLICY DDL. Dynamic functions like USERPRINCIPALNAME() or RELATED() return "not translated".
      </div>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 10 }}>
        <input type="text" value={rlsTargetDb} onChange={(e) => setRlsTargetDb(e.target.value)} placeholder="Target database (required)" style={INPUT_STYLE} />
        <input type="text" value={rlsTargetSchema} onChange={(e) => setRlsTargetSchema(e.target.value)} placeholder="Target schema (required)" style={INPUT_STYLE} />
        <input type="text" value={rlsRoleName} onChange={(e) => setRlsRoleName(e.target.value)} placeholder="Role name" style={INPUT_STYLE} />
        <input type="text" value={rlsTableName} onChange={(e) => setRlsTableName(e.target.value)} placeholder="Table name" style={INPUT_STYLE} />
        <input
          type="text"
          value={rlsDaxExpr}
          onChange={(e) => setRlsDaxExpr(e.target.value)}
          placeholder='DAX filter, e.g. [Region] = "EMEA"'
          style={{ ...INPUT_STYLE, fontFamily: MONO }}
        />
        <button type="button" disabled={runningRls || !ready} onClick={onTranslateRls} style={{ ...BTN_PRIMARY, opacity: runningRls || !ready ? 0.6 : 1 }}>
          <Lock size={13} /> {runningRls ? 'Compiling…' : 'Compile to Snowflake'}
        </button>
      </div>
      {rlsStatus === 'not translated' && (
        <div style={{ padding: '8px 12px', borderRadius: 8, background: 'var(--color-warning-bg)', color: 'var(--color-warning)', fontSize: 12 }}>
          <strong>Not translated:</strong> {rlsReason || 'Unsupported or ambiguous DAX filter.'}
        </div>
      )}
      {rlsDdl && (
        <div style={{ position: 'relative' }}>
          <button
            type="button"
            onClick={() => navigator.clipboard?.writeText(rlsDdl)}
            style={{ ...BTN_SM, position: 'absolute', top: 8, right: 8 }}
          >
            <Copy size={11} /> Copy
          </button>
          <pre style={{ ...PANEL, margin: 0, display: 'block', color: 'var(--color-success)', fontFamily: MONO, fontSize: 12, overflowX: 'auto' }}>
            {rlsDdl}
          </pre>
        </div>
      )}
    </div>
  );
}

export function QualityIssues({ issues, onOpenMetric, gov }) {
  const [expandedGroups, setExpandedGroups] = React.useState({});
  const toggleGroup = (k) => setExpandedGroups((prev) => ({ ...prev, [k]: !prev[k] }));

  // Group warnings (and >5 errors) by (rule_id, domain) while keeping rule_id unclipped.
  const groups = React.useMemo(() => {
    const map = {};
    for (const iss of issues) {
      const rule = iss.rule_id || 'RULE';
      const dom = iss.domain || 'Global';
      const key = `${iss.severity}::${rule}::${dom}`;
      if (!map[key]) map[key] = { key, severity: iss.severity, rule, domain: dom, items: [] };
      map[key].items.push(iss);
    }
    return Object.values(map);
  }, [issues]);

  const stewardSelector = gov?.setLintStewardSeverity && (
    <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8, fontSize: 12 }}>
      <span style={{ color: 'var(--text-secondary)' }}>Data Steward Rule:</span>
      <select
        value={gov.lintStewardSeverity}
        onChange={(e) => {
          gov.setLintStewardSeverity(e.target.value);
          gov.onRunLintWithSteward?.(e.target.value);
        }}
        style={{ ...SELECT_STYLE, fontSize: 12 }}
        aria-label="Data Steward Rule severity"
      >
        <option value="WARNING">WARNING (Recommended)</option>
        <option value="ERROR">ERROR</option>
        <option value="OFF">OFF</option>
      </select>
    </div>
  );

  if (!issues.length) {
    return (
      <div>
        {stewardSelector}
        <div style={{ fontSize: 12, color: 'var(--text-secondary)' }}>No issues found.</div>
      </div>
    );
  }

  return (
    <div>
      {stewardSelector}
      <div style={{ ...PANEL, gap: 0, padding: 0 }}>
        {groups.map((grp, gIdx) => {
          const shouldGroup = grp.items.length > 1 && (grp.severity !== 'ERROR' || grp.items.length > 5);
          if (!shouldGroup) {
            return grp.items.map((iss, idx) => {
              const name = iss.object_name || iss.target_name;
              return (
                <div
                  key={`${grp.key}-${idx}`}
                  style={{
                    padding: '10px 14px',
                    borderTop: gIdx || idx ? '1px solid var(--border-main)' : 'none',
                    display: 'flex',
                    alignItems: 'flex-start',
                    gap: 10,
                    fontSize: 12,
                  }}
                >
                  <Pill tone={iss.severity === 'ERROR' ? 'bad' : iss.severity === 'INFO' ? 'n' : 'warn'}>{iss.severity}</Pill>
                  <span style={{ fontFamily: MONO, fontSize: 11, color: 'var(--text-tertiary)', whiteSpace: 'nowrap', flexShrink: 0 }}>
                    {grp.rule}
                  </span>
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <div>
                      <b>{name}</b>
                      {iss.domain && <span style={{ color: 'var(--text-tertiary)' }}> · {iss.domain}</span>}
                    </div>
                    <div style={{ color: 'var(--text-secondary)', marginTop: 2 }}>{iss.message}</div>
                    {iss.remediation && <div style={{ color: 'var(--text-tertiary)', marginTop: 2 }}>{iss.remediation}</div>}
                  </div>
                  {onOpenMetric && iss.object_type === 'METRIC' && iss.domain && !iss.domain.includes(',') && (
                    <button type="button" style={BTN_SM} onClick={() => onOpenMetric(name, iss.domain)}>
                      Open
                    </button>
                  )}
                </div>
              );
            });
          }

          const isOpen = !!expandedGroups[grp.key];
          return (
            <div key={grp.key} style={{ borderTop: gIdx ? '1px solid var(--border-main)' : 'none' }}>
              <div
                style={{
                  padding: '10px 14px',
                  display: 'flex',
                  alignItems: 'center',
                  gap: 10,
                  fontSize: 12,
                }}
              >
                <Pill tone={grp.severity === 'ERROR' ? 'bad' : 'warn'}>{grp.severity}</Pill>
                <span style={{ fontFamily: MONO, fontSize: 11, color: 'var(--text-primary)', fontWeight: 700, whiteSpace: 'nowrap', flexShrink: 0 }}>
                  {grp.rule}
                </span>
                <span style={{ color: 'var(--text-secondary)', flex: 1 }}>
                  {grp.domain} · <b>{grp.items.length} items</b>
                </span>
                <button type="button" style={BTN_SM} onClick={() => toggleGroup(grp.key)}>
                  {isOpen ? 'Hide items' : `Inspect ${grp.items.length}`}
                </button>
              </div>
              {isOpen && (
                <div style={{ padding: '0 14px 10px 32px', display: 'flex', flexDirection: 'column', gap: 6 }}>
                  {grp.items.map((iss, idx) => {
                    const name = iss.object_name || iss.target_name;
                    return (
                      <div key={idx} style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 11.5, color: 'var(--text-secondary)' }}>
                        <b style={{ color: 'var(--text-primary)', fontFamily: MONO }}>{name}</b>
                        <span style={{ flex: 1 }}>{iss.message}</span>
                        {onOpenMetric && iss.object_type === 'METRIC' && iss.domain && !iss.domain.includes(',') && (
                          <button type="button" style={BTN_SM} onClick={() => onOpenMetric(name, iss.domain)}>
                            Open
                          </button>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}

export function CollisionDetail({ collision, onOpenMetric }) {
  if (collision?.occurrences && Array.isArray(collision.occurrences)) {
    return (
      <div style={{ ...PANEL, gap: 12 }}>
        {collision.occurrences.map((c, idx) => {
          const doms = c.conflicting_domains || Object.keys(c.expressions || {});
          return (
            <div key={idx} style={{ display: 'flex', flexDirection: 'column', gap: 6, borderBottom: idx < collision.occurrences.length - 1 ? '1px solid var(--border-main)' : 'none', paddingBottom: 8 }}>
              <div style={{ fontWeight: 600, fontSize: 12 }}>{c.item_name} ({doms.join(' · ')})</div>
              {doms.map((d) => (
                <div key={d} style={{ display: 'flex', alignItems: 'flex-start', gap: 10, fontSize: 12 }}>
                  <b style={{ minWidth: 140 }}>{d}</b>
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <code style={{ fontFamily: MONO, fontSize: 11.5 }}>{c.expressions?.[d] || 'no formula'}</code>
                    {c.descriptions?.[d] && (
                      <div style={{ color: 'var(--text-secondary)', marginTop: 2 }}>{c.descriptions[d]}</div>
                    )}
                  </div>
                  {onOpenMetric && (
                    <button type="button" style={BTN_SM} onClick={() => onOpenMetric(c.item_name, d)}>
                      Open in {d}
                    </button>
                  )}
                </div>
              ))}
            </div>
          );
        })}
      </div>
    );
  }
  const doms = collision.conflicting_domains || Object.keys(collision.expressions || {});
  return (
    <div style={{ ...PANEL, gap: 8 }}>
      {doms.map((d) => (
        <div key={d} style={{ display: 'flex', alignItems: 'flex-start', gap: 10, fontSize: 12 }}>
          <b style={{ minWidth: 140 }}>{d}</b>
          <div style={{ flex: 1, minWidth: 0 }}>
            <code style={{ fontFamily: MONO, fontSize: 11.5 }}>{collision.expressions?.[d] || 'no formula'}</code>
            {collision.descriptions?.[d] && (
              <div style={{ color: 'var(--text-secondary)', marginTop: 2 }}>{collision.descriptions[d]}</div>
            )}
          </div>
          {onOpenMetric && (
            <button type="button" style={BTN_SM} onClick={() => onOpenMetric(collision.item_name, d)}>
              Open in {d}
            </button>
          )}
        </div>
      ))}
    </div>
  );
}

export function SimpleList({ items }) {
  return (
    <div style={{ ...PANEL, gap: 4 }}>
      {items.map((x, i) => (
        <code key={i} style={{ fontFamily: MONO, fontSize: 11.5, whiteSpace: 'pre-wrap' }}>
          {typeof x === 'object' ? JSON.stringify(x) : String(x)}
        </code>
      ))}
    </div>
  );
}

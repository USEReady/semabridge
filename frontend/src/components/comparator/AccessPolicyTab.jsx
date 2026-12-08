import React, { useState, useMemo } from 'react';
import {
  ShieldCheck, Lock, Play, RefreshCw, CheckCircle2, XCircle, AlertCircle,
  Copy, Check, Code, ArrowRight, MinusCircle, UserCheck, AlertTriangle
} from 'lucide-react';
import { BTN_PRIMARY, BTN_SECONDARY, SELECT_STYLE, INPUT_STYLE, LABEL_STYLE } from './comparatorUtils';
import { authFetch, safeJson } from '../../utils/api';

export default function AccessPolicyTab({
  projectId,
  targetPlatform = 'SNOWFLAKE',
  readiness,
  projectMetrics = [],
  projectDimensions = [],
  onVerifySuccess,
}) {
  const [roleName, setRoleName] = useState('');
  const [tableName, setTableName] = useState('');
  const [customTable, setCustomTable] = useState(false);
  const [filterExpression, setFilterExpression] = useState('');
  const [testIdentity, setTestIdentity] = useState('');
  const [targetDatabase, setTargetDatabase] = useState('');
  const [targetSchema, setTargetSchema] = useState('');

  // Discover actual source TMDL roles from project metadata if available
  const discoveredRoles = useMemo(() => {
    const roles = [];
    if (Array.isArray(readiness?.source?.roles)) {
      readiness.source.roles.forEach((r) => {
        const name = typeof r === 'string' ? r : r.name;
        if (name && !roles.includes(name)) roles.push(name);
      });
    }
    return roles;
  }, [readiness]);

  React.useEffect(() => {
    if (!roleName && discoveredRoles.length > 0) {
      setRoleName(discoveredRoles[0]);
    }
  }, [discoveredRoles, roleName]);

  // Dynamically sync target database and schema from project deployment context
  React.useEffect(() => {
    const tgt = readiness?.target || {};
    if (tgt.database || tgt.catalog) {
      setTargetDatabase(tgt.database || tgt.catalog);
    }
    if (tgt.schema) {
      setTargetSchema(tgt.schema);
    }
  }, [readiness]);

  // Extract dynamic tables & concepts from project metadata
  const availableTables = useMemo(() => {
    const tableSet = new Set();
    (projectMetrics || []).forEach((m) => {
      if (m.concept) tableSet.add(m.concept.replace(/["\[\]]/g, ''));
      if (m.table) tableSet.add(m.table.replace(/["\[\]]/g, ''));
      if (Array.isArray(m.dimensions)) {
        m.dimensions.forEach((d) => {
          const t = String(d).split('.')[0]?.replace(/["\[\]]/g, '');
          if (t && t.toUpperCase() !== 'METRICS') tableSet.add(t);
        });
      }
    });
    (projectDimensions || []).forEach((d) => {
      const t = (d.table || String(d.name || d.id || '').split('.')[0] || '').replace(/["\[\]]/g, '');
      if (t && t.toUpperCase() !== 'METRICS') tableSet.add(t);
    });
    if (tableSet.size === 0) {
      tableSet.add('BU');
    }
    return Array.from(tableSet).sort();
  }, [projectMetrics, projectDimensions]);

  // Dynamically default target table from availableTables
  React.useEffect(() => {
    if (!tableName && availableTables.length > 0) {
      setTableName(availableTables[0]);
    }
  }, [availableTables, tableName]);

  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState(null);
  const [error, setError] = useState(null);
  const [copied, setCopied] = useState(false);

  // Status computation: 'NOT_CHECKED' | 'RUNNING' | 'PASSED' | 'ACTION_REQUIRED' | 'FAILED' | 'NOT_COMPARABLE'
  const currentStatus = loading
    ? 'RUNNING'
    : result?.verification_status || (result ? (result.status === 'translated' ? 'PASSED' : 'FAILED') : 'NOT_CHECKED');

  const handleVerifyPolicy = async (e) => {
    e?.preventDefault();
    if (!roleName.trim()) {
      setError('Role Name must not be blank.');
      return;
    }
    if (!tableName.trim()) {
      setError('Target Table / View must not be blank.');
      return;
    }
    if (!filterExpression.trim()) {
      setError('TMDL DAX Filter Expression must not be blank.');
      return;
    }

    const effDb = targetDatabase.trim() || readiness?.target?.database || readiness?.target?.catalog;
    const effSchema = targetSchema.trim() || readiness?.target?.schema;
    if (!effDb || !effSchema) {
      setError('Target warehouse database and schema must be provided or configured in project settings.');
      return;
    }

    const isSourceReady = Boolean(readiness?.source?.source_connected || readiness?.source?.is_deployed || readiness?.source?.live_desktop_active);
    const isMock = Boolean(readiness?.mock_mode);
    if (readiness && !isMock && !isSourceReady) {
      setError('Deployment Gate: Source model is extracted only; live access policy verification requires a connected Fabric endpoint.');
      return;
    }

    setLoading(true);
    setError(null);
    try {
      const res = await authFetch('/api/security/rls/tmdl-to-snowflake', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          project_id: projectId,
          roles: [
            {
              name: roleName.trim(),
              table_permissions: [
                {
                  table_name: tableName.trim(),
                  dax_filter_expression: filterExpression.trim(),
                },
              ],
            },
          ],
          target_database: effDb,
          target_schema: effSchema,
          target_platform: targetPlatform || 'SNOWFLAKE',
          test_identity: testIdentity.trim() || undefined,
          verify_effective_access: true,
        }),
      });

      const data = await safeJson(res);
      if (!res.ok) {
        let errMsg = data.detail || data.message || data.reason || `RLS translation failed (${res.status})`;
        if (typeof data.detail === 'string') {
          errMsg = data.detail;
        } else if (Array.isArray(data.detail)) {
          errMsg = data.detail.map((d) => `${d.loc ? d.loc.slice(1).join('.') + ': ' : ''}${d.msg}`).join('; ');
        } else if (data.message) {
          errMsg = data.message;
        } else if (data.reason) {
          errMsg = data.reason;
        }
        throw new Error(typeof errMsg === 'string' ? errMsg : JSON.stringify(errMsg));
      }
      setResult(data);
      onVerifySuccess?.(data);
    } catch (err) {
      setError(err.message || 'Error executing RLS policy verification.');
    } finally {
      setLoading(false);
    }
  };

  const handleCopySql = () => {
    const text = result?.ddl || result?.sql_ddl || previewDdl || '';
    if (text) {
      navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    }
  };

  // Client-side instant DDL preview before verification runs
  const previewDdl = useMemo(() => {
    const db = (targetDatabase || readiness?.target?.database || readiness?.target?.catalog || 'DATABASE').toUpperCase();
    const sch = (targetSchema || readiness?.target?.schema || 'SCHEMA').toUpperCase();
    const tbl = (tableName || 'TABLE_NAME').toUpperCase();
    const roleSafe = (roleName || 'ROLE_NAME').toUpperCase().replace(/[^A-Z0-9_]+/g, '_');
    const tblSafe = tbl.replace(/[^A-Z0-9_]+/g, '_');
    const policyName = `RAP_${tblSafe}_${roleSafe}`;

    const matchCol = (filterExpression.match(/\[([A-Za-z0-9_]+)\]/) || [])[1]?.toUpperCase() || 'COLUMN_NAME';
    return `-- =============================================================================
-- Snowflake Row Access Policies (Role: ${roleName || 'ROLE_NAME'})
-- Uses IS_ROLE_IN_SESSION() to respect Snowflake role hierarchies.
-- Roles not explicitly granted access by a clause receive 0 rows.
-- =============================================================================
CREATE OR REPLACE ROW ACCESS POLICY ${db}.${sch}.${policyName}
AS (${matchCol} VARCHAR) RETURNS BOOLEAN ->
    IS_ROLE_IN_SESSION('ACCOUNTADMIN') OR IS_ROLE_IN_SESSION('SECURITYADMIN')
    OR (IS_ROLE_IN_SESSION('${roleSafe}') AND (${tbl}.${matchCol} = CURRENT_USER()));

ALTER TABLE ${db}.${sch}.${tbl}
    ADD ROW ACCESS POLICY ${db}.${sch}.${policyName} ON (${matchCol});`;
  }, [targetDatabase, targetSchema, tableName, roleName, filterExpression, readiness]);

  const renderBadge = (status) => {
    switch (status) {
      case 'PASSED':
        return {
          icon: <CheckCircle2 size={12} />,
          label: 'PARITY COMPLIANT',
          bg: 'rgba(34, 197, 94, 0.15)',
          color: '#22c55e',
          border: 'rgba(34, 197, 94, 0.35)',
        };
      case 'ACTION_REQUIRED':
      case 'POLICY_NOT_DEPLOYED':
        return {
          icon: <AlertTriangle size={12} />,
          label: 'ACTION REQUIRED: DEPLOY DDL',
          bg: 'rgba(245, 158, 11, 0.15)',
          color: '#f59e0b',
          border: 'rgba(245, 158, 11, 0.35)',
        };
      case 'FAILED':
      case 'DATABASE_NOT_FOUND':
      case 'TABLE_NOT_FOUND':
      case 'MISMATCHED':
        return {
          icon: <XCircle size={12} />,
          label: status === 'DATABASE_NOT_FOUND' ? 'DATABASE NOT FOUND' : (status === 'TABLE_NOT_FOUND' ? 'TABLE NOT FOUND' : 'PARITY MISMATCH'),
          bg: 'rgba(239, 68, 68, 0.15)',
          color: '#ef4444',
          border: 'rgba(239, 68, 68, 0.35)',
        };
      case 'RUNNING':
        return {
          icon: <RefreshCw size={12} className="animate-spin" />,
          label: 'RUNNING',
          bg: 'rgba(59, 130, 246, 0.15)',
          color: 'var(--accent-blue)',
          border: 'rgba(59, 130, 246, 0.35)',
        };
      case 'NOT_COMPARABLE':
        return {
          icon: <AlertCircle size={12} />,
          label: 'NOT COMPARABLE',
          bg: 'rgba(234, 179, 8, 0.15)',
          color: '#eab308',
          border: 'rgba(234, 179, 8, 0.35)',
        };
      default:
        return {
          icon: <MinusCircle size={12} />,
          label: 'NOT CHECKED',
          bg: 'var(--bg-surface-raised)',
          color: 'var(--text-tertiary)',
          border: 'var(--border-main)',
        };
    }
  };

  const badge = renderBadge(currentStatus);
  const comparison = result?.verification?.policy_comparison || {};
  const effectiveAccess = result?.verification?.effective_access || {};

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      {/* Header Banner */}
      <div style={{
        padding: '12px 16px',
        borderRadius: 8,
        background: 'var(--bg-surface)',
        border: '1px solid var(--border-main)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'space-between',
        flexWrap: 'wrap',
        gap: 10,
      }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <Lock size={18} style={{ color: 'var(--accent-blue)' }} />
          <div>
            <div style={{ fontSize: 13, fontWeight: 700, color: 'var(--text-primary)' }}>
              Row-Level Security (RLS) &amp; Access Policy Parity
            </div>
            <div style={{ fontSize: 11, color: 'var(--text-tertiary)' }}>
              Bi-directional verification and translation of Power BI / Fabric TMDL roles into {targetPlatform === 'DATABRICKS' ? 'Databricks Row Filters' : 'Snowflake Row Access Policies'}.
            </div>
          </div>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <span style={{
            fontSize: 11,
            fontWeight: 700,
            padding: '3px 8px',
            borderRadius: 4,
            background: badge.bg,
            color: badge.color,
            border: `1px solid ${badge.border}`,
            display: 'inline-flex',
            alignItems: 'center',
            gap: 5,
          }}>
            {badge.icon}
            {badge.label}
          </span>
          <button
            type="button"
            onClick={handleVerifyPolicy}
            disabled={loading || (readiness && !Boolean(readiness?.mock_mode) && !Boolean(readiness?.source?.source_connected || readiness?.source?.is_deployed || readiness?.source?.live_desktop_active))}
            title={readiness && !Boolean(readiness?.mock_mode) && !Boolean(readiness?.source?.source_connected || readiness?.source?.is_deployed || readiness?.source?.live_desktop_active)
              ? "Deployment Gate: Source model is extracted only; live access policy verification requires a connected Fabric endpoint."
              : "Translate & Verify RLS Parity"}
            style={{
              ...BTN_PRIMARY,
              opacity: loading || (readiness && !Boolean(readiness?.mock_mode) && !Boolean(readiness?.source?.source_connected || readiness?.source?.is_deployed || readiness?.source?.live_desktop_active)) ? 0.6 : 1,
              cursor: (readiness && !Boolean(readiness?.mock_mode) && !Boolean(readiness?.source?.source_connected || readiness?.source?.is_deployed || readiness?.source?.live_desktop_active)) ? 'not-allowed' : 'pointer',
            }}
          >
            {loading ? <RefreshCw size={13} className="animate-spin" /> : <Play size={13} />}
            {loading ? 'Compiling & Verifying…' : 'Translate & Verify RLS Parity'}
          </button>
        </div>
      </div>

      {error && (
        <div style={{
          padding: '10px 14px',
          borderRadius: 6,
          background: 'rgba(239, 68, 68, 0.1)',
          border: '1px solid rgba(239, 68, 68, 0.3)',
          color: '#f87171',
          fontSize: 12,
          display: 'flex',
          alignItems: 'center',
          gap: 8,
        }}>
          <AlertCircle size={15} />
          <span>{error}</span>
        </div>
      )}

      {/* Configuration Grid */}
      <div style={{
        display: 'grid',
        gridTemplateColumns: 'minmax(300px, 360px) 1fr',
        gap: 16,
        alignItems: 'start',
      }}>
        {/* Left: Input Parameters */}
        <div style={{
          background: 'var(--bg-surface)',
          borderRadius: 8,
          border: '1px solid var(--border-main)',
          padding: 16,
          display: 'flex',
          flexDirection: 'column',
          gap: 12,
        }}>
          <div style={{ fontSize: 12, fontWeight: 700, color: 'var(--text-primary)', borderBottom: '1px solid var(--border-main)', paddingBottom: 8 }}>
            TMDL Role Definition
          </div>

          <div>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 4 }}>
              <label style={{ ...LABEL_STYLE, margin: 0 }}>Role Name</label>
              {discoveredRoles.length > 0 && (
                <span style={{ fontSize: 10, color: 'var(--text-tertiary)' }}>
                  {discoveredRoles.length} role(s) discovered from TMDL
                </span>
              )}
            </div>
            {discoveredRoles.length > 0 ? (
              <select
                value={roleName}
                onChange={(e) => {
                  setRoleName(e.target.value);
                  setResult(null);
                }}
                style={SELECT_STYLE}
              >
                {discoveredRoles.map((r) => (
                  <option key={r} value={r}>{r}</option>
                ))}
              </select>
            ) : (
              <>
                <input
                  type="text"
                  value={roleName}
                  onChange={(e) => {
                    setRoleName(e.target.value);
                    setResult(null);
                  }}
                  placeholder="e.g. Regional_Manager or Executive"
                  style={INPUT_STYLE}
                />
                <div style={{ fontSize: 10, color: 'var(--text-tertiary)', marginTop: 4 }}>
                  {readiness?.source?.roles_available === false
                    ? `Roles not available from this source type (${readiness?.source?.source_type || 'unknown'} — no extracted TMSL snapshot). Enter a role name manually.`
                    : 'No RLS roles defined in this model (0 roles found in extracted metadata). Enter a role name manually to test.'}
                </div>
              </>
            )}
          </div>

          <div>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 4 }}>
              <label style={{ ...LABEL_STYLE, margin: 0 }}>Target Table / View</label>
              <button
                type="button"
                onClick={() => setCustomTable(!customTable)}
                style={{ fontSize: 10, color: 'var(--accent-blue)', background: 'none', border: 'none', cursor: 'pointer', padding: 0 }}
              >
                {customTable ? '← Select from Project' : '+ Enter Custom'}
              </button>
            </div>
            {customTable ? (
              <input
                type="text"
                value={tableName}
                onChange={(e) => {
                  setTableName(e.target.value);
                  setResult(null);
                }}
                placeholder="e.g. BU or DIM_CUSTOMER"
                style={INPUT_STYLE}
              />
            ) : (
              <select
                value={tableName}
                onChange={(e) => {
                  setTableName(e.target.value);
                  setResult(null);
                }}
                style={SELECT_STYLE}
              >
                {availableTables.map((tbl) => (
                  <option key={tbl} value={tbl}>
                    {tbl}
                  </option>
                ))}
              </select>
            )}
          </div>

          <div>
            <label style={LABEL_STYLE}>TMDL DAX Filter Expression</label>
            <textarea
              rows={2}
              value={filterExpression}
              onChange={(e) => {
                setFilterExpression(e.target.value);
                setResult(null);
              }}
              placeholder="e.g. [Region] = USERNAME()"
              style={{
                ...INPUT_STYLE,
                fontFamily: 'monospace',
                fontSize: 11.5,
                resize: 'vertical',
              }}
            />
            {/* Template Chips */}
            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginTop: 6 }}>
              {[
                `[Region] = USERNAME()`,
                `[BU] = USERNAME()`,
                `[VP] = USERNAME()`,
                `[Email] = USERPRINCIPALNAME()`,
              ].map((tmpl) => (
                <button
                  key={tmpl}
                  type="button"
                  onClick={() => {
                    setFilterExpression(tmpl);
                    setResult(null);
                  }}
                  style={{
                    fontSize: 9.5,
                    fontFamily: 'monospace',
                    padding: '2px 6px',
                    borderRadius: 4,
                    background: 'var(--bg-surface-raised)',
                    border: '1px solid var(--border-main)',
                    color: 'var(--text-secondary)',
                    cursor: 'pointer',
                  }}
                >
                  {tmpl}
                </button>
              ))}
            </div>
          </div>

          <div>
            <label style={LABEL_STYLE}>Test Identity (Required for effective-access verification)</label>
            <input
              type="text"
              value={testIdentity}
              onChange={(e) => {
                setTestIdentity(e.target.value);
                setResult(null);
              }}
              placeholder="e.g. APAC_USER or user@domain.com"
              style={INPUT_STYLE}
            />
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
            <div>
              <label style={LABEL_STYLE}>Target Database</label>
              <input
                type="text"
                value={targetDatabase}
                onChange={(e) => {
                  setTargetDatabase(e.target.value);
                  setResult(null);
                }}
                style={INPUT_STYLE}
              />
            </div>
            <div>
              <label style={LABEL_STYLE}>Target Schema</label>
              <input
                type="text"
                value={targetSchema}
                onChange={(e) => {
                  setTargetSchema(e.target.value);
                  setResult(null);
                }}
                style={INPUT_STYLE}
              />
            </div>
          </div>

          <div style={{
            fontSize: 11,
            color: 'var(--text-tertiary)',
            background: 'var(--bg-surface-raised)',
            padding: '8px 10px',
            borderRadius: 6,
            lineHeight: 1.4,
          }}>
            ℹ️ Translates TMDL table permissions to Snowflake DDL (checks 1–2) and inspects the live warehouse for a matching deployed policy and effective access under the Test Identity (checks 3–4). Semabridge does not deploy policies automatically — use <b>Copy DDL</b> and execute the statement in Snowflake, then re-run to verify all 4 checks.
          </div>
        </div>

        {/* Right: Compiled Policy & Parity Status */}
        <div style={{
          background: 'var(--bg-surface)',
          borderRadius: 8,
          border: '1px solid var(--border-main)',
          padding: 16,
          display: 'flex',
          flexDirection: 'column',
          gap: 14,
          minHeight: 380,
        }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', borderBottom: '1px solid var(--border-main)', paddingBottom: 10 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              <span style={{ fontSize: 13, fontWeight: 700, color: 'var(--text-primary)' }}>
                Target Access Policy Verification
              </span>
              <span style={{
                padding: '2px 8px',
                borderRadius: 4,
                fontSize: 11,
                fontWeight: 700,
                background: badge.bg,
                color: badge.color,
                border: `1px solid ${badge.border}`,
                display: 'inline-flex',
                alignItems: 'center',
                gap: 4,
              }}>
                {badge.icon}
                {badge.label}
              </span>
            </div>

            <button
              type="button"
              onClick={handleCopySql}
              style={BTN_SECONDARY}
            >
              {copied ? <Check size={12} style={{ color: '#10b981' }} /> : <Copy size={12} />}
              {copied ? 'Copied' : 'Copy DDL'}
            </button>
          </div>

          {loading && (
            <div style={{
              flex: 1,
              display: 'flex',
              flexDirection: 'column',
              alignItems: 'center',
              justifyContent: 'center',
              gap: 12,
              padding: 40,
            }}>
              <RefreshCw size={26} className="animate-spin" style={{ color: 'var(--accent-blue)' }} />
              <div style={{ fontSize: 12, color: 'var(--text-secondary)' }}>
                Verifying target access policy on live warehouse...
              </div>
            </div>
          )}

          {!loading && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
              {/* Checks Checklist */}
              <div style={{
                display: 'grid',
                gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))',
                gap: 10,
              }}>
                <div style={{
                  padding: '8px 12px',
                  borderRadius: 6,
                  background: result ? 'rgba(16, 185, 129, 0.08)' : 'var(--bg-surface-raised)',
                  border: `1px solid ${result ? 'rgba(16, 185, 129, 0.25)' : 'var(--border-main)'}`,
                  display: 'flex',
                  alignItems: 'center',
                  gap: 8,
                }}>
                  {result ? <CheckCircle2 size={14} style={{ color: '#10b981' }} /> : <MinusCircle size={14} style={{ color: 'var(--text-tertiary)' }} />}
                  <div>
                    <div style={{ fontSize: 11, fontWeight: 700, color: 'var(--text-primary)' }}>Predicate Mapping</div>
                    <div style={{ fontSize: 10, color: 'var(--text-tertiary)' }}>{result ? 'DAX expression mapped to SQL' : 'NOT CHECKED'}</div>
                  </div>
                </div>

                <div style={{
                  padding: '8px 12px',
                  borderRadius: 6,
                  background: result ? 'rgba(16, 185, 129, 0.08)' : 'var(--bg-surface-raised)',
                  border: `1px solid ${result ? 'rgba(16, 185, 129, 0.25)' : 'var(--border-main)'}`,
                  display: 'flex',
                  alignItems: 'center',
                  gap: 8,
                }}>
                  {result ? <CheckCircle2 size={14} style={{ color: '#10b981' }} /> : <MinusCircle size={14} style={{ color: 'var(--text-tertiary)' }} />}
                  <div>
                    <div style={{ fontSize: 11, fontWeight: 700, color: 'var(--text-primary)' }}>Identity Context</div>
                    <div style={{ fontSize: 10, color: 'var(--text-tertiary)' }}>{result ? 'CURRENT_USER() bound' : 'NOT CHECKED'}</div>
                  </div>
                </div>

                <div style={{
                  padding: '8px 12px',
                  borderRadius: 6,
                  background: !result
                    ? 'var(--bg-surface-raised)'
                    : (comparison.equivalent
                      ? 'rgba(16, 185, 129, 0.08)'
                      : (currentStatus === 'ACTION_REQUIRED' ? 'rgba(245, 158, 11, 0.08)' : 'rgba(239, 68, 68, 0.08)')),
                  border: !result
                    ? '1px solid var(--border-main)'
                    : (comparison.equivalent
                      ? '1px solid rgba(16, 185, 129, 0.25)'
                      : (currentStatus === 'ACTION_REQUIRED' ? '1px solid rgba(245, 158, 11, 0.25)' : '1px solid rgba(239, 68, 68, 0.25)')),
                  display: 'flex',
                  alignItems: 'center',
                  gap: 8,
                }}>
                  {!result ? (
                    <MinusCircle size={14} style={{ color: 'var(--text-tertiary)' }} />
                  ) : comparison.equivalent ? (
                    <CheckCircle2 size={14} style={{ color: '#10b981' }} />
                  ) : currentStatus === 'ACTION_REQUIRED' ? (
                    <AlertTriangle size={14} style={{ color: '#f59e0b' }} />
                  ) : (
                    <AlertCircle size={14} style={{ color: '#ef4444' }} />
                  )}
                  <div>
                    <div style={{ fontSize: 11, fontWeight: 700, color: 'var(--text-primary)' }}>Policy Comparison</div>
                    <div style={{ fontSize: 10, color: 'var(--text-tertiary)' }}>
                      {!result ? 'NOT CHECKED' : (comparison.match_verdict || (comparison.equivalent ? 'EQUIVALENT' : (currentStatus === 'ACTION_REQUIRED' ? 'PENDING DEPLOYMENT' : 'NOT EQUIVALENT')))}
                    </div>
                  </div>
                </div>

                <div style={{
                  padding: '8px 12px',
                  borderRadius: 6,
                  background: !result
                    ? 'var(--bg-surface-raised)'
                    : (effectiveAccess.match
                      ? 'rgba(16, 185, 129, 0.08)'
                      : (currentStatus === 'ACTION_REQUIRED' ? 'rgba(245, 158, 11, 0.08)' : 'rgba(239, 68, 68, 0.08)')),
                  border: !result
                    ? '1px solid var(--border-main)'
                    : (effectiveAccess.match
                      ? '1px solid rgba(16, 185, 129, 0.25)'
                      : (currentStatus === 'ACTION_REQUIRED' ? '1px solid rgba(245, 158, 11, 0.25)' : '1px solid rgba(239, 68, 68, 0.25)')),
                  display: 'flex',
                  alignItems: 'center',
                  gap: 8,
                }}>
                  {!result ? (
                    <MinusCircle size={14} style={{ color: 'var(--text-tertiary)' }} />
                  ) : (
                    <UserCheck size={14} style={{ color: effectiveAccess.match ? '#10b981' : (currentStatus === 'ACTION_REQUIRED' ? '#f59e0b' : '#ef4444') }} />
                  )}
                  <div>
                    <div style={{ fontSize: 11, fontWeight: 700, color: 'var(--text-primary)' }}>Effective Access</div>
                    <div style={{ fontSize: 10, color: 'var(--text-tertiary)' }}>
                      {!result ? 'NOT CHECKED' : (effectiveAccess.status || (effectiveAccess.match ? 'MATCHED' : (currentStatus === 'ACTION_REQUIRED' ? 'NOT DEPLOYED' : 'FAILED')))}
                    </div>
                  </div>
                </div>
              </div>

              {/* Diagnostic / Reason Banner */}
              {result?.reason && (
                <div style={{
                  padding: '9px 12px',
                  borderRadius: 6,
                  background: currentStatus === 'PASSED'
                    ? 'rgba(16, 185, 129, 0.08)'
                    : (currentStatus === 'ACTION_REQUIRED' ? 'rgba(245, 158, 11, 0.08)' : 'rgba(239, 68, 68, 0.08)'),
                  border: currentStatus === 'PASSED'
                    ? '1px solid rgba(16, 185, 129, 0.25)'
                    : (currentStatus === 'ACTION_REQUIRED' ? '1px solid rgba(245, 158, 11, 0.25)' : '1px solid rgba(239, 68, 68, 0.25)'),
                  fontSize: 11.5,
                  color: currentStatus === 'PASSED' ? '#22c55e' : (currentStatus === 'ACTION_REQUIRED' ? '#f59e0b' : '#f87171'),
                  display: 'flex',
                  alignItems: 'center',
                  gap: 8,
                }}>
                  {currentStatus === 'PASSED' ? (
                    <CheckCircle2 size={14} />
                  ) : currentStatus === 'ACTION_REQUIRED' ? (
                    <AlertTriangle size={14} />
                  ) : (
                    <AlertCircle size={14} />
                  )}
                  <span>{result.reason}</span>
                </div>
              )}

              {/* Compiled DDL Code block */}
              <div>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                  <div style={{
                    fontSize: 11,
                    fontWeight: 700,
                    color: result ? 'var(--text-tertiary)' : '#f59e0b',
                    textTransform: 'uppercase',
                    display: 'flex',
                    alignItems: 'center',
                    gap: 6,
                  }}>
                    {!result && <AlertTriangle size={13} style={{ color: '#f59e0b' }} />}
                    {result ? `Verified Warehouse DDL (${targetPlatform})` : `Generated DDL Preview (unverified)`}
                  </div>
                  {!result && (
                    <span style={{ fontSize: 10, color: 'var(--text-tertiary)', fontStyle: 'italic' }}>
                      (Policy that WOULD be applied • Access unverified)
                    </span>
                  )}
                </div>
                <pre style={{
                  background: 'var(--bg-app)',
                  padding: '12px 14px',
                  borderRadius: 6,
                  border: `1px solid ${!result ? 'rgba(245, 158, 11, 0.25)' : 'var(--border-main)'}`,
                  fontFamily: 'Consolas, Monaco, monospace',
                  fontSize: 11.5,
                  lineHeight: 1.5,
                  color: '#e2e8f0',
                  overflowX: 'auto',
                  margin: 0,
                  whiteSpace: 'pre-wrap',
                }}>
                  {result?.ddl || result?.sql_ddl || previewDdl}
                </pre>
              </div>

              {/* Side-by-side predicate summary */}
              <div style={{
                display: 'grid',
                gridTemplateColumns: '1fr 1fr',
                gap: 12,
                background: 'var(--bg-surface-raised)',
                padding: '10px 12px',
                borderRadius: 6,
                border: '1px solid var(--border-main)',
              }}>
                <div>
                  <div style={{ fontSize: 10.5, fontWeight: 700, color: 'var(--text-tertiary)', textTransform: 'uppercase' }}>
                    Source TMDL Predicate
                  </div>
                  <div style={{ fontSize: 11.5, fontFamily: 'monospace', color: 'var(--text-primary)', marginTop: 4 }}>
                    {filterExpression}
                  </div>
                </div>
                <div>
                  <div style={{ fontSize: 10.5, fontWeight: 700, color: 'var(--text-tertiary)', textTransform: 'uppercase' }}>
                    Target Warehouse Predicate
                  </div>
                  <div style={{ fontSize: 11.5, fontFamily: 'monospace', color: '#10b981', marginTop: 4 }}>
                    {filterExpression.includes('USERNAME')
                      ? `${(tableName || 'BU').toUpperCase()}.${(filterExpression.match(/\[([A-Za-z0-9_]+)\]/) || [])[1]?.toUpperCase() || 'REGION'} = CURRENT_USER()`
                      : filterExpression.includes('USERPRINCIPALNAME')
                      ? `${(tableName || 'BU').toUpperCase()}.${(filterExpression.match(/\[([A-Za-z0-9_]+)\]/) || [])[1]?.toUpperCase() || 'EMAIL'} = CURRENT_USER()`
                      : `${(tableName || 'BU').toUpperCase()} -> ROW ACCESS POLICY`}
                  </div>
                </div>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

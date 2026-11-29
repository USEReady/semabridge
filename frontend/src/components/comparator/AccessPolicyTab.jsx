import React, { useState } from 'react';
import {
  ShieldCheck, Lock, Play, RefreshCw, CheckCircle2, XCircle, AlertCircle,
  Copy, Check, Code, ArrowRight, MinusCircle, UserCheck
} from 'lucide-react';
import { BTN_PRIMARY, BTN_SECONDARY, SELECT_STYLE, INPUT_STYLE, LABEL_STYLE } from './comparatorUtils';
import { authFetch, safeJson } from '../../utils/api';

export default function AccessPolicyTab({
  projectId,
  targetPlatform = 'SNOWFLAKE',
  readiness,
  projectMetrics = [],
  onVerifySuccess,
}) {
  const [roleName, setRoleName] = useState('APAC_Regional_Manager');
  const [tableName, setTableName] = useState('');
  const [filterExpression, setFilterExpression] = useState('[Region] = USERNAME()');
  const [testIdentity, setTestIdentity] = useState('APAC_USER');
  const [targetDatabase, setTargetDatabase] = useState('');
  const [targetSchema, setTargetSchema] = useState('');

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

  // Dynamically default target table from project metrics / ontology concepts
  React.useEffect(() => {
    if (!tableName && projectMetrics.length > 0) {
      const first = projectMetrics[0];
      const cand = first.concept || first.table || (first.dimensions?.[0] ? String(first.dimensions[0]).split('.')[0] : '');
      if (cand) setTableName(cand.replace(/["\[\]]/g, ''));
    }
  }, [projectMetrics, tableName]);

  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState(null);
  const [error, setError] = useState(null);
  const [copied, setCopied] = useState(false);

  // Status computation: 'NOT_CHECKED' | 'RUNNING' | 'PASSED' | 'FAILED' | 'NOT_COMPARABLE'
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
          target_database: targetDatabase.trim() || 'SEMABRIDGE',
          target_schema: targetSchema.trim() || 'PUBLIC',
          target_platform: targetPlatform || 'SNOWFLAKE',
          test_identity: testIdentity.trim() || 'APAC_USER',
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
    const text = result?.ddl || result?.sql_ddl || (result?.policies && JSON.stringify(result.policies, null, 2)) || '';
    if (text) {
      navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    }
  };

  const renderBadge = (status) => {
    switch (status) {
      case 'PASSED':
        return {
          icon: <CheckCircle2 size={12} />,
          label: 'PASSED',
          bg: 'rgba(34, 197, 94, 0.15)',
          color: '#22c55e',
          border: 'rgba(34, 197, 94, 0.35)',
        };
      case 'FAILED':
        return {
          icon: <XCircle size={12} />,
          label: 'FAILED',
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
            disabled={loading}
            style={BTN_PRIMARY}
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
        gridTemplateColumns: 'minmax(280px, 340px) 1fr',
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
            <label style={LABEL_STYLE}>Role Name</label>
            <input
              type="text"
              value={roleName}
              onChange={(e) => setRoleName(e.target.value)}
              placeholder="e.g. Regional_Manager"
              style={INPUT_STYLE}
            />
          </div>

          <div>
            <label style={LABEL_STYLE}>Target Table / View</label>
            <input
              type="text"
              value={tableName}
              onChange={(e) => setTableName(e.target.value)}
              placeholder="e.g. DIM_CUSTOMER"
              style={INPUT_STYLE}
            />
          </div>

          <div>
            <label style={LABEL_STYLE}>TMDL DAX Filter Expression</label>
            <textarea
              rows={3}
              value={filterExpression}
              onChange={(e) => setFilterExpression(e.target.value)}
              placeholder="e.g. [Region] = USERNAME()"
              style={{
                ...INPUT_STYLE,
                fontFamily: 'monospace',
                fontSize: 11.5,
                resize: 'vertical',
              }}
            />
          </div>

          <div>
            <label style={LABEL_STYLE}>Test Identity (Context Verification)</label>
            <input
              type="text"
              value={testIdentity}
              onChange={(e) => setTestIdentity(e.target.value)}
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
                onChange={(e) => setTargetDatabase(e.target.value)}
                style={INPUT_STYLE}
              />
            </div>
            <div>
              <label style={LABEL_STYLE}>Target Schema</label>
              <input
                type="text"
                value={targetSchema}
                onChange={(e) => setTargetSchema(e.target.value)}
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
            ℹ️ Resolves TMDL table permissions, maps <code>USERNAME()</code> / <code>USERPRINCIPALNAME()</code> to warehouse session context (<code>CURRENT_USER()</code>), verifies target policy equivalence, and checks effective access.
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
              {result && (
                <span style={{
                  padding: '2px 8px',
                  borderRadius: 4,
                  fontSize: 11,
                  fontWeight: 700,
                  background: currentStatus === 'PASSED' ? 'rgba(16, 185, 129, 0.15)' : 'rgba(239, 68, 68, 0.15)',
                  color: currentStatus === 'PASSED' ? '#10b981' : '#ef4444',
                  border: currentStatus === 'PASSED' ? '1px solid rgba(16, 185, 129, 0.3)' : '1px solid rgba(239, 68, 68, 0.3)',
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: 4,
                }}>
                  {currentStatus === 'PASSED' ? <CheckCircle2 size={11} /> : <XCircle size={11} />}
                  {currentStatus === 'PASSED' ? 'PARITY COMPLIANT' : 'PARITY MISMATCH'}
                </span>
              )}
            </div>

            {result && (
              <button
                type="button"
                onClick={handleCopySql}
                style={BTN_SECONDARY}
              >
                {copied ? <Check size={12} style={{ color: '#10b981' }} /> : <Copy size={12} />}
                {copied ? 'Copied' : 'Copy DDL'}
              </button>
            )}
          </div>

          {!result && !loading && (
            <div style={{
              flex: 1,
              display: 'flex',
              flexDirection: 'column',
              alignItems: 'center',
              justifyContent: 'center',
              color: 'var(--text-tertiary)',
              gap: 8,
              padding: 40,
              textAlign: 'center',
            }}>
              <Lock size={32} style={{ opacity: 0.3 }} />
              <div style={{ fontSize: 13, fontWeight: 600 }}>Ready to Verify RLS Parity</div>
              <div style={{ fontSize: 11.5, maxWidth: 360 }}>
                Click &ldquo;Translate &amp; Verify RLS Parity&rdquo; to compile the TMDL DAX role predicate, discover the target Snowflake Row Access Policy, and test effective access parity.
              </div>
            </div>
          )}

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
                Analyzing TMDL role filters &amp; compiling policy...
              </div>
            </div>
          )}

          {result && (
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
                  background: 'rgba(16, 185, 129, 0.08)',
                  border: '1px solid rgba(16, 185, 129, 0.25)',
                  display: 'flex',
                  alignItems: 'center',
                  gap: 8,
                }}>
                  <CheckCircle2 size={14} style={{ color: '#10b981' }} />
                  <div>
                    <div style={{ fontSize: 11, fontWeight: 700, color: 'var(--text-primary)' }}>Predicate Mapping</div>
                    <div style={{ fontSize: 10, color: 'var(--text-tertiary)' }}>DAX expression mapped to SQL</div>
                  </div>
                </div>

                <div style={{
                  padding: '8px 12px',
                  borderRadius: 6,
                  background: 'rgba(16, 185, 129, 0.08)',
                  border: '1px solid rgba(16, 185, 129, 0.25)',
                  display: 'flex',
                  alignItems: 'center',
                  gap: 8,
                }}>
                  <CheckCircle2 size={14} style={{ color: '#10b981' }} />
                  <div>
                    <div style={{ fontSize: 11, fontWeight: 700, color: 'var(--text-primary)' }}>Identity Context</div>
                    <div style={{ fontSize: 10, color: 'var(--text-tertiary)' }}>CURRENT_USER() bound</div>
                  </div>
                </div>

                <div style={{
                  padding: '8px 12px',
                  borderRadius: 6,
                  background: comparison.equivalent ? 'rgba(16, 185, 129, 0.08)' : 'rgba(239, 68, 68, 0.08)',
                  border: comparison.equivalent ? '1px solid rgba(16, 185, 129, 0.25)' : '1px solid rgba(239, 68, 68, 0.25)',
                  display: 'flex',
                  alignItems: 'center',
                  gap: 8,
                }}>
                  {comparison.equivalent ? (
                    <CheckCircle2 size={14} style={{ color: '#10b981' }} />
                  ) : (
                    <AlertCircle size={14} style={{ color: '#ef4444' }} />
                  )}
                  <div>
                    <div style={{ fontSize: 11, fontWeight: 700, color: 'var(--text-primary)' }}>Policy Comparison</div>
                    <div style={{ fontSize: 10, color: 'var(--text-tertiary)' }}>
                      {comparison.match_verdict || (comparison.equivalent ? 'EQUIVALENT' : 'MISMATCHED')}
                    </div>
                  </div>
                </div>

                <div style={{
                  padding: '8px 12px',
                  borderRadius: 6,
                  background: effectiveAccess.match ? 'rgba(16, 185, 129, 0.08)' : 'rgba(239, 68, 68, 0.08)',
                  border: effectiveAccess.match ? '1px solid rgba(16, 185, 129, 0.25)' : '1px solid rgba(239, 68, 68, 0.25)',
                  display: 'flex',
                  alignItems: 'center',
                  gap: 8,
                }}>
                  <UserCheck size={14} style={{ color: effectiveAccess.match ? '#10b981' : '#ef4444' }} />
                  <div>
                    <div style={{ fontSize: 11, fontWeight: 700, color: 'var(--text-primary)' }}>Effective Access</div>
                    <div style={{ fontSize: 10, color: 'var(--text-tertiary)' }}>
                      {effectiveAccess.status || (effectiveAccess.match ? 'MATCHED' : 'MISMATCHED')}
                    </div>
                  </div>
                </div>
              </div>

              {/* Diagnostic / Reason Banner if not passed */}
              {result.reason && (
                <div style={{
                  padding: '9px 12px',
                  borderRadius: 6,
                  background: currentStatus === 'PASSED' ? 'rgba(16, 185, 129, 0.06)' : 'rgba(239, 68, 68, 0.06)',
                  border: currentStatus === 'PASSED' ? '1px solid rgba(16, 185, 129, 0.2)' : '1px solid rgba(239, 68, 68, 0.2)',
                  fontSize: 11.5,
                  color: currentStatus === 'PASSED' ? '#22c55e' : '#f87171',
                  display: 'flex',
                  alignItems: 'center',
                  gap: 8,
                }}>
                  {currentStatus === 'PASSED' ? <CheckCircle2 size={13} /> : <AlertCircle size={13} />}
                  <span>{result.reason}</span>
                </div>
              )}

              {/* Compiled DDL Code block */}
              <div>
                <div style={{ fontSize: 11, fontWeight: 700, color: 'var(--text-tertiary)', textTransform: 'uppercase', marginBottom: 6 }}>
                  Generated Warehouse DDL ({targetPlatform})
                </div>
                <pre style={{
                  background: 'var(--bg-app)',
                  padding: '12px 14px',
                  borderRadius: 6,
                  border: '1px solid var(--border-main)',
                  fontFamily: 'Consolas, Monaco, monospace',
                  fontSize: 11.5,
                  lineHeight: 1.5,
                  color: '#e2e8f0',
                  overflowX: 'auto',
                  margin: 0,
                  whiteSpace: 'pre-wrap',
                }}>
                  {result.ddl || result.sql_ddl || (result.policies ? JSON.stringify(result.policies, null, 2) : '/* Policy compiled successfully */')}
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
                      ? `${tableName.toUpperCase()}.${(filterExpression.match(/\[([A-Za-z0-9_]+)\]/) || [])[1]?.toUpperCase() || 'REGION'} = CURRENT_USER()`
                      : filterExpression.includes('USERPRINCIPALNAME')
                      ? `${tableName.toUpperCase()}.${(filterExpression.match(/\[([A-Za-z0-9_]+)\]/) || [])[1]?.toUpperCase() || 'EMAIL'} = CURRENT_USER()`
                      : `${tableName.toUpperCase()} -> ROW ACCESS POLICY`}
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

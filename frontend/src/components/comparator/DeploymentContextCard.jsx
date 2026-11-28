import React from 'react';
import { Shield, Database, AlertCircle, CheckCircle2, RefreshCw, ExternalLink } from 'lucide-react';
import { extractViewName } from './comparatorUtils';

export default function DeploymentContextCard({
  readiness,
  targetView,
  targetPlatform,
  mockMode,
  setMockMode,
  onRefresh,
  loading = false,
}) {
  const source = readiness?.source || {};
  const target = readiness?.target || {};
  const canRunLive = Boolean(readiness?.can_run_live);

  return (
    <div style={{
      padding: '12px 16px',
      borderRadius: 8,
      background: 'var(--bg-surface)',
      border: '1px solid var(--border-main)',
      display: 'flex',
      flexDirection: 'column',
      gap: 10,
    }}>
      {/* Top Status Strip */}
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
          <span style={{ fontSize: 11, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--text-tertiary)' }}>
            Model &amp; Deployment Context
          </span>
          <span style={{
            fontSize: 10.5,
            fontWeight: 700,
            padding: '2px 8px',
            borderRadius: 4,
            background: canRunLive ? 'rgba(34, 197, 94, 0.15)' : 'rgba(234, 179, 8, 0.15)',
            color: canRunLive ? '#22c55e' : '#eab308',
            display: 'inline-flex',
            alignItems: 'center',
            gap: 4,
          }}>
            {canRunLive ? <CheckCircle2 size={11} /> : <AlertCircle size={11} />}
            {canRunLive ? 'LIVE ENDPOINTS READY' : 'DEPLOYMENT REQUIRED FOR LIVE'}
          </span>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <button
            type="button"
            onClick={onRefresh}
            disabled={loading}
            style={{
              background: 'transparent',
              border: 'none',
              color: 'var(--text-secondary)',
              fontSize: 11,
              fontWeight: 600,
              cursor: loading ? 'not-allowed' : 'pointer',
              display: 'inline-flex',
              alignItems: 'center',
              gap: 4,
            }}
          >
            <RefreshCw size={11} style={loading ? { animation: 'spin 1s linear infinite' } : undefined} />
            Verify Endpoints
          </button>
        </div>
      </div>

      {/* Side-by-Side Deployment Cards */}
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: 10 }}>
        {/* Source Model Side */}
        <div style={{
          padding: '10px 12px',
          borderRadius: 6,
          background: 'var(--bg-app)',
          border: `1px solid ${source.is_deployed ? 'rgba(34, 197, 94, 0.35)' : 'var(--border-main)'}`,
          display: 'flex',
          flexDirection: 'column',
          gap: 4,
        }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
            <span style={{ fontSize: 11, fontWeight: 700, color: 'var(--text-secondary)', textTransform: 'uppercase' }}>
              Source Model (DAX)
            </span>
            <span style={{
              fontSize: 9.5,
              fontWeight: 700,
              padding: '1px 6px',
              borderRadius: 3,
              background: source.is_deployed ? 'rgba(34, 197, 94, 0.15)' : 'rgba(234, 179, 8, 0.15)',
              color: source.is_deployed ? '#22c55e' : '#eab308',
            }}>
              {source.is_deployed ? 'DEPLOYED' : 'EXTRACTED ONLY'}
            </span>
          </div>
          <div style={{ fontSize: 12.5, fontWeight: 700, color: 'var(--text-primary)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
            {source.model_name || 'Fabric / Power BI Model'}
          </div>
          <div style={{ fontSize: 10.5, color: 'var(--text-tertiary)' }}>
            {source.is_deployed
              ? `Workspace: ${source.workspace_id?.slice(0, 8)}… · Dataset: ${source.dataset_id?.slice(0, 8)}…`
              : 'PBIX metadata extracted. Service workspace endpoint not connected.'}
          </div>
        </div>

        {/* Target Model Side */}
        <div style={{
          padding: '10px 12px',
          borderRadius: 6,
          background: 'var(--bg-app)',
          border: `1px solid ${target.is_deployed ? 'rgba(34, 197, 94, 0.35)' : 'rgba(239, 68, 68, 0.35)'}`,
          display: 'flex',
          flexDirection: 'column',
          gap: 4,
        }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
            <span style={{ fontSize: 11, fontWeight: 700, color: 'var(--text-secondary)', textTransform: 'uppercase' }}>
              Target Model (SQL)
            </span>
            <span style={{
              fontSize: 9.5,
              fontWeight: 700,
              padding: '1px 6px',
              borderRadius: 3,
              background: target.is_deployed ? 'rgba(34, 197, 94, 0.15)' : 'rgba(239, 68, 68, 0.15)',
              color: target.is_deployed ? '#22c55e' : '#ef4444',
            }}>
              {target.is_deployed ? 'DEPLOYED' : 'NOT DEPLOYED'}
            </span>
          </div>
          <div style={{ fontSize: 12.5, fontWeight: 700, color: 'var(--text-primary)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
            {extractViewName(targetView) || target.semantic_view || 'No Target View'}
          </div>
          <div style={{ fontSize: 10.5, color: 'var(--text-tertiary)' }}>
            {targetPlatform} {target.database ? `· DB: ${target.database}.${target.schema || 'PUBLIC'}` : '· Not deployed to warehouse'}
          </div>
        </div>
      </div>

      {/* Deployment Guidance Banner if live runs are blocked */}
      {!mockMode && !canRunLive && (
        <div style={{
          padding: '8px 12px',
          borderRadius: 6,
          background: 'rgba(234, 179, 8, 0.08)',
          border: '1px solid rgba(234, 179, 8, 0.25)',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          gap: 8,
          fontSize: 11,
          color: '#d97706',
        }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <AlertCircle size={14} style={{ flexShrink: 0 }} />
            <span>
              {!source.is_deployed
                ? 'Source model is extracted from PBIX but not deployed to Fabric REST/XMLA. Enable Mock Mode to compare against baseline snapshot fixtures.'
                : !target.is_deployed
                ? 'Target semantic view has not been deployed to the warehouse. Please deploy first.'
                : 'Target warehouse credentials not configured in Settings.'}
            </span>
          </div>
          <button
            type="button"
            onClick={() => setMockMode(true)}
            style={{
              padding: '3px 8px',
              borderRadius: 4,
              background: '#f59e0b',
              color: '#000',
              fontWeight: 700,
              fontSize: 10.5,
              border: 'none',
              cursor: 'pointer',
              whiteSpace: 'nowrap',
            }}
          >
            Switch to Mock Mode
          </button>
        </div>
      )}
    </div>
  );
}

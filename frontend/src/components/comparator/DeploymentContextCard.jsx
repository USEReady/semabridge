import React from 'react';
import {
  Shield, Database, AlertCircle, CheckCircle2, XCircle, RefreshCw,
  ExternalLink, Lock, ShieldCheck, MinusCircle, Play, ArrowRight, Clock
} from 'lucide-react';
import { extractViewName, DEPLOYMENT_GATE_SOURCE_MESSAGE } from './comparatorUtils';

export default function DeploymentContextCard({
  readiness,
  targetView,
  targetPlatform = 'SNOWFLAKE',
  onRefresh,
  loading = false,
  parityStatus = 'NOT_CHECKED',
  parityDetails = {},
  onCheckParity,
  parityRunning = false,
  accessStatus = 'NOT_CHECKED',
  accessDetails = {},
  onOpenAccessPolicy,
}) {
  const source = readiness?.source || {};
  const target = readiness?.target || {};
  const canRunLive = Boolean(readiness?.can_run_live);

  // Helper for status badge presentation
  const renderStatusBadge = (status) => {
    switch (status) {
      case 'PASSED':
        return {
          icon: <CheckCircle2 size={13} />,
          label: 'PASSED',
          bg: 'rgba(34, 197, 94, 0.15)',
          color: '#22c55e',
          border: 'rgba(34, 197, 94, 0.35)',
        };
      case 'FAILED':
        return {
          icon: <XCircle size={13} />,
          label: 'FAILED',
          bg: 'rgba(239, 68, 68, 0.15)',
          color: '#ef4444',
          border: 'rgba(239, 68, 68, 0.35)',
        };
      case 'RUNNING':
        return {
          icon: <RefreshCw size={13} className="animate-spin" />,
          label: 'RUNNING',
          bg: 'rgba(59, 130, 246, 0.15)',
          color: 'var(--accent-blue)',
          border: 'rgba(59, 130, 246, 0.35)',
        };
      case 'NOT_COMPARABLE':
        return {
          icon: <AlertCircle size={13} />,
          label: 'NOT COMPARABLE',
          bg: 'rgba(234, 179, 8, 0.15)',
          color: '#eab308',
          border: 'rgba(234, 179, 8, 0.35)',
        };
      case 'TRANSLATED':
      case 'ACTION_REQUIRED':
        return {
          icon: <AlertCircle size={13} />,
          label: 'TRANSLATED · NOT VERIFIED',
          bg: 'rgba(234, 179, 8, 0.15)',
          color: '#eab308',
          border: 'rgba(234, 179, 8, 0.35)',
        };
      default:
        return {
          icon: <MinusCircle size={13} />,
          label: 'NOT CHECKED',
          bg: 'var(--bg-surface-raised)',
          color: 'var(--text-tertiary)',
          border: 'var(--border-main)',
        };
    }
  };

  const parityBadge = renderStatusBadge(parityRunning ? 'RUNNING' : parityStatus);
  const accessBadge = renderStatusBadge(accessStatus);

  return (
    <div style={{
      padding: '12px 16px',
      borderRadius: 8,
      background: 'var(--bg-surface)',
      border: '1px solid var(--border-main)',
      display: 'flex',
      flexDirection: 'column',
      gap: 12,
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
              background: source.live_desktop_active || source.service_deployed ? 'rgba(34, 197, 94, 0.15)' : 'rgba(234, 179, 8, 0.15)',
              color: source.live_desktop_active || source.service_deployed ? '#22c55e' : '#eab308',
            }}>
              {source.service_deployed ? 'DEPLOYED' : (source.live_desktop_active ? 'LIVE DESKTOP' : 'EXTRACTED ONLY')}
            </span>
          </div>
          <div style={{ fontSize: 12.5, fontWeight: 700, color: 'var(--text-primary)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
            {source.model_name || 'Fabric / Power BI Model'}
          </div>
          <div style={{ fontSize: 10.5, color: 'var(--text-tertiary)' }}>
            {source.service_deployed
              ? `Workspace: ${source.workspace_id?.slice(0, 8)}… · Dataset: ${source.dataset_id?.slice(0, 8)}…`
              : (source.live_desktop_active
                ? `Live Power BI Desktop Analysis Services connected (port ${source.live_port || 'local'}).`
                : (source.message || (source.source_type === 'fabric'
                  ? 'Fabric source configured. Dataset pointer not linked yet.'
                  : 'PBIX metadata extracted. Service workspace endpoint not connected.')))}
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
            {targetPlatform === 'DATABRICKS' ? (
              target.is_deployed
                ? `Catalog: ${target.catalog || target.database || 'main'} · Schema: ${target.schema || 'default'} · Metric View: ${target.metric_view || target.view || extractViewName(targetView)}`
                : 'Databricks · Not deployed to workspace'
            ) : (
              target.database ? `Snowflake · DB: ${target.database}.${target.schema || 'PUBLIC'}` : 'Snowflake · Not deployed to warehouse'
            )}
          </div>
        </div>
      </div>

      {/* ── RESTORED VALIDATION CHECKLIST CAPABILITIES (Section 10) ────────── */}
      <div style={{
        display: 'flex',
        flexDirection: 'column',
        gap: 6,
        paddingTop: 4,
      }}>
        {/* 1. Parity Validation Check Item */}
        <div style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          padding: '9px 12px',
          borderRadius: 6,
          background: 'var(--bg-app)',
          border: `1px solid ${parityBadge.border}`,
          flexWrap: 'wrap',
          gap: 8,
        }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, flex: 1, minWidth: 260 }}>
            <div style={{
              color: parityBadge.color,
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              width: 22,
              height: 22,
              borderRadius: 4,
              background: parityBadge.bg,
            }}>
              {parityBadge.icon}
            </div>
            <div>
              <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                <span style={{ fontSize: 12, fontWeight: 700, color: 'var(--text-primary)' }}>
                  {parityDetails.title || 'Parity not checked yet'}
                </span>
                <span style={{
                  fontSize: 9.5,
                  fontWeight: 700,
                  padding: '1px 5px',
                  borderRadius: 3,
                  background: parityBadge.bg,
                  color: parityBadge.color,
                }}>
                  {parityBadge.label}
                </span>
              </div>
              <div style={{ fontSize: 11, color: 'var(--text-secondary)', marginTop: 2 }}>
                {parityDetails.detail || 'Real-time comparison: Fabric / Power BI DAX vs Snowflake / Databricks SQL measure with tolerance checks.'}
              </div>
              {parityDetails.modelPair && (
                <div style={{ fontSize: 10, color: 'var(--text-tertiary)', marginTop: 2 }}>
                  Last run: {parityDetails.lastRunTime} · {parityDetails.modelPair}
                </div>
              )}
            </div>
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <span style={{
              fontSize: 10.5,
              fontWeight: 600,
              color: 'var(--text-tertiary)',
              padding: '2px 6px',
              borderRadius: 4,
              background: 'var(--bg-surface)',
              border: '1px solid var(--border-main)',
            }}>
              Parity
            </span>
            <button
              type="button"
              onClick={onCheckParity}
              disabled={parityRunning || (!canRunLive && parityStatus === 'NOT_CHECKED')}
              style={{
                padding: '4px 12px',
                borderRadius: 4,
                border: '1px solid var(--border-main)',
                background: 'var(--bg-surface)',
                color: 'var(--text-primary)',
                fontSize: 11,
                fontWeight: 700,
                cursor: parityRunning ? 'not-allowed' : 'pointer',
                display: 'inline-flex',
                alignItems: 'center',
                gap: 5,
                transition: 'all 0.15s ease',
              }}
              title={!canRunLive ? 'Deploy source and target models to execute live parity check' : 'Run live source DAX vs target SQL comparison'}
            >
              {parityRunning ? <RefreshCw size={11} className="animate-spin" /> : <Play size={11} />}
              {parityRunning ? 'Running…' : 'Check'}
            </button>
          </div>
        </div>

        {/* 2. Row-Level Security / Access Policy Validation Check Item */}
        <div style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          padding: '9px 12px',
          borderRadius: 6,
          background: 'var(--bg-app)',
          border: `1px solid ${accessBadge.border}`,
          flexWrap: 'wrap',
          gap: 8,
        }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, flex: 1, minWidth: 260 }}>
            <div style={{
              color: accessBadge.color,
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              width: 22,
              height: 22,
              borderRadius: 4,
              background: accessBadge.bg,
            }}>
              {accessBadge.icon}
            </div>
            <div>
              <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                <span style={{ fontSize: 12, fontWeight: 700, color: 'var(--text-primary)' }}>
                  {accessDetails.title || 'Row-level security not checked yet'}
                </span>
                <span style={{
                  fontSize: 9.5,
                  fontWeight: 700,
                  padding: '1px 5px',
                  borderRadius: 3,
                  background: accessBadge.bg,
                  color: accessBadge.color,
                }}>
                  {accessBadge.label}
                </span>
              </div>
              <div style={{ fontSize: 11, color: 'var(--text-secondary)', marginTop: 2 }}>
                {accessDetails.detail || 'Compile a Power BI role filter into a Snowflake row access policy to keep both in sync.'}
              </div>
            </div>
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <span style={{
              fontSize: 10.5,
              fontWeight: 600,
              color: 'var(--text-tertiary)',
              padding: '2px 6px',
              borderRadius: 4,
              background: 'var(--bg-surface)',
              border: '1px solid var(--border-main)',
            }}>
              Access
            </span>
            <button
              type="button"
              onClick={onOpenAccessPolicy}
              style={{
                padding: '4px 12px',
                borderRadius: 4,
                border: '1px solid var(--border-main)',
                background: 'var(--bg-surface)',
                color: 'var(--text-primary)',
                fontSize: 11,
                fontWeight: 700,
                cursor: 'pointer',
                display: 'inline-flex',
                alignItems: 'center',
                gap: 5,
                transition: 'all 0.15s ease',
              }}
              title="Navigate to Access Policy tab to view TMDL roles and translate/verify warehouse row access policies"
            >
              <ExternalLink size={11} />
              Open
            </button>
          </div>
        </div>
      </div>

      {/* Deployment Guidance Banner if live runs are blocked */}
      {!canRunLive && (
        <div style={{
          padding: '8px 12px',
          borderRadius: 6,
          background: 'rgba(234, 179, 8, 0.08)',
          border: '1px solid rgba(234, 179, 8, 0.25)',
          display: 'flex',
          alignItems: 'center',
          gap: 8,
          fontSize: 11,
          color: '#d97706',
        }}>
          <AlertCircle size={14} style={{ flexShrink: 0 }} />
          <span>
            {!source.is_deployed
              ? DEPLOYMENT_GATE_SOURCE_MESSAGE
              : !target.is_deployed
              ? 'Deployment Gate: Target semantic view has not been deployed to the target warehouse. Deploy the model to Snowflake or Databricks first.'
              : 'Deployment Gate: Target warehouse credentials are not configured or connection failed. Please verify credentials in Settings.'}
          </span>
        </div>
      )}
    </div>
  );
}

export function extractViewName(v) {
  if (!v) return '';
  if (typeof v === 'string') {
    const trimmed = v.trim();
    return (trimmed === '[object Object]' || trimmed === 'undefined' || trimmed === 'null') ? '' : trimmed;
  }
  if (typeof v === 'object' && v !== null) {
    const candidate = v.semantic_view || v.view || v.view_name || v.name || v.target_view || v.target_table_or_view;
    if (typeof candidate === 'string') {
      const trimmed = candidate.trim();
      return (trimmed === '[object Object]' || trimmed === 'undefined' || trimmed === 'null') ? '' : trimmed;
    }
    if (typeof candidate === 'object' && candidate !== null) {
      return extractViewName(candidate);
    }
    if (v.database && v.schema && (v.view || v.table)) {
      return `${v.database}.${v.schema}.${v.view || v.table}`;
    }
  }
  return '';
}

export function extractMetricName(m) {
  if (!m) return '';
  if (typeof m === 'string') {
    const trimmed = m.trim();
    return trimmed === '[object Object]' ? '' : trimmed;
  }
  if (typeof m === 'object' && m !== null) {
    const candidate = m.name || m.logical_name || m.metric_name || m.measure_name || m.id;
    if (typeof candidate === 'string') {
      const trimmed = candidate.trim();
      return trimmed === '[object Object]' ? '' : trimmed;
    }
    if (typeof candidate === 'object' && candidate !== null) {
      return extractMetricName(candidate);
    }
  }
  return '';
}

export const DEPLOYMENT_GATE_SOURCE_MESSAGE = 'Deployment Gate: Source model is extracted from PBIX metadata but has not been deployed to a live Fabric/Power BI workspace endpoint. To run live cross-platform parity checks, publish the dataset to Fabric or configure workspace_id and dataset_id in project settings.';

export const SELECT_STYLE = {
  padding: '6px 10px',
  borderRadius: 6,
  background: 'var(--bg-surface)',
  border: '1px solid var(--border-main)',
  color: 'var(--text-primary)',
  fontSize: 12,
  outline: 'none',
  width: '100%',
};

export const INPUT_STYLE = {
  ...SELECT_STYLE,
};

export const LABEL_STYLE = {
  display: 'block',
  fontSize: 11,
  fontWeight: 700,
  textTransform: 'uppercase',
  letterSpacing: '0.04em',
  color: 'var(--text-tertiary)',
  marginBottom: 4,
};

export const BTN_PRIMARY = {
  padding: '8px 16px',
  borderRadius: 6,
  background: 'var(--accent-blue, #2563eb)',
  color: '#fff',
  border: 'none',
  fontSize: 12,
  fontWeight: 700,
  cursor: 'pointer',
  display: 'inline-flex',
  alignItems: 'center',
  gap: 6,
};

export const BTN_SECONDARY = {
  padding: '6px 12px',
  borderRadius: 6,
  background: 'var(--bg-surface-raised)',
  color: 'var(--text-primary)',
  border: '1px solid var(--border-main)',
  fontSize: 12,
  fontWeight: 600,
  cursor: 'pointer',
  display: 'inline-flex',
  alignItems: 'center',
  gap: 6,
};

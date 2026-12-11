// Styles shared by the Databricks deploy and Genie panels and their preview details
// (the single-model panels and the batch rows use the same look).

export const ROW = { display: 'flex', gap: 8, alignItems: 'flex-start', padding: '6px 14px', borderTop: '1px solid var(--border-subtle)' };
export const BTN = {
  display: 'inline-flex', alignItems: 'center', gap: 6, padding: '5px 10px', borderRadius: 6,
  border: '1px solid var(--border-default)', background: 'var(--bg-elevated)', color: 'var(--text-primary)',
  fontSize: 12, cursor: 'pointer',
};
export const PRIMARY = { ...BTN, background: '#2563eb', borderColor: '#2563eb', color: '#fff' };
export const PRE = { margin: '4px 0 0', padding: 8, background: 'var(--bg-base)', borderRadius: 6, fontSize: 11,
  whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', maxHeight: 240, overflow: 'auto' };
export const RED = '#f87171';
export const AMBER = '#fbbf24';

/** Shared formatting helpers for Comparator tabs (SIR-native). */

export function extractMetricName(metric) {
  if (!metric) return "";
  if (typeof metric === "string") return metric;
  return metric.metric_id || metric.name || metric.source_name || "";
}

export function formatNum(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "—";
  const n = Number(val);
  return Number.isInteger(n) ? n.toLocaleString() : n.toLocaleString(undefined, { maximumFractionDigits: 4 });
}

export function verdictBadgeClass(verdict) {
  const v = String(verdict || "").toUpperCase();
  if (v === "PASS" || v === "MATCH") return "bg-emerald-500/20 text-emerald-300 border border-emerald-500/40";
  if (v === "FAIL" || v === "MISMATCH") return "bg-rose-500/20 text-rose-300 border border-rose-500/40";
  return "bg-slate-800 text-slate-300 border border-slate-700";
}

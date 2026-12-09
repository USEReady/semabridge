const NUMERIC_STRING = /^-?(0|[1-9]\d*)(\.\d+)?([eE][+-]?\d+)?$/;

/**
 * Format a live parity value for display. Only real numbers (and canonical
 * numeric strings without leading zeros) are locale-formatted; identifiers
 * like "00123" or "1e" stay as authored.
 */
export function formatParityValue(value) {
  if (value === null || value === undefined) return "NULL";
  if (typeof value === "number") {
    return Number.isFinite(value) ? value.toLocaleString(undefined, { maximumFractionDigits: 4 }) : String(value);
  }
  if (typeof value === "string" && NUMERIC_STRING.test(value.trim())) {
    return Number(value.trim()).toLocaleString(undefined, { maximumFractionDigits: 4 });
  }
  return String(value);
}

/** Batch-level errors apply to every metric; they are shown once above the list. */
export function batchErrors(live) {
  return {
    source: live?.source_errors?._batch || "",
    target: live?.errors?._batch || "",
  };
}

/**
 * Normalise per-dimension verdicts into [{key, status}] whether the backend
 * sends an array of rows or an object keyed by dimension tuple.
 */
export function dimensionVerdicts(verdict) {
  const raw = verdict?.dimensions ?? verdict?.dimension_verdicts;
  if (Array.isArray(raw)) {
    return raw.map((row, i) => ({ key: String(row?.key ?? row?.dimension ?? i), status: row?.status || "unverified" }));
  }
  if (raw && typeof raw === "object") {
    return Object.entries(raw).map(([key, row]) => ({ key, status: row?.status || String(row) }));
  }
  return [];
}

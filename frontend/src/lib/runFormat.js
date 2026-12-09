/** Display helpers for run records (timestamps and short run tags). */

export function formatRunTime(iso) {
  if (!iso) return "";
  try {
    const dt = new Date(iso);
    return dt.toLocaleString(undefined, {
      month: "short",
      day: "numeric",
      hour: "numeric",
      minute: "2-digit",
    });
  } catch {
    return iso;
  }
}

export function shortRunTag(runId) {
  if (!runId) return "";
  const raw = String(runId).replace(/^(run|dry|sync)-/, "");
  return `#${raw.slice(0, 6)}`;
}

/** Drift (read-only) labels and the one-line summary. */
export const DRIFT_TEXT = {
  in_sync: { label: 'As deployed', tone: 'ok' },
  changed: { label: 'Changed in Databricks', tone: 'warn' },
  recreated: { label: 'Re-created', tone: 'warn' },
  missing: { label: 'Missing', tone: 'err' },
  unreadable: { label: 'Could not check', tone: 'n' },
  not_verified: { label: 'Not verified', tone: 'n' },
};

export function driftHeadline(data) {
  const s = data?.summary || {};
  const total = (data?.views || []).length;
  if (!total) return { tone: 'n', text: 'Nothing deployed to check.' };
  if (data.drifted) return { tone: 'warn', text: `${data.drifted} of ${total} views were changed outside SemaBridge.` };
  if (s.unreadable || s.not_verified) {
    return { tone: 'warn', text: `${s.in_sync || 0} of ${total} views as deployed; ${(s.unreadable || 0) + (s.not_verified || 0)} could not be checked.` };
  }
  return { tone: 'ok', text: `All ${total} views are as SemaBridge deployed them.` };
}

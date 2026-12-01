/**
 * A dry-run failure as a sentence a person can act on, with the raw text kept
 * for "Show details". The API helper throws "Dry run failed: <status> - <body>"
 * where body is usually JSON ({error} or {detail}).
 */

const KNOWN = [
  {
    test: /could not be processed by the warehouse|warehouse.*(stopped|not running|unavailable)|BUDGET_EXCEEDED|reached your budget/i,
    message: "Databricks couldn't run the check: the SQL warehouse refused the query. Check that the warehouse can start, and the account's billing or budget, then run the check again.",
  },
  {
    test: /live schema unavailable/i,
    message: "The target's tables couldn't be read, so the check couldn't compare against them. Check the connection and the target catalog / schema, then run the check again.",
  },
  {
    test: /(401|403)\b.*|invalid access token|PERMISSION_DENIED|not authorized/i,
    message: 'The target refused the connection (sign-in or permissions). Check the credentials in the project settings, then run the check again.',
  },
  {
    test: /timed? ?out|timeout/i,
    message: 'The check took too long and was stopped. Try again; if it keeps happening, check that the target is reachable.',
  },
];

function bodyMessage(raw) {
  const m = /^Dry run failed:\s*(\d{3})\s*-\s*([\s\S]*)$/.exec(String(raw || '').trim());
  if (!m) return { status: null, text: String(raw || '').trim() };
  let text = m[2].trim();
  try {
    const data = JSON.parse(text);
    const detail = data?.error ?? data?.detail ?? data?.message;
    if (typeof detail === 'string') text = detail;
    else if (detail && typeof detail === 'object') text = String(detail.message || JSON.stringify(detail));
  } catch {
    /* not JSON: keep the text */
  }
  return { status: Number(m[1]), text };
}

/** {message, detail}: detail is the raw text (null when it adds nothing). */
export function readableDryRunError(raw) {
  const text = String(raw || '').trim();
  if (!text) return { message: '', detail: null };
  const { text: inner } = bodyMessage(text);
  const known = KNOWN.find((k) => k.test.test(inner) || k.test.test(text));
  if (known) return { message: known.message, detail: text };
  if (inner && inner !== text) return { message: inner, detail: text };
  return { message: text, detail: null };
}

/**
 * Measure health (Databricks): labels for the three independent answers per measure --
 * conversion, deployment, numbers -- as returned by /measure-health. Pure functions.
 */
import { classifyLeftOut } from './checkFields.js';

export const CONVERSION = {
  exact: { tone: 'ok', text: 'Translated exactly' },
  approximate: { tone: 'warn', text: 'Approximate' },
  left_out: { tone: 'bad', text: 'Left out' },
  not_planned: { tone: 'n', text: 'Not in the current plan' },
};

export const DEPLOYMENT = {
  verified: { tone: 'ok', text: 'Deployed and verified' },
  partly_verified: { tone: 'warn', text: 'Partly verified' },
  not_verified: { tone: 'warn', text: 'Deployed, not verified' },
  not_deployed: { tone: 'n', text: 'Not deployed' },
};

export const NUMBERS = {
  matches: { tone: 'ok', text: 'Matches Power BI' },
  differs: { tone: 'bad', text: 'Differs from Power BI' },
  inconclusive: { tone: 'warn', text: 'Inconclusive' },
  stale: { tone: 'warn', text: 'Re-test: the measure changed' },
  not_checked: { tone: 'n', text: 'Not checked' },
};

const OUTCOME = { pass: 'matches', fail: 'differs', error: 'error', inconclusive: 'inconclusive' };

/** One line per tested context: "total · direct SQL matches · Genie differs". */
export function checkLine(check) {
  const parts = [check.context];
  parts.push(`direct SQL ${OUTCOME[check.direct_sql?.outcome] || 'not run'}`);
  if (check.genie?.outcome) parts.push(`Genie ${OUTCOME[check.genie.outcome] || check.genie.outcome}`);
  return parts.join(' · ');
}

/** Why a measure was left out, in plain words (reuses the Check & plan reason classes). */
export function leftOutText(conversion) {
  return conversion?.left_out ? classifyLeftOut(conversion.left_out).text : '';
}

/** Counts for the summary line. */
export function healthSummary(measures) {
  const out = { total: 0, verified: 0, approximate: 0, left_out: 0, matches: 0, differs: 0, stale: 0, not_checked: 0 };
  (measures || []).forEach((m) => {
    out.total += 1;
    if (m.deployment?.state === 'verified') out.verified += 1;
    if (m.conversion?.state === 'approximate') out.approximate += 1;
    if (m.conversion?.state === 'left_out') out.left_out += 1;
    const n = m.numbers?.state;
    if (n in out) out[n] += 1;
  });
  return out;
}

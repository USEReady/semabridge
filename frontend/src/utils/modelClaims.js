// One model, one project, one schema (Databricks): display helpers for the claims a
// project holds. The backend always enforces the rule; these only explain it.

const norm = (v) => String(v || '').trim().toLowerCase();

/** The claim of one model of this project (by its plan key; "" = single-model project). */
export function claimForModel(claims, modelKey) {
  const key = norm(modelKey);
  return (Array.isArray(claims) ? claims : []).find((c) => norm(c.model_key) === key) || null;
}

/** One line for a model's claim, or '' when it holds nothing yet. */
export function claimLine(claim) {
  if (!claim) return '';
  const where = `${claim.catalog}.${claim.schema}`;
  if (claim.state === 'conflict') {
    return `${claim.model} is on Databricks from more than one project or schema: blocked until only one remains.`;
  }
  return `Held by this project in ${where}: it can only be deployed there.`;
}

/** Warning when the Settings destination differs from where this project's models are
 *  held; '' when nothing is held or the destination matches. */
export function destinationWarning(claims, catalog, schema) {
  const held = (Array.isArray(claims) ? claims : []).filter((c) => c.state === 'held');
  if (!held.length || !String(schema || '').trim()) return '';
  const away = held.filter((c) => norm(c.catalog) !== norm(catalog) || norm(c.schema) !== norm(schema));
  if (!away.length) return '';
  const where = [...new Set(away.map((c) => `${c.catalog}.${c.schema}`))].join(', ');
  const names = away.map((c) => c.model).join(', ');
  return `${names} ${away.length === 1 ? 'is' : 'are'} already on Databricks in ${where}. A model can belong to one `
    + 'schema only, so checks and deploys of it will be refused for the new schema until its views and tables '
    + 'are removed from the old one in Databricks.';
}

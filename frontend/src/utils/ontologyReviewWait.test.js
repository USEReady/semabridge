import test from 'node:test';
import assert from 'node:assert/strict';

test('step 4 waits longer only for Fabric -> Databricks', async () => {
  const { ontologyReviewNeedsLongWait } = await import('./dryRunPayload.js');
  const req = (source, target) => ({ source_config: { type: source }, target_type: target });
  assert.equal(ontologyReviewNeedsLongWait(req('fabric', 'databricks')), true);
  assert.equal(ontologyReviewNeedsLongWait(req('fabric', 'snowflake')), false);   // Snowflake unchanged
  assert.equal(ontologyReviewNeedsLongWait(req('pbix', 'databricks')), false);
  assert.equal(ontologyReviewNeedsLongWait(req('snowflake', 'snowflake')), false);
  assert.equal(ontologyReviewNeedsLongWait({}), false);
  assert.equal(ontologyReviewNeedsLongWait(null), false);
});

import test from 'node:test';
import assert from 'node:assert/strict';
import { driftHeadline } from './drift.js';

test('drift headline never says "as deployed" when something could not be checked', () => {
  assert.equal(driftHeadline({ views: [{}, {}], summary: { in_sync: 2 }, drifted: 0 }).text, 'All 2 views are as SemaBridge deployed them.');
  assert.match(driftHeadline({ views: [{}, {}], summary: { in_sync: 1, unreadable: 1 }, drifted: 0 }).text, /1 could not be checked/);
  assert.match(driftHeadline({ views: [{}, {}, {}], summary: { changed: 1, missing: 1, in_sync: 1 }, drifted: 2 }).text, /2 of 3 views were changed/);
  assert.equal(driftHeadline({ views: [] }).text, 'Nothing deployed to check.');
});

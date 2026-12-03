// Shared AI Impact enums matching src/semabridge/governance/ai_impact_service.py.
// Verified by Tests/drift_tests/test_ai_impact_comparable.py.

export const QUESTION_IMPACT_STATUS = Object.freeze({
  CHANGED: 'CHANGED',
  UNCHANGED: 'UNCHANGED',
  NOT_COMPARABLE: 'NOT_COMPARABLE',
});

export const OVERALL_IMPACT = Object.freeze({
  HIGH_IMPACT: 'HIGH_IMPACT',
  MEDIUM_IMPACT: 'MEDIUM_IMPACT',
  NO_DETECTED_IMPACT: 'NO_DETECTED_IMPACT',
  NOT_ASSESSED: 'NOT_ASSESSED',
});

export const AI_IMPACT_RUN_STATUS = Object.freeze({
  COMPLETED: 'completed',
  NO_COVERING_QUESTIONS: 'no_covering_questions',
  PARTIAL: 'partial',
  FAILED: 'failed',
});

export const DESCRIPTION_CLASSIFICATION = Object.freeze({
  TEXT_ADDED: 'TEXT_ADDED',
  TEXT_REMOVED: 'TEXT_REMOVED',
  TEXT_REWORDED: 'TEXT_REWORDED',
  NO_CHANGE: 'NO_CHANGE',
  UNCLASSIFIED: 'UNCLASSIFIED',
});

"""BI-Truth framework: approved questions answered by Power BI (the reference)
and by a target platform, compared.

Shared pieces live here (interfaces, reference engine, result checks, scoring,
orchestration); a platform supplies its runner and case source from its own
backend package (Databricks: ``semabridge.target_backends.databricks.bi_truth``),
built by the existing composition root (``semabridge.api.ai_wiring``).

Two separate scores per question:
  * semantic parity -- Power BI vs the platform's approved SQL run directly
    (did SemaBridge convert the measure correctly?);
  * AI parity       -- Power BI vs the platform's AI answer (Genie)
    (did the AI understand the question?).
"SQL produced" is reported apart and is never counted as correctness.

The Snowflake BI-Truth path (``semabridge.ai.bi_truth_service``) is unchanged
and does not use these pieces yet.
"""

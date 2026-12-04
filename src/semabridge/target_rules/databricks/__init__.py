"""Databricks rules: Unity Catalog metric views.

    dialect.py       how Databricks SQL is spelled
    policies.py      keep/decline per ReasonCode + wording, placeholder
    capabilities.py  what metric views support (starting values)

Used only when the target is Databricks; Snowflake's rules are untouched.
"""

from __future__ import annotations

from semabridge.target_rules.base import TargetFeatures, TargetRules
from semabridge.target_rules.databricks.capabilities import DATABRICKS_CAPABILITIES
from semabridge.target_rules.databricks.dialect import DatabricksDialect
from semabridge.target_rules.databricks.naming import DatabricksNaming
from semabridge.target_rules.databricks.policies import (
    BY_DESIGN_PREFIX,
    PLACEHOLDER_SQL,
    DATABRICKS_POLICIES,
)
from semabridge.target_rules.registry import register_target_rules, register_target_alias

DATABRICKS_RULES = TargetRules(
    target="databricks",
    policies=DATABRICKS_POLICIES,
    capabilities=DATABRICKS_CAPABILITIES,
    dialect=DatabricksDialect(),
    naming=DatabricksNaming(),
    # live_query: Ask AI is implemented for Databricks (through Genie). This is
    # implementation support only -- each project still has to switch Ask AI on
    # and list its allowed users (semabridge.ai.access).
    # Snowflake's other live features (parity, RLS, reverse sync, knowledge
    # graph) have no Databricks version yet: each is switched on when it exists.
    features=TargetFeatures(live_query=True, bi_truth=True, sql_label="Databricks SQL"),
)

register_target_rules(DATABRICKS_RULES)
# other spellings stored in older project configs
register_target_alias("databricks_sql", "databricks")
register_target_alias("dbx", "databricks")

__all__ = [
    "BY_DESIGN_PREFIX",
    "PLACEHOLDER_SQL",
    "DATABRICKS_CAPABILITIES",
    "DATABRICKS_POLICIES",
    "DATABRICKS_RULES",
    "DatabricksDialect",
]

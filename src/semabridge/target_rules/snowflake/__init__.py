"""Snowflake rules: today's Snowflake behaviour, unchanged.

    dialect.py       how Snowflake SQL is spelled
    policies.py      keep/decline per ReasonCode + exact wording, placeholder
    capabilities.py  what Snowflake semantic views support

Every value equals what the Snowflake path produces today; Tests/target_rules
and the golden tests check them against the live code and real output.
"""

from __future__ import annotations

from semabridge.target_rules.base import TargetRules
from semabridge.target_rules.registry import register_target_rules, register_target_alias
from semabridge.target_rules.snowflake.capabilities import SNOWFLAKE_CAPABILITIES
from semabridge.target_rules.snowflake.dialect import SnowflakeDialect
from semabridge.target_rules.snowflake.features import SNOWFLAKE_FEATURES
from semabridge.target_rules.snowflake.naming import SnowflakeNaming
from semabridge.target_rules.snowflake.policies import (
    BY_DESIGN_PREFIX,
    PLACEHOLDER_SQL,
    SNOWFLAKE_POLICIES,
)

SNOWFLAKE_RULES = TargetRules(
    target="snowflake",
    policies=SNOWFLAKE_POLICIES,
    capabilities=SNOWFLAKE_CAPABILITIES,
    dialect=SnowflakeDialect(),
    naming=SnowflakeNaming(),
    features=SNOWFLAKE_FEATURES,
)

register_target_rules(SNOWFLAKE_RULES)
# other spellings stored in older project configs
register_target_alias("snowflake_semantic_view", "snowflake")

__all__ = [
    "BY_DESIGN_PREFIX",
    "PLACEHOLDER_SQL",
    "SNOWFLAKE_CAPABILITIES",
    "SNOWFLAKE_FEATURES",
    "SNOWFLAKE_POLICIES",
    "SNOWFLAKE_RULES",
    "SnowflakeDialect",
]

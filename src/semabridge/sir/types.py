"""Core enumerations for the Semantic Intermediate Representation (SIR)."""

from __future__ import annotations

from enum import Enum


class SIRDataType(str, Enum):
    STRING = "string"
    INTEGER = "integer"
    DECIMAL = "decimal"
    FLOAT = "float"
    BOOLEAN = "boolean"
    DATE = "date"
    DATETIME = "datetime"
    TIME = "time"
    BINARY = "binary"
    VARIANT = "variant"
    UNKNOWN = "unknown"


class TableKind(str, Enum):
    PHYSICAL = "physical"
    SQL_QUERY = "sql_query"
    CALCULATED = "calculated"
    FIELD_PARAMETER = "field_parameter"


class JoinCardinality(str, Enum):
    ONE_TO_ONE = "one_to_one"
    ONE_TO_MANY = "one_to_many"
    MANY_TO_ONE = "many_to_one"
    MANY_TO_MANY = "many_to_many"


class CrossFilterDirection(str, Enum):
    SINGLE = "single"
    BOTH = "both"


class AggOp(str, Enum):
    SUM = "sum"
    COUNT = "count"
    COUNT_ROWS = "count_rows"
    COUNT_DISTINCT = "count_distinct"
    COUNT_DISTINCT_NO_BLANK = "count_distinct_no_blank"
    AVG = "avg"
    MIN = "min"
    MAX = "max"


class StatOp(str, Enum):
    MEDIAN = "median"
    PERCENTILE_CONT = "percentile_cont"
    PERCENTILE_DISC = "percentile_disc"
    STDDEV_POP = "stddev_pop"
    STDDEV_SAMP = "stddev_samp"
    VAR_POP = "var_pop"
    VAR_SAMP = "var_samp"


class ScalarBinaryOperator(str, Enum):
    ADD = "+"
    SUB = "-"
    MUL = "*"
    DIV = "/"
    EQ = "="
    NEQ = "!="
    LT = "<"
    LTE = "<="
    GT = ">"
    GTE = ">="
    AND = "and"
    OR = "or"
    CONCAT = "||"
    LIKE = "like"


class ScalarUnaryOperator(str, Enum):
    NEG = "-"
    NOT = "not"


class ScalarFuncName(str, Enum):
    COALESCE = "coalesce"
    NULLIF = "nullif"
    CAST = "cast"
    LOWER = "lower"
    UPPER = "upper"
    TRIM = "trim"
    SUBSTRING = "substring"
    LENGTH = "length"
    YEAR = "year"
    QUARTER = "quarter"
    MONTH = "month"
    DAY = "day"
    DATE_TRUNC = "date_trunc"
    DATE_ADD = "date_add"
    DATE_DIFF = "date_diff"
    ROUND = "round"
    ABS = "abs"
    FLOOR = "floor"
    CEIL = "ceil"
    POWER = "power"


class MetricBinaryOperator(str, Enum):
    ADD = "+"
    SUB = "-"
    MUL = "*"
    MIN_OF = "min_of"
    MAX_OF = "max_of"
    COALESCE = "coalesce"
    FLOOR = "floor"
    CEIL = "ceil"
    ABS = "abs"
    ROUND = "round"
    IS_NULL = "is_null"
    EQ = "="
    NEQ = "!="
    LT = "<"
    LTE = "<="
    GT = ">"
    GTE = ">="
    AND = "and"
    OR = "or"
    POW = "^"


class DivideByZeroPolicy(str, Enum):
    NULL = "null"
    ZERO = "zero"
    ALTERNATE = "alternate"


class TimeWindowKind(str, Enum):
    YTD = "ytd"
    QTD = "qtd"
    MTD = "mtd"
    PRIOR_YEAR = "prior_year"
    PRIOR_QUARTER = "prior_quarter"
    PRIOR_MONTH = "prior_month"
    PARALLEL_PERIOD = "parallel_period"
    ROLLING_DAYS = "rolling_days"
    ROLLING_MONTHS = "rolling_months"


class WindowKind(str, Enum):
    RANK = "rank"
    DENSE_RANK = "dense_rank"
    RUNNING_SUM = "running_sum"
    RUNNING_AVG = "running_avg"
    MOVING_AVG = "moving_avg"
    MOVING_SUM = "moving_sum"


class SemiAdditiveMode(str, Enum):
    """Which date of the filter context a semi-additive metric is evaluated at.

    ``*_NON_BLANK``: the last/first date where the metric itself is non-blank (DAX LASTNONBLANK).
    ``*_VALUE``: the last/first date visible in the date column, data or not (DAX LASTDATE / FIRSTDATE).
    """

    LAST_NON_BLANK = "last_non_blank"
    FIRST_NON_BLANK = "first_non_blank"
    LAST_VALUE = "last_value"
    FIRST_VALUE = "first_value"


class ExclusionCategory(str, Enum):
    UI_PRESENTATION_HELPER = "ui_presentation_helper"
    DYNAMIC_TEXT_LABEL = "dynamic_text_label"
    SCOPE_GUARD_FORMATTER = "scope_guard_formatter"
    FIELD_PARAMETER_SLICER = "field_parameter_slicer"


class SynonymOrigin(str, Enum):
    AUTHORED = "authored"
    REPORT_ALIAS = "report_alias"
    MANUAL_OVERRIDE = "manual_override"
    WAREHOUSE_COMMENT = "warehouse_comment"


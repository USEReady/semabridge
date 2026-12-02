"""One regression test per defect found and fixed across CS-16 to CS-20.

Each test names the symptom that was observed, so a failure here says which
behaviour regressed rather than which assertion broke. Nothing in this file
touches a warehouse, a model, or a running server: every case is a pure
function call or a fake adapter. Live verification lives elsewhere, behind
SB_BT_RUN.

Run:  pytest Tests/governance_regression/test_governance_regressions.py -q
"""

from __future__ import annotations

import inspect
import re
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from semabridge.ai.bi_truth_comparison import (
    Verdict,
    compare_metric_execution,
    compare_values,
)
from semabridge.ai.bi_truth_windows import build_windowed_sql
from semabridge.ai.metric_execution.adapters.dax_shared import build_dax_query
from semabridge.ai.metric_execution.result_normalizer import normalize_metric_value
from semabridge.ai.metric_execution.service import is_comparable_against_source
from semabridge.sync.parity_engines.base import classify_executed_value


REPO_ROOT = Path(__file__).resolve().parents[2]
SRC = REPO_ROOT / "src" / "semabridge"
FRONTEND = REPO_ROOT / "frontend" / "src"


# =====================================================================
# FAMILY 1 - AN ABSENCE RENDERED AS A VALUE
#
# The most dangerous class found. A value that was never produced was
# displayed as a number, and a number reads as agreement.
# =====================================================================


class TestAbsenceIsNotAValue:
    def test_null_against_null_passes(self):
        """A window with genuinely no data on either side is not a failure."""
        c = compare_values(None, None)
        assert c.verdict == Verdict.PASS

    def test_null_against_a_number_fails_and_names_the_side(self):
        """Observed: a null compared against a number slipped through as a pass."""
        c = compare_values(None, 100)
        assert c.verdict == Verdict.FAIL
        assert "null" in (c.reason or "").lower()

        c2 = compare_values(100, None)
        assert c2.verdict == Verdict.FAIL
        assert "null" in (c2.reason or "").lower()

    def test_missing_side_does_not_produce_a_zero_variance(self):
        """Observed: a time-window table read 0.0000 and 0.0000% on every row
        where the source was absent, which scans as a perfect match."""
        c = compare_metric_execution(
            source_val=None,
            target_val=Decimal("774.0000"),
            source_executed=False,
            source_error="Deployment gate: source endpoint not connected",
        )
        assert c.verdict == Verdict.NOT_COMPARABLE
        assert c.variance_pct in (None, 0) or c.variance_pct is None
        # The important part: it must not read as a computed match.
        assert not (c.verdict == Verdict.PASS and c.variance_pct == 0)

    def test_null_policy_does_not_apply_to_an_unexecuted_query(self):
        """Observed: NULL_EQUALS_ZERO turned a failed execution into 0.0000,
        which then compared against a real target as a 100% variance."""
        c = compare_metric_execution(
            source_val=None,
            target_val=Decimal("514740978.0000"),
            null_policy="NULL_EQUALS_ZERO",
            source_executed=False,
            source_error="Fabric executeQueries failed (HTTP 400)",
        )
        assert c.verdict == Verdict.NOT_COMPARABLE
        assert c.verdict != Verdict.FAIL

    def test_normalizer_keeps_null_as_none_under_strict_policy(self):
        assert normalize_metric_value(None, null_policy="STRICT_NULL") is None

    def test_normalizer_only_zeroes_a_null_when_the_policy_says_so(self):
        assert normalize_metric_value(None, null_policy="NULL_EQUALS_ZERO") == Decimal("0.0000")

    def test_non_numeric_text_is_not_a_value(self):
        """A string that cannot parse is absent, not zero."""
        assert normalize_metric_value("abc") is None


# =====================================================================
# FAMILY 2 - A FAILURE REPORTED AS A SUCCESS
#
# Both directions were observed: a side that ran badged NOT EXECUTED,
# and a side that failed badged SUCCESS.
# =====================================================================


class TestExecutionStatusIsHonest:
    def test_an_executed_side_is_never_reported_as_not_executed(self):
        """Observed: Snowflake returned 10000 in 3.8s and the panel read
        NOT EXECUTED with a value of NULL."""
        c = compare_metric_execution(
            source_val=None,
            target_val=Decimal("10000"),
            source_executed=False,
            target_executed=True,
            source_error="Deployment gate: source not connected",
        )
        assert c.verdict == Verdict.NOT_COMPARABLE
        # The target's own value survives into the result.
        assert c.actual == Decimal("10000")

    def test_a_failed_side_is_never_reported_as_success(self):
        """Observed: an HTTP 400 on the source, badged SUCCESS with 0.0000."""
        c = compare_metric_execution(
            source_val=None,
            target_val=Decimal("100"),
            source_executed=True,
            source_error="HTTP 400 DatasetExecuteQueriesError",
        )
        assert c.verdict == Verdict.NOT_COMPARABLE

    def test_both_sides_failing_invents_no_verdict(self):
        c = compare_metric_execution(
            source_val=None,
            target_val=None,
            source_executed=False,
            target_executed=False,
            source_error="source down",
            target_error="target down",
        )
        assert c.verdict == Verdict.NOT_COMPARABLE
        assert c.verdict not in (Verdict.PASS, Verdict.FAIL)


class TestEngineValueClassification:
    """classify_executed_value separates four outcomes that once looked alike."""

    def _call(self, rows, raw, norm):
        return classify_executed_value(
            platform="snowflake",
            query_text="SELECT 1",
            rows=rows,
            raw_value=raw,
            norm_value=norm,
            execution_ms=12.0,
            columns=["V"],
        )

    def test_a_usable_value_is_success(self):
        r = self._call([{"V": 100}], 100, Decimal("100"))
        assert r.status == "SUCCESS"
        assert r.value == Decimal("100")

    def test_a_null_result_is_no_value_with_a_reason(self):
        """Observed: a null was dropped from the comparison set and the
        remaining engines produced a clean PASS."""
        r = self._call([{"V": None}], None, None)
        assert r.status == "NO_VALUE"
        assert r.error

    def test_no_rows_is_no_value_not_success(self):
        r = self._call([], None, None)
        assert r.status == "NO_VALUE"

    def test_text_where_a_number_was_expected_is_no_value(self):
        r = self._call([{"V": "abc"}], "abc", None)
        assert r.status == "NO_VALUE"


# =====================================================================
# FAMILY 3 - ONE THING'S NAME USED FOR ANOTHER
#
# The warehouse and the published model hold two names for one metric.
# Sending the wrong one produced HTTP 400 on every source execution.
# =====================================================================


class TestNameMapping:
    def test_dax_invokes_the_measure_by_name(self):
        q = build_dax_query("Count of BU")
        assert "[Count of BU]" in q
        assert q.strip().upper().startswith("EVALUATE")

    def test_dax_never_redefines_the_measure(self):
        """Observed: DEFINE MEASURE made Fabric evaluate SemaBridge's stored
        copy of the formula, so a translation bug would agree with itself."""
        q = build_dax_query("Count of BU", dax_expression="COUNTA('BU'[BU])", concept_table="BU")
        assert "DEFINE" not in q.upper()
        assert "MEASURE " not in q.upper()

    def test_a_dimension_uses_summarizecolumns(self):
        q = build_dax_query("Actives", dimensions=["'AgeGroup'[AgeGroup]"])
        assert "SUMMARIZECOLUMNS" in q.upper()

    def test_a_filter_uses_calculatetable(self):
        q = build_dax_query("Count of BU", slice_filters={"'Date'[Period]": "01"})
        assert "CALCULATETABLE" in q.upper()

    def test_the_deployed_name_is_not_sent_to_the_source(self):
        """A regression guard: COUNT_OF_BU is the warehouse's name. If it ever
        reaches the DAX builder unmapped the query fails at position 23."""
        q = build_dax_query("Count of BU")
        assert "COUNT_OF_BU" not in q


# =====================================================================
# FAMILY 4 - A PARTIAL ANSWER PRESENTED AS A WHOLE ONE
# =====================================================================


class TestPartialAnswers:
    def test_a_matching_value_over_differing_rows_is_reported(self):
        """Observed: a scalar benchmark compared against a 30-row result."""
        c = compare_values(1392.0, 1392.0, expected_row_count=1, actual_row_count=30)
        assert c.verdict == Verdict.ROWS_DIFFER
        assert c.verdict != Verdict.PASS

    def test_a_metric_that_cannot_be_compared_is_not_a_failure(self):
        c = compare_metric_execution(
            source_val=None,
            target_val=Decimal("514740978"),
            not_comparable=True,
            source_error="Warehouse-only metric: auto-generated, not in the source model",
        )
        assert c.verdict == Verdict.NOT_COMPARABLE


class TestWarehouseOnlyMetrics:
    """Auto-generated metrics have no measure in the published model, so DAX
    for them can never succeed. One function answers this for every caller."""

    def test_a_synthesised_metric_is_not_comparable(self):
        m = {"name": "SUM_OF_PERIODNUMBER", "label": "SUM_OF_PERIODNUMBER"}
        ok, reason = is_comparable_against_source(m)
        assert ok is False
        assert reason

    def test_a_real_measure_is_comparable(self):
        m = {"name": "COUNT_OF_BU", "label": "Count of BU"}
        ok, _ = is_comparable_against_source(m)
        assert ok is True

    def test_an_older_ontology_without_the_property_still_resolves(self):
        """Observed: a model synced before is_synthesized existed reported
        41 of 87 auto-generated metrics as comparable."""
        m = {"name": "SUM_OF_LATITUDE", "label": "SUM_OF_LATITUDE", "is_synthesized": None}
        ok, reason = is_comparable_against_source(m)
        assert ok is False
        assert reason

    def test_a_real_measure_named_like_a_synthesised_one_is_not_excluded(self):
        """The heuristic must not exclude a genuine Power BI measure whose
        display name differs from the deployed name."""
        m = {"name": "SUM_OF_REVENUE", "label": "Sum of Revenue", "is_synthesized": False}
        ok, _ = is_comparable_against_source(m)
        assert ok is True


# =====================================================================
# FAMILY 5 - TOLERANCE AND PRECISION
# =====================================================================


class TestToleranceAndPrecision:
    def test_identical_values_pass(self):
        assert compare_values(30, 30).verdict == Verdict.PASS

    def test_a_real_divergence_fails_with_a_real_variance(self):
        """The live proof: 1195 moved to 1695 in the warehouse."""
        c = compare_values(1195.0, 1695.0, tolerance_pct=0.001)
        assert c.verdict == Verdict.FAIL
        assert c.variance_pct and c.variance_pct > 40

    def test_zero_tolerance_means_exact(self):
        c = compare_values(100.0, 100.0001, tolerance_pct=0.0)
        assert c.verdict == Verdict.FAIL

    def test_zero_tolerance_passes_on_an_exact_match(self):
        assert compare_values(100.0, 100.0, tolerance_pct=0.0).verdict == Verdict.PASS

    def test_a_difference_beyond_four_places_is_not_a_difference(self):
        c = compare_values(100.00001, 100.00002)
        assert c.verdict == Verdict.PASS

    def test_zero_against_zero_passes(self):
        assert compare_values(0, 0).verdict == Verdict.PASS

    def test_zero_against_non_zero_is_decided_on_the_floor(self):
        """A percentage of zero is undefined, so the absolute floor decides."""
        c = compare_values(0, 5)
        assert c.verdict == Verdict.FAIL
        assert c.reason

    def test_decimal_and_float_of_the_same_value_agree(self):
        assert compare_values(Decimal("100.0000"), 100.0).verdict == Verdict.PASS

    def test_a_string_typed_number_normalises(self):
        assert normalize_metric_value("30") == Decimal("30.0000")

    def test_negative_values_compare(self):
        assert compare_values(-50.0, -50.0).verdict == Verdict.PASS
        assert compare_values(-50.0, 50.0).verdict == Verdict.FAIL

    def test_a_large_value_keeps_its_precision(self):
        v = normalize_metric_value("999999999999.1234")
        assert v == Decimal("999999999999.1234")


# =====================================================================
# FAMILY 6 - WINDOWS, PER PLATFORM
#
# The filter goes inside SEMANTIC_VIEW on Snowflake and after FROM on
# Databricks. A trailing WHERE on a semantic view is an invalid
# identifier, proven live.
# =====================================================================


SF_BASE = "SELECT * FROM SEMANTIC_VIEW(DB.SCH.VIEW METRICS AVG_TENURE_DAYS)"
DB_BASE = "SELECT MEASURE(`AVG_TENURE_DAYS`) FROM `cat`.`sch`.`view`"


class TestWindowBuilding:
    def test_snowflake_puts_the_filter_inside_the_call(self):
        out = build_windowed_sql(SF_BASE, "COL_DATE.YEAR = 2014", platform="SNOWFLAKE")
        assert out is not None
        inner = out[out.index("SEMANTIC_VIEW(") : out.rindex(")") + 1]
        assert "WHERE" in inner.upper()
        # and not after the closing bracket
        tail = out[out.rindex(")") + 1 :]
        assert "WHERE" not in tail.upper()

    def test_an_unqualified_filter_is_refused_rather_than_guessed(self):
        out = build_windowed_sql(SF_BASE, "YEAR = 2014", platform="SNOWFLAKE")
        assert out is None

    def test_an_unrecognised_shape_is_refused(self):
        out = build_windowed_sql(SF_BASE, "something that is not a comparison", platform="SNOWFLAKE")
        assert out is None

    def test_an_unknown_platform_is_refused(self):
        out = build_windowed_sql(SF_BASE, "COL_DATE.YEAR = 2014", platform="ORACLE")
        assert out is None

    def test_an_empty_query_is_refused(self):
        assert build_windowed_sql(None, "COL_DATE.YEAR = 2014", platform="SNOWFLAKE") is None
        assert build_windowed_sql("", "COL_DATE.YEAR = 2014", platform="SNOWFLAKE") is None


# =====================================================================
# FAMILY 7 - LAYERING, ASSERTED RATHER THAN CONVENTIONAL
#
# Every one of these was violated at some point and caused a real bug.
# =====================================================================


def _read(p: Path) -> str:
    return p.read_text(encoding="utf-8", errors="ignore")


class TestLayering:
    def test_the_comparison_engine_names_no_platform(self):
        """It serves drift, BI Truth, the comparator and cross-platform. A
        branch for one warehouse would diverge from the others."""
        text = _read(SRC / "ai" / "bi_truth_comparison.py").lower()
        for token in ("snowflake", "databricks", "fabric"):
            assert token not in text, f"{token} leaked into the comparison engine"

    def test_the_comparison_engine_imports_no_adapter(self):
        text = _read(SRC / "ai" / "bi_truth_comparison.py")
        assert "adapters" not in text
        assert "executors" not in text

    def test_the_bi_truth_service_opens_no_warehouse_connection_itself(self):
        """Observed: run_truth_suite called snowflake.connector.connect directly,
        so a Databricks project silently produced nothing."""
        text = _read(SRC / "ai" / "bi_truth_service.py")
        assert "snowflake.connector" not in text

    def test_the_parity_service_reaches_into_no_router(self):
        """Observed: cross_platform imported _execute_snowflake from ai_router."""
        text = _read(SRC / "sync" / "cross_platform.py")
        assert "ai_router" not in text

    def test_no_stale_project_config_store_import_remains(self):
        """Observed: a stale import was swallowed by except Exception and left
        the blast radius adapter as None, silently, for an unknown time."""
        hits = []
        pat = re.compile(r"^\s*(?:from|import)\s+semabridge\.api\.project_config_store\b", re.M)
        for p in SRC.rglob("*.py"):
            if pat.search(_read(p)):
                hits.append(str(p.relative_to(SRC)))
        assert not hits, f"stale import still present in {hits}"

    def test_no_source_adapter_reads_credentials_from_the_environment(self):
        """Credentials come from the project's stored configuration. An
        environment read means two people get different answers."""
        adapters = SRC / "ai" / "metric_execution" / "adapters"
        offenders = []
        for p in adapters.glob("*.py"):
            text = _read(p)
            for secret in ("CLIENT_SECRET", "TENANT_ID", "CLIENT_ID"):
                if re.search(rf"getenv\(\s*['\"][A-Z_]*{secret}", text):
                    offenders.append(f"{p.name}:{secret}")
        assert not offenders, f"environment credential reads: {offenders}"


class TestFrontendHasNoSeededState:
    """Observed: the cross-platform SQL boxes were seeded with a placeholder
    query, and a naive SELECT from the page overrode the compilers."""

    PAGES = [
        FRONTEND / "pages" / "GovernanceSuitePage.jsx",
        FRONTEND / "pages" / "MetricComparatorPage.jsx",
    ]

    def test_no_state_is_initialised_with_a_renderable_value(self):
        bad = []
        for p in self.PAGES:
            if not p.exists():
                continue
            for m in re.finditer(r"useState\(\s*(['\"])(.+?)\1\s*\)", _read(p)):
                literal = m.group(2).strip()
                if not literal:
                    continue
                if re.match(r"^(SELECT|EVALUATE)\b", literal, re.I):
                    bad.append(f"{p.name}: {literal[:60]}")
        assert not bad, f"seeded query state: {bad}"

    def test_the_page_renders_no_tolerance_default_of_its_own(self):
        """Observed: tolerance_pct ?? 0.01 displayed a tolerance the backend
        never resolved. The value shown must be the value applied."""
        for p in self.PAGES:
            if not p.exists():
                continue
            assert "tolerance_pct ?? 0.01" not in _read(p)


# =====================================================================
# FAMILY 8 - PER-ENGINE ISOLATION
#
# Each engine resolves its own target from its own platform's
# deployment. Requoting another platform's view name is not a target.
# =====================================================================


class TestEngineIsolation:
    def test_no_engine_derives_a_view_from_another_platform(self):
        """Observed: the Databricks engine compiled Snowflake's database and
        schema in backticks, against an object that does not exist there."""
        engines = SRC / "sync" / "parity_engines"
        for p in engines.glob("*.py"):
            text = _read(p)
            assert "_resolve_default_view" not in text, f"{p.name} shares a cross-platform view"

    def test_every_engine_exposes_the_same_contract(self):
        from semabridge.sync.parity_engines import get_engine_adapter

        for name in ("snowflake", "databricks", "fabric"):
            a = get_engine_adapter(name, mode="live")
            assert a is not None, f"no adapter for {name}"
            for method in ("compile", "run", "is_configured"):
                assert hasattr(a, method), f"{name} is missing {method}"

    def test_an_unknown_engine_returns_no_adapter(self):
        from semabridge.sync.parity_engines import get_engine_adapter

        assert get_engine_adapter("oracle", mode="live") is None


# =====================================================================
# FAMILY 9 - COUNTS THAT MUST PARTITION
#
# Several screens showed counts that did not sum to their total:
# group badges summing to 12 under a 6 filter, 20 rows parsed with 0 in
# every bucket.
# =====================================================================


class TestCountsPartition:
    def test_a_verdict_set_covers_every_outcome(self):
        """Every result lands in exactly one verdict. A fifth state appearing
        without a home is how a row goes missing from a total."""
        assert {v.value for v in Verdict} == {
            "PASS",
            "FAIL",
            "ROWS_DIFFER",
            "NOT_COMPARABLE",
        }

    @pytest.mark.parametrize(
        "expected,actual,rows_e,rows_a",
        [
            (100, 100, None, None),
            (100, 200, None, None),
            (100, 100, 1, 30),
            (None, 100, None, None),
            (None, None, None, None),
        ],
    )
    def test_every_comparison_yields_exactly_one_verdict(self, expected, actual, rows_e, rows_a):
        c = compare_values(expected, actual, expected_row_count=rows_e, actual_row_count=rows_a)
        assert c.verdict in set(Verdict)


# =====================================================================
# FAMILY 10 - CONTRACT SHAPES
#
# A caller that reads the wrong field is how a real value became NULL on
# screen, so the shapes are asserted rather than assumed.
# =====================================================================


class TestResultShapes:
    def test_a_comparison_carries_what_a_reader_needs(self):
        c = compare_values(100.0, 101.0, tolerance_pct=0.5)
        for field in ("verdict", "expected", "actual", "reason"):
            assert hasattr(c, field), f"Comparison is missing {field}"

    def test_an_engine_result_carries_its_own_status_and_timing(self):
        r = classify_executed_value(
            platform="databricks",
            query_text="SELECT MEASURE(`m`) FROM `c`.`s`.`v`",
            rows=[{"m": 42}],
            raw_value=42,
            norm_value=Decimal("42"),
            execution_ms=99.5,
            columns=["m"],
        )
        for field in ("platform", "query_text", "status", "value", "execution_ms", "error"):
            assert hasattr(r, field), f"EngineResult is missing {field}"
        assert r.execution_ms == 99.5

    def test_compare_metric_execution_accepts_the_per_side_flags(self):
        """These parameters exist so a failure on one side is never reported
        as a numerical mismatch. A signature change would silently undo that."""
        sig = inspect.signature(compare_metric_execution)
        for param in (
            "source_executed",
            "target_executed",
            "source_error",
            "target_error",
            "not_comparable",
            "null_policy",
        ):
            assert param in sig.parameters, f"compare_metric_execution lost {param}"

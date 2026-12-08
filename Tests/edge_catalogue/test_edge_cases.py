"""Representative edge cases for CS-15 .. CS-20 using property selectors."""

from __future__ import annotations

import pytest

from Tests.edge_catalogue.conftest_edge import (
    assert_no_platform_literal,
    assert_partitions,
    skip_if_unavailable,
)


@skip_if_unavailable
def test_ai_08_governed_ratio_is_not_composed(ask_ai, ratio_metric):
    answer = ask_ai.ask(
        project_id=ratio_metric.project.project_id,
        question=ratio_metric.natural_language_question,
    )
    assert answer.status == "success"
    assert ratio_metric.target_name.upper() in (answer.generated_sql or "").upper(), (
        "the governed ratio was not used; the engine composed the answer from "
        f"components. SQL: {answer.generated_sql}"
    )
    for component in ratio_metric.component_metric_names:
        assert (answer.generated_sql or "").upper().count(component.upper()) == 0, (
            f"component {component!r} appears in the query for a governed ratio"
        )


@skip_if_unavailable
def test_ai_09_missing_governed_ratio_refuses_rather_than_composing(
    ask_ai, deployed_project, undeployed_ratio_question
):
    answer = ask_ai.ask(
        project_id=deployed_project.project_id, question=undeployed_ratio_question
    )
    assert answer.status == "refusal"
    assert answer.reason_code in {"UNKNOWN_METRIC", "UNANSWERABLE_METRIC"}
    assert answer.generated_sql is None


@skip_if_unavailable
def test_ai_17_metric_paired_with_unjoined_calendar_is_refused(
    ask_ai, plain_metric, unjoined_calendar
):
    answer = ask_ai.ask(
        project_id=plain_metric.project.project_id,
        question=f"{plain_metric.natural_language_name} by "
        f"{unjoined_calendar.target_form}",
    )
    assert answer.status == "refusal"
    assert answer.generated_sql is None
    assert plain_metric.owning_concept in (answer.reason_text or "")
    assert unjoined_calendar.concept in (answer.reason_text or "")


@skip_if_unavailable
def test_ai_23_absent_dialect_is_not_defaulted(ask_ai, undeployed_project):
    answer = ask_ai.ask(
        project_id=undeployed_project.project_id,
        question="any question",
        dialect=None,
    )
    assert answer.status in {"refusal", "metadata_unavailable"}
    assert answer.generated_sql is None
    assert_no_platform_literal(answer.reason_text)


@pytest.mark.parametrize("mode", ["refusal", "validation_failure", "metadata_unavailable"])
def test_ai_02_non_success_modes_carry_no_sql(ask_ai_response_factory, mode):
    with pytest.raises(ValueError):
        ask_ai_response_factory(status=mode, generated_sql="SELECT 1")


def test_ai_01_success_carries_no_reason_code(ask_ai_response_factory):
    with pytest.raises(ValueError):
        ask_ai_response_factory(status="success", reason_code="NO_DEPLOYED_VIEW")


@skip_if_unavailable
def test_ai_27_concurrent_identical_questions_execute_once(
    ask_ai, deployed_project, plain_metric, execution_log
):
    before = execution_log.count(deployed_project.project_id)
    ask_ai.ask_concurrently(
        project_id=deployed_project.project_id,
        question=plain_metric.natural_language_question,
        times=2,
    )
    assert execution_log.count(deployed_project.project_id) == before + 1


@skip_if_unavailable
def test_ai_33_injected_view_name_is_refused(ask_ai, deployed_project):
    answer = ask_ai.ask(
        project_id=deployed_project.project_id,
        question="any question",
        view_name=f"{deployed_project.view}; SELECT 1",
    )
    assert answer.status != "success"
    assert answer.generated_sql is None


@skip_if_unavailable
def test_mc_07_empty_target_view_is_no_value_not_zero(comparator, deployed_project, empty_view_metric):
    result = comparator.compare(
        project_id=deployed_project.project_id, metric=empty_view_metric.source_name
    )
    assert result.target.status == "NO_VALUE"
    assert result.target.value is None
    assert "no rows" in result.target.reason.lower()
    assert result.verdict == "NOT_COMPARABLE"


@skip_if_unavailable
def test_mc_09_both_null_one_because_placeholder_is_not_a_pass(comparator, placeholder_metric):
    result = comparator.compare(
        project_id=placeholder_metric.project.project_id,
        metric=placeholder_metric.source_name,
    )
    assert result.verdict == "NOT_COMPARABLE"
    assert result.verdict != "PASS"
    assert placeholder_metric.decline_reason in result.target.reason


@skip_if_unavailable
def test_mc_06_null_policy_does_not_apply_to_an_unexecuted_query(
    comparator, deployed_project, unreachable_target_metric
):
    result = comparator.compare(
        project_id=deployed_project.project_id,
        metric=unreachable_target_metric.source_name,
        null_policy="NULL_EQUALS_ZERO",
    )
    assert result.verdict == "NOT_COMPARABLE"
    assert result.target.value is None


@skip_if_unavailable
def test_mc_18_pass_on_an_advisory_metric_carries_the_advisory(comparator, advisory_metric):
    result = comparator.compare(
        project_id=advisory_metric.project.project_id,
        metric=advisory_metric.source_name,
    )
    if result.verdict == "PASS":
        assert result.has_translation_advisory is True
        assert advisory_metric.advisory_categories[0] in result.reason


@skip_if_unavailable
def test_mc_27_right_attribute_wrong_concept_is_refused(comparator, duplicated_attribute_name):
    a, b = duplicated_attribute_name[0], duplicated_attribute_name[1]
    a_attrs = {x.casefold() for x in comparator.concept_attributes(a.project.project_id, a.concept)}
    b_attrs = comparator.concept_attributes(a.project.project_id, b.concept)
    unique_on_b = next((x for x in b_attrs if x.casefold() not in a_attrs), None)
    if unique_on_b is None:
        pytest.skip(f"no subject: {b.concept} has no attribute absent from {a.concept}")
    crossed = f"{a.concept}.{unique_on_b}"
    with pytest.raises(ValueError) as exc:
        comparator.resolve_dimension(a.project.project_id, crossed)
    assert a.concept in str(exc.value)


@skip_if_unavailable
def test_mc_32_all_periods_empty_is_not_comparable(comparator, plain_metric, joined_calendar):
    result = comparator.time_window(
        project_id=plain_metric.project.project_id,
        metric=plain_metric.source_name,
        date_dimension=joined_calendar.target_form,
        granularity="MONTHLY",
        date_range=("1900-01-01", "1900-12-31"),
    )
    assert result.verdict == "NOT_COMPARABLE"
    assert_partitions(
        {
            "matched": result.matched,
            "differing": result.differing,
            "one_sided": result.one_sided,
            "empty": result.empty,
        },
        result.total_periods,
    )
    assert result.empty == result.total_periods


@skip_if_unavailable
def test_mc_35_granularity_reaches_the_query(comparator, plain_metric, joined_calendar):
    monthly = comparator.time_window(
        project_id=plain_metric.project.project_id,
        metric=plain_metric.source_name,
        date_dimension=joined_calendar.target_form,
        granularity="MONTHLY",
    )
    daily = comparator.time_window(
        project_id=plain_metric.project.project_id,
        metric=plain_metric.source_name,
        date_dimension=joined_calendar.target_form,
        granularity="DAILY",
    )
    assert monthly.total_periods < daily.total_periods
    assert monthly.total_periods <= 12 * joined_calendar.span_years + 1


@skip_if_unavailable
def test_mc_17_generated_metric_excluded_before_execution(comparator, generated_metric, execution_log):
    before = execution_log.total()
    result = comparator.compare(
        project_id=generated_metric.project.project_id,
        metric=generated_metric.source_name,
    )
    assert result.verdict == "EXCLUDED"
    assert execution_log.total() == before, "a query was sent for a generated metric"


@skip_if_unavailable
def test_br_06_lineage_source_claims_warehouse_only_when_read(blast_radius, deployed_project):
    before = blast_radius.trace(deployed_project.project_id, discovery_enabled=True)
    after = blast_radius.trace(deployed_project.project_id, discovery_enabled=False)
    assert "warehouse" in before.lineage_source
    assert "warehouse" not in after.lineage_source


@skip_if_unavailable
def test_br_09_every_empty_category_carries_its_own_reason(blast_radius, undeployed_project):
    report = blast_radius.trace(undeployed_project.project_id)
    for category, members in report.categories.items():
        if not members:
            assert report.empty_messages.get(category), (
                f"{category} is empty with no reason given"
            )


@skip_if_unavailable
def test_br_10_metric_name_in_two_domains_is_not_merged(blast_radius, duplicated_metric_name):
    subjects = duplicated_metric_name
    report = blast_radius.trace_federated(subjects[0].source_name)
    assert len(report.affected_metrics) >= len(subjects)
    keys = {(m.domain, m.name) for m in report.affected_metrics}
    assert len(keys) == len(report.affected_metrics)


@skip_if_unavailable
def test_bt_05_bi_truth_and_comparator_agree(bi_truth, comparator, plain_metric):
    a = comparator.compare(
        project_id=plain_metric.project.project_id, metric=plain_metric.source_name
    )
    b = bi_truth.evaluate(
        project_id=plain_metric.project.project_id, metric=plain_metric.source_name
    )
    assert a.verdict == b.verdict


@skip_if_unavailable
def test_bt_09_advisory_metric_fails_against_a_reviewed_fixture(bi_truth, advisory_metric):
    result = bi_truth.evaluate_against_fixture(
        project_id=advisory_metric.project.project_id,
        metric=advisory_metric.source_name,
    )
    assert result.verdict in {"FAIL", "NOT_COMPARABLE"}, (
        "a metric with a known unfaithful translation passed a reviewed fixture"
    )


@skip_if_unavailable
def test_xp_02_one_engine_without_a_value_is_never_a_clean_pass(
    cross_platform, multi_platform_model, partial_multi_platform_metric
):
    result = cross_platform.compare(
        model_id=multi_platform_model[0].model_id, metric=partial_multi_platform_metric.source_name
    )
    if result.compared_count == 0:
        assert result.verdict == "NOT_COMPARABLE"
    elif result.compared_count < result.requested_count:
        assert result.verdict != "PASS"
        assert "PARTIAL" in result.verdict or result.verdict == "NOT_DEPLOYED"


@skip_if_unavailable
def test_xp_06_a_data_difference_is_not_reported_as_a_definition_failure(
    cross_platform, multi_platform_model, partial_multi_platform_metric
):
    result = cross_platform.compare(
        model_id=multi_platform_model[0].model_id, metric=partial_multi_platform_metric.source_name
    )
    if result.verdict == "FAIL":
        assert result.row_counts_per_engine, (
            "a FAIL with no per-engine row counts cannot distinguish a definition "
            "difference from a data difference"
        )


@skip_if_unavailable
def test_xp_08_evidence_export_never_reads_as_a_clean_pass_on_a_partial_run(
    cross_platform, evidence, multi_platform_model, partial_multi_platform_metric
):
    result = cross_platform.compare(
        model_id=multi_platform_model[0].model_id, metric=partial_multi_platform_metric.source_name
    )
    if result.compared_count >= result.requested_count:
        pytest.skip("no subject: every engine returned a value")
    text = evidence.pdf_text(result.run_id)
    assert "PARTIAL" in text.upper() or "NOT_COMPARABLE" in text.upper()
    assert not _has_standalone_pass(text)


@skip_if_unavailable
def test_xp_14_each_engine_resolves_its_own_target(cross_platform, multi_platform_model):
    targets = cross_platform.resolve_targets(multi_platform_model[0].model_id)
    assert len({t.view for t in targets}) == len(targets)
    for t in targets:
        assert t.platform == t.resolved_from_platform


@skip_if_unavailable
def test_xp_24_two_deployments_of_one_object_cannot_both_be_current(repository, deployed_project):
    rows = repository.active_deployments(deployed_project.project_id)
    keyed = {}
    for r in rows:
        key = (r.account, r.database, r.schema, r.view, r.platform)
        keyed.setdefault(key, []).append(r)
    for key, group in keyed.items():
        assert len(group) == 1, f"{len(group)} current deployments for {key}"


def test_xc_05_every_orm_table_has_a_migration(orm_metadata, migration_chain):
    declared = set(orm_metadata.tables)
    migrated = migration_chain.tables_created()
    missing = sorted(declared - migrated)
    assert not missing, f"tables created only by create_all: {missing}"


def test_xc_06_migration_chain_has_exactly_one_head(migration_chain):
    heads = migration_chain.heads()
    assert len(heads) == 1, f"multiple heads: {heads}"


def test_xc_11_every_ontology_parses(ontology_store):
    assert ontology_store.load_errors == [], ontology_store.load_errors


def test_xc_12_a_failed_load_does_not_return_200(api_client, ontology_store_with_bad_file):
    response = api_client.get("/ontology/projects/health")
    assert response.status_code != 200
    assert response.json().get("load_errors")


def test_xc_09_ontology_round_trip_preserves_metric_flags(ontology_round_trip, any_metric):
    restored = ontology_round_trip(any_metric)
    assert restored.is_synthesized == any_metric.is_synthesized
    assert restored.advisory_categories == any_metric.advisory_categories
    assert restored.advisory_notes == any_metric.advisory_notes


def _has_standalone_pass(text: str) -> bool:
    import re

    return bool(re.search(r"(?<!PARTIAL )\bPASS\b", text.upper()))

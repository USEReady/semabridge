"""Tests for Metric Comparator, collision scoping, identical formulas, and preview exclusion."""

import pytest
from semabridge.governance.linter import SemanticLinter
from semabridge.ontology.federated_loader import FederatedOntologyLoader
from semabridge.ontology.models import DomainConcept, DomainMetric, DomainOntology, OntologyCollision
from semabridge.ontology.store import DomainOntologyStore
from semabridge.api.routers.governance_router import _resolve_project_allowed_domains


def test_identical_definitions_across_projects_are_info():
    """Identical formulas across domains yield collision with identical=True and severity='INFO'."""
    d1 = DomainOntology(
        domain="HR_A",
        id="hr_a",
        source_project_id="proj-hr",
        metrics=[DomainMetric(name="Headcount", sql_expression="COUNT(emp_id)", description="Total employees")],
    )
    d2 = DomainOntology(
        domain="HR_B",
        id="hr_b",
        source_project_id="proj-other",
        metrics=[DomainMetric(name="Headcount", sql_expression="count( emp_id )", description="Total staff")],
    )
    fed = FederatedOntologyLoader.merge_domains([d1, d2])
    cols = [c for c in fed.collisions if c.item_name == "Headcount"]
    assert len(cols) == 1
    col = cols[0]
    assert col.identical is True
    assert col.severity == "INFO"
    assert "identical formula" in col.message


def test_different_definitions_across_projects_are_error():
    """Different formulas across domains yield collision with identical=False and severity='ERROR'."""
    d1 = DomainOntology(
        domain="HR_A",
        id="hr_a",
        source_project_id="proj-hr",
        metrics=[DomainMetric(name="Headcount", sql_expression="COUNT(emp_id)")],
    )
    d2 = DomainOntology(
        domain="HR_B",
        id="hr_b",
        source_project_id="proj-other",
        metrics=[DomainMetric(name="Headcount", sql_expression="SUM(active_flag)")],
    )
    fed = FederatedOntologyLoader.merge_domains([d1, d2])
    cols = [c for c in fed.collisions if c.item_name == "Headcount"]
    assert len(cols) == 1
    col = cols[0]
    assert col.identical is False
    assert col.severity == "ERROR"


def test_proj_hr_scope_shows_no_collisions_involving_only_one_project_domain():
    """In project scope, collisions involving only 1 domain of the project are not flagged."""
    d_hr = DomainOntology(
        domain="HR_Domain",
        id="hr__human_resources_sample_pbix",
        source_project_id="proj-hr",
        metrics=[DomainMetric(name="Actives", sql_expression="COUNT(id)")],
    )
    d_other = DomainOntology(
        domain="Other_Domain",
        id="other__model",
        source_project_id="proj-other",
        metrics=[DomainMetric(name="Actives", sql_expression="SUM(active)")],
    )
    fed = FederatedOntologyLoader.merge_domains([d_hr, d_other])
    assert len(fed.collisions) >= 1

    linter = SemanticLinter()
    # Scoped to proj-hr allowed domains
    report = linter.lint_ontology(fed, allowed_domains=["HR_Domain", "hr__human_resources_sample_pbix"])
    col_issues = [i for i in report.issues if i.rule_id == "RULE_METRIC_COLLISION"]
    assert len(col_issues) == 0, "Cross-project collision involving only 1 proj-hr domain must not be reported in proj-hr scope"
    assert report.metrics_checked == 1, "Must return metrics_checked for proj-hr's domains"


def test_preview_dry_run_creates_no_ontology_domain(tmp_path):
    """Preview-* projects must never persist domain YAMLs to disk or record attachments."""
    store = DomainOntologyStore(storage_dir=tmp_path)
    dom = DomainOntology(
        domain="Preview Test Domain",
        id="preview_123456__sample",
        source_project_id="preview-123456",
        source_model_id="sample",
        metrics=[DomainMetric(name="M1", sql_expression="1")],
    )
    store.add_or_update_domain(dom, save_to_disk=True)
    store.attach_model_domain("preview-123456", "sample", dom.id)

    # Check disk
    yaml_files = list(tmp_path.glob("*.yaml"))
    assert len(yaml_files) == 0, f"Preview domain must not be written to disk: {yaml_files}"
    attachments = store.get_project_attachments("preview-123456")
    assert attachments == {"models": {}, "shared": []}, "Preview project must not be attached"


def test_project_with_metrics_never_shows_no_metrics_in_this_project():
    """Project with metrics resolves allowed domains and checks them."""
    allowed = _resolve_project_allowed_domains("proj-hr")
    assert allowed is not None
    assert any("hr" in str(a).lower() for a in allowed)

    from semabridge.ontology.store import ontology_store
    fed = ontology_store.get_federated_ontology()
    linter = SemanticLinter()
    report = linter.lint_ontology(fed, allowed_domains=allowed)
    assert report.metrics_checked > 0, "proj-hr has metrics, so metrics_checked must be > 0"


def test_attribute_collision_rule_emits_info_with_concepts():
    """QL-012 emits INFO for attributes shared across concepts and PASS for unique attributes."""
    from semabridge.ontology.models import DomainAttribute, DomainConcept

    dom = DomainOntology(
        domain="Demo_Domain",
        id="demo__sample",
        source_project_id="proj-demo",
        concepts=[
            DomainConcept(
                name="Concept A",
                logical_name="CONCEPT_A",
                attributes=[
                    DomainAttribute(name="SharedAttr", logical_name="SHARED_ATTR", data_type="STRING"),
                    DomainAttribute(name="UniqueA", logical_name="UNIQUE_A", data_type="STRING"),
                ],
            ),
            DomainConcept(
                name="Concept B",
                logical_name="CONCEPT_B",
                attributes=[
                    DomainAttribute(name="SharedAttr", logical_name="SHARED_ATTR", data_type="STRING"),
                ],
            ),
        ],
    )
    fed = FederatedOntologyLoader.merge_domains([dom])
    report = SemanticLinter().lint_ontology(fed, allowed_domains=["Demo_Domain", "demo__sample"])

    ql12_issues = [i for i in report.issues if i.rule_code == "QL-012"]
    assert len(ql12_issues) == 1
    assert ql12_issues[0].severity == "INFO"
    assert ql12_issues[0].object_name == "SharedAttr"
    assert ql12_issues[0].affected_objects == ["Concept A", "Concept B"]

    ql12_passed = [p for p in report.passed_checks if p.rule_code == "QL-012"]
    assert any(p.object_name == "Concept A.UniqueA" for p in ql12_passed)

    ql12_rb = next(b for b in report.rule_breakdown if b["rule_code"] == "QL-012")
    assert ql12_rb["category"] == "info"
    assert ql12_rb["granularity"] == "per_attribute"
    assert ql12_rb["objects_inspected"] == 3
    assert ql12_rb["unique_objects"] == 1
    assert ql12_rb["objects_with_collisions"] == 2
    assert "failed_objects" not in ql12_rb
    assert "fail_share_pct" not in ql12_rb
    assert "pass_rate_pct" not in ql12_rb
    assert ql12_rb["included_in_score"] is False


def test_resolve_pbi_measure_and_dimensions_keys_by_concept_and_attribute():
    """Dimension lookup resolves by (concept, attribute) and disambiguates metric vs attribute."""
    from unittest.mock import patch
    from semabridge.ontology.models import DomainAttribute, DomainConcept
    from semabridge.api.routers.reconciliation_router import resolve_pbi_measure_and_dimensions

    dom = DomainOntology(
        domain="Demo_Domain",
        id="demo__sample",
        source_project_id="proj-demo",
        metrics=[DomainMetric(name="AMOUNT", logical_name="Amount", label="Amount", dax_expression="SUM(Fact[Amount])")],
        concepts=[
            DomainConcept(
                name="Cal One",
                logical_name="CAL_ONE",
                attributes=[DomainAttribute(name="Period", logical_name="PERIOD", data_type="STRING")],
            ),
            DomainConcept(
                name="Cal Two",
                logical_name="CAL_TWO",
                attributes=[DomainAttribute(name="Period", logical_name="PERIOD", data_type="STRING")],
            ),
            DomainConcept(
                name="Fact",
                logical_name="FACT",
                attributes=[DomainAttribute(name="Amount", logical_name="AMOUNT", data_type="NUMBER")],
            ),
        ],
    )
    with patch("semabridge.api.routers.reconciliation_router._get_project_domains_for_validation", return_value=[dom]):
        measure, dims, _ = resolve_pbi_measure_and_dimensions(
            "proj-demo",
            "AMOUNT",
            ["CAL_ONE.PERIOD", "CAL_TWO.PERIOD", "FACT.AMOUNT"],
        )

    assert measure == "Amount"
    assert dims == ["'Cal One'[Period]", "'Cal Two'[Period]", "'Fact'[Amount]"]


def test_resolve_pbi_measure_and_dimensions_refuses_unknown_concept_or_attribute():
    """Unknown concept, unknown attribute, and unqualified dimension must raise ValueError."""
    import pytest
    from unittest.mock import patch
    from semabridge.ontology.models import DomainAttribute, DomainConcept
    from semabridge.api.routers.reconciliation_router import resolve_pbi_measure_and_dimensions

    dom = DomainOntology(
        domain="Demo_Domain",
        id="demo__sample",
        source_project_id="proj-demo",
        concepts=[
            DomainConcept(
                name="Fact A",
                logical_name="FACT_A",
                attributes=[DomainAttribute(name="Dim One", logical_name="DIM_ONE", data_type="STRING")],
            ),
        ],
    )
    with patch("semabridge.api.routers.reconciliation_router._get_project_domains_for_validation", return_value=[dom]):
        with pytest.raises(ValueError, match="Unknown concept"):
            resolve_pbi_measure_and_dimensions("proj-demo", "M1", ["MISSING_CONCEPT.DIM_ONE"])
        with pytest.raises(ValueError, match="Unknown attribute"):
            resolve_pbi_measure_and_dimensions("proj-demo", "M1", ["FACT_A.MISSING_ATTR"])
        with pytest.raises(ValueError, match="concept-qualified"):
            resolve_pbi_measure_and_dimensions("proj-demo", "M1", ["DIM_ONE"])


def test_validate_metric_dimension_pairing_refuses_cross_fact_calendar_mispairing():
    """Metric on Fact A paired with Fact B's calendar must be refused before query execution."""
    import pytest
    from unittest.mock import patch
    from semabridge.ontology.models import CardinalityType, DomainAttribute, DomainConcept, DomainRelationship
    from semabridge.api.routers.reconciliation_router import validate_metric_dimension_pairing

    dom = DomainOntology(
        domain="Demo_Domain",
        id="demo__sample",
        source_project_id="proj-demo",
        metrics=[
            DomainMetric(name="METRIC_A", concept="Fact A", sql_expression="COUNT(1)"),
            DomainMetric(name="METRIC_B", concept="Fact B", sql_expression="COUNT(1)"),
        ],
        concepts=[
            DomainConcept(name="Fact A", logical_name="FACT_A", attributes=[]),
            DomainConcept(name="Fact B", logical_name="FACT_B", attributes=[]),
            DomainConcept(name="Shared Dim", logical_name="SHARED_DIM", attributes=[]),
            DomainConcept(name="Cal A", logical_name="CAL_A", attributes=[DomainAttribute(name="Month", logical_name="MONTH", data_type="STRING")]),
            DomainConcept(name="Cal B", logical_name="CAL_B", attributes=[DomainAttribute(name="Month", logical_name="MONTH", data_type="STRING")]),
        ],
        relationships=[
            DomainRelationship(name="r1", from_concept="Fact A", to_concept="Shared Dim", cardinality=CardinalityType.MANY_TO_ONE, is_active=True),
            DomainRelationship(name="r2", from_concept="Fact B", to_concept="Shared Dim", cardinality=CardinalityType.MANY_TO_ONE, is_active=True),
            DomainRelationship(name="r3", from_concept="Fact A", to_concept="Cal A", cardinality=CardinalityType.MANY_TO_ONE, is_active=True),
            DomainRelationship(name="r4", from_concept="Fact B", to_concept="Cal B", cardinality=CardinalityType.MANY_TO_ONE, is_active=True),
        ],
    )
    with patch("semabridge.api.routers.reconciliation_router._get_project_domains_for_validation", return_value=[dom]):
        # Valid pairings pass
        validate_metric_dimension_pairing("proj-demo", "METRIC_A", ["CAL_A.MONTH", "SHARED_DIM.K"])
        validate_metric_dimension_pairing("proj-demo", "METRIC_B", ["CAL_B.MONTH", "SHARED_DIM.K"])
        # Cross-fact mispairings refuse
        with pytest.raises(ValueError, match="does not join"):
            validate_metric_dimension_pairing("proj-demo", "METRIC_A", ["CAL_B.MONTH"])
        with pytest.raises(ValueError, match="does not join"):
            validate_metric_dimension_pairing("proj-demo", "METRIC_B", ["CAL_A.MONTH"])


def test_resolve_pbi_measure_and_dimensions_refuses_ambiguous_collision():
    """Overlapping source/logical names inside concept_map or attr_map must raise ValueError with candidates."""
    import pytest
    from unittest.mock import patch
    from semabridge.ontology.models import DomainAttribute, DomainConcept
    from semabridge.api.routers.reconciliation_router import resolve_pbi_measure_and_dimensions

    dom = DomainOntology(
        domain="Demo_Domain",
        id="demo__sample",
        source_project_id="proj-demo",
        concepts=[
            DomainConcept(
                name="Fact A",
                logical_name="FACT_A",
                attributes=[
                    DomainAttribute(name="Attr One", logical_name="COL_ALIAS", data_type="STRING"),
                    DomainAttribute(name="COL_ALIAS", logical_name="COL_ALIAS_TWO", data_type="STRING"),
                ],
            ),
            DomainConcept(
                name="Fact B",
                logical_name="CONCEPT_ALIAS",
                attributes=[DomainAttribute(name="Dim X", logical_name="DIM_X", data_type="STRING")],
            ),
            DomainConcept(
                name="CONCEPT_ALIAS",
                logical_name="CONCEPT_ALIAS_TWO",
                attributes=[DomainAttribute(name="Dim Y", logical_name="DIM_Y", data_type="STRING")],
            ),
        ],
    )
    with patch("semabridge.api.routers.reconciliation_router._get_project_domains_for_validation", return_value=[dom]):
        with pytest.raises(ValueError, match="Ambiguous attribute"):
            resolve_pbi_measure_and_dimensions("proj-demo", "M1", ["FACT_A.COL_ALIAS"])
        with pytest.raises(ValueError, match="Ambiguous concept"):
            resolve_pbi_measure_and_dimensions("proj-demo", "M1", ["CONCEPT_ALIAS.DIM_X"])


def test_validate_metric_dimension_pairing_userelationship_many_to_many_and_inferred_concept():
    """USERELATIONSHIP activates inactive edges, MANY_TO_MANY bridges traverse, and missing concept infers from SQL/DAX."""
    from unittest.mock import patch
    from semabridge.ontology.models import CardinalityType, DomainAttribute, DomainConcept, DomainRelationship
    from semabridge.api.routers.reconciliation_router import validate_metric_dimension_pairing

    dom = DomainOntology(
        domain="Demo_Domain",
        id="demo__sample",
        source_project_id="proj-demo",
        metrics=[
            DomainMetric(
                name="INACTIVE_ROLE_METRIC",
                concept="Fact A",
                dax_expression="CALCULATE(SUM('Fact A'[Amt]), USERELATIONSHIP('Fact A'[AltDate], 'Cal Alt'[Date]))",
                sql_expression="SUM(FACT_A.AMT)",
            ),
            DomainMetric(
                name="INFERRED_METRIC",
                concept=None,
                dax_expression="SUM('Fact A'[Amt])",
                sql_expression="SUM(FACT_A.AMT)",
            ),
        ],
        concepts=[
            DomainConcept(name="Fact A", logical_name="FACT_A", attributes=[]),
            DomainConcept(name="Cal Alt", logical_name="CAL_ALT", attributes=[DomainAttribute(name="Month", logical_name="MONTH", data_type="STRING")]),
            DomainConcept(name="Bridge", logical_name="BRIDGE", attributes=[]),
            DomainConcept(name="Dim Via Bridge", logical_name="DIM_VIA_BRIDGE", attributes=[DomainAttribute(name="Code", logical_name="CODE", data_type="STRING")]),
        ],
        relationships=[
            DomainRelationship(name="r_inactive", from_concept="Fact A", to_concept="Cal Alt", cardinality=CardinalityType.MANY_TO_ONE, is_active=False),
            DomainRelationship(name="r_m2m", from_concept="Bridge", to_concept="Fact A", cardinality=CardinalityType.MANY_TO_MANY, is_active=True),
            DomainRelationship(name="r_bridge_dim", from_concept="Bridge", to_concept="Dim Via Bridge", cardinality=CardinalityType.MANY_TO_ONE, is_active=True),
        ],
    )
    with patch("semabridge.api.routers.reconciliation_router._get_project_domains_for_validation", return_value=[dom]):
        # Inactive role activated by USERELATIONSHIP
        validate_metric_dimension_pairing("proj-demo", "INACTIVE_ROLE_METRIC", ["CAL_ALT.MONTH"])
        # Bridge reached in reverse via MANY_TO_MANY + inferred concept when m.concept is None
        validate_metric_dimension_pairing("proj-demo", "INFERRED_METRIC", ["DIM_VIA_BRIDGE.CODE"])


def test_find_matching_verified_query_withholds_when_deployment_superseded():
    """Certified queries bound to a superseded deployment must be withheld from reuse."""
    from unittest.mock import MagicMock, patch
    from semabridge.ai.verified_queries_service import find_matching_verified_query

    fake_items = [{
        "id": "vq1",
        "name": "vq_sample",
        "question": "sample question",
        "sql": "SELECT 1",
        "view_name": "DB.SCH.OLD_VIEW",
        "target": "SNOWFLAKE",
    }]
    fake_repo = MagicMock()
    fake_repo.list_project_deployments.return_value = [
        {"semantic_view": "DB.SCH.NEW_VIEW", "view": "NEW_VIEW", "snapshot_id": "snap-2", "is_latest": True},
    ]
    with patch("semabridge.ai.verified_queries_service.list_verified_queries_for_project", return_value=fake_items), \
         patch("semabridge.repository.model_repository.ModelRepository", return_value=fake_repo):
        res = find_matching_verified_query("proj-demo", "sample question", target="SNOWFLAKE")

    assert res is not None
    assert res.get("_withheld") is True
    assert "superseded" in (res.get("reason") or "").lower()

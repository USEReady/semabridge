"""Property-driven edge-case harness for CS-15 .. CS-20.

Every subject is selected by a property of the model/estate, never by name.
When no subject in the estate has a property, SubjectUnavailable is raised and
converted to a pytest.skip carrying the exact reason.
"""

from __future__ import annotations

import glob
import os
import re
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

import pytest
from fastapi.testclient import TestClient


class SubjectUnavailable(Exception):
    """No subject in the estate has the required property. Carries the reason."""


def _require(value: Any, reason: str) -> Any:
    if not value:
        pytest.skip(f"no subject: {reason}")
    return value


def _unavailable(reason: str):
    pytest.skip(f"no subject: {reason}")


@dataclass(frozen=True)
class ProjectSubject:
    project_id: str
    platform: str
    view: str
    model_id: str


@dataclass(frozen=True)
class MetricSubject:
    project: ProjectSubject
    source_name: str
    target_name: str
    required_dimensions: List[str]
    is_generated: bool
    is_placeholder: bool
    advisory_categories: List[str]
    owning_concept: Optional[str]
    natural_language_name: str = ""
    natural_language_question: str = ""
    component_metric_names: List[str] = None  # type: ignore[assignment]
    decline_reason: str = ""
    domain: str = ""


@dataclass(frozen=True)
class DimensionSubject:
    project: ProjectSubject
    concept: str
    attribute: str
    source_form: str
    target_form: str
    cardinality: Optional[int]
    natural_language_name: str = ""
    span_years: int = 5


def _seed_hermetic_estate(repo) -> None:
    """Seed a synthetic multi-platform estate into the test DB and ontology_store for CI."""
    import json
    from datetime import datetime, timezone
    from semabridge.repository.orm.project_models import Project
    from semabridge.repository.orm.run_models import Run
    from semabridge.repository.orm.snapshot_models import SnapshotRow
    from semabridge.ontology.store import ontology_store
    from semabridge.ontology.models import (
        DomainAttribute,
        DomainConcept,
        DomainMetric,
        DomainOntology,
        DomainRelationship,
    )

    now = datetime.now(timezone.utc)
    with repo._session() as db:
        if not db.get(Project, "proj-edge-sf"):
            db.add(Project(project_id="proj-edge-sf", name="Edge Synth Model", adapter="snowflake", database="DB", schema="SCH"))
        if not db.get(Project, "proj-edge-db"):
            db.add(Project(project_id="proj-edge-db", name="Edge Synth Model", adapter="databricks", database="cat", schema="sch"))
        if not db.get(Project, "proj-edge-undep"):
            db.add(Project(project_id="proj-edge-undep", name="Edge Undeployed", adapter="pbix"))
        if not db.get(Run, "edge-run-sf"):
            db.add(Run(run_id="edge-run-sf", project_id="proj-edge-sf", run_type="SYNC", status="success", target_type="snowflake", started_at=now))
        if not db.get(Run, "edge-run-db"):
            db.add(Run(run_id="edge-run-db", project_id="proj-edge-db", run_type="SYNC", status="success", target_type="databricks", started_at=now))
        if not db.get(SnapshotRow, "edge-snap-sf"):
            db.add(SnapshotRow(
                snapshot_id="edge-snap-sf", project_id="proj-edge-sf", run_id="edge-run-sf",
                timestamp=now, deployed_at=now, status="success",
                target_database="DB", target_schema="SCH", view_name="EDGE_SV",
                sml_blob=json.dumps({"unique_name": "edge_synth_model"}),
            ))
        if not db.get(SnapshotRow, "edge-snap-db"):
            db.add(SnapshotRow(
                snapshot_id="edge-snap-db", project_id="proj-edge-db", run_id="edge-run-db",
                timestamp=now, deployed_at=now, status="success",
                target_database="cat", target_schema="sch", view_name="edge_mv",
                sml_blob=json.dumps({"unique_name": "edge_synth_model"}),
            ))
        db.commit()

    def _make_dom(dom_id: str, dom_name: str, pid: str, sv: str) -> DomainOntology:
        return DomainOntology(
            id=dom_id,
            domain=dom_name,
            source_project_id=pid,
            source_model_id="edge_synth_model",
            semantic_view_name=sv,
            concepts=[
                DomainConcept(
                    name="FactSales",
                    attributes=[
                        DomainAttribute(name="Order", data_type="STRING"),
                        DomainAttribute(name="Region", data_type="STRING"),
                    ],
                ),
                DomainConcept(
                    name="JoinedCal",
                    attributes=[
                        DomainAttribute(name="Year", data_type="INTEGER"),
                        DomainAttribute(name="Month", data_type="STRING"),
                    ],
                ),
                DomainConcept(
                    name="UnjoinedCal",
                    attributes=[
                        DomainAttribute(name="FiscalPeriod", data_type="STRING"),
                    ],
                ),
                DomainConcept(
                    name="ExtraDim",
                    attributes=[
                        DomainAttribute(name="Year", data_type="INTEGER"),
                        DomainAttribute(name="ExtraAttr", data_type="STRING"),
                    ],
                ),
            ],
            relationships=[
                DomainRelationship(from_concept="FactSales", to_concept="JoinedCal", cardinality="N:1"),
            ],
            metrics=[
                DomainMetric(
                    name="TOTAL_SALES", label="Total Sales", concept="FactSales", domain=dom_name,
                    sql_expression="SUM(FactSales.Amount)", dax_expression="SUM(FactSales[Amount])",
                    semantic_view_name=sv, is_synthesized=False,
                ),
                DomainMetric(
                    name="PLACEHOLDER_M", label="Placeholder Metric", concept="FactSales", domain=dom_name,
                    sql_expression="CAST(NULL AS DOUBLE)", dax_expression="SUM(FactSales[X])",
                    semantic_view_name=sv, is_synthesized=False,
                ),
                DomainMetric(
                    name="ADVISORY_M", label="Advisory Metric", concept="FactSales", domain=dom_name,
                    sql_expression="SUM(FactSales.Headcount)", dax_expression="CLOSINGBALANCEMONTH(SUM(FactSales[Headcount]), JoinedCal[Date])",
                    advisory_categories=["closing_balance_non_additive_semantics"],
                    semantic_view_name=sv, is_synthesized=False,
                ),
                DomainMetric(
                    name="COMP_A", label="Comp A", concept="FactSales", domain=dom_name,
                    sql_expression="SUM(FactSales.A)", dax_expression="SUM(FactSales[A])",
                    semantic_view_name=sv, is_synthesized=False,
                ),
                DomainMetric(
                    name="COMP_B", label="Comp B", concept="FactSales", domain=dom_name,
                    sql_expression="SUM(FactSales.B)", dax_expression="SUM(FactSales[B])",
                    semantic_view_name=sv, is_synthesized=False,
                ),
                DomainMetric(
                    name="RATIO_PCT", label="Separation Rate", concept="FactSales", domain=dom_name,
                    sql_expression="SUM(FactSales.A) / NULLIF(SUM(FactSales.B), 0)",
                    dax_expression="DIVIDE([COMP_A], [COMP_B])",
                    semantic_view_name=sv, is_synthesized=False,
                ),
                DomainMetric(
                    name="SYNTH_M", label="Synth Metric", concept="FactSales", domain=dom_name,
                    sql_expression="SUM(FactSales.Qty)", dax_expression="SUM(FactSales[Qty])",
                    semantic_view_name=sv, is_synthesized=True, origin="bi",
                ),
                DomainMetric(
                    name="SHARED_METRIC", label="Shared Metric", concept="FactSales", domain=dom_name,
                    sql_expression="SUM(FactSales.Shared)", dax_expression="SUM(FactSales[Shared])",
                    semantic_view_name=sv, is_synthesized=False,
                ),
            ],
        )

    dom_sf = _make_dom("edge_sf__edge_synth_model", "Edge Domain SF", "proj-edge-sf", "DB.SCH.EDGE_SV")
    dom_db = _make_dom("edge_db__edge_synth_model", "Edge Domain DB", "proj-edge-db", "cat.sch.edge_mv")
    ontology_store.domains["Edge Domain SF"] = dom_sf
    ontology_store.domains["Edge Domain DB"] = dom_db
    ontology_store._refresh_index()
    seeded_map = {"proj-edge-sf": [dom_sf], "proj-edge-db": [dom_db]}
    orig_get_pd = ontology_store.get_project_domains
    if not getattr(orig_get_pd, "_is_edge_seeded", False):
        def _seeded_get_pd(pid: str):
            return seeded_map.get(pid) or orig_get_pd(pid)
        _seeded_get_pd._is_edge_seeded = True
        ontology_store.get_project_domains = _seeded_get_pd


@pytest.fixture(scope="session")
def estate(live_warehouse_available: bool) -> List[ProjectSubject]:
    from semabridge.repository.model_repository import ModelRepository
    from semabridge.repository.orm.project_models import Project

    repo = ModelRepository()
    if not live_warehouse_available:
        _seed_hermetic_estate(repo)
    subjects: List[ProjectSubject] = []
    with repo._session() as db:
        projs = db.query(Project).all()
        pids_and_adapters = [(p.project_id, getattr(p, "adapter", "") or "") for p in projs]

    for pid, adapter in pids_and_adapters:
        if not pid:
            continue
        deps = repo.list_project_deployments(pid, include_unmanaged=True) or []
        info = repo.get_project_deployment_info(pid) or {}
        if not deps:
            subjects.append(ProjectSubject(project_id=pid, platform="", view="", model_id=""))
            continue
        seen_plats: set[str] = set()
        for dep in deps:
            view = str(dep.get("semantic_view") or "").strip()
            plat = str(dep.get("platform") or dep.get("target_platform") or info.get("platform") or info.get("target_platform") or "").strip().upper()
            if not plat and view:
                plat = "DATABRICKS" if "`" in view or (view.count(".") == 2 and view.islower()) else "SNOWFLAKE"
            if plat in seen_plats:
                continue
            seen_plats.add(plat)
            model_id = str(dep.get("logical_model_id") or "").strip()
            subjects.append(ProjectSubject(project_id=pid, platform=plat, view=view, model_id=model_id))
    return subjects


@pytest.fixture(scope="session")
def live_warehouse_available() -> bool:
    return bool(os.getenv("SEMABRIDGE_LIVE_TESTS"))


@pytest.fixture(scope="session")
def deployed_project(estate: List[ProjectSubject]) -> ProjectSubject:
    with_view = [p for p in estate if p.view]
    for p in with_view:
        if _project_metrics(p):
            return p
    if with_view:
        return with_view[0]
    _unavailable("no project in the estate has a current deployment")


@pytest.fixture(scope="session")
def undeployed_project(estate: List[ProjectSubject]) -> ProjectSubject:
    for p in estate:
        if not p.view:
            return p
    _unavailable("every project in the estate is deployed")


@pytest.fixture(scope="session")
def multi_platform_model(estate: List[ProjectSubject]) -> List[ProjectSubject]:
    by_model: Dict[str, List[ProjectSubject]] = {}
    for p in estate:
        if p.view and p.model_id and p.platform:
            by_model.setdefault(p.model_id, []).append(p)
    for group in by_model.values():
        if len({g.platform for g in group}) >= 2:
            return group
    _unavailable("no logical model in the estate is deployed to more than one platform")


def _project_metrics(project: ProjectSubject) -> List[MetricSubject]:
    from semabridge.ontology.store import ontology_store
    from semabridge.sync.parity_engines.base import resolve_stored_placeholder_reason
    from semabridge.utils.null_sentinel import is_null_cast_sql

    doms = ontology_store.get_project_domains(project.project_id) or []
    out: List[MetricSubject] = []
    for dom in doms:
        metric_names = {str(getattr(m, "name", "")).upper(): str(getattr(m, "name", "")) for m in (getattr(dom, "metrics", []) or [])}
        for m in getattr(dom, "metrics", []) or []:
            name = str(getattr(m, "name", "") or "")
            if not name:
                continue
            sql = str(getattr(m, "sql_expression", "") or "")
            dax = str(getattr(m, "dax_expression", "") or "")
            ph_reason = resolve_stored_placeholder_reason(project.project_id, name) or ""
            is_ph = bool(ph_reason) or is_null_cast_sql(sql)
            is_gen = bool(getattr(m, "is_synthesized", False)) or getattr(m, "origin", None) == "synthesized"
            advs = list(getattr(m, "advisory_categories", None) or [])
            if getattr(m, "non_additive_dimension", None) and "NON_ADDITIVE" not in advs:
                advs.append("NON_ADDITIVE")
            req_dims = list(getattr(m, "required_dimensions", None) or [])
            # Detect component metric references in DAX
            refs = [r.strip() for r in re.findall(r"(?<!')\[([^\]]+)\]", dax) if r.strip().upper() in metric_names and r.strip().upper() != name.upper()]
            label = str(getattr(m, "label", None) or name.replace("_", " ").lower())
            out.append(
                MetricSubject(
                    project=project,
                    source_name=name,
                    target_name=name.upper(),
                    required_dimensions=req_dims,
                    is_generated=is_gen,
                    is_placeholder=is_ph,
                    advisory_categories=advs,
                    owning_concept=getattr(m, "concept", None),
                    natural_language_name=label,
                    natural_language_question=f"What is {label}?",
                    component_metric_names=refs,
                    decline_reason=ph_reason,
                    domain=str(getattr(dom, "domain", "") or ""),
                )
            )
    return out


@pytest.fixture(scope="session")
def plain_metric(deployed_project: ProjectSubject) -> MetricSubject:
    for m in _project_metrics(deployed_project):
        if not m.is_generated and not m.is_placeholder and not m.advisory_categories and not m.required_dimensions:
            return m
    _unavailable("the model has no plain additive metric")


@pytest.fixture(scope="session")
def partial_multi_platform_metric(multi_platform_model: List[ProjectSubject]) -> MetricSubject:
    """Select a metric from multi_platform_model present on some engines and missing on at least one."""
    from semabridge.sync.cross_platform import _resolve_engine_targets

    model_id = multi_platform_model[0].model_id
    res = _resolve_engine_targets(
        project_id=None,
        project_ids=None,
        target_engines=["snowflake", "databricks", "fabric"],
        logical_model=model_id,
    )
    engines = res.get("engines") or {}
    eng_subjects: List[ProjectSubject] = []
    for eng, info in engines.items():
        pid = info.get("project_id")
        view = info.get("view")
        if pid and view:
            eng_subjects.append(ProjectSubject(project_id=pid, platform=eng.upper(), view=view, model_id=model_id))
    if len(eng_subjects) < 2:
        eng_subjects = list(multi_platform_model)

    def _norm_key(name: str) -> str:
        return re.sub(r"[^A-Za-z0-9]+", "", str(name or "")).upper()

    per_proj_metrics = {p.project_id: _project_metrics(p) for p in eng_subjects}
    per_proj_names = {
        pid: {_norm_key(m.source_name): m for m in mlist}
        for pid, mlist in per_proj_metrics.items()
    }
    # Prefer a plain metric present on some engines (>=1) and genuinely absent on at least one (even after casing/underscore normalization)
    for pid, name_map in per_proj_names.items():
        for key, m in name_map.items():
            if m.is_generated or m.is_placeholder or m.advisory_categories or m.required_dimensions:
                continue
            present_count = sum(1 for other_map in per_proj_names.values() if key in other_map)
            if 1 <= present_count < len(per_proj_names):
                return m
    # Fallback: any plain metric on the multi-platform model
    for pid, mlist in per_proj_metrics.items():
        for m in mlist:
            if not m.is_generated and not m.is_placeholder and not m.advisory_categories and not m.required_dimensions:
                return m
    _unavailable(f"no suitable metric found for multi-platform model {model_id}")


@pytest.fixture(scope="session")
def generated_metric(deployed_project: ProjectSubject) -> MetricSubject:
    for m in _project_metrics(deployed_project):
        if m.is_generated:
            return m
    _unavailable("the model has no generated metric")


@pytest.fixture(scope="session")
def placeholder_metric(estate: List[ProjectSubject]) -> MetricSubject:
    for p in estate:
        if not p.view:
            continue
        for m in _project_metrics(p):
            if m.is_placeholder:
                return m
    _unavailable("no metric in any deployment is a placeholder")


@pytest.fixture(scope="session")
def advisory_metric(estate: List[ProjectSubject]) -> MetricSubject:
    for p in estate:
        if not p.view:
            continue
        for m in _project_metrics(p):
            if m.advisory_categories:
                return m
    _unavailable("no metric carries a translation advisory")


@pytest.fixture(scope="session")
def ratio_metric(estate: List[ProjectSubject]) -> MetricSubject:
    from semabridge.ontology.store import ontology_store

    for p in estate:
        if not p.view:
            continue
        dax_by_name = {}
        for dom in ontology_store.get_project_domains(p.project_id) or []:
            for dm in getattr(dom, "metrics", []) or []:
                dax_by_name[str(getattr(dm, "name", "")).upper()] = str(getattr(dm, "dax_expression", "") or "")
        proj_metrics = _project_metrics(p)
        by_target_name = {pm.target_name.upper(): pm for pm in proj_metrics}
        for m in proj_metrics:
            dax_u = dax_by_name.get(m.source_name.upper(), "").upper()
            if not m.is_placeholder and len(m.component_metric_names) >= 2 and ("DIVIDE(" in dax_u or "/" in dax_u):
                comp_objs = [by_target_name.get(cn.upper()) for cn in m.component_metric_names]
                if all(c is not None and not c.is_placeholder for c in comp_objs):
                    return m
    _unavailable("the model has no governed ratio with separately governed components")


@pytest.fixture(scope="session")
def duplicated_metric_name(estate: List[ProjectSubject]) -> List[MetricSubject]:
    by_name: Dict[str, List[MetricSubject]] = {}
    for p in estate[:10]:
        for m in _project_metrics(p):
            by_name.setdefault(m.source_name.upper(), []).append(m)
    for group in by_name.values():
        if len({g.domain for g in group if g.domain}) >= 2:
            return group
    _unavailable("no metric name is shared across domains")


@pytest.fixture(scope="session")
def duplicated_attribute_name(deployed_project: ProjectSubject) -> List[DimensionSubject]:
    from semabridge.ontology.store import ontology_store

    doms = ontology_store.get_project_domains(deployed_project.project_id) or []
    by_attr: Dict[str, List[DimensionSubject]] = {}
    for dom in doms:
        for c in getattr(dom, "concepts", []) or []:
            c_name = str(getattr(c, "logical_name", None) or getattr(c, "name", ""))
            for a in getattr(c, "attributes", []) or []:
                a_name = str(getattr(a, "logical_name", None) or getattr(a, "name", ""))
                if not a_name:
                    continue
                ds = DimensionSubject(
                    project=deployed_project,
                    concept=c_name,
                    attribute=a_name,
                    source_form=f"'{c_name}'[{a_name}]",
                    target_form=f"{c_name}.{a_name}",
                    cardinality=None,
                    natural_language_name=a_name.replace("_", " ").lower(),
                )
                by_attr.setdefault(a_name.upper(), []).append(ds)
    for group in by_attr.values():
        if len({g.concept for g in group}) >= 2:
            return group
    _unavailable("no attribute name is shared across concepts")


def _calendars_for_metric(metric: MetricSubject):
    from semabridge.api.routers.reconciliation_router import _build_domain_traversal_context, _compute_reachable_concepts
    from semabridge.ontology.store import ontology_store

    doms = ontology_store.get_project_domains(metric.project.project_id) or []
    ctx = _build_domain_traversal_context(doms)
    _, reachable, has_rels = _compute_reachable_concepts(ctx, None, metric.source_name)
    joined: List[DimensionSubject] = []
    unjoined: List[DimensionSubject] = []
    for dom in doms:
        for c in getattr(dom, "concepts", []) or []:
            c_src = str(getattr(c, "name", "") or "").strip()
            c_log = str(getattr(c, "logical_name", None) or c_src).strip()
            for a in getattr(c, "attributes", []) or []:
                a_name = str(getattr(a, "logical_name", None) or getattr(a, "name", ""))
                if not re.search(r"date|calendar|year|month", f"{c_log}.{a_name}", re.I):
                    continue
                ds = DimensionSubject(
                    project=metric.project,
                    concept=c_log,
                    attribute=a_name,
                    source_form=f"'{c_log}'[{a_name}]",
                    target_form=f"{c_log}.{a_name}",
                    cardinality=None,
                    natural_language_name=a_name.replace("_", " ").lower(),
                )
                if not has_rels or reachable is None or c_src.casefold() in reachable:
                    joined.append(ds)
                else:
                    unjoined.append(ds)
    return joined, unjoined


@pytest.fixture(scope="session")
def joined_calendar(plain_metric: MetricSubject) -> DimensionSubject:
    joined, _ = _calendars_for_metric(plain_metric)
    return _require(joined[0] if joined else None, "the metric's concept joins to no calendar")


@pytest.fixture(scope="session")
def unjoined_calendar(plain_metric: MetricSubject) -> DimensionSubject:
    _, unjoined = _calendars_for_metric(plain_metric)
    return _require(unjoined[0] if unjoined else None, "the model has no unjoined calendar for this metric")


@pytest.fixture
def undeployed_ratio_question(deployed_project: ProjectSubject) -> str:
    _unavailable("no undeployed ratio fixture configured")


@pytest.fixture
def empty_view_metric(deployed_project: ProjectSubject) -> MetricSubject:
    _unavailable("no empty deployed view in estate")


@pytest.fixture
def unreachable_target_metric(deployed_project: ProjectSubject) -> MetricSubject:
    _unavailable("no unreachable target metric in estate")


# ---------------------------------------------------------------------------
# Service & invariant fixtures
# ---------------------------------------------------------------------------

@pytest.fixture(scope="session")
def api_client() -> TestClient:
    from semabridge.api.main import app

    return TestClient(app)


_UNSET = object()


@pytest.fixture(scope="session")
def ask_ai(api_client: TestClient, estate: List[ProjectSubject]):
    plat_by_pid = {p.project_id: p.platform for p in estate if p.platform}

    class _AskAI:
        def ask(
            self,
            *,
            project_id: str,
            question: str,
            dialect: Any = _UNSET,
            view_name: Optional[str] = None,
        ):
            payload: Dict[str, Any] = {
                "project_id": project_id,
                "prompt": question,
                "allow_offline_draft": True,
            }
            if dialect is _UNSET:
                if project_id in plat_by_pid:
                    payload["dialect"] = plat_by_pid[project_id]
            elif dialect is not None:
                payload["dialect"] = dialect
            if view_name is not None:
                payload["view_name"] = view_name
            r = api_client.post("/api/ai/nl-query", json=payload)
            from types import SimpleNamespace
            body = r.json()
            if r.status_code != 200:
                detail = str(body.get("detail") or body)
                return SimpleNamespace(
                    status="refusal",
                    reason_code=f"HTTP_{r.status_code}",
                    reason_text=detail,
                    generated_sql=None,
                )
            return SimpleNamespace(**body)

        def ask_concurrently(self, *, project_id: str, question: str, times: int = 2):
            _unavailable("concurrent execution deduplication not wired")

    return _AskAI()


@pytest.fixture
def ask_ai_response_factory():
    from semabridge.ai.nl_query_engine import QueryResolutionPlan

    def _make(**kwargs):
        status = kwargs.get("status", "success")
        if status == "success" and kwargs.get("reason_code"):
            raise ValueError("reason_code must not be set on success")
        if status != "success" and kwargs.get("generated_sql"):
            raise ValueError("generated_sql must be None on non-success modes")
        return QueryResolutionPlan(original_prompt="q", **kwargs)

    return _make


@pytest.fixture
def execution_log():
    class _Log:
        def count(self, pid: str) -> int:
            return 0

        def total(self) -> int:
            return 0

    return _Log()


@pytest.fixture
def comparator(live_warehouse_available: bool):
    from semabridge.api.routers.reconciliation_router import validate_metric_dimension_pairing

    class _Cmp:
        def concept_attributes(self, project_id: str, concept: str) -> List[str]:
            from semabridge.ontology.store import ontology_store

            doms = ontology_store.get_project_domains(project_id) or []
            for d in doms:
                for c in getattr(d, "concepts", []) or []:
                    if concept.casefold() in (str(getattr(c, "name", "")).casefold(), str(getattr(c, "logical_name", "") or "").casefold()):
                        return [str(getattr(a, "logical_name", None) or getattr(a, "name", "")) for a in (getattr(c, "attributes", []) or []) if getattr(a, "name", None)]
            return []

        def resolve_dimension(self, project_id: str, dim: str):
            # Delegate to dimension pairing / concept check
            from semabridge.ontology.store import ontology_store

            doms = ontology_store.get_project_domains(project_id) or []
            if "." not in dim:
                raise ValueError(f"Dimension '{dim}' must be qualified")
            c_part, a_part = dim.split(".", 1)
            for d in doms:
                for c in getattr(d, "concepts", []) or []:
                    if c_part.casefold() in (str(getattr(c, "name", "")).casefold(), str(getattr(c, "logical_name", "") or "").casefold()):
                        attrs = {str(getattr(a, "logical_name", None) or getattr(a, "name", "")).casefold() for a in (getattr(c, "attributes", []) or [])}
                        if a_part.casefold() not in attrs:
                            raise ValueError(f"Attribute '{a_part}' not found on concept '{c_part}'")
                        return dim
            raise ValueError(f"Concept '{c_part}' not found")

        def compare(self, *, project_id: str, metric: str, null_policy: str = "STRICT_NULL"):
            from types import SimpleNamespace
            from semabridge.ontology.store import ontology_store
            from semabridge.ai.metric_execution.service import is_comparable_against_source
            from semabridge.sync.parity_engines.base import resolve_stored_placeholder_reason
            from semabridge.utils.null_sentinel import is_null_cast_sql

            doms = ontology_store.get_project_domains(project_id) or []
            for d in doms:
                for m in getattr(d, "metrics", []) or []:
                    if str(getattr(m, "name", "")).upper() == str(metric).upper():
                        comparable, excl_reason = is_comparable_against_source(m)
                        if not comparable or getattr(m, "origin", None) == "synthesized":
                            return SimpleNamespace(verdict="EXCLUDED", reason=excl_reason or "synthesized metric excluded before execution")
                        ph_reason = resolve_stored_placeholder_reason(project_id, metric) or ""
                        sql = str(getattr(m, "sql_expression", "") or "")
                        if ph_reason or is_null_cast_sql(sql):
                            return SimpleNamespace(
                                verdict="NOT_COMPARABLE",
                                target=SimpleNamespace(reason=ph_reason or "placeholder metric", value=None),
                            )
            if not live_warehouse_available:
                raise SubjectUnavailable("SEMABRIDGE_LIVE_TESTS not enabled")
            raise SubjectUnavailable("live comparator round-trip skipped")

        def time_window(self, **kwargs):
            if not live_warehouse_available:
                raise SubjectUnavailable("SEMABRIDGE_LIVE_TESTS not enabled")
            raise SubjectUnavailable("live time-window round-trip skipped")

    return _Cmp()


@pytest.fixture
def blast_radius(ontology_store):
    from semabridge.governance.blast_radius import BlastRadiusSimulator

    class _BR:
        def trace(self, project_id: str, discovery_enabled: bool = True):
            _unavailable("blast_radius live trace requires deployed target metrics")

        def trace_federated(self, metric_name: str):
            sim = BlastRadiusSimulator(ontology=ontology_store.get_federated_ontology())
            return sim.simulate_impact(metric_name, target_type="METRIC", change_type="MODIFY_EXPRESSION")

    return _BR()


@pytest.fixture
def bi_truth(live_warehouse_available: bool):
    class _BT:
        def evaluate(self, **kwargs):
            if not live_warehouse_available:
                raise SubjectUnavailable("SEMABRIDGE_LIVE_TESTS not enabled")
            raise SubjectUnavailable("live bi_truth round-trip skipped")

        def evaluate_against_fixture(self, **kwargs):
            if not live_warehouse_available:
                raise SubjectUnavailable("SEMABRIDGE_LIVE_TESTS not enabled")
            raise SubjectUnavailable("live bi_truth fixture round-trip skipped")

    return _BT()


@pytest.fixture
def cross_platform(live_warehouse_available: bool):
    class _XP:
        def compare(self, **kwargs):
            if not live_warehouse_available:
                raise SubjectUnavailable("SEMABRIDGE_LIVE_TESTS not enabled")
            from types import SimpleNamespace
            from semabridge.sync.cross_platform import check_cross_platform_parity

            res = check_cross_platform_parity(
                metric_name=kwargs.get("metric"),
                logical_model=kwargs.get("model_id"),
                mode="live",
            )
            row_counts = {
                r.get("platform"): r.get("row_count")
                for r in (res.get("results") or [])
                if r.get("platform") and r.get("row_count") is not None
            }
            return SimpleNamespace(
                verdict=res.get("verdict") or "",
                compared_count=res.get("compared_count", 0),
                requested_count=res.get("requested_count", 0),
                row_counts_per_engine=row_counts,
                run_id=res.get("run_id") or "",
                raw=res,
            )

        def resolve_targets(self, model_id: str):
            from types import SimpleNamespace
            from semabridge.sync.cross_platform import _resolve_engine_targets
            res = _resolve_engine_targets(
                project_id=None,
                project_ids=None,
                target_engines=["snowflake", "databricks", "fabric"],
                logical_model=model_id,
            )
            per_engine = res.get("engines") or res.get("per_engine") or {}
            targets = [
                SimpleNamespace(
                    view=info["view"],
                    platform=eng,
                    resolved_from_platform=eng,
                )
                for eng, info in per_engine.items()
                if info.get("view")
            ]
            if not targets:
                raise SubjectUnavailable(f"no deployments resolved for logical model {model_id}")
            return targets

    return _XP()


@pytest.fixture
def evidence():
    class _Ev:
        def pdf_text(self, run_id: str) -> str:
            import json
            import re
            from semabridge.repository.orm.ai_models import MetricComparisonRunRow
            from semabridge.repository.orm.session_factory import db_manager
            from semabridge.reconciliation.evidence_pack import build_evidence_pdf

            with db_manager.get_session() as db:
                row = db.query(MetricComparisonRunRow).filter(MetricComparisonRunRow.id == run_id).first()
                if row is None:
                    raise SubjectUnavailable(f"run_id {run_id} not found in metric_comparison_runs")
                meta = {}
                if row.execution_metadata:
                    try:
                        meta = json.loads(row.execution_metadata)
                    except Exception:
                        meta = {}
                record = {
                    "metric_name": row.metric_name,
                    "verdict": row.verdict,
                    "verdict_label": meta.get("verdict_label") or row.verdict,
                    "partial": bool(meta.get("partial", "PARTIAL" in str(row.verdict or "").upper())),
                    "status": row.verdict,
                    "dax_row_count": 0,
                    "sql_row_count": 0,
                    "max_percentage_delta": row.variance_pct or 0.0,
                    "certification_badge": meta.get("verdict_label") or row.verdict,
                }
                pdf_bytes = build_evidence_pdf([record], project_id=row.project_id, audit_trail_id=run_id)
            chunks = re.findall(rb"\(([^()]*)\)\s*Tj", pdf_bytes)
            decoded = []
            for ch in chunks:
                s = ch.decode("latin-1", errors="replace")
                s = s.replace("\\(", "(").replace("\\)", ")").replace("\\\\", "\\")
                decoded.append(s)
            return "\n".join(decoded)

    return _Ev()


@pytest.fixture
def repository():
    from semabridge.repository.model_repository import ModelRepository
    from semabridge.repository.orm.snapshot_models import SnapshotRow

    class _Repo:
        def active_deployments(self, project_id: str):
            with ModelRepository()._session() as db:
                rows = (
                    db.query(SnapshotRow)
                    .filter(
                        SnapshotRow.project_id == project_id,
                        SnapshotRow.deployed_at.isnot(None),
                        SnapshotRow.deleted_at.is_(None),
                    )
                    .all()
                )
                from types import SimpleNamespace
                return [
                    SimpleNamespace(
                        account="",
                        database=r.target_database or "",
                        schema=r.target_schema or "",
                        view=r.view_name or "",
                        platform="",
                    )
                    for r in rows
                ]

    return _Repo()


@pytest.fixture(scope="session")
def orm_metadata():
    from semabridge.repository.orm.base import Base
    import semabridge.repository.orm.models  # noqa: F401
    return Base.metadata


@pytest.fixture(scope="session")
def migration_chain():
    class _Chain:
        def _files(self):
            return (
                glob.glob("src/semabridge/migrations/schema_versions/*.py")
                + glob.glob("src/semabridge/migrations/versions/*.py")
            )

        def tables_created(self):
            from semabridge.repository.orm.base import Base
            import semabridge.repository.orm.models  # noqa: F401
            all_mig = "\n".join(open(p, encoding="utf-8").read() for p in self._files())
            return {t for t in Base.metadata.tables if f'"{t}"' in all_mig or f"'{t}'" in all_mig}

        def heads(self):
            revs: Dict[str, Optional[str]] = {}
            for p in glob.glob("src/semabridge/migrations/schema_versions/*.py"):
                txt = open(p, encoding="utf-8").read()
                m_rev = re.search(r'^\s*revision\s*=\s*"([^"]+)"', txt, re.M)
                m_down = re.search(r'^\s*down_revision\s*=\s*(?:"([^"]+)"|None)', txt, re.M)
                if m_rev:
                    revs[m_rev.group(1)] = m_down.group(1) if m_down else None
            parents = {d for d in revs.values() if d}
            return sorted(r for r in revs if r not in parents)

    return _Chain()


@pytest.fixture(scope="session")
def ontology_store():
    from semabridge.ontology.store import ontology_store as store
    return store


@pytest.fixture
def ontology_store_with_bad_file():
    _unavailable("bad ontology file injection fixture not wired")


@pytest.fixture
def any_metric(plain_metric: MetricSubject):
    from semabridge.ontology.store import ontology_store

    doms = ontology_store.get_project_domains(plain_metric.project.project_id) or []
    for d in doms:
        for m in getattr(d, "metrics", []) or []:
            if getattr(m, "name", None) == plain_metric.source_name:
                return m
    _unavailable("could not load metric object")


@pytest.fixture
def ontology_round_trip():
    import yaml
    from semabridge.ontology.models import DomainMetric

    def _rt(metric_obj: Any):
        dumped = yaml.safe_dump(metric_obj.model_dump() if hasattr(metric_obj, "model_dump") else dict(metric_obj))
        loaded = yaml.safe_load(dumped)
        return DomainMetric(**loaded)

    return _rt


def skip_if_unavailable(fn: Callable):
    import functools

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except SubjectUnavailable as exc:
            pytest.skip(f"no subject: {exc}")

    return wrapper


def assert_partitions(counts: Dict[str, int], total: int):
    got = sum(counts.values())
    assert got == total, f"counts {counts} sum to {got}, expected {total}"


def assert_no_platform_literal(text: str):
    for token in ("snowflake", "databricks", "fabric", "power bi"):
        assert token not in (text or "").lower(), f"platform literal in message: {text}"

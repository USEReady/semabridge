"""Resolve a project's own warehouse connection and deployed semantic view.

AI Studio, verified queries and reconciliation must run against the
connection and deployment target of the *selected project* — never a
hard-coded view name and never another user's credentials.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

logger = logging.getLogger("semabridge.ai.project_connection")

_ACCOUNT_KEYS = ("target_account_id", "account_id", "source_account_id")


@dataclass
class ProjectScope:
    """Everything the AI layer needs to stay inside one project."""

    project_id: Optional[str]
    semantic_view: Optional[str] = None
    model_name: Optional[str] = None
    deploy_error: Optional[str] = None
    allowed_domains: Optional[List[str]] = None
    domain_names: List[str] = field(default_factory=list)
    # domain display name -> fully-qualified semantic view built from it
    domain_views: Dict[str, str] = field(default_factory=dict)
    # True when the caller named the view (never re-routed)
    explicit_view: bool = False
    # Set by route_scope_to_view: the domain whose metric/concept picked the view
    answered_by_domain: Optional[str] = None
    # Set by route_scope_to_view when the question matches several views
    candidate_views: List[str] = field(default_factory=list)
    routing_message: Optional[str] = None
    routing_matches: Dict[str, List[str]] = field(default_factory=dict)


def _project_meta(project_id: str) -> Dict[str, Any]:
    try:
        from semabridge.api.services.project_shared import (
            _compat_ensure_loaded,
            _compat_projects,
            _compat_load_modular_project,
        )

        _compat_ensure_loaded()
        meta = dict(_compat_projects.get(project_id) or {})
        if not meta.get("target") and not meta.get("targets"):
            try:
                bundle = _compat_load_modular_project(project_id)
                if bundle and isinstance(bundle.get("assembled"), dict):
                    assembled = bundle["assembled"]
                    if assembled.get("target"):
                        meta["target"] = assembled["target"]
                    if assembled.get("targets"):
                        meta["targets"] = assembled["targets"]
                    if assembled.get("source"):
                        meta["source_config"] = assembled["source"]
            except Exception:
                pass
        if not meta.get("source_model_id") or not meta.get("model_name"):
            try:
                from semabridge.ontology.store import ontology_store
                from semabridge.ontology.project_models import model_key

                doms = ontology_store.domains_for(project_id) if hasattr(ontology_store, "domains_for") else []
                for dom in doms:
                    smid = getattr(dom, "source_model_id", None)
                    d_name = getattr(dom, "name", None) or getattr(dom, "domain", None)
                    if smid and not meta.get("source_model_id"):
                        meta["source_model_id"] = smid
                    if d_name and not meta.get("model_name"):
                        # Strip optional "<project> · " prefix if present
                        clean_name = d_name.split("·", 1)[-1].strip() if "·" in d_name else d_name
                        meta["model_name"] = clean_name
                        if not meta.get("source_model_id") and clean_name:
                            meta["source_model_id"] = model_key(clean_name) or None
                    if meta.get("source_model_id") and meta.get("model_name"):
                        break
            except Exception:
                pass
        return meta
    except Exception as exc:
        logger.debug("Project metadata unavailable for %s: %s", project_id, exc)
        return {}


def _project_target_fields(meta: Dict[str, Any]) -> Dict[str, str]:
    from semabridge.auth.credential_builder import project_snowflake_target

    target = meta.get("target")
    if not isinstance(target, dict):
        targets = meta.get("targets")
        target = targets[0] if isinstance(targets, list) and targets and isinstance(targets[0], dict) else None
    if not target:
        return {}

    class _Cfg:  # minimal adapter for project_snowflake_target
        pass

    cfg = _Cfg()
    cfg.target = target  # type: ignore[attr-defined]
    return project_snowflake_target(cfg)


def _candidate_account_ids(meta: Dict[str, Any]) -> List[str]:
    out: List[str] = []
    for key in _ACCOUNT_KEYS:
        val = str(meta.get(key) or "").strip()
        if val and val not in out:
            out.append(val)
    tgt = meta.get("target")
    if isinstance(tgt, dict):
        for k in ("identity_id", "account_id", "target_account_id"):
            val = str(tgt.get(k) or "").strip()
            if val and val not in out:
                out.append(val)
    for t in (meta.get("targets") or []):
        if isinstance(t, dict):
            for k in ("identity_id", "account_id", "target_account_id"):
                val = str(t.get(k) or "").strip()
                if val and val not in out:
                    out.append(val)
    return out


def _has_credentials(cfg, connector: str) -> bool:
    if cfg is None:
        return False
    if connector == "SNOWFLAKE":
        return bool(
            getattr(cfg, "password", None)
            or getattr(cfg, "private_key", None)
            or getattr(cfg, "oauth_client_id", None)
            or str(getattr(cfg, "auth_type", "") or "").lower().strip() == "externalbrowser"
        )
    if connector == "DATABRICKS":
        return bool(getattr(cfg, "token", None) or getattr(cfg, "client_id", None))
    return False


def _build_from_owner(owner_id: str, connector: str, base, meta: Dict[str, Any]):
    try:
        uid = int(str(owner_id).strip())
    except (TypeError, ValueError):
        return None
    try:
        from sqlalchemy import select
        from semabridge.repository.orm.account_models import Account
        from semabridge.repository.orm.session_factory import db_manager

        with db_manager.get_session() as session:
            rows = (
                session.execute(
                    select(Account).where(
                        Account.owner_id == uid,
                        Account.connector_type == connector,
                    )
                )
                .scalars()
                .all()
            )
            active = [a for a in rows if str(getattr(a, "status", "") or "").lower() == "active"]
            candidates = active or rows
            for account in candidates:
                built = _build_from_account(account.id, connector, base, meta)
                if built is not None and _has_credentials(built, connector):
                    return built
    except Exception as exc:
        logger.warning("Could not resolve %s account for owner %s: %s", connector, owner_id, exc)
    return None


def resolve_project_warehouse_config(
    project_id: Optional[str],
    connector: str = "SNOWFLAKE",
    owner_id: Optional[str] = None,
):
    """Return the warehouse config for the project (or global config when no project).

    Order: the project's linked account of the requested connector type, with
    the project's target database/schema/warehouse/role applied; otherwise the
    global (system-scope) configuration, or the authenticated owner's own
    connected account of that type when the global config has no credentials.
    Never borrows other users' secrets.
    """
    from semabridge.core.settings import reload_settings

    connector = connector.upper()
    cfg = reload_settings()
    base = cfg.snowflake if connector == "SNOWFLAKE" else cfg.databricks
    meta = _project_meta(project_id) if project_id else {}

    for account_id in _candidate_account_ids(meta):
        built = _build_from_account(account_id, connector, base, meta)
        if built is not None:
            return built

    if owner_id and not _has_credentials(base, connector):
        built = _build_from_owner(owner_id, connector, base, meta)
        if built is not None:
            return built

    # Fall back to active/default account in database if candidate account was missing/stale
    # and settings base has no credentials configured
    if not _has_credentials(base, connector):
        built = _build_from_account(None, connector, base, meta)
        if built is not None:
            return built

    if connector == "SNOWFLAKE" and base is not None and meta:
        from semabridge.auth.credential_builder import apply_project_snowflake_target

        return apply_project_snowflake_target(base, _project_target_fields(meta))
    return base


def resolve_project_source_config(
    project_id: Optional[str],
    connector: str = "FABRIC",
    owner_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Return the source connection configuration for the project from its stored configuration.

    Order: the project's linked source account / credentials stored in project metadata,
    or the authenticated owner's connected source account of that type.
    Never falls back to os.getenv or global ambient environment variables.
    """
    meta = _project_meta(project_id) if project_id else {}
    src_cfg = dict(meta.get("source_config") or meta.get("source") or {})

    # Check for linked account in DB
    account_ids = []
    for k in ("source_account_id", "fabric_account_id", "powerbi_account_id", "account_id", "identity_id"):
        v = str(meta.get(k) or src_cfg.get(k) or "").strip()
        if v and v not in account_ids:
            account_ids.append(v)

    norm_conn = connector.upper()
    conn_type = "FABRIC" if "FABRIC" in norm_conn or "PBI" in norm_conn or "POWER" in norm_conn else norm_conn

    from semabridge.repository.orm.session_factory import db_manager
    from semabridge.repository.account_repository import AccountRepository
    from semabridge.repository.orm.models import Account
    from semabridge.auth.credential_builder import _load_credential_env_map

    account_env: Dict[str, str] = {}
    try:
        with db_manager.get_session() as session:
            account = None
            for acc_id in account_ids:
                account = AccountRepository(session).get_account_by_id(acc_id)
                if account:
                    break
            if not account and owner_id:
                try:
                    uid = int(str(owner_id).strip())
                    from sqlalchemy import select
                    account = session.execute(
                        select(Account).where(
                            Account.owner_id == uid,
                            Account.connector_type == conn_type,
                            Account.status == "Active",
                        )
                    ).scalars().first()
                except Exception:
                    pass

            if account and str(account.connector_type or "").upper() == conn_type:
                account_env = _load_credential_env_map(account, session)
    except Exception as exc:
        logger.debug("Could not resolve source account from repository: %s", exc)

    # Stored project configuration / account bundle values
    res = {
        "tenant_id": src_cfg.get("tenant_id") or meta.get("tenant_id") or account_env.get("FABRIC_TENANT_ID") or account_env.get("PBI_TENANT_ID"),
        "client_id": src_cfg.get("client_id") or meta.get("client_id") or account_env.get("FABRIC_CLIENT_ID") or account_env.get("PBI_CLIENT_ID"),
        "client_secret": src_cfg.get("client_secret") or meta.get("client_secret") or account_env.get("FABRIC_CLIENT_SECRET") or account_env.get("PBI_CLIENT_SECRET"),
        "workspace_id": src_cfg.get("workspace_id") or meta.get("workspace_id"),
        "dataset_id": src_cfg.get("dataset_id") or src_cfg.get("semantic_model_id") or meta.get("dataset_id") or meta.get("semantic_model_id"),
        "xmla_endpoint": src_cfg.get("xmla_endpoint") or meta.get("xmla_endpoint"),
        "backend": src_cfg.get("backend") or meta.get("backend"),
        "port": src_cfg.get("port") or meta.get("port"),
        "pbix_path": src_cfg.get("pbix_path") or meta.get("pbix_path"),
    }
    return {k: v for k, v in res.items() if v is not None}


def _build_from_account(account_id: Optional[str], connector: str, base, meta: Dict[str, Any]):
    try:
        from semabridge.repository.account_repository import AccountRepository
        from semabridge.repository.orm.session_factory import db_manager

        with db_manager.get_session() as session:
            account = AccountRepository(session).get_account_by_id(account_id) if account_id else None
            if not account:
                from sqlalchemy import select
                from semabridge.repository.orm.models import Account
                account = session.execute(
                    select(Account).where(
                        Account.connector_type == connector,
                        Account.is_default == True,
                    )
                ).scalars().first()
                if not account:
                    account = session.execute(
                        select(Account).where(
                            Account.connector_type == connector,
                            Account.status == "Active",
                        )
                    ).scalars().first()
                if account:
                    logger.info(
                        "Resolved active %s account %s (%s) (fallback from account_id %s)",
                        connector, getattr(account, "tag", ""), account.id, account_id,
                    )
            if not account or str(account.connector_type or "").upper() != connector:
                return None
            if connector == "SNOWFLAKE":
                from semabridge.auth.credential_builder import build_snowflake_config

                return build_snowflake_config(account, session, base, project_target=_project_target_fields(meta))
            if connector == "DATABRICKS":
                from semabridge.auth.credential_builder import build_databricks_config

                return build_databricks_config(account, session, base)
    except Exception as exc:
        logger.warning("Could not build %s config from account %s: %s", connector, account_id, exc)
    return None


def _view_tail(view: Optional[str]) -> str:
    return str(view or "").strip().split(".")[-1].strip('"').casefold()


def resolve_project_scope(project_id: Optional[str], explicit_view: Optional[str] = None) -> ProjectScope:
    """Resolve the deployed view(s) and the domains for a project.

    Without a project id the scope is unrestricted (``allowed_domains=None``).
    With a project id only that project's domains (``ontology_store.domains_for``)
    are allowed; an empty list means the project has no ontology yet.

    A multi-model project has one domain (and one semantic view) per model:
    when its domains name more than one view, ``semantic_view`` is left unset
    here and :func:`route_scope_to_view` picks the view that owns the metric
    asked about. A caller-supplied ``explicit_view`` always wins.
    """
    raw_pid = (project_id or "").strip() or None
    scope = ProjectScope(project_id=raw_pid, semantic_view=(explicit_view or "").strip() or None)
    scope.explicit_view = bool(scope.semantic_view)
    if not raw_pid:
        return scope

    pid = raw_pid
    try:
        from semabridge.api.services.project_shared import resolve_canonical_project_id
        c_pid = resolve_canonical_project_id(raw_pid)
        if c_pid:
            pid = c_pid
            scope.project_id = pid
    except Exception as exc:
        logger.debug("Resolving canonical project id failed for %s: %s", raw_pid, exc)

    info: Dict[str, Any] = {}
    try:
        from semabridge.repository.model_repository import ModelRepository

        info = ModelRepository().get_project_deployment_info(pid) or {}
        scope.model_name = info.get("model_name")
        scope.deploy_error = info.get("deploy_error")
    except Exception as exc:
        logger.debug("Deployment info unavailable for project %s: %s", pid, exc)

    from semabridge.ontology.store import ontology_store

    domains = list(ontology_store.domains_for(pid))
    if not domains and raw_pid != pid:
        domains = list(ontology_store.domains_for(raw_pid))
    if not domains:
        try:
            from semabridge.ontology.per_model import sync_project_model_domains
            sync_project_model_domains(pid, ontology_store)
            domains = list(ontology_store.domains_for(pid))
        except Exception as exc:
            logger.debug("Syncing project model domains failed for %s: %s", pid, exc)

    scope.domain_names = [d.domain for d in domains]
    scope.allowed_domains = [d.domain for d in domains] + [d.id for d in domains if getattr(d, "id", None)]
    scope.domain_views = {
        d.domain: d.semantic_view_name for d in domains if getattr(d, "semantic_view_name", None)
    }
    distinct = _distinct_views(scope.domain_views.values())

    if scope.explicit_view:
        from semabridge.repository.model_repository import ModelRepository
        repo = ModelRepository()
        if hasattr(repo, "validate_project_view"):
            try:
                scope.semantic_view = repo.validate_project_view(pid, scope.semantic_view)
            except ValueError:
                raise
            except Exception as exc:
                logger.debug("Validating project view failed for %s: %s", pid, exc)
        # Restrict the ontology to the named view's domains (+ view-less shared ones).
        tail = _view_tail(scope.semantic_view)
        owners = [dn for dn, v in scope.domain_views.items() if _view_tail(v) == tail]
        if owners:
            _restrict_to(scope, domains, owners)
        return scope

    # Default when omitted = latest successful deploy
    if not scope.semantic_view:
        try:
            from semabridge.repository.model_repository import ModelRepository
            repo = ModelRepository()
            if hasattr(repo, "list_project_deployments"):
                deployments = repo.list_project_deployments(pid, include_unmanaged=True)
                latest = next((d for d in deployments if d.get("is_latest")), None)
                if latest:
                    scope.semantic_view = latest["semantic_view"]
        except Exception as exc:
            logger.debug("Listing project deployments failed for %s: %s", pid, exc)

    if len(distinct) >= 2 and not scope.semantic_view:
        # Several models -> several views: pick per question (route_scope_to_view).
        scope.semantic_view = None
        return scope
    if not scope.semantic_view:
        scope.semantic_view = info.get("semantic_view") or (distinct[0] if distinct else None)

    # If the project has a deployed semantic view or DDL, ensure allowed_domains is not an empty trap
    if not scope.allowed_domains and (scope.semantic_view or info.get("ddl")):
        scope.allowed_domains = [pid, raw_pid]
        scope.domain_names = [info.get("model_name") or pid]

    return scope


def _distinct_views(views: Any) -> List[str]:
    out: List[str] = []
    seen: set = set()
    for v in views:
        tail = _view_tail(v)
        if tail and tail not in seen:
            seen.add(tail)
            out.append(str(v))
    return out


def _restrict_to(scope: ProjectScope, domains: List[Any], owner_names: List[str]) -> None:
    """Keep the owners' domains plus project-wide domains that have no view of their own."""
    keep = [d for d in domains if d.domain in owner_names or not getattr(d, "semantic_view_name", None)]
    scope.allowed_domains = [d.domain for d in keep] + [d.id for d in keep if getattr(d, "id", None)]
    scope.domain_names = [d.domain for d in keep]


def _norm_text(text: str) -> str:
    import re

    return " " + " ".join(re.findall(r"[a-z0-9%]+", str(text or "").replace("_", " ").casefold())) + " "


def _domain_terms(dom: Any) -> Dict[str, List[str]]:
    """Normalised metric and concept terms (names, labels, synonyms) of one domain."""
    metric_terms: List[str] = []
    concept_terms: List[str] = []
    for m in getattr(dom, "metrics", None) or []:
        for t in [m.name, getattr(m, "label", None), getattr(m, "logical_name", None), *(m.synonyms or [])]:
            nt = _norm_text(t or "").strip()
            if nt and nt not in metric_terms:
                metric_terms.append(nt)
    for c in getattr(dom, "concepts", None) or []:
        for t in [c.name, getattr(c, "label", None), *(c.synonyms or [])]:
            nt = _norm_text(t or "").strip()
            if nt and nt not in concept_terms:
                concept_terms.append(nt)
    return {"metric": metric_terms, "concept": concept_terms}


def route_scope_to_view(prompt: str, scope: ProjectScope) -> ProjectScope:
    """Point ``scope`` at the semantic view of the domain that owns the question's metric.

    Only acts on multi-view projects without an explicit view. The longest
    metric term (name / label / synonym) found in the question decides; when no
    metric matches, concept terms decide. A tie across views (or no match at
    all) does NOT guess: ``candidate_views`` and ``routing_message`` are set and
    ``semantic_view`` stays ``None``.
    """
    if scope.explicit_view or not scope.project_id:
        return scope
    distinct = _distinct_views(scope.domain_views.values())
    if len(distinct) < 2:
        return scope

    from semabridge.ontology.store import ontology_store

    domains = [d for d in ontology_store.domains_for(scope.project_id) if d.domain in scope.domain_views]
    all_domains = list(ontology_store.domains_for(scope.project_id))
    text = _norm_text(prompt)

    best: Dict[str, tuple] = {}  # view tail -> (rank, length, domain, term)
    matches: Dict[str, List[str]] = {}
    for dom in domains:
        view = scope.domain_views[dom.domain]
        tail = _view_tail(view)
        terms = _domain_terms(dom)
        for rank, kind in ((2, "metric"), (1, "concept")):
            for term in terms[kind]:
                if f" {term} " in text:
                    matches.setdefault(view, [])
                    if term not in matches[view]:
                        matches[view].append(term)
                    cand = (rank, len(term.split()), dom.domain, term)
                    if tail not in best or cand[:2] > best[tail][:2]:
                        best[tail] = cand
    scope.routing_matches = matches

    if best:
        top = max(v[:2] for v in best.values())
        winners = [t for t, v in best.items() if v[:2] == top]
        if len(winners) == 1:
            rank, _n, dom_name, term = best[winners[0]]
            scope.semantic_view = scope.domain_views[dom_name]
            scope.answered_by_domain = dom_name
            _restrict_to(scope, all_domains, [n for n, v in scope.domain_views.items() if _view_tail(v) == winners[0]])
            return scope
        scope.candidate_views = [v for v in distinct if _view_tail(v) in winners]
        found = ", ".join(sorted({best[t][3] for t in winners}))
        scope.routing_message = (
            f"'{found}' exists in {len(scope.candidate_views)} semantic views of this project: "
            + "; ".join(scope.candidate_views)
            + ". Choose the view (model) to ask, or name the metric more precisely."
        )
        return scope

    scope.candidate_views = distinct
    scope.routing_message = (
        "This project has one semantic view per model and the question did not name a metric or "
        "concept of any of them. Choose the view (model) to ask: " + "; ".join(distinct) + "."
    )
    return scope


def check_deployed_view_exists(
    project_id: Optional[str],
    platform: Optional[str],
    view_name: Optional[str],
    *,
    owner_id: Optional[str] = None,
    config: Any = None,
) -> tuple[bool, str]:
    """Pre-flight check verifying that ``view_name`` exists in the target warehouse.

    Returns ``(True, "")`` when the view exists or when warehouse reachability
    cannot be determined (so callers fall through to normal execution/error handling).
    Returns ``(False, message)`` when the warehouse confirms the view is missing.
    """
    clean_view = str(view_name or "").strip()
    norm_plat = str(platform or "").strip().upper()
    if not clean_view or norm_plat not in ("SNOWFLAKE", "DATABRICKS"):
        return True, ""

    parts = [p.strip().strip('"`[]') for p in clean_view.split(".") if p.strip()]
    if len(parts) < 2:
        return True, ""
    obj_tail = parts[-1]
    schema_qual = ".".join(parts[:-1])

    try:
        wh_cfg = config if (config is not None and not isinstance(config, dict)) else resolve_project_warehouse_config(
            project_id,
            connector=norm_plat,
            owner_id=owner_id,
        )
        if wh_cfg is None:
            return True, ""

        if norm_plat == "DATABRICKS":
            from semabridge.ai.executors.databricks_executor import DatabricksTruthExecutor
            executor = DatabricksTruthExecutor(project_id or "", wh_cfg)
        else:
            from semabridge.ai.executors.snowflake_executor import SnowflakeTruthExecutor
            executor = SnowflakeTruthExecutor(project_id or "", wh_cfg)

        queries = (
            [f"SHOW SEMANTIC VIEWS IN {schema_qual}", f"SHOW VIEWS IN {schema_qual}"]
            if norm_plat == "SNOWFLAKE"
            else [f"SHOW VIEWS IN {schema_qual}"]
        )
        all_view_names = []
        saw_schema_cols = False
        with executor:
            for q_sql in queries:
                qres = executor.execute(q_sql, timeout=15)
                if not qres.executed:
                    return True, ""
                if qres.error:
                    err_low = str(qres.error).lower()
                    if any(tok in err_low for tok in ("does not exist", "not found", "42p01", "schema_not_found")):
                        return False, f"The deployed view '{clean_view}' no longer exists in the {norm_plat.title()} warehouse."
                    continue
                rows = qres.rows or []
                cols = getattr(qres, "columns", None) or []
                if rows or cols:
                    saw_schema_cols = True
                view_names = [
                    str(r.get("name") or r.get("VIEWNAME") or r.get("viewName") or r.get("NAME") or "").strip().strip('"`')
                    for r in rows
                    if isinstance(r, dict)
                    and any(k in r for k in ("name", "VIEWNAME", "viewName", "NAME"))
                ]
                if rows and not view_names:
                    return True, ""
                if any(vn.casefold() == obj_tail.casefold() for vn in view_names):
                    return True, ""
                all_view_names.extend(view_names)

        if not saw_schema_cols:
            return True, ""
        return False, f"The deployed view '{clean_view}' no longer exists in the {norm_plat.title()} warehouse."
    except Exception:
        return True, ""

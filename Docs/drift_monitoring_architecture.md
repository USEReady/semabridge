# Drift Monitoring — High-Level & Low-Level Architecture

## 1. High-Level Architecture (HLD)

Drift Monitoring continuously reconciles SemaBridge's deployed semantic baselines against live warehouse views (Snowflake `SEMANTIC VIEW` / regular views and Databricks Unity Catalog Metric Views) to detect unauthorized or out-of-band DDL changes—expression edits, additions, deletions, and description changes—without false positives from dialect formatting differences.

```mermaid
flowchart LR
    UI["Frontend UI\n(DriftMonitoringPage / GovernanceSuitePage)"] -->|REST /api/drift/*| Router["drift_router.py\n(Auth + Project Scope)"]
    Sched["APScheduler\n(Cron Schedules)"] -->|Scheduled Trigger| Service["drift_service.py\nrun_drift_check()"]
    Router --> Service
    Service -->|1. Baseline| BaseStore["baseline_store.py\n(DB Deploy Baselines)"]
    Service -->|2. Pre-Flight| Preflight["project_connection.py\ncheck_deployed_view_exists()"]
    Service -->|3. Cache| Cache["introspection_cache.py\n(TTL 300s)"]
    Service -->|4. Live Introspect| Registry["adapters/registry.py\nSnowflakeAdapter / DatabricksAdapter"]
    Registry --> SF["Snowflake\nGET_DDL / DESCRIBE SEMANTIC VIEW"]
    Registry --> DBX["Databricks\nDESCRIBE / Statement Execution API"]
    Service -->|5. Normalize & Diff| Diff["normalize.py + comparison.py\ncompare_views()"]
    Diff -->|6. Persist Events| DB["Drift State / Events Store"]
    Service -->|7. Alert| Webhook["webhook.py\n(Outbound Alerts)"]
```

### Core Architectural Principles
- **Canonical Deploy Baselines (`baseline_store.py`)**: Baselines are recorded at deploy time in the database (with versioning/history), keyed by `(project_id, platform, full_view_name)`. Local file fallback is refused in production paths.
- **Presence vs. Expression Separation (`comparison.py`)**:
  - Objects listed in `not_deployed_objects` are suppressed from `DELETION` drift.
  - Any baseline object absent from the live view emits `DELETION` regardless of whether its baseline expression was a null placeholder (`CAST(NULL AS DOUBLE)`).
  - Objects present on both sides with null placeholders on both sides are exempt from `EXPRESSION_DRIFT`.
- **Platform-Scoped Resolution**: `resolve_project_warehouse_config(project_id, connector=platform)` ensures Databricks projects resolve Databricks credentials and Snowflake projects resolve Snowflake credentials.
- **Shared Pre-Flight Existence Check**: Before calling `adapter.fetch_definition_text(...)`, `check_deployed_view_exists` verifies the view exists (`SHOW SEMANTIC VIEWS` / `SHOW VIEWS` on Snowflake; `SHOW VIEWS` on Databricks) and returns a readable `"The deployed view '...' no longer exists in the ... warehouse."` `NOT_CHECKED` reason instead of raw `42P01`.

---

## 2. Low-Level Architecture (LLD)

### 2.1 Module Inventory

| Layer | File | Key Symbols & Responsibilities |
|---|---|---|
| **API Router** | `src/semabridge/api/routers/drift_router.py` | FastAPI endpoints under `/api/drift`; `_find_drift_event`, `_enforce_drift_permission` |
| **Project Scope & Auth** | `src/semabridge/governance/drift/project_scope.py` | `verify_drift_project_access` enforcing `auth_is_enabled()`, `request.state.user_id`, and `assert_project_access` |
| **Orchestrator** | `src/semabridge/governance/drift_service.py` | `run_drift_check`, `_run_drift_check_impl`, `record_deploy_baseline`, `resolve_drift_event`, `bulk_resolve_drift_events`, `create_schedule`, `restore_drift_schedules` |
| **Models** | `src/semabridge/governance/drift/models.py` | `ViewDefinition`, `ObjectDef`, `ObjectKind` (`METRIC`, `FACT`, `DIMENSION`, `RELATIONSHIP`), `DriftFinding`, `DriftCategory` |
| **Comparison Engine** | `src/semabridge/governance/drift/comparison.py` | `compare_views`, `is_placeholder_expression`, `normalize_expression_fallback` |
| **Normalization** | `src/semabridge/governance/drift/normalize.py` | SQLGlot-based AST expression canonicalization |
| **Description Diff** | `src/semabridge/governance/drift/description_diff.py` | Description normalization & `DESCRIPTION_DRIFT` (`low` severity) |
| **Baseline Store** | `src/semabridge/governance/drift/baseline_store.py` | Versioned canonical deploy baselines in SQLite/PostgreSQL |
| **Introspection Cache** | `src/semabridge/governance/drift/introspection_cache.py` | Connection-identity-scoped definition cache (`SEMABRIDGE_DRIFT_CACHE_TTL_SECONDS`, invalidated on `force_refresh=True`) |
| **Adapters** | `src/semabridge/governance/drift/adapters/{base,registry,snowflake,databricks,fixture}.py` | `get_adapter(platform, mode)`, `resolve_project_platform`, `fetch_definition_text`, `parse_definition` |
| **Webhooks** | `src/semabridge/governance/drift/webhook.py` | Outbound webhook notifications on drift detection |

### 2.2 API Surface (`/api/drift`)

- `POST /api/drift/check` — Triggers `run_drift_check(project_id, domain, view, mode, force_refresh)`.
- `GET /api/drift/events` — Paged, filterable drift events list (`category`, `status`, `project_id`).
- `POST /api/drift/events/bulk-resolve` — Bulk approve/ignore/accept events.
- `POST /api/drift/events/{event_id}/approve` — Approves drift event and optionally triggers sync/baseline refresh.
- `POST /api/drift/events/{event_id}/ignore` — Marks event ignored.
- `POST /api/drift/events/{event_id}/accept` — Accepts live warehouse value.
- `POST /api/drift/events/{event_id}/action` — Unified resolution action endpoint.
- `DELETE /api/drift/events` / `POST /api/drift/events/refresh` — Event cleanup & refresh.
- `GET|POST|DELETE /api/drift/schedules` — APScheduler cron schedule management.
- `GET /api/drift/capabilities` — Adapter capability matrix.
- `POST /api/drift/ai-impact-check` — Evaluates AI consumer impact for drift events.

### 2.3 Sequence Diagram — Live Drift Check & Event Resolution

```mermaid
sequenceDiagram
    participant C as Client / Scheduler
    participant R as drift_router.py
    participant S as drift_service.py
    participant P as project_connection.py
    participant A as Warehouse Adapter
    participant D as comparison.py

    C->>R: POST /api/drift/check (project_id, force_refresh)
    R->>R: _enforce_drift_permission(request, project_id)
    R->>S: run_drift_check(...)
    S->>S: get_deploy_baseline(project_id, sv, platform)
    alt No deploy baseline
        S-->>R: status="NOT_CHECKED", reason_code="NO_DEPLOY_BASELINE"
    else Baseline found
        S->>P: check_deployed_view_exists(project_id, platform, sv)
        alt View missing in warehouse
            P-->>S: (False, "The deployed view '...' no longer exists...")
            S-->>R: status="NOT_CHECKED", not_checked=[{view, reason}]
        else View exists
            S->>A: fetch_definition_text(sv, wh_cfg)
            A-->>S: raw_live DDL / metadata
            S->>D: compare_views(base_def, live_def)
            D-->>S: List[DriftFinding]
            S->>S: Upsert / auto-close / reopen events by drift_event_key()
            S-->>R: status="IN_SYNC" | "DRIFT_DETECTED", category_counts
        end
    end

    C->>R: POST /api/drift/events/{event_id}/approve
    R->>R: ev_existing = _find_drift_event(event_id)
    R->>R: _enforce_drift_permission(request, ev_existing["project_id"])
    R->>S: resolve_drift_event(event_id, "approve", project_id=ev_existing["project_id"])
    R-->>C: 200 OK (or 403 Forbidden for non-owner)
```

### 2.4 Security & Testing
- **Event Ownership**: All `/events/{event_id}/{approve,ignore,accept,action}` routes resolve `project_id` from `ev_existing` (never trusting caller-supplied `project_id`) and enforce `_enforce_drift_permission`.
- **Verification**: `Tests/drift_tests` (**272 passed**), including `Tests/drift_tests/test_drift_event_ownership.py` and `Tests/drift_tests/test_live_and_placeholder_matching.py`.

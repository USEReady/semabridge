# Cross-Platform Parity — High-Level & Low-Level Architecture

## 1. High-Level Architecture (HLD)

Cross-Platform Parity compiles one metric definition into native queries for **Snowflake** (`SEMANTIC_VIEW(...)`), **Databricks** (`MEASURE(...)`), and **Microsoft Fabric** (`EVALUATE ROW(...)`), executes them side-by-side against each platform's own deployment (supporting both single-project and split-across-projects topologies), and verifies mathematical parity within tolerance.

```mermaid
flowchart LR
    UI["Frontend UI\n(GovernanceSuitePage.jsx -> CrossPlatformView)"] -->|REST /api/cross-platform/*| Router["cross_platform_router.py"]
    Router --> Service["sync/cross_platform.py\ncompile_cross_platform_queries()\ncheck_cross_platform_parity()"]
    Service -->|Per-Engine project_ids| Adapters["parity_engines/registry\nSnowflake | Databricks | Fabric | Mock"]
    Adapters -->|Pre-Flight| Check["project_connection.py\ncheck_deployed_view_exists()"]
    Adapters -->|Execute| Engines["SnowflakeTruthExecutor\nDatabricksTruthExecutor\nFabricAdapter"]
    Engines -->|Classify| Classify["classify_executed_value()\nSUCCESS | NO_VALUE | EXECUTION_FAILED | NOT_CONFIGURED"]
    Classify -->|Pairwise Compare| Cmp["bi_truth_comparison.py\ncompare_values()"]
    Service -->|Persist| Hist["Cross-Platform Parity History"]
```

### Core Architectural Principles
- **Strict Per-Engine Isolation**: Each `ParityEngineAdapter` resolves its view strictly from its own platform's deployment (`_resolve_platform_deployed_view`), never falling back to another platform's view name or requoting Snowflake identifiers for Databricks.
- **Multi-Project Split Topology (`project_ids`)**: Because models are often deployed to Snowflake under one `project_id` and Databricks under another, `compile` and `parity-check` accept a per-engine `project_ids` map (e.g. `{snowflake: "proj-ai_sample_test", databricks: "proj-ai_databricks", fabric: "proj-arti_fabric"}`) and surface `available_projects` hints when an engine is unconfigured on the active project.
- **Four Distinct Engine Outcomes (`classify_executed_value`)**:
  - `SUCCESS`: Executed and returned a usable numeric value.
  - `NO_VALUE`: Executed and returned `NULL`, `0` rows, or non-numeric text (never silently dropped or treated as agreement; Databricks also runs a cheap `SELECT 1 FROM <view> LIMIT 1` probe to report `"The view '<view>' exists, but holds no rows."` when empty).
  - `EXECUTION_FAILED`: Query/warehouse error or missing deployed view caught by pre-flight.
  - `NOT_CONFIGURED`: Missing deployment or credentials for that engine.
- **Honest Verdicts**:
  - `PASS (3/3 engines)` vs `PARTIAL PASS (2/3 engines)` when fewer than all requested engines produced usable values.
  - `NOT_COMPARABLE` when fewer than 2 engines return `SUCCESS`.
  - Mock runs are explicitly badged `MOCK / BASELINE — NOT CERTIFIABLE`.

---

## 2. Low-Level Architecture (LLD)

### 2.1 Module Inventory

| Layer | File | Key Symbols & Responsibilities |
|---|---|---|
| **API Router** | `src/semabridge/api/routers/cross_platform_router.py` | `/api/cross-platform/{preview,compile,history,parity-check}` |
| **Orchestrator** | `src/semabridge/sync/cross_platform.py` | `preview_cross_platform_definitions`, `compile_cross_platform_queries`, `check_cross_platform_parity`, `list_cross_platform_history` |
| **Engine Base & Classifier** | `src/semabridge/sync/parity_engines/base.py` | `ParityEngineAdapter`, `EngineResult`, `classify_executed_value`, `_resolve_platform_deployed_view`, `_resolve_warehouse_executor_config` |
| **Engine Registry** | `src/semabridge/sync/parity_engines/__init__.py` | `get_engine_adapter(platform, mode)` |
| **Platform Engines** | `src/semabridge/sync/parity_engines/{snowflake,databricks,fabric,mock}.py` | `SnowflakeParityEngine`, `DatabricksParityEngine`, `FabricParityEngine`, `MockParityEngine` |
| **Shared Pre-Flight** | `src/semabridge/ai/project_connection.py` | `check_deployed_view_exists` (`SHOW SEMANTIC VIEWS` + `SHOW VIEWS` on Snowflake; `SHOW VIEWS` on Databricks) |
| **Frontend UI** | `frontend/src/pages/GovernanceSuitePage.jsx` | `CrossPlatformView`: metric-first header, advanced settings toggle, collapsible compiled queries, side-by-side large value cards, aligned 3-engine history columns & filters |

### 2.2 API Surface (`/api/cross-platform`)

- `POST /api/cross-platform/preview` — Generates platform DDL/DAX previews (`Snowflake`, `Databricks`, `Fabric`) with gap summaries.
- `POST /api/cross-platform/compile` — Compiles a metric for each requested engine using `project_ids` overrides, returning `{configured, query, reason, available_projects}`.
- `POST /api/cross-platform/parity-check` — Executes compiled or custom override queries across engines, runs pairwise `compare_values`, persists run history, and returns `{verdict, verdict_label, partial, compared_count, requested_count, diverging_pairs, results}`.
- `GET /api/cross-platform/history` — Returns persisted parity runs with per-engine `results` for aligned table display and JSON evidence export.

### 2.3 Sequence Diagram — Cross-Platform Parity Check

```mermaid
sequenceDiagram
    participant U as CrossPlatformView (UI)
    participant R as cross_platform_router.py
    participant S as cross_platform.py
    participant E as ParityEngineAdapter (SF/DBX/FAB)
    participant P as check_deployed_view_exists
    participant C as bi_truth_comparison.py

    U->>R: POST /api/cross-platform/parity-check (project_id, project_ids, metric_name, engines, mode, tolerance_pct)
    R->>S: check_cross_platform_parity(...)
    loop For each engine in engines
        S->>E: adapter.run(eng_pid, view, metric, custom_query)
        E->>E: is_configured(eng_pid, view=eff_view)
        alt Not configured
            E-->>S: EngineResult(status="NOT_CONFIGURED", error=reason)
        else Configured
            E->>P: check_deployed_view_exists(eng_pid, platform, clean_view)
            alt View missing in warehouse
                P-->>E: (False, "The deployed view '...' no longer exists...")
                E-->>S: EngineResult(status="EXECUTION_FAILED", error=missing_msg)
            else View exists
                E->>E: Execute SQL/DAX via platform executor
                E->>E: classify_executed_value(...)
                opt Databricks NO_VALUE
                    E->>E: SELECT 1 FROM <view> LIMIT 1 -> empty-view error if 0 rows
                end
                E-->>S: EngineResult(status="SUCCESS" | "NO_VALUE" | "EXECUTION_FAILED", value)
            end
        end
    end
    S->>C: Pairwise compare_values() across SUCCESS results
    C-->>S: verdict, diverging_pairs, compared_count, partial
    S-->>R: Parity response + persisted history entry
    R-->>U: 200 OK -> Render big side-by-side numbers + scrollIntoView
```

### 2.4 Verification
- **Cross-Platform Suite (`Tests/cross_platform_tests`)**: **22 passed** (including `test_preflight_view_check.py`, `test_parity_engines.py`, `test_fabric_discovery.py`, `test_cross_platform_parity.py`).
- **Governance Regressions (`Tests/governance_regression/test_governance_regressions.py`)**: **61 passed** (covers engine isolation, contract shapes, and frontend state hygiene).
- **Frontend**: `eslint` reports **0 new errors** on `GovernanceSuitePage.jsx`, and `npm run build` passes cleanly.

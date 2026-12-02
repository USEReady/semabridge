# Metric Comparator — High-Level & Low-Level Architecture

## 1. High-Level Architecture (HLD)

Metric Comparator executes live side-by-side metric parity checks between a **Source BI Model** (Power BI / Microsoft Fabric semantic model queried via DAX) and a **Target Warehouse** (Snowflake Semantic View or Databricks Metric View queried via SQL), normalizing both results and evaluating mathematical equivalence under an explicit tolerance and null policy.

```mermaid
flowchart LR
    UI["Frontend UI\n(MetricComparatorPage.jsx)"] -->|REST /api/bi-truth/metric-comparison/*| Router["bi_truth_router.py\n(Auth + Project Scope)"]
    Router --> Service["metric_execution/service.py\nMetricComparisonService"]
    Service -->|1. Comparability Gate| Gate["is_comparable_against_source()\nis_dimension_comparable_against_source()"]
    Service -->|2. Source Adapter| SrcReg["adapters/registry.py\nFabricAdapter / PowerBIAdapter / Mock"]
    Service -->|3. Target Builder + Executor| TgtSQL["sql_builders/{snowflake,databricks}.py\n+ SnowflakeTruthExecutor / DatabricksTruthExecutor"]
    SrcReg -->|DAX executeQueries| Fabric["Fabric / Power BI XMLA/REST"]
    TgtSQL -->|SQL| WH["Snowflake / Databricks"]
    Service -->|4. Normalize| Norm["result_normalizer.py\nnormalize_metric_value()"]
    Service -->|5. Compare| Cmp["bi_truth_comparison.py\ncompare_metric_execution()"]
    Service -->|6. Persist| Hist["Comparison Run History (DB)"]
```

### Core Architectural Principles
- **No `DEFINE MEASURE` Self-Agreement**: `build_dax_query` in `dax_shared.py` invokes the published measure directly by name (`EVALUATE ROW("Value", [Measure Name])` or `SUMMARIZECOLUMNS(...)`), never redefining the formula inline via `DEFINE MEASURE`, ensuring Fabric evaluates the true published model logic.
- **Auto-Generated Metric Guard (`is_comparable_against_source`)**: Warehouse-only synthesized metrics (`SUM_OF_*` / `is_synthesized=True`, including older ontologies lacking the property) have no measure in the source BI model and are explicitly marked `NOT_COMPARABLE` rather than failing with DAX syntax errors.
- **Honest Execution & Absence Semantics**:
  - Execution failures (`source_executed=False` or `source_error`) yield `NOT_COMPARABLE` (never `PASS` and never `0.0000%` variance).
  - `NULL_EQUALS_ZERO` applies **only** to executed queries that returned `NULL`, never to failed/unexecuted queries.
- **Platform-Agnostic Comparison Core**: `bi_truth_comparison.py` contains zero warehouse-specific logic and is shared across Metric Comparator, BI Truth, and Cross-Platform Parity.

---

## 2. Low-Level Architecture (LLD)

### 2.1 Module Inventory

| Layer | File | Key Symbols & Responsibilities |
|---|---|---|
| **API Router** | `src/semabridge/api/routers/bi_truth_router.py` | `/api/bi-truth/metric-comparison/*` endpoints + `_enforce_comparator_project_access` |
| **YAML/Semantic Comparator** | `src/semabridge/api/routers/comparator_router.py` | `/api/comparator/{parse,compare,compare-semantic}` for model-to-model YAML/OSI structural diffing |
| **Orchestrator** | `src/semabridge/ai/metric_execution/service.py` | `MetricComparisonService` (`resolve_tolerance`, `_execute_target`, `run_comparison`), `is_comparable_against_source`, `check_project_metric_comparable`, `is_dimension_comparable_against_source` |
| **Source Adapters** | `src/semabridge/ai/metric_execution/adapters/{base,registry,fabric_adapter,powerbi_adapter,mock_source_adapter,mock_target_adapter}.py` | Source DAX execution & target mock fixtures using project-stored SPN credentials |
| **DAX Builder** | `src/semabridge/ai/metric_execution/adapters/dax_shared.py` | `build_dax_query(measure_name, dimensions, slice_filters)` (`ROW`, `SUMMARIZECOLUMNS`, `CALCULATETABLE`) |
| **Target SQL Builders** | `src/semabridge/ai/metric_execution/sql_builders/{base,snowflake,databricks}.py` | `SnowflakeMetricSQLBuilder` (`SEMANTIC_VIEW(...)`), `DatabricksMetricSQLBuilder` (`SELECT MEASURE(...)`) |
| **Normalizer** | `src/semabridge/ai/metric_execution/result_normalizer.py` | `normalize_metric_value(val, null_policy)` (`STRICT_NULL` vs `NULL_EQUALS_ZERO`, 4-decimal `Decimal` precision) |
| **Comparison Engine** | `src/semabridge/ai/bi_truth_comparison.py` | `Verdict` (`PASS`, `FAIL`, `ROWS_DIFFER`, `NOT_COMPARABLE`), `compare_values`, `compare_metric_execution` |

### 2.2 API Surface (`/api/bi-truth/metric-comparison`)

- `GET /api/bi-truth/metric-comparison/health` — Integration health & dependency check.
- `GET /api/bi-truth/metric-comparison/readiness` — Checks source (Fabric/Power BI) and target (Snowflake/Databricks) readiness for a project.
- `GET /api/bi-truth/metric-comparison/models` — Lists comparable projects/models.
- `GET /api/bi-truth/metric-comparison/metrics` — Lists project metrics annotated with `source_comparable` and reason.
- `POST /api/bi-truth/metric-comparison/run` — Executes source DAX + target SQL comparison (`MetricComparisonService.run_comparison`).
- `GET /api/bi-truth/metric-comparison/history` & `GET /api/bi-truth/metric-comparison/{run_id}` — Persisted run history & evidence.
- `GET|PUT /api/bi-truth/metric-comparison/config` — Per-project tolerance & null policy configuration.

### 2.3 Sequence Diagram — Metric Comparison Run

```mermaid
sequenceDiagram
    participant U as MetricComparatorPage
    participant R as bi_truth_router.py
    participant S as MetricComparisonService
    participant F as FabricAdapter (DAX)
    participant W as Target SQL Builder + Executor
    participant C as bi_truth_comparison.py

    U->>R: POST /api/bi-truth/metric-comparison/run (project_id, metric_name, dimensions, filters)
    R->>R: _enforce_comparator_project_access(request, project_id)
    R->>S: run_comparison(...)
    S->>S: is_comparable_against_source(metric)
    alt Warehouse-only synthesized metric
        S-->>R: verdict=NOT_COMPARABLE (skipped source DAX)
    else Comparable measure
        par Execute Source & Target
            S->>F: build_dax_query(label, dims, filters) -> executeQueries
            F-->>S: source_val, source_executed, source_error
        and
            S->>W: build_metric_query(view, metric, dims, filters) -> execute
            W-->>S: target_val, target_executed, target_error
        end
        S->>S: normalize_metric_value(..., null_policy)
        S->>C: compare_metric_execution(source_val, target_val, executed flags, errors, tol)
        C-->>S: ComparisonResult (PASS | FAIL | ROWS_DIFFER | NOT_COMPARABLE)
        S-->>R: Comparison payload + persisted run_id
    end
    R-->>U: 200 OK JSON
```

### 2.4 Verification
- **Comparator Suite (`Tests/comparator_tests`)**: **63 passed**.
- **Metric Execution Suite (`Tests/metric_execution_tests`)**: **27 passed**.
- **Governance Regressions (`Tests/governance_regression/test_governance_regressions.py`)**: **61 passed** (covers `NULL_EQUALS_ZERO`, `build_dax_query`, `is_comparable_against_source`, tolerance/precision, and partitioning).

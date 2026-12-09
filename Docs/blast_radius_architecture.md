# Blast Radius Simulation — High-Level & Low-Level Architecture

## 1. High-Level Architecture (HLD)

Blast Radius Simulation answers *"If I drop, rename, or modify a source column, metric, or description, which downstream metrics, semantic models, BI reports, BI Truth cases, and AI tools will break?"* before changes reach production.

```mermaid
flowchart LR
    UI["Frontend UI\n(AIImpactModal / GovernanceSuitePage)"] -->|POST /api/governance/blast-radius| Router["governance_router.py\nsimulate_blast_radius()"]
    Router --> Sim["blast_radius.py\nBlastRadiusSimulator"]
    Sim -->|1. Ontology Graph| Ont["ontology_store\n(DomainMetric / DomainConcept / Relationships)"]
    Sim -->|2. Warehouse Check| Drift["drift/adapters/registry.py\nSnowflakeAdapter / DatabricksAdapter"]
    Sim -->|3. BI Truth Cases| BT["bi_truth_service.py\nlist_truth_cases()"]
    Sim -->|4. Consumers| Cons["BI Reports & AI Tools\n(Cortex / Genie / Fabric)"]
    Sim -->|5. Risk Scoring| Report["BlastRadiusReport\n(severity, impacted items, graph, remediation)"]
```

### Core Architectural Principles
- **Multi-Hop Transitive Graph**: Traces both direct dependants (metrics referencing a modified `COLUMN` or `TABLE` in their SQL/DAX expression) and transitive dependants (derived metrics referencing impacted metrics), building a directed graph of `ImpactNode`s and `{source, target, relationship}` edges (`computed_from`, `derives_from`).
- **Change-Type Severity Prioritization**:
  - `DROP` / structural removal → `BREAKING`
  - `MODIFY_EXPRESSION` → `DEGRADED` (`ADVISORY` risk)
  - `MODIFY_DESCRIPTION` → description impact check without breaking structural calculations
  - `ADD` (unmanaged column addition) → `SAFE` / `INFO` (`status: "ok"`)
- **Explicit Empty Consumer Messaging**: Categories with zero downstream consumers return populated explanatory `empty_messages` rather than silent empty arrays, and leaf metrics with no dependants cleanly report `0` impacted downstream items.

---

## 2. Low-Level Architecture (LLD)

### 2.1 Module Inventory

| Layer | File | Key Symbols & Responsibilities |
|---|---|---|
| **API Router** | `src/semabridge/api/routers/governance_router.py` | `POST /api/governance/blast-radius` (`simulate_blast_radius(req: BlastRadiusRequest) -> BlastRadiusReport`) |
| **Simulator Core** | `src/semabridge/governance/blast_radius.py` | `BlastRadiusSimulator`, `BlastRadiusReport`, `ImpactedItem`, `ImpactNode`, `Metric`, `build_graph`, `extract_stated_dimension_constraints` |
| **Risk Classifier** | `src/semabridge/governance/risk_classifier.py` | Risk classification rules for structural vs. advisory changes |
| **AI Impact** | `src/semabridge/governance/ai_impact.py`, `ai_impact_service.py` | AI consumer & verified query impact evaluation |
| **Ontology Store** | `src/semabridge/ontology/store.py` | `ontology_store.domains_for(...)` providing metrics, concepts, and relationships |
| **Warehouse Adapters** | `src/semabridge/governance/drift/adapters/registry.py` | Warehouse reference checks for live semantic views |

### 2.2 Key Data Contracts (`blast_radius.py`)

- **`BlastRadiusReport` (Pydantic `BaseModel`)**:
  - `target` (`str`), `category` (`Optional[str]`), `model_source` (`str`)
  - `severity` (`BREAKING` | `DEGRADED` | `SAFE`), `risk`, `status`
  - `impacted_items` (`List[ImpactedItem]`), `total` (`int`)
  - `nodes` (`List[ImpactNode]` — target marked `is_target=True, risk="INFO"`), `edges` (`List[Dict[str, str]]`)
  - `warehouse_references` (`List[str]`), `messages` (`Dict[str, str]`), `truncated` (`bool`)
- **`BlastRadiusSimulator` Methods**:
  - `simulate(...)` / `simulate_impact(...)` — Main entry point dispatching by change type:
    - `_addition_metrics(...)`: Evaluates `ADD` changes (`SAFE` / `INFO`).
    - `_description_metrics(...)`: Evaluates `MODIFY_DESCRIPTION`.
    - `_structural_metrics(...)`: Evaluates `DROP` and `MODIFY_EXPRESSION`.
  - `_direct_dependants(target, target_type)` — Uses `_ident_in_expr` and `_norm_ident` to match column/metric identifiers in expressions (with optional `table_filter`).
  - `_simulate_metrics_model(...)` — Traverses direct + transitive metric dependencies and attaches `build_graph(report)`.
  - `_consumers(view_name)` — Collects BI Truth cases (`_get_bi_truth_cases`), BI report consumers, and AI tool consumers.

### 2.3 Sequence Diagram — Blast Radius Simulation

```mermaid
sequenceDiagram
    participant U as UI / Caller
    participant G as governance_router.py
    participant B as BlastRadiusSimulator
    participant O as ontology_store
    participant T as bi_truth_service.py

    U->>G: POST /api/governance/blast-radius (project_id, target, target_type, change_type)
    G->>O: Load domain(s) for project_id
    G->>B: simulate(target, target_type, change_type, ...)
    alt change_type == ADD
        B->>B: _addition_metrics() -> severity="SAFE"
    else change_type == MODIFY_DESCRIPTION
        B->>B: _description_metrics() -> check description consumers
    else DROP / MODIFY_EXPRESSION
        B->>B: _structural_metrics()
        B->>B: _direct_dependants() via _ident_in_expr()
        B->>B: BFS/transitive walk across derived metrics
        B->>T: _get_bi_truth_cases(project_id)
        B->>B: _consumers(view_name) -> BI reports + AI tools
    end
    B->>B: build_graph(report) -> nodes + edges
    B-->>G: BlastRadiusReport
    G-->>U: 200 OK JSON
```

### 2.4 Verification
- **Test Suite**: `Tests/blast_radius_tests` (**53 passed**, 15 live e2e skipped when API server URL is unset).
- **Live Verification**:
  - `INDICATORS.LIFE_EXPECTANCY_YRS` → **69 metrics, 69 edges**.
  - `SALES.PRODUCTREVENUE` → **4 metrics, 4 edges**.
  - Leaf metrics (`LIFE_EXPECTANCY`, `TOTAL_REVENUE`) cleanly return `0` impacted downstream dependants.

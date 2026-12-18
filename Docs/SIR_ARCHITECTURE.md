# SemaBridge — SIR (Semantic Intermediate Representation) Architecture Guide

## 1. What Is SIR in Simple Words?

**SIR (Semantic Intermediate Representation)** is the **universal semantic blueprint** at the center of SemaBridge.

Every BI tool and data warehouse describes business logic differently:
- **Power BI & Microsoft Fabric** write measures in **DAX** (`CALCULATE`, `DIVIDE`, `TOTALYTD`, `SAMEPERIODLASTYEAR`).
- **Tableau** uses **LOD expressions** (`{ FIXED [Region] : SUM([Sales]) }`).
- **Snowflake** uses **`CREATE SEMANTIC VIEW`** DDL (`TABLES`, `RELATIONSHIPS`, `FACTS`, `DIMENSIONS`, `METRICS`) and Cortex Analyst YAML.
- **Databricks** uses Unity Catalog **`CREATE VIEW ... WITH METRICS LANGUAGE YAML`**.

Without SIR, syncing **4 BI tools** with **2 warehouses** in both directions requires writing **$4 \times 2 \times 2 = 16$ custom translators**. Whenever one formula rule changes, translators drift apart.

With **SIR**, every connector only speaks **one** neutral format:
1. **Source plugins** read their native model and convert it **into SIR**.
2. **SemaBridge's core** validates, diffs, governs, and symbolically tests the **SIR model**.
3. **Target plugins** render **SIR** into their native warehouse DDL or BI model format.

```mermaid
flowchart LR
  subgraph Sources["Source Connectors (Extract to SIR)"]
    PBI["Power BI (.pbix / .bim)"]
    FAB["Microsoft Fabric (TMDL)"]
    TAB["Tableau (.twb / .twbx)"]
    SFSrc["Snowflake Semantic View"]
    DBXSrc["Databricks Metric View"]
  end

  SIR["SIRModel\n(Immutable, Tool-Neutral Blueprint)"]

  subgraph Core["Core Engine on SIR"]
    VER["PostgreSQL Symbolic Verifier (Dry-Run checks)"]
    MRK["Merkle-DAG Change Detector"]
    DRP["DropLedger Transparency"]
  end

  subgraph Targets["Target Connectors (Deploy from SIR)"]
    SFTgt["Snowflake SEMANTIC VIEW + Cortex YAML"]
    DBXTgt["Databricks Unity Catalog METRIC VIEW"]
    FABTgt["Fabric / Power BI Model"]
  end

  PBI --> SIR
  FAB --> SIR
  TAB --> SIR
  SFSrc --> SIR
  DBXSrc --> SIR
  SIR --> VER
  SIR --> MRK
  SIR --> DRP
  SIR --> SFTgt
  SIR --> DBXTgt
  SIR --> FABTgt
```

---

## 2. How SIR Is Organized (Module-by-Module)

All SIR definitions live in [src/semabridge/sir/](file:///Users/bonifacea/Desktop/Docs/Projects/Semabridge_code/semabridge/src/semabridge/sir/__init__.py). Every object in SIR is **immutable (`frozen=True`)** and strictly typed with Pydantic — meaning once a `SIRModel` is built, no plugin can accidentally mutate it in place, and every model serializes cleanly to JSON for versioned snapshots and rollbacks.

| File | Layer | Plain-English Responsibility |
|---|---|---|
| [types.py](file:///Users/bonifacea/Desktop/Docs/Projects/Semabridge_code/semabridge/src/semabridge/sir/types.py) | Shared Types | Canonical data types (`INTEGER`, `DECIMAL`, `FLOAT`, `STRING`, `DATE`, `DATETIME`, `BOOLEAN`) and operator enums (`SUM`, `COUNT_DISTINCT`, `YTD`, `PRIOR_YEAR`, etc.). |
| [graph.py](file:///Users/bonifacea/Desktop/Docs/Projects/Semabridge_code/semabridge/src/semabridge/sir/graph.py) | **Layer A — Model Graph** | Tables, columns, join relationships, calendars, hierarchies, row-level security (RLS), presentation metadata (synonyms, descriptions, folders), and report visual lineage. |
| [scalar.py](file:///Users/bonifacea/Desktop/Docs/Projects/Semabridge_code/semabridge/src/semabridge/sir/scalar.py) | **Layer B — Row-Level Math** | Expressions evaluated **row by row** (calculated columns, `WHERE` filter predicates, `CASE WHEN`, `IN`, `IS NULL`, type casts, date math). |
| [metrics.py](file:///Users/bonifacea/Desktop/Docs/Projects/Semabridge_code/semabridge/src/semabridge/sir/metrics.py) | **Layer C — Aggregated KPIs** | Business measures / KPIs represented as a composable tree of **14 universal metric building blocks** (plus explicit non-SQL markers). |
| [merkle.py](file:///Users/bonifacea/Desktop/Docs/Projects/Semabridge_code/semabridge/src/semabridge/sir/merkle.py) | **Change Fingerprinting** | Computes SHA-256 hashes for every table, join, and metric so SemaBridge knows which metrics are **`new`**, **`modified`**, or **`unchanged`**. |
| [drop_ledger.py](file:///Users/bonifacea/Desktop/Docs/Projects/Semabridge_code/semabridge/src/semabridge/sir/drop_ledger.py) | **Drop Transparency** | Records every measure intentionally excluded (e.g., hex color formatting helpers) or unresolved, with the exact reason — nothing is ever silently dropped. |

---

## 3. Deep Dive Into the Three Layers of `SIRModel`

### 3.1 Layer A — The Business Model Graph ([graph.py](file:///Users/bonifacea/Desktop/Docs/Projects/Semabridge_code/semabridge/src/semabridge/sir/graph.py))

`SIRModel` is the root container for a semantic model. It holds:

- **`tables` (`SIRTable`)**: Physical tables, SQL query tables, calculated tables, or UI field-parameter tables. Each table contains typed `SIRColumn` items, optional `RowCalc` calculated columns, `is_fact` classification, and physical binding hints (`physical_database`, `physical_schema`, `physical_table`).
- **`joins` (`SIRJoin`)**: Directed relationships (`from_table_id → to_table_id`), join keys, cardinality (`many_to_one`, `one_to_one`, `many_to_many`), cross-filter direction, and `is_active` status.
- **`presentation` (`SIRPresentation`)**: Carried on every table, column, and metric — stores `label`, `description`, `display_folder`, `format_string`, `is_hidden`, `business_owner`, and deduplicated `synonyms` (tagged with `SynonymOrigin` such as authored vs. report visual alias).
- **`calendars` & `hierarchies`**: Fiscal-year calendar settings and drill-down levels (`Year → Quarter → Month`).
- **`security_policies` (`SIRSecurityPolicy`)**: Row-Level Security (RLS) role predicates expressed as portable `ScalarExpr` trees.
- **`visual_bindings` (`SIRVisualBinding`)**: Records which BI report pages and visuals use each column or metric — powering SemaBridge's **Blast Radius** impact view and visual synonym extraction.

---

### 3.2 Layer B — Row-Level Expressions ([scalar.py](file:///Users/bonifacea/Desktop/Docs/Projects/Semabridge_code/semabridge/src/semabridge/sir/scalar.py))

Whenever logic runs **on an individual row** — either inside a calculated column (`RowCalc`) or inside a metric filter (`Product[IsVanArsdel] = "Yes"`) — SIR represents it using `ScalarExpr` nodes:

| Node | Meaning | Example |
|---|---|---|
| `ColumnRef` | Column on a table | `SalesFact.Units` |
| `RelatedColumnRef` | Lookup across a join (`RELATED(...)`) | `Product.Category` referenced from `SalesFact` |
| `Literal` | Typed constant | `'Yes'`, `100`, `0.55`, `TRUE` |
| `ScalarOp` / `ScalarUnary` | Arithmetic, comparison, boolean logic | `Price * Qty`, `Score >= 65`, `NOT IsHidden` |
| `ScalarCase` | Multi-branch conditional (`IF` / `SWITCH`) | `CASE WHEN Score < 65 THEN 'Low' ELSE 'High' END` |
| `ScalarIn` / `ScalarNullCheck` | Set membership & null/blank checks | `Channel IN ('Online', 'Retail')`, `Product IS NULL` |
| `ScalarFunc` | Portable scalar functions | `COALESCE`, `CAST`, `LOWER`, `UPPER`, `DATE_TRUNC`, `DATE_ADD`, `ROUND`, `FLOOR`, `ABS` |

---

### 3.3 Layer C — The Metric AST ([metrics.py](file:///Users/bonifacea/Desktop/Docs/Projects/Semabridge_code/semabridge/src/semabridge/sir/metrics.py))

KPIs and measures cannot be represented as plain row math because their value depends on **grouping, joins, filter overrides, and calendar windows**. SIR captures business KPIs using composable `MetricExpr` nodes:

| # | SIR Metric Node | BI Equivalent | How Targets Render It |
|---|---|---|---|
| 1 | **`MeasureAgg`** | `SUM(x)`, `AVG(x)`, `MIN`, `MAX`, `COUNT`, `DISTINCTCOUNT`, `COUNTROWS` | Standard SQL aggregate (`SUM(...)`, `COUNT(DISTINCT ...)`), wrapping row filters inside `CASE WHEN ... END` when needed. |
| 2 | **`StatAgg`** | `MEDIAN`, `PERCENTILE.INC`, `STDEV`, `VAR` | `MEDIAN(...)`, `PERCENTILE_CONT(...)` (Snowflake) / `PERCENTILE_APPROX(...)` (Databricks). |
| 3 | **`MetricConst`** | Numeric constant (`0`, `100.0`, `BLANK()`) | Literal number or `CAST(NULL AS DOUBLE)`. |
| 4 | **`MetricRef`** | Referencing another measure `[Total Units]` | Inlined AST expansion (Snowflake/PostgreSQL checker) or `MEASURE(...)` (Databricks when unfiltered). |
| 5 | **`MetricOp`** | `[Revenue] - [Cost]`, `INT([Share] * 100)`, `ROUND`, `ABS`, `ISBLANK([M])` | Aggregate-level arithmetic, rounding, floor/ceiling, or null checks. |
| 6 | **`MetricCase`** | `IF([Margin] < 0, 1, IF([Margin] > 0.2, 3, 2))` | SQL `CASE WHEN <metric_cond> THEN <metric_res> ... END`. |
| 7 | **`Ratio`** | `DIVIDE([Numerator], [Denominator], 0)` | `(CAST(num AS DOUBLE) / NULLIF(CAST(den AS DOUBLE), 0))` wrapped with `COALESCE(..., 0)` so division by zero never fails. |
| 8 | **`LetBinding` & `LocalVarRef`** | DAX `VAR x = ... RETURN ...` | Evaluates bound metric variables once and substitutes them cleanly into the return expression. |
| 9 | **`ContextModifier`** | DAX `CALCULATE([Sales], Product[IsVanArsdel] = "Yes", ALL(Date))` | Pushes row filter predicates down into leaf aggregations (`SUM(CASE WHEN cond THEN col ELSE NULL END)`). |
| 10 | **`RelationshipScope`** | DAX `USERELATIONSHIP(Sales[ShipDate], Date[Date])` | Marks an inactive/role-playing join active for that metric's subgraph. |
| 11 | **`GrainLockedAgg`** | Tableau `{ FIXED [Customer] : SUM([Sales]) }` / `SUMX(VALUES(...))` | Locks inner aggregation grain before outer rollup. |
| 12 | **`TimeShift`** | `TOTALYTD`, `TOTALQTD`, `SAMEPERIODLASTYEAR`, `DATEADD`, rolling windows | Injects dialect-specific date window predicates (`DATE_TRUNC`, `DATEADD` / `TIMESTAMPADD` / `INTERVAL`). |
| 13 | **`WindowMetric`** | `RANKX`, running totals, moving averages | Analytic `RANK() OVER (...)` / `SUM(...) OVER (ROWS BETWEEN ...)`. |
| 14 | **`SemiAdditive`** | `LASTNONBLANK`, `CLOSINGBALANCEMONTH` | `MAX_BY(val, date_col)` (Snowflake/Databricks) (native semi-additive measure; the PostgreSQL checker verifies only the inner metric). |

#### Non-SQL Transparency Nodes
Not every BI measure is a warehouse number — Power BI authors frequently create measures returning CSS hex colors (`"#28A745"`), SVG icons, or dynamic title text. Instead of failing or silently hiding them, SIR assigns one of two explicit nodes:
- **`ExcludedByDesign`**: Valid BI presentation helpers (`ui_presentation_helper`, `dynamic_text_label`, `field_parameter_slicer`) that do not belong in a SQL semantic view.
- **`UnresolvedExpr`**: Any formula containing an unsupported construct, recorded with its exact reason and source DAX.

In `SIRModel.with_propagated_deployability()`, SemaBridge walks all metrics in **topological order**: if Metric B depends on Metric A and Metric A is non-deployable, Metric B is automatically marked non-deployable with a clear upstream dependency explanation.

---

## 4. End-to-End Execution Flow: How SIR Works During a Run

```mermaid
sequenceDiagram
  participant Src as Source Plugin (e.g. Power BI)
  participant Fml as DAX Compiler (formula/)
  participant Gov as Ontology & Field Overrides
  participant Mrk as Merkle Hasher (merkle.py)
  participant Ver as PostgreSQL Verifier (verifier/)
  participant Tgt as Target Compiler (e.g. Snowflake)

  Src->>Fml: Raw tables, joins, DAX formulas
  Fml-->>Src: Validated SIRModel + DropLedger
  Src->>Gov: Apply user synonym merges & column bindings
  Gov->>Mrk: Compute SHA-256 hashes & diff vs prior snapshot
  Mrk-->>Gov: Metric states (new / modified / unchanged)
  Gov->>Ver: Run 50ms synthetic SQL check on all deployable metrics
  Ver-->>Tgt: Verified SIRModel passes readiness gate
  Tgt->>Tgt: Render SQL via SqlAstRenderer & execute staged DDL
```

### Step 1 — Extraction & Formula Lowering ([formula/](file:///Users/bonifacea/Desktop/Docs/Projects/Semabridge_code/semabridge/src/semabridge/formula/compiler.py))
1. The source connector (e.g., [pbix_extractor.py](file:///Users/bonifacea/Desktop/Docs/Projects/Semabridge_code/semabridge/src/semabridge/endpoints/bi/powerbi/pbix_extractor.py) or Fabric TMDL parser) extracts tables, data types, relationships, synonyms, and raw DAX strings.
2. [parser.py](file:///Users/bonifacea/Desktop/Docs/Projects/Semabridge_code/semabridge/src/semabridge/formula/parser.py) tokenizes and parses each DAX expression into a syntax tree.
3. [scalar.py](file:///Users/bonifacea/Desktop/Docs/Projects/Semabridge_code/semabridge/src/semabridge/formula/scalar.py) and [compiler.py](file:///Users/bonifacea/Desktop/Docs/Projects/Semabridge_code/semabridge/src/semabridge/formula/compiler.py) lower DAX patterns (`CALCULATE`, `DIVIDE`, `SWITCH`, `VAR/RETURN`, `TOTALYTD`, `SAMEPERIODLASTYEAR`, `FILTER(ALL(...))`, `ISBLANK`, `COUNTBLANK`) into canonical `ScalarExpr` and `MetricExpr` trees.

### Step 2 — Governance Overrides Without Mutating Source Files
Before Dry-Run or Sync, user choices from the Wizard are applied as pure `SIRModel → SIRModel` transformations:
- **Step 3 Ontology Review ([preflight_review.py](file:///Users/bonifacea/Desktop/Docs/Projects/Semabridge_code/semabridge/src/semabridge/governance/preflight_review.py))**: Folds duplicate metrics into a primary metric's `synonyms` tuple and applies edited descriptions.
- **Step 4 Column & Target Match ([field_mapping.py](file:///Users/bonifacea/Desktop/Docs/Projects/Semabridge_code/semabridge/src/semabridge/governance/field_mapping.py))**: Binds SIR tables/columns to existing physical warehouse tables/columns or excludes user-unchecked metrics.

### Step 3 — Merkle-DAG Fingerprinting ([merkle.py](file:///Users/bonifacea/Desktop/Docs/Projects/Semabridge_code/semabridge/src/semabridge/sir/merkle.py))
`compute_merkle_snapshot(model)` computes deterministic SHA-256 hashes bottom-up:
1. **`table_hashes`**: Hash of each table's columns, types, and calculated columns.
2. **`join_hashes`**: Hash of each join definition **plus** the hashes of the two tables it connects.
3. **`metric_hashes`** *(in topological dependency order)*: Hash of the metric's AST + presentation **plus** the hashes of every upstream table, join, and referenced metric it touches.

Because hashes cascade upward like a Git Merkle tree:
- Renaming a column or changing a join automatically marks every affected downstream KPI as **`modified`**.
- Untouched KPIs stay **`unchanged`**.
- Every successful sync saves the full `SIRModel` JSON + `model_hash` in SQLite/PostgreSQL so any historical snapshot can be diffed or rolled back in one click.

### Step 4 — Symbolic Verification on a PostgreSQL Scratch Database ([symbolic.py](file:///Users/bonifacea/Desktop/Docs/Projects/Semabridge_code/semabridge/src/semabridge/verifier/symbolic.py), [scratch_db.py](file:///Users/bonifacea/Desktop/Docs/Projects/Semabridge_code/semabridge/src/semabridge/verifier/scratch_db.py))
Before any warehouse warehouse credits are spent or production views are touched:
1. SemaBridge opens one transaction on the PostgreSQL database in `SEMABRIDGE_VERIFIER_DATABASE_URL`; it is always rolled back, so nothing is kept.
2. Creates every `SIRTable` as a temporary table with exact column types and seeds deterministic edge-case rows (zeros, `NULL`s, matching join keys, dates).
3. Renders every deployable `SIRMetric` into PostgreSQL SQL via [renderer.py](file:///Users/bonifacea/Desktop/Docs/Projects/Semabridge_code/semabridge/src/semabridge/sql_ast/renderer.py), builds the required `LEFT JOIN` path from `SIRJoin` edges, and executes the query.
4. Flags broken join paths (CROSS JOIN fan-out warnings) or type mismatches (each query in its own savepoint, so one failure does not stop the rest). Sync is blocked by `SyncReadinessGateError` if verification fails.

### Step 5 — Multi-Dialect Rendering & Staged Deployment ([sql_ast/](file:///Users/bonifacea/Desktop/Docs/Projects/Semabridge_code/semabridge/src/semabridge/sql_ast/renderer.py))
Once verified, the target plugin compiles the `SIRModel`:
- **Snowflake ([snowflake/compiler.py](file:///Users/bonifacea/Desktop/Docs/Projects/Semabridge_code/semabridge/src/semabridge/endpoints/data/snowflake/compiler.py))**: Infers `PRIMARY KEY`s from `SIRJoin` targets, splits numeric fact columns (`FACTS`) from attributes (`DIMENSIONS`), re-homes cross-table metrics to reachable root tables, renders all metric SQL via `SqlAstRenderer(SqlDialect.SNOWFLAKE)`, validates the `SEMANTIC VIEW` in `SEMABRIDGE_STAGING`, promotes it to the production schema, and emits Cortex Analyst YAML.
- **Databricks ([databricks/plugin.py](file:///Users/bonifacea/Desktop/Docs/Projects/Semabridge_code/semabridge/src/semabridge/endpoints/data/databricks/plugin.py))**: Renders `SqlAstRenderer(SqlDialect.DATABRICKS)` expressions (using native `MEASURE(...)` references where supported) into Unity Catalog `METRIC VIEW` DDL.

---

## 5. Concrete Walkthrough: One Real Measure End-to-End

From `Competitive Marketing Analysis (More Synonyms) (1).pbix`:

### 1. Source DAX in Power BI
```dax
Total VanArsdel Units YTD =
CALCULATE(
    TOTALYTD(SUM('SalesFact'[Units]), 'Date'[Date]),
    'Product'[IsVanArsdel] = "Yes"
)
```

### 2. Canonical SIR Representation (`SIRMetric`)
```text
SIRMetric(
  metric_id = "total_vanarsdel_units_ytd",
  source_name = "Total VanArsdel Units YTD",
  home_table_id = "salesfact",
  expr = ContextModifier(
    add_filters = (
      ScalarOp(op="=", left=ColumnRef("product", "isvanarsdel"), right=Literal("Yes")),
    ),
    metric = TimeShift(
      window = TimeWindowKind.YTD,
      date_column = ColumnRef("date", "date"),
      metric = MeasureAgg(op=AggOp.SUM, expr=ColumnRef("salesfact", "units"))
    )
  )
)
```

### 3. Rendered SQL per Engine (from the Same SIR Tree)
- **PostgreSQL Pre-Flight Check**:
  ```sql
  SUM(CASE
    WHEN ("product"."isvanarsdel" = 'Yes')
     AND (CAST("date"."date" AS DATE) >= CAST(DATE_TRUNC('year', CURRENT_DATE) AS DATE)
          AND CAST("date"."date" AS DATE) <= CURRENT_DATE)
    THEN "salesfact"."units"
    ELSE NULL
  END)
  ```
- **Snowflake `SEMANTIC VIEW` (`METRICS` clause)**:
  ```sql
  SALESFACT."TOTAL_VANARSDEL_UNITS_YTD" AS SUM(CASE
    WHEN (PRODUCT."ISVANARSDEL" = 'Yes')
     AND (CAST(TBL_DATE."DATE" AS DATE) >= CAST(DATE_TRUNC('year', CURRENT_DATE()) AS DATE)
          AND CAST(TBL_DATE."DATE" AS DATE) <= CURRENT_DATE())
    THEN SALESFACT."UNITS"
    ELSE NULL
  END) COMMENT = 'Total VanArsdel Units YTD'
  ```

---

## 6. Architectural Guardrails Protecting SIR

Enforced automatically on every test run in [test_architecture_gates.py](file:///Users/bonifacea/Desktop/Docs/Projects/Semabridge_code/semabridge/tests/architectural/test_architecture_gates.py):

1. **Zero Endpoint Coupling**: `src/semabridge/sir/` never imports Power BI, Fabric, Tableau, Snowflake, or Databricks modules. Adding a new BI tool or warehouse never requires changing SIR core classes.
2. **Strict Immutability**: Every SIR node sets `ConfigDict(frozen=True, extra="forbid")`, guaranteeing deterministic hashing and thread-safe snapshot caching.
3. **400-Line Modularity Ceiling**: Every module in `sir/`, `formula/`, `sql_ast/`, and `verifier/` stays strictly under 400 lines so each stage of compilation remains easy to read, test, and extend.


# SemaBridge — Target Architecture Specification

- **Vector Blueprint**: [semabridge_target_architecture.svg](architecture/semabridge_target_architecture.svg)
- **Companion Docs**: [ARCHITECTURE_AND_ROADMAP.md](ARCHITECTURE_AND_ROADMAP.md) · [GATES.md](GATES.md)

---

## 1. The Goal: What SemaBridge Exists to Solve

Enterprises lock decades of trusted business logic — KPIs, measures, filter rules, time intelligence (`YTD`, `YoY`), calculated columns, hierarchies, and table joins — inside BI tools (**Power BI**, **Microsoft Fabric**, **Tableau**, **Looker**, **Qlik**), while raw data and AI assistants (**Snowflake Cortex Analyst**, **Databricks AI/BI Genie**, **BigQuery**) sit in cloud data warehouses without those definitions.

**SemaBridge's Core Goal**: Act as the **Universal Bidirectional `BI ↔ Data` Semantic Compiler & Verification Plane** — syncing **BI semantic models (`Power BI`, `Fabric`, `Tableau`, `Looker`) into cloud data warehouse semantic layers (`Snowflake`, `Databricks`, `BigQuery`) AND publishing governed data warehouse semantic layers back into BI tools (`Data → Fabric TMDL / Power BI / Tableau .tds`)** with 100% mathematical fidelity (or explicit `DropLedger` transparency), proving numerical parity continuously, and running via a single command on **Azure**, as a **Snowflake Native App**, or as a **Databricks Native App**.

---

## 2. How the Legacy Pipeline Works (292,433 LOC)

```mermaid
flowchart LR
    S["Sources<br/>Fabric · PBIX · (Partial Tableau)"] --> O["OSI Intermediate Model<br/>(Tables/Joins + Raw DAX Strings)"]
    O --> C["6 Overlapping DAX Converters<br/>(AST + Regex + Direct LLM SQL)"]
    C --> P["TargetAdapter (Step 9)"]
    P --> SF["Snowflake<br/>Legacy SnowflakeEmitter"]
    P --> DBX["Databricks<br/>Planner &amp; Safe Deploy<br/>(+ 8.8k Legacy Publisher)"]
    SF & DBX --> G["Governance &amp; AI<br/>Parity · BI-Truth · Drift · Blast Radius"]
```

### Proven Foundations Preserved in the Redesign
- **Multi-Replica Control Plane**: PostgreSQL shared state and `FOR UPDATE SKIP LOCKED` durable workers.
- **Per-Run Safety**: `ContextVar` SQL allowlists, scoped run credentials, 24h fingerprinted Plan-Once Readiness Gate, and `DropLedger` loss accounting.
- **Staged Deployment Discipline**: Deterministic join/rename planning, stored deployment intents, restricted staging schema, catalog object ownership checks, active leases, statement journals, and read-back verification.

---

## 3. What Needs Improvement: 5 Structural Bottlenecks

1. **Raw DAX Strings in `OSI + SML` ($N \times M$ Lock-In)**: `OSI` and `SML` carry raw DAX strings and pre-rendered Snowflake SQL strings instead of a neutral expression AST, forcing ~40 converter files to assume every source is Power BI/Fabric DAX and blocking Tableau LODs, LookML, or Qlik.
2. **Generational Code Accretion (`292,433 LOC`)**: Dual IRs (`intermediate/` + `sml/`), 6 coexisting DAX translation stacks (`39k LOC`), dual Databricks deployers (`8,841 LOC` publisher + `target_backends/databricks/`), string-concatenated DDL builders, `44k LOC` in `api/`, and `68k LOC` in hardcoded React connector pages.
3. **Asymmetric Targets & Scattered `if target == "DATABRICKS"`**: Snowflake bypasses `TargetBackend`, and Parity, BI-Truth, Drift, and Ask AI branch on target names rather than calling plugin interfaces.
4. **Direct `DAX → Raw SQL` LLM Translation & Full Re-Runs**: LLM fallback outputs raw target SQL (risking dialect hallucinations), every sync recompiles the entire model, JSON-blob state suffers write contention, and tenant isolation relies on Python route checks instead of PostgreSQL RLS.
5. **Cloud & Native App Packaging Friction**:
   - **Snowflake Native App**: Bundled `postgres` sidecar with hardcoded password + missing `/snowflake/session/token` & Caller's Rights auth.
   - **Databricks App**: Raw `source_code_path: ../..` misses gitignored `frontend/dist`, hits upload limits, and requires manual Lakebase + pre-created secrets before first boot.
   - **Azure**: Needs `azure.yaml` (`azd up`), pre-start migration Init Job, KEDA `0 → N` worker autoscaling, and passwordless Entra Managed Identity DB auth.

---

## 4. The New Target Architecture ("LLVM for Business Semantics")

![SemaBridge Target Architecture Blueprint](architecture/semabridge_target_architecture.svg)

### Five Core Architectural Pillars

| Pillar | Design | Why This Is the Best Way |
| :--- | :--- | :--- |
| **1. Typed Semantic Algebra (`SIR`)** | 8 language-neutral AST operators (`MeasureAgg`, `ContextModifier`, `GrainLockedAgg`, `TimeShift`, `SemiAdditive`, `Ratio`, `RowCalc`, `UnresolvedExpr`) + **SQLGlot** scalar ASTs. | Turns $N \times M$ into **$N + M$**. Power BI `CALCULATE`, Tableau `FIXED/EXCLUDE` LODs, and LookML lower into the exact same semantic graph. |
| **2. Symmetric Plugin SPI** | `SourcePlugin` (`discover`, `extract_to_sir`, `truth_query`) × `SemanticTargetPlugin` (`probe`, `lower`, `plan`, `deploy`, `metric_sql`, `ask_ai`) + JSON-Schema UI forms. | Adding a new BI tool or warehouse takes **~3k LOC in 1 folder** with **zero edits** to Core, Parity, Drift, Blast Radius, or React wizard pages. |
| **3. Neuro-Symbolic AI Lifter + SQL Check** | LLM lifts unknown BI formulas into **typed `SIR` JSON** (never raw warehouse SQL), verified against a 30-row synthetic edge-case star schema of temporary tables on a **PostgreSQL** scratch database (`SEMABRIDGE_VERIFIER_DATABASE_URL`; rolled back, nothing kept). | Eliminates SQL hallucinations/injection, translates once for *all* target warehouses, and catches 95% of fan-out/NULL bugs at **\$0 cloud cost**. |
| **4. Merkle-DAG Engine, PG RLS & `pgvector`** | Content-hash every table/join/measure node; normalize append-heavy tables with **PostgreSQL Row-Level Security (RLS)** + **`pgvector`**; sandbox `.pbix`/`.twbx` parsing. | **85–95% faster** incremental syncs on large models, mathematically enforced multi-tenant RBAC, and stateless `~150 MB` worker pods. |
| **5. Zero-Config Host Runtime & `<10 MB` Wheel** | Bundle `frontend/dist` inside `semabridge-*.whl` + 4 Host Adapters (`HostIdentity`, `HostTargetAuth`, `HostStateStore`, `HostLLM`). | True **1-command deploy** (`azd up`, `snow app run`, `databricks bundle deploy`) with auto-bound warehouse auth and zero-egress host LLMs (`CORTEX.COMPLETE`, Mosaic AI, Azure OpenAI). |

---

## 5. Turnkey Deployment Matrix: Azure vs. Snowflake Native App vs. Databricks App

| Capability | Azure (`azd up`) | Snowflake Native App (`snow app run`) | Databricks App (`databricks bundle deploy`) |
| :--- | :--- | :--- | :--- |
| **Artifact** | Slim OCI image wrapping `semabridge.whl` | Slim OCI image wrapping `semabridge.whl` (0 sidecars) | `semabridge.whl` (with bundled SPA) via DAB `artifacts` |
| **User SSO** | Entra EasyAuth (`X-MS-CLIENT-PRINCIPAL-*`) | SPCS `Sf-Context-Current-User` | Proxy `X-Forwarded-Email` |
| **Warehouse Auth** | Key Vault + OAuth OBO | `/snowflake/session/token` + `executeAsCaller: true` | `X-Forwarded-Access-Token` (OBO) + App Service Principal |
| **State Store** | PG Flexible Server (Entra Managed Identity) | **Snowflake Hybrid Tables (Unistore)** | **Auto-bound Lakebase Resource** (rotated OAuth) |
| **Host LLM (0 Egress)** | Private VNet Azure OpenAI | `SNOWFLAKE.CORTEX.COMPLETE` | Mosaic AI Model Serving (`CAN_QUERY`) |

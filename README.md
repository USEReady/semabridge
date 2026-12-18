# SemaBridge

**SemaBridge** is an enterprise **Bidirectional `BI ↔ Data Warehouse` Semantic Compiler, Mathematical Verifier, and Governance Plane**.

It compiles semantic models between BI platforms (**Power BI `.pbix`**, **Microsoft Fabric**, **Tableau `.twb/.twbx/.tds`**) and cloud data warehouse semantic layers (**Snowflake Semantic Views**, **Databricks Unity Catalog Metric Views**) through a typed, 3-layer **Semantic Intermediate Representation (`SIR`)** — checking every generated measure on a **PostgreSQL** scratch database (temporary tables, rolled back) before anything touches production.

---

## Key Capabilities

- **True $N + M$ Bidirectional Compiler**: Any BI endpoint (`powerbi`, `fabric`, `tableau`) syncs into any Data endpoint (`snowflake`, `databricks`) — and governed warehouse semantic layers publish back to BI (`TMSL model.bim`, `.tds`).
- **Complete 3-Layer `SIR` Grammar**: Separates Model/Presentation/Security entities, Row-Level `ScalarExpr`, and 14 Aggregate `MetricExpr` operators with deterministic Merkle SHA-256 subgraph diffing and explicit `DropLedger` loss accounting.
- **PostgreSQL Symbolic Pre-Verification + Guarded Neuro-Symbolic AI Lifter**: Lifts unknown BI formulas into schema-checked `SIR` JSON (never raw SQL) gated by synthetic star-schema verification.
- **Enterprise Governance Suite**: Platform-exact Parity SQL (`SEMANTIC_VIEW(...)` & `SELECT MEASURE(...)`), Stored-Baseline BI-Truth, Exact-AST Blast Radius (metrics, visuals, Genie spaces, Cortex agents), Cross-Platform View Diff, Overlap Merge Suggestions, Canonical KPIs, Project RBAC (`viewer` / `editor` / `admin`), and an immutable Audit Trail.
- **Turnkey Single-Command Deployment**: Runs from one self-contained artifact locally, on **Azure Container Apps (`azd up`)**, as a **Snowflake Native App (`snow app run`)**, or as a **Databricks Native App (`databricks bundle deploy`)**.

---

## Quick Start (Local)

```bash
# 1. Run architectural gates & full test suite
make test

# 2. Build & bundle the React SPA + start the unified API/UI server on :8002
make bundle-ui
PYTHONPATH=src .venv/bin/python -m semabridge.cli.app serve --port 8002

# 3. Inspect registered bidirectional endpoints via CLI
PYTHONPATH=src .venv/bin/python -m semabridge.cli.app endpoints
```

---

## Documentation

- [Architecture Specification](Docs/ARCHITECTURE.md)
- [Cloud & Native App Deployment Guide](Docs/DEPLOYMENT.md)

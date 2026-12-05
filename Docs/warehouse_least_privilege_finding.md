# Deployment Security Finding: Warehouse Credentials Hold Ownership / DDL Privileges

**Date:** 2026-12-02  
**Severity:** High (Least-Privilege & Account-Ownership Gap)  
**Scope:** Snowflake & Databricks execution paths

---

## Summary

SemaBridge's deploy pipeline legitimately requires DDL and ownership privileges to create and manage semantic views, metric views, and schemas. However, the **read-only query execution paths** (Ask AI `/api/ai/execute-query`, BI Truth Comparator, and Cross-Platform Parity) currently connect using the **same** configured Snowflake and Databricks credentials.

This is worse than missing least privilege: **both connections hold full ownership**, and **both are named individual accounts** (`MANOJ.S@USEREADY.COM` / `manoj.s@useready.com`) rather than dedicated service principals. Consequently, the **only** control preventing a generated or injected query from dropping a schema or database is two Python functions (`sql_validator.WRITE_START` and `connectors/sql_guard.py:validate_read_only_sql` SQLGlot AST check), neither of which is a warehouse security boundary.

---

## Observed Warehouse Grants (2026-12-02)

### Snowflake
- **Connected as:** `MANOJ.S@USEREADY.COM`, role `SEMABRIDGE_DEVELOPER`, warehouse `DI_OTH_POC_WH`, database `SEMABRIDGE`
- **Grants (`SHOW GRANTS TO ROLE SEMABRIDGE_DEVELOPER`):** **838 rows**, including:
  - `OWNERSHIP | DATABASE | SEMABRIDGE`
  - `OWNERSHIP | SCHEMA | SEMABRIDGE.ARTIFICIAL_INTELLIGENCE`
  - `OWNERSHIP | SCHEMA | SEMABRIDGE.HUMAN_RESOURCES`
  - `OWNERSHIP` across SemaBridge-managed schemas in `SEMABRIDGE` (full DDL + DML + DROP rights)

### Databricks
- **Connected as:** `manoj.s@useready.com` (`semabridge.public`)
- **Grants (`DESCRIBE CATALOG semabridge` / `SHOW GRANTS ON CATALOG semabridge`):**
  - `Owner: manoj.s@useready.com` on catalog `semabridge`
  - `account users | BROWSE | CATALOG | semabridge`

---

## The Ask (For Account Owners)

Create a **second, read-only role/principal** for Ask AI (`/api/ai/execute-query`) and all other read-only query paths (BI Truth Comparator, Cross-Platform Parity):

1. **Snowflake:** Create role `SEMABRIDGE_READER` (on a service user rather than a named individual) with:
   - `USAGE` on warehouse `DI_OTH_POC_WH`, `USAGE` on database `SEMABRIDGE` and target schemas
   - `SELECT` / `REFERENCES` on deployed semantic views and underlying tables (no `OWNERSHIP`, `CREATE`, `ALTER`, or `DROP`)
2. **Databricks:** Create a read-only Service Principal with:
   - `USE CATALOG` on `semabridge`, `USE SCHEMA` on target schemas, `SELECT` on deployed metric views/tables, and `CAN USE` on the SQL Warehouse

**Cost:** Zero additional license cost (~15 minutes per platform for role + grant + second credential in SemaBridge).

---

## Connection Store Assessment (`project_connection.py`)

- **Can the connection store hold two credentials per platform today?** **Yes** — the `accounts` table supports multiple credentials per `connector_type` (Snowflake / Databricks), each with its own `id`, `tag`, and role.
- **What still needs wiring:** Today, a project links only a **single** target/warehouse account via `_candidate_account_ids(meta)` in `src/semabridge/ai/project_connection.py` (`resolve_project_warehouse_config`). Routing query execution to a separate read-only account requires adding an optional `read_only_account_id` / `query_account_id` field on project metadata (and a `purpose="query"` flag on `resolve_project_warehouse_config` / `get_executor`) — roughly **30–50 lines of code** once the read-only role/principal exists.

---

## Audit of User-Influenced Warehouse SQL Paths

1. **Ask AI (`/api/ai/execute-query` in `src/semabridge/api/routers/ai_router.py`):** Guarded by `_guard_statements(exec_sql)` + `validate_read_only_sql(exec_sql)`.
2. **BI Truth Comparator (`src/semabridge/ai/bi_truth_service.py`):** Guarded by `validate_read_only_sql(...)` before `get_executor`.
3. **Cross-Platform Parity (`src/semabridge/sync/cross_platform.py`):** Guarded by `validate_read_only_sql(custom_sql, warn_only=False)` before `adapter.run()`.

---

## Owner & Target Date

- **Assigned Owner:** Snowflake & Databricks Account Owners / Platform Infra Admin (external warehouse role provisioning) + SemaBridge Backend (read-only account wiring once provisioned)
- **Logged Date:** 2026-12-02 (updated 2026-12-03)
- **Target Date:** Next warehouse admin maintenance window (pending creation of `SEMABRIDGE_READER` and Databricks read-only Service Principal)
- **Current Mitigation:** All three user-influenced SQL paths (`ai_router.py`, `bi_truth_service.py`, `cross_platform.py`) enforce `validate_read_only_sql(..., warn_only=False)` (Stage 1.4).

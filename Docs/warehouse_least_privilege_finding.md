# Deployment Security Finding: Warehouse Credentials Hold Deploy / DDL Privileges

**Date:** 2026-12-02  
**Severity:** High (Defense-in-Depth / Least-Privilege Gap)  
**Scope:** Snowflake & Databricks execution paths

---

## Summary

SemaBridge's deploy pipeline legitimately requires DDL and ownership privileges to create and manage semantic views, metric views, and schemas. However, the **read-only query execution paths** (Ask AI `/api/ai/execute-query`, BI Truth Comparator, and Cross-Platform Parity) currently connect using the **same** configured Snowflake and Databricks principals.

As a result, the only control preventing a destructive SQL statement from modifying or dropping warehouse objects is application-side Python validation (`sql_validator.WRITE_START` and `connectors/sql_guard.py:validate_read_only_sql` SQLGlot AST checks). If either Python guard is bypassed or misconfigured, the database connection itself has full write rights.

---

## Observed Warehouse Grants (2026-12-02)

### Snowflake
- **Context:** `CURRENT_USER() = MANOJ.S@USEREADY.COM`, `CURRENT_ROLE() = SEMABRIDGE_DEVELOPER`, `CURRENT_WAREHOUSE() = DI_OTH_POC_WH`, `CURRENT_DATABASE() = SEMABRIDGE`
- **Grants (`SHOW GRANTS TO ROLE SEMABRIDGE_DEVELOPER`):** **838 rows**, including:
  - `OWNERSHIP | DATABASE | SEMABRIDGE`
  - `OWNERSHIP | SCHEMA | SEMABRIDGE.ARTIFICIAL_INTELLIGENCE`
  - `OWNERSHIP | SCHEMA | SEMABRIDGE.HUMAN_RESOURCES`
  - `OWNERSHIP` across all SemaBridge-managed schemas in `SEMABRIDGE`

### Databricks
- **Context:** `CURRENT_USER() = manoj.s@useready.com`, `CURRENT_CATALOG() = semabridge`, `CURRENT_SCHEMA() = public`
- **Grants (`DESCRIBE CATALOG semabridge` / `SHOW GRANTS ON CATALOG semabridge`):**
  - `Owner: manoj.s@useready.com`
  - `account users | BROWSE | CATALOG | semabridge`

---

## Audit of User-Influenced Warehouse SQL Paths

1. **Ask AI (`/api/ai/execute-query` in `src/semabridge/api/routers/ai_router.py`):**
   - Guarded by `_guard_statements(exec_sql)` and `validate_read_only_sql(exec_sql)` before `get_executor`.
2. **BI Truth Comparator (`src/semabridge/ai/bi_truth_service.py`):**
   - Guarded by `validate_read_only_sql(...)` before `get_executor` (golden queries, custom SQL, slice clauses).
3. **Cross-Platform Parity (`src/semabridge/sync/cross_platform.py` + `parity_engines/`):**
   - **Gap found and fixed:** `custom_queries` / `sql_snowflake` / `sql_databricks` previously passed straight to `adapter.run()` → `get_executor()` without `validate_read_only_sql`. Added `validate_read_only_sql(custom_sql, warn_only=False)` in `cross_platform.py` before `adapter.run()`.

---

## Feasibility & Cost of a Second Read-Only Role

A separate read-only role is **feasible with zero additional license cost** on both platforms:

- **Snowflake (~15 min setup):**
  - Create role `SEMABRIDGE_READER` with `USAGE` on warehouse `DI_OTH_POC_WH`, `USAGE` on database `SEMABRIDGE` and target schemas, and `SELECT` / `REFERENCES` on deployed semantic views and underlying tables.
  - Configure a dedicated read-only account entry in SemaBridge for Ask AI / Comparator / Parity query execution while keeping `SEMABRIDGE_DEVELOPER` for deploy/sync jobs.
- **Databricks (~15 min setup):**
  - Create a read-only Service Principal (or group) with `USE CATALOG` on `semabridge`, `USE SCHEMA` on target schemas, `SELECT` on deployed metric views/tables, and `CAN USE` on the SQL Warehouse.
  - Configure that Service Principal's PAT/OAuth token for query execution paths.

# SemaBridge — Multi-Cloud & Native App Deployment Guide

SemaBridge compiles into a single self-contained Python wheel (`make wheel`) bundling both the FastAPI control plane, durable worker, and compiled React SPA (`semabridge/_ui/`). At runtime, `SEMABRIDGE_DEPLOYMENT_PROFILE` activates zero-config host adapters.

---

## 1. Microsoft Azure (`azd up`)

Deploys Azure Container Apps (`semabridge-api` + KEDA `0 → N` `semabridge-worker`), User-Assigned Managed Identity, and passwordless Entra-authenticated Azure Database for PostgreSQL Flexible Server via [azure.yaml](../azure.yaml) and [main.bicep](../deploy/azure/main.bicep).

```bash
azd auth login
azd up
```

---

## 2. Snowflake Native App (`snow app run`)

Deploys a single-container Snowpark Container Services (SPCS) Native App (zero sidecar Postgres containers) using **Caller's Rights (`executeAsCaller: true`)**, `/snowflake/session/token` OAuth, **Snowflake Hybrid Tables**, and zero-egress `SNOWFLAKE.CORTEX.COMPLETE` via [snowflake.yml](../snowflake.yml) and [deploy/snowflake-native/](../deploy/snowflake-native).

```bash
docker build --platform linux/amd64 -t semabridge:latest .
snow spcs image-registry login
snow app run -c prod
```

---

## 3. Databricks Native App (`databricks bundle deploy`)

Builds the `<10 MB` SemaBridge wheel (with prebuilt SPA) and deploys via Databricks Asset Bundles ([databricks.yml](../databricks.yml)), binding the workspace's SQL Warehouse (`CAN_USE`), Mosaic AI Model Serving (`CAN_QUERY`), Lakebase PostgreSQL (`PGHOST`), and user On-Behalf-Of (`X-Forwarded-Access-Token`) tokens automatically.

```bash
databricks bundle validate -t prod
databricks bundle deploy -t prod
databricks bundle run semabridge -t prod
```


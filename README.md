# Migrato — Power BI (`.pbix` / `.pbit`) to Databricks Migration Control Plane

**Migrato** is an end-to-end web platform (FastAPI + React/TypeScript/Tailwind) that automates migrating Power BI / PBIR / `.pbit` reports into **Databricks Unity Catalog** tables and **Databricks AI/BI (Lakeview) Dashboards** (`.lvdash.json`), with live 20-stage observability, bulk migration, Unity Catalog Volume staging (`/importBI`), and governance controls.

---

## 1. End-to-End Architecture & Execution Flow

```mermaid
flowchart TB
    A["1. Upload .pbix / .pbit\n(Single or Multi-File Batch)"] --> B["2. Pre-Flight Inspection\n& Readiness Check"]
    B --> C["3. Scope Selection & SHA-256 Plan Lock\n(Data Layer / Dashboard / Both)"]
    C --> D["4. Phase 1: Extraction & Sanitization\n• VertiPaq DataModel / DataModelSchema\n• Strip LocalDateTable_* & measure-only tables\n• SemaBridge IdentifierSanitizer"]
    D --> E["5. Phase 2: Databricks Data Layer\n• CREATE SCHEMA & CREATE OR REPLACE TABLE\n• Parquet + Volume PUT + COPY INTO\n  (Auto-fallback: Batched Multi-Row INSERT)\n• Row-count, NULL & FK orphan validation"]
    E --> F["6. Phase 3: Lakeview Dashboard Conversion\n• Classic Report/Layout & PBIR parser\n• BFS multi-hop LEFT JOIN SQL builder\n• Where, OrderBy, TopN & Page/Report filters\n• SQL deduplication + 16-page / 100-dataset guards"]
    F --> G["7. Deployment, Verification & Rollback\n• Lakeview REST API (Draft or Published)\n  (Auto-fallback: Local .lvdash.json download)\n• Live SQL Dataset Editor & Tester\n• Pre-change snapshot for 1-Click Rollback\n• .zip Bundle & JSON/CSV Parity Reports"]
```

### 20-Stage Live Pipeline (`backend/pipeline_runner.py`)
1. `pbix_upload` — Upload & ZIP validation (`backend/main.py`)
2. `pbix_inspection` — Archive, format (`classic_layout` / `pbir`), DataModel, and Power Query `M` inspection
3. `datamodel_extraction` — Open VertiPaq DataModel via `pbixray.PBIXRay`
4. `table_metadata_extraction` — Extract physical tables & relationships (`load_pbix_databricks.py`)
5. `identifier_sanitization` — Apply SemaBridge `IdentifierSanitizer` & collision resolution
6. `dataframe_generation` — Coerce pandas columns to Databricks SQL types
7. `parquet_generation` — Prepare Parquet serialization (`coerce_timestamps='us'`)
8. `databricks_volume_upload` — Stage Parquet into Unity Catalog Volume (`PUT`)
9. `uc_table_creation` — Execute `CREATE OR REPLACE TABLE` DDL in Unity Catalog
10. `copy_into_insert` — Load rows via `COPY INTO` (with automatic fallback to Batched `INSERT`)
11. `data_validation` — Verify row counts, non-null counts, orphan FKs, and key uniqueness
12. `report_layout_extraction` — Parse `Report/Layout` (UTF-16-LE) or PBIR `Report/definition/`
13. `visual_query_parsing` — Extract visuals, titles, coordinates, and `prototypeQuery` / `queryState`
14. `dax_measure_detection` — Flag DAX measures (`measures_needing_translation`)
15. `sql_query_generation` — Generate Databricks SQL datasets + verify UC tables (`SHOW TABLES`)
16. `lakeview_widget_conversion` — Map Power BI visuals to Lakeview widgets (`_make_widget`)
17. `dashboard_json_generation` — Write `<SCHEMA>.lvdash.json` and `_migration_report.json`
18. `lakeview_dashboard_creation` — `POST`/`PATCH` via Lakeview REST API (saving `pre_change_snapshot` for 1-click rollback; auto-falls back to local `.lvdash.json` on API error)
19. `dashboard_publishing` — Publish dashboard (`/published`) or keep in **Draft Mode**
20. `final_migration_report` — Compute Data, Structural, Semantic, and Visual parity summary

---

## 2. What Migrato Automates vs. What Cannot Be Fully Migrated

### Supported & Automated
- **Data Layer**: Full physical table extraction, SemaBridge naming sanitization, Unity Catalog DDL generation (`01_create_tables.sql`), Parquet/`COPY INTO` & Batched `INSERT` loading, and row/null/relationship validation.
- **Report Formats**: Classic `Report/Layout`, modern **PBIR** (`Report/definition/`), and **`.pbit`** (`DataModelSchema`) templates.
- **SQL Query Translation**:
  - `Select` columns & aggregations (`SUM`, `AVG`, `COUNT`, `COUNT_DISTINCT`, `MIN`, `MAX`)
  - Multi-hop relationship joins via **BFS shortest path** (`LEFT JOIN`) + shared-column fallback
  - `Where` predicates (`In`, `Comparison`, `And`, `Or`, `Not`, `Contains`), `OrderBy`, `TopN` (`LIMIT`), and Report/Page/Visual filters
- **Visual Mappings**:
  - Standard: Bar/Column, Line, Area, Pie/Donut, Scatter, Card/KPI/Gauge (`counter`), Table (`table`), Matrix (`pivot`), Textbox (`textbox`)
  - Slicers: Date-range (`filter-date-range-picker`), Single-select (`filter-single-select`), Multi-select (`filter-multi-select`), and synced slicers (`syncGroup` → `PAGE_TYPE_GLOBAL_FILTERS`)
  - Approximated / Structural: Combo, Waterfall, Ribbon, Funnel, Treemap, Decomposition Tree, Key Drivers, Maps, Action Buttons (`webUrl` / `navigationSection`), Page/Bookmark Navigators, Labeled Shapes, Q&A/AI Narratives, and Custom Visuals with `prototypeQuery`
- **Bulk & Governance**: Multi-report inventory & shared-table rationalization, chunked UC Volume staging (`batch_001` … `batch_N` with `/importBI` commands), clean `.pbit` + `*_visual_spec.json` packaging, `SHA-256` plan locking, and **1-Click Lakeview Rollback**.

### Limitations (Cannot Be Fully Migrated Automatically)
| Component / Area | Limitation |
| :--- | :--- |
| **DAX Measures & Formula Layer** | **Not auto-translated** into Metric Views or Databricks SQL. Visuals referencing DAX measures emit `COUNT(*) /* TODO: DAX measure [...] */` and are explicitly listed in `measures_needing_translation`. |
| **Decorative Visuals & Custom Formatting** | Empty decorative shapes, images without data bindings, custom visual JS/CSS rendering, and Power BI themes/conditional formatting do not have 1:1 Lakeview equivalents. |
| **Interactive Power BI Mechanics** | Bookmarks (state deltas), drillthrough pages, hover tooltip pages, and cross-table row highlighting cannot be reproduced 1:1 in Lakeview. |
| **Power Query (`M`) Transforms** | Detected and flagged during inspection, but `M` transformation scripts are not automatically executed or converted to Spark/SQL. |
| **Databricks Platform Limits** | Lakeview enforces a maximum of **16 pages** and **100 datasets** per dashboard (Migrato deduplicates identical SQL queries and caps/warns when exceeded). |
| **Numerical Parity** | Data-layer row/null parity is verified against Unity Catalog, but aggregated visual numbers are **not** automatically compared against Power BI Desktop renders—always validate before publishing. |

---

## 3. Repository Structure

```text
├── backend/
│   ├── main.py              # FastAPI server (SSE, upload, inspect, bulk, .env, rollback, bundles)
│   ├── pipeline_runner.py   # 20-stage background runner + JSON persistence
│   ├── bulk_migrator.py     # Multi-report inventory, rationalization & chunked UC Volume staging
│   ├── factory_packager.py  # Clean .pbit + *_visual_spec.json, Power Query M detector, SHA-256 lock
│   ├── code_explorer.py     # AST/inspect Code Flow Explorer
│   └── env_settings.py      # .env configuration manager (masked secrets)
├── report_converter/        # Modular Power BI -> Lakeview converter (<300 lines/module)
│   ├── pbix_reader.py       # .pbix / PBIR / .pbit reader & filter/button/shape extractors
│   ├── sql_builder.py       # BFS joins, Where, OrderBy, TopN, report/page filter SQL builder
│   ├── widget_builder.py    # Lakeview widget specs, pivot, smart slicers & 6-col grid resolver
│   ├── converter.py         # Orchestrator, syncGroup global filters & Lakeview limit guards
│   └── publisher.py         # Lakeview REST API client + pre-change snapshot rollback
├── frontend/                # React + TypeScript + Tailwind CSS + Lucide UI
├── load_pbix_databricks.py  # PBIX table extraction, IdentifierSanitizer, UC DDL & data loader
├── export_pbix_dashboard.py # CLI & facade re-exporting report_converter
└── requirements.txt
```

---

## 4. Setup & Run Instructions

### Prerequisites
- Python 3.11+ (`.venv` with `requirements.txt` installed)
- Node.js 18+ (for building or developing `frontend/`)

### 1. Configure `.env` (or use the **Settings** UI page)
```env
DATABRICKS_SERVER_HOSTNAME="dbc-xxxxxxxx-xxxx.cloud.databricks.com"
DATABRICKS_HTTP_PATH="/sql/1.0/warehouses/xxxxxxxxxxxxxxxx"
DATABRICKS_CATALOG="semabridge"
DATABRICKS_AUTH_TYPE="pat" # or "databricks-oauth" for browser SSO
DATABRICKS_TOKEN="dapi********************************"
DATABRICKS_STAGING_VOLUME="/Volumes/semabridge/default/staging"
```

### 2. Build Frontend (one-time or after UI edits)
```powershell
cd frontend
npm install
npm run build
```

### 3. Start Backend + Built UI
```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```
Open **http://127.0.0.1:8000** in your browser (or run `npm run dev` inside `frontend/` for Vite hot reload on `http://localhost:5173`).

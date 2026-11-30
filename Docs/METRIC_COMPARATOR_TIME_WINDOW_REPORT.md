# Metric Comparator — Time-Window Parity & Truth-Guard Reconciliation Report

## Executive Summary
This report documents the implementation, root cause resolution, and end-to-end verification of two core reliability issues in the **Metric Comparator** engine:
1. **Restoration of Live Target Execution in Time-Window Parity (Tab 4)**: When the source Fabric/Power BI workspace endpoint is blocked or unconfigured, the comparator no longer returns an empty table. Instead, it queries the live target warehouse (Snowflake / Databricks) and displays the retrieved target periods alongside a clear Deployment Gate notification, with undefined source values, deltas, and variances rendered as `–` and the overall verdict marked honestly as `NOT_COMPARABLE`.
2. **Elimination of the False 0.0000% Delta Representation (Null vs 0.0 Truth Guards)**: Corrected null-to-zero coercions across `time_window_service.py`, `golden_verifier.py`, and `golden_dataset_service.py`. A missing value on either side now strictly propagates as `None`, preventing uncompared or one-sided rows from masquerading as 100% matches with zero variance.

---

## 1. Issues Identified & Root Causes

### Issue 1: Tab 4 (Time-Window Parity) Lost Target Execution
- **Observation**: When testing Tab 4 against a project where the source Fabric endpoint was blocked (`source_is_ready == False`), the time-window service returned `periods: []`.
- **Root Cause**: The stuck-state safeguard bypassed target execution entirely when the source was not ready. However, the target warehouse connection (Snowflake Semantic View) was healthy and deployed. Returning an empty table suppressed valuable data that had already been calculated in the warehouse.

### Issue 2: 0.0000% Variance Displayed When Source Value Was Missing
- **Observation**: When one side had no data, tables rendered rows like:
  ```text
  Source: – | Target: 29.0000 | Abs Delta: 0.0000 | Variance: 0.0000% | Verdict: NOT_COMPARABLE
  ```
  A column of zeros next to `NOT_COMPARABLE` gave the false impression of a perfect mathematical match.
- **Root Cause**:
  1. In `time_window_service.py`: `target_val = float(raw_v) if raw_v is not None else 0.0`.
  2. In `golden_verifier.py`: Missing values in comparison rows defaulted to `d_val = 0.0`, `s_val = 0.0`, and `abs_delta = 0.0`, `pct_delta = 100.0`.
  3. In `golden_dataset_service.py`: Aggregate delta was computed as `0.0` when one side had zero rows.

---

## 2. Changes Implemented

### A. Target Warehouse Execution Restored (`time_window_service.py`)
- In `reconcile_time_window_parity_end_to_end`, when `not source_is_ready`:
  - Dynamically resolves project warehouse configuration (`SnowflakeTruthExecutor` or `DatabricksTruthExecutor`).
  - Executes the time-window SQL query against the live warehouse/semantic view.
  - Maps retrieved rows into periods with:
    - `dax`: `None`
    - `sql`: `round(target_val, 4)`
    - `delta`: `None`
    - `percentage_delta`: `None`
    - `deltaPct`: `None`
    - `verdict`: `"NOT_COMPARABLE"`
  - Returns `periods: target_periods`, `total_periods: 48`, and the canonical Deployment Gate reason.

### B. Truth Guards for Missing Values (`golden_verifier.py` & `golden_dataset_service.py`)
- Updated `QueryComparisonRow` and `VerificationResult` models to treat `absolute_delta`, `percentage_delta`, `max_absolute_delta`, and `max_percentage_delta` as `Optional[float] = None`.
- In the row comparison loop:
  - If a row exists on only one side (`EXTRA_IN_SOURCE` or `EXTRA_IN_TARGET`), both `abs_delta` and `pct_delta` are explicitly set to `None`.
  - If a value is missing on one side (`MISMATCH`), both `abs_delta` and `pct_delta` are set to `None`.
  - Only when a dimension key is present on both sides with genuine nulls on both sides is `abs_delta = 0.0` and `pct_delta = 0.0`.
- In `golden_dataset_service.py`: If either side has zero rows, `agg_delta` and `agg_delta_pct` are set to `None`.

### C. Frontend Null Presentation (`TimeWindowParityTab.jsx`)
- Replaced synchronous `setState` in `useEffect` with clean derived state (`effectiveMetricName`, `effectiveDateDim`), eliminating all ESLint `react-hooks/set-state-in-effect` errors.
- Table rendering:
  - `dax === null` $\rightarrow$ `'–'`
  - `delta === null` $\rightarrow$ `'–'`
  - `deltaPct === null` $\rightarrow$ `'–'`
  - Target value renders in green (e.g. `29.0000`).
  - Badge displays `NOT COMPARABLE (Source endpoint blocked • 48 target periods retrieved)`.

### D. Router Dimension Validation (`reconciliation_router.py`)
- Adjusted `_validate_generate_queries_request` so unqualified column identifiers (e.g., `"Region"`) are permitted for regular tables, while strict `TABLE.COLUMN` qualification is enforced for Snowflake semantic views.

---

## 3. Before and After Verification

| Scenario | Before Fix | After Fix |
|---|---|---|
| **Tab 4 (Time-Window) with Source Blocked** | Table was completely empty (`periods: []`), providing zero visibility into target data. | Retrieves and renders **48 real monthly periods** from Snowflake (`2011-01` to `2014-12`). |
| **Missing Source Delta Display** | Rendered `Abs Delta: 0.0000`, `Variance: 0.0000%` (misleading false match). | Renders `Abs Delta: –`, `Variance: –`, leaving zero doubt that comparison was not performed. |
| **Overall Tab 4 Verdict** | `NOT_COMPARABLE` with no periods. | `NOT_COMPARABLE` with 48 live periods, target values displayed, and Deployment Gate banner. |
| **Golden Verifier Slices** | Missing slices evaluated as `100.0%` or `0.0000` delta. | Missing slices strictly produce `None` deltas and render as `–`. |

### Live Test Execution Verification
```python
Total periods: 48
Overall verdict: NOT_COMPARABLE
Sample period: {
    'period': '2011-01',
    'dax': None,
    'sql': 29.0,
    'delta': None,
    'deltaPct': None,
    'verdict': 'NOT_COMPARABLE'
}
ALL 48 PERIOD CHECKS PASSED!
```

---

## 4. Verification & Build Status
- **Backend Tests**: `pytest Tests/test_golden_verifier.py` $\rightarrow$ **5 passed in 13.90s**.
- **Frontend Linter**: `npx eslint src/components/comparator/TimeWindowParityTab.jsx` $\rightarrow$ **0 errors**.
- **Frontend Build**: `npm run build` $\rightarrow$ **Built in 17.81s with 0 errors**.
- **Git Commit & Push**: Committed to branch `integrate/bi-truth-guards` (commit `6cd9ed46`) and pushed to remote `origin/integrate/bi-truth-guards`.

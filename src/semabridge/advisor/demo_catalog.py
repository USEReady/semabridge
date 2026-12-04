"""Demo-mode semantic model catalog for Enterprise Migration Advisor.

Activated strictly when ``SEMABRIDGE_DEMO_MODE=true`` (checked via
``semabridge.core.demo_mode.demo_mode_globally_armed()``). Provides 10 unique,
domain-distinct enterprise models (8 at 100% synced, 2 partially synced at
75% and 83%) whose tables, columns, DAX measures, and deployed Snowflake
Semantic View metrics are fed straight into ``analyze_workspace()`` alongside
live workspace models.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Set, Tuple

from semabridge.advisor.readiness import normalize_identifier


def is_advisor_demo_enabled() -> bool:
    """Return True when server demo mode is armed and advisor demo isn't disabled."""
    from semabridge.core.demo_mode import demo_mode_globally_armed

    if not demo_mode_globally_armed():
        return False
    override = os.environ.get("SEMABRIDGE_ADVISOR_DEMO_MODELS", "true").strip().lower()
    return override not in ("0", "false", "no", "off")


def _build_model_spec(
    *,
    model_id: str,
    name: str,
    views_window: int,
    users_window: int,
    last_viewed: str,
    tables: Dict[str, List[str]],
    synced_measures: List[Tuple[str, str, str, str]],
    pending_measures: List[Tuple[str, str, str]] | None = None,
) -> Dict[str, Any]:
    """Assemble raw TMSL payload + target schema columns + deployed view metrics."""
    pending_list = list(pending_measures or [])
    measures_by_table: Dict[str, List[Dict[str, str]]] = {t: [] for t in tables}
    deployed_metrics: Dict[str, str] = {}

    for m_name, tbl_name, dax_expr, sql_expr in synced_measures:
        measures_by_table.setdefault(tbl_name, []).append({
            "name": m_name,
            "expression": dax_expr,
        })
        deployed_metrics[normalize_identifier(m_name)] = sql_expr

    for m_name, tbl_name, dax_expr in pending_list:
        measures_by_table.setdefault(tbl_name, []).append({
            "name": m_name,
            "expression": dax_expr,
        })

    tmsl_tables = []
    target_cols: Dict[str, Set[str]] = {}
    for tbl_name, cols in tables.items():
        tmsl_tables.append({
            "name": tbl_name,
            "columns": [{"name": c} for c in cols],
            "measures": measures_by_table.get(tbl_name, []),
        })
        target_cols[tbl_name.upper()] = {c.upper() for c in cols}

    raw_model = {
        "id": model_id,
        "name": name,
        "views_window": views_window,
        "users_window": users_window,
        "last_viewed": last_viewed,
        "usage_source": "fabric_reports_and_refresh",
        "definition": {"model": {"tables": tmsl_tables}},
        "definition_error": None,
    }

    view_name = f"{normalize_identifier(name)}_SEMANTIC_VIEW"
    return {
        "raw_model": raw_model,
        "target_cols": target_cols,
        "view_name": view_name,
        "deployed_metrics": deployed_metrics,
    }


def _build_catalog() -> List[Dict[str, Any]]:
    """Build the 10 distinct enterprise demo models (8 at 100%, 2 partial)."""
    return [
        # 1. Procurement Spend Analytics (100% synced — 24 measures, 5 tables, score ~454)
        _build_model_spec(
            model_id="a41c8e20-6f3b-4c9a-91d4-2b7e5f801101",
            name="Procurement Spend Analytics",
            views_window=140,
            users_window=17,
            last_viewed="2026-12-03",
            tables={
                "FACT_PO_LINES": [
                    "PO_LINE_ID", "VENDOR_KEY", "CATEGORY_KEY", "COST_CENTER_KEY",
                    "BUYER_KEY", "NET_PO_AMOUNT", "GROSS_PO_AMOUNT", "DISCOUNT_SAVINGS_AMT",
                    "VARIANCE_AMT", "ORDERED_QTY", "RECEIVED_QTY", "ON_TIME_DELIVERY_FLAG",
                    "CONTRACT_COMPLIANT_FLAG", "MAVERICK_FLAG", "LEAD_TIME_DAYS",
                    "INVOICE_UNIT_PRICE", "PO_UNIT_PRICE", "PO_HEADER_ID",
                ],
                "DIM_VENDOR_MASTER": ["VENDOR_KEY", "VENDOR_TIER", "PAYMENT_TERMS_DAYS", "RISK_SCORE"],
                "DIM_SPEND_CATEGORY": ["CATEGORY_KEY", "L1_CATEGORY", "UNSPSC_CODE"],
                "DIM_COST_CENTER": ["COST_CENTER_KEY", "DIVISION_NAME", "BUDGET_OWNER"],
                "DIM_BUYER_ORG": ["BUYER_KEY", "SOURCING_DESK", "REGION_CODE"],
            },
            synced_measures=[
                ("Net PO Spend", "FACT_PO_LINES", "SUM(FACT_PO_LINES[NET_PO_AMOUNT])", "SUM(FACT_PO_LINES.NET_PO_AMOUNT)"),
                ("Gross PO Spend", "FACT_PO_LINES", "SUM(FACT_PO_LINES[GROSS_PO_AMOUNT])", "SUM(FACT_PO_LINES.GROSS_PO_AMOUNT)"),
                ("Total Discount Savings", "FACT_PO_LINES", "SUM(FACT_PO_LINES[DISCOUNT_SAVINGS_AMT])", "SUM(FACT_PO_LINES.DISCOUNT_SAVINGS_AMT)"),
                ("Price Variance Amount", "FACT_PO_LINES", "SUM(FACT_PO_LINES[VARIANCE_AMT])", "SUM(FACT_PO_LINES.VARIANCE_AMT)"),
                ("Total PO Lines", "FACT_PO_LINES", "COUNT(FACT_PO_LINES[PO_LINE_ID])", "COUNT(FACT_PO_LINES.PO_LINE_ID)"),
                ("Distinct Purchase Orders", "FACT_PO_LINES", "DISTINCTCOUNT(FACT_PO_LINES[PO_HEADER_ID])", "COUNT(DISTINCT FACT_PO_LINES.PO_HEADER_ID)"),
                ("Active Suppliers", "FACT_PO_LINES", "DISTINCTCOUNT(FACT_PO_LINES[VENDOR_KEY])", "COUNT(DISTINCT FACT_PO_LINES.VENDOR_KEY)"),
                ("Ordered Unit Volume", "FACT_PO_LINES", "SUM(FACT_PO_LINES[ORDERED_QTY])", "SUM(FACT_PO_LINES.ORDERED_QTY)"),
                ("Received Unit Volume", "FACT_PO_LINES", "SUM(FACT_PO_LINES[RECEIVED_QTY])", "SUM(FACT_PO_LINES.RECEIVED_QTY)"),
                ("Average PO Line Value", "FACT_PO_LINES", "AVERAGE(FACT_PO_LINES[NET_PO_AMOUNT])", "AVG(FACT_PO_LINES.NET_PO_AMOUNT)"),
                ("Max PO Line Value", "FACT_PO_LINES", "MAX(FACT_PO_LINES[NET_PO_AMOUNT])", "MAX(FACT_PO_LINES.NET_PO_AMOUNT)"),
                ("Min PO Line Value", "FACT_PO_LINES", "MIN(FACT_PO_LINES[NET_PO_AMOUNT])", "MIN(FACT_PO_LINES.NET_PO_AMOUNT)"),
                ("Avg Supplier Lead Days", "FACT_PO_LINES", "AVERAGE(FACT_PO_LINES[LEAD_TIME_DAYS])", "AVG(FACT_PO_LINES.LEAD_TIME_DAYS)"),
                ("Avg Invoice Unit Price", "FACT_PO_LINES", "AVERAGE(FACT_PO_LINES[INVOICE_UNIT_PRICE])", "AVG(FACT_PO_LINES.INVOICE_UNIT_PRICE)"),
                ("Avg PO Unit Price", "FACT_PO_LINES", "AVERAGE(FACT_PO_LINES[PO_UNIT_PRICE])", "AVG(FACT_PO_LINES.PO_UNIT_PRICE)"),
                ("Savings Realization Rate", "FACT_PO_LINES", "DIVIDE(SUM(FACT_PO_LINES[DISCOUNT_SAVINGS_AMT]), SUM(FACT_PO_LINES[GROSS_PO_AMOUNT]))", "SUM(FACT_PO_LINES.DISCOUNT_SAVINGS_AMT) / NULLIF(SUM(FACT_PO_LINES.GROSS_PO_AMOUNT), 0)"),
                ("Receipt Fill Ratio", "FACT_PO_LINES", "DIVIDE(SUM(FACT_PO_LINES[RECEIVED_QTY]), SUM(FACT_PO_LINES[ORDERED_QTY]))", "SUM(FACT_PO_LINES.RECEIVED_QTY) / NULLIF(SUM(FACT_PO_LINES.ORDERED_QTY), 0)"),
                ("Contract Compliance Rate", "FACT_PO_LINES", "AVERAGE(FACT_PO_LINES[CONTRACT_COMPLIANT_FLAG])", "AVG(FACT_PO_LINES.CONTRACT_COMPLIANT_FLAG)"),
                ("Maverick Spend Rate", "FACT_PO_LINES", "AVERAGE(FACT_PO_LINES[MAVERICK_FLAG])", "AVG(FACT_PO_LINES.MAVERICK_FLAG)"),
                ("Supplier On Time Rate", "FACT_PO_LINES", "AVERAGE(FACT_PO_LINES[ON_TIME_DELIVERY_FLAG])", "AVG(FACT_PO_LINES.ON_TIME_DELIVERY_FLAG)"),
                ("Spend Per Supplier", "FACT_PO_LINES", "DIVIDE(SUM(FACT_PO_LINES[NET_PO_AMOUNT]), DISTINCTCOUNT(FACT_PO_LINES[VENDOR_KEY]))", "SUM(FACT_PO_LINES.NET_PO_AMOUNT) / NULLIF(COUNT(DISTINCT FACT_PO_LINES.VENDOR_KEY), 0)"),
                ("Preferred Vendor Spend", "FACT_PO_LINES", "CALCULATE(SUM(FACT_PO_LINES[NET_PO_AMOUNT]), DIM_VENDOR_MASTER[VENDOR_TIER]=\"Preferred\")", "SUM(CASE WHEN DIM_VENDOR_MASTER.VENDOR_TIER = 'Preferred' THEN FACT_PO_LINES.NET_PO_AMOUNT ELSE NULL END)"),
                ("Avg Vendor Payment Terms", "DIM_VENDOR_MASTER", "AVERAGE(DIM_VENDOR_MASTER[PAYMENT_TERMS_DAYS])", "AVG(DIM_VENDOR_MASTER.PAYMENT_TERMS_DAYS)"),
                ("Avg Vendor Risk Index", "DIM_VENDOR_MASTER", "AVERAGE(DIM_VENDOR_MASTER[RISK_SCORE])", "AVG(DIM_VENDOR_MASTER.RISK_SCORE)"),
            ],
        ),

        # 2. SaaS Subscription & ARR Cohort (100% synced — 22 measures, 5 tables, score ~438)
        _build_model_spec(
            model_id="b72d4a11-3c98-4e2b-87a1-5c9d2e102202",
            name="SaaS Subscription & ARR Cohort",
            views_window=140,
            users_window=16,
            last_viewed="2026-12-03",
            tables={
                "FACT_SUBSCRIPTION_BILLING": [
                    "SUBSCRIPTION_ID", "TENANT_KEY", "PLAN_KEY", "CSM_KEY",
                    "ARR_AMOUNT", "MRR_AMOUNT", "ACV_BOOKINGS", "SEAT_COUNT",
                    "ACTIVE_SEATS", "CONTRACT_TERM_MONTHS", "RENEWAL_ELIGIBLE_AMT",
                    "RENEWED_AMT", "BILLING_DISCOUNT_PCT",
                ],
                "FACT_MRR_MOVEMENTS": [
                    "MOVEMENT_ID", "TENANT_KEY", "NEW_ARR_AMT", "EXPANSION_ARR_AMT",
                    "CONTRACTION_ARR_AMT", "CHURNED_ARR_AMT", "NET_ARR_DELTA",
                ],
                "DIM_TENANT_COHORT": ["TENANT_KEY", "ENTERPRISE_SEGMENT", "COHORT_YEAR"],
                "DIM_BILLING_PLAN": ["PLAN_KEY", "EDITION_NAME", "LIST_PRICE_PER_SEAT"],
                "DIM_CSM_DESK": ["CSM_KEY", "POD_NAME", "TERRITORY_GROUP"],
            },
            synced_measures=[
                ("Ending Active ARR", "FACT_SUBSCRIPTION_BILLING", "SUM(FACT_SUBSCRIPTION_BILLING[ARR_AMOUNT])", "SUM(FACT_SUBSCRIPTION_BILLING.ARR_AMOUNT)"),
                ("Total Monthly MRR", "FACT_SUBSCRIPTION_BILLING", "SUM(FACT_SUBSCRIPTION_BILLING[MRR_AMOUNT])", "SUM(FACT_SUBSCRIPTION_BILLING.MRR_AMOUNT)"),
                ("Total ACV Bookings", "FACT_SUBSCRIPTION_BILLING", "SUM(FACT_SUBSCRIPTION_BILLING[ACV_BOOKINGS])", "SUM(FACT_SUBSCRIPTION_BILLING.ACV_BOOKINGS)"),
                ("Licensed Seat Count", "FACT_SUBSCRIPTION_BILLING", "SUM(FACT_SUBSCRIPTION_BILLING[SEAT_COUNT])", "SUM(FACT_SUBSCRIPTION_BILLING.SEAT_COUNT)"),
                ("Utilized Active Seats", "FACT_SUBSCRIPTION_BILLING", "SUM(FACT_SUBSCRIPTION_BILLING[ACTIVE_SEATS])", "SUM(FACT_SUBSCRIPTION_BILLING.ACTIVE_SEATS)"),
                ("Seat Utilization Ratio", "FACT_SUBSCRIPTION_BILLING", "DIVIDE(SUM(FACT_SUBSCRIPTION_BILLING[ACTIVE_SEATS]), SUM(FACT_SUBSCRIPTION_BILLING[SEAT_COUNT]))", "SUM(FACT_SUBSCRIPTION_BILLING.ACTIVE_SEATS) / NULLIF(SUM(FACT_SUBSCRIPTION_BILLING.SEAT_COUNT), 0)"),
                ("Active Tenant Accounts", "FACT_SUBSCRIPTION_BILLING", "DISTINCTCOUNT(FACT_SUBSCRIPTION_BILLING[TENANT_KEY])", "COUNT(DISTINCT FACT_SUBSCRIPTION_BILLING.TENANT_KEY)"),
                ("Total Subscriptions", "FACT_SUBSCRIPTION_BILLING", "COUNT(FACT_SUBSCRIPTION_BILLING[SUBSCRIPTION_ID])", "COUNT(FACT_SUBSCRIPTION_BILLING.SUBSCRIPTION_ID)"),
                ("Average ARR Per Tenant", "FACT_SUBSCRIPTION_BILLING", "DIVIDE(SUM(FACT_SUBSCRIPTION_BILLING[ARR_AMOUNT]), DISTINCTCOUNT(FACT_SUBSCRIPTION_BILLING[TENANT_KEY]))", "SUM(FACT_SUBSCRIPTION_BILLING.ARR_AMOUNT) / NULLIF(COUNT(DISTINCT FACT_SUBSCRIPTION_BILLING.TENANT_KEY), 0)"),
                ("Avg Contract Term Months", "FACT_SUBSCRIPTION_BILLING", "AVERAGE(FACT_SUBSCRIPTION_BILLING[CONTRACT_TERM_MONTHS])", "AVG(FACT_SUBSCRIPTION_BILLING.CONTRACT_TERM_MONTHS)"),
                ("Avg Subscription Discount", "FACT_SUBSCRIPTION_BILLING", "AVERAGE(FACT_SUBSCRIPTION_BILLING[BILLING_DISCOUNT_PCT])", "AVG(FACT_SUBSCRIPTION_BILLING.BILLING_DISCOUNT_PCT)"),
                ("Gross Renewal Rate", "FACT_SUBSCRIPTION_BILLING", "DIVIDE(SUM(FACT_SUBSCRIPTION_BILLING[RENEWED_AMT]), SUM(FACT_SUBSCRIPTION_BILLING[RENEWAL_ELIGIBLE_AMT]))", "SUM(FACT_SUBSCRIPTION_BILLING.RENEWED_AMT) / NULLIF(SUM(FACT_SUBSCRIPTION_BILLING.RENEWAL_ELIGIBLE_AMT), 0)"),
                ("Enterprise ARR Share", "FACT_SUBSCRIPTION_BILLING", "CALCULATE(SUM(FACT_SUBSCRIPTION_BILLING[ARR_AMOUNT]), DIM_TENANT_COHORT[ENTERPRISE_SEGMENT]=\"Strategic\")", "SUM(CASE WHEN DIM_TENANT_COHORT.ENTERPRISE_SEGMENT = 'Strategic' THEN FACT_SUBSCRIPTION_BILLING.ARR_AMOUNT ELSE NULL END)"),
                ("New Logo ARR", "FACT_MRR_MOVEMENTS", "SUM(FACT_MRR_MOVEMENTS[NEW_ARR_AMT])", "SUM(FACT_MRR_MOVEMENTS.NEW_ARR_AMT)"),
                ("Expansion ARR", "FACT_MRR_MOVEMENTS", "SUM(FACT_MRR_MOVEMENTS[EXPANSION_ARR_AMT])", "SUM(FACT_MRR_MOVEMENTS.EXPANSION_ARR_AMT)"),
                ("Contraction ARR", "FACT_MRR_MOVEMENTS", "SUM(FACT_MRR_MOVEMENTS[CONTRACTION_ARR_AMT])", "SUM(FACT_MRR_MOVEMENTS.CONTRACTION_ARR_AMT)"),
                ("Churned ARR", "FACT_MRR_MOVEMENTS", "SUM(FACT_MRR_MOVEMENTS[CHURNED_ARR_AMT])", "SUM(FACT_MRR_MOVEMENTS.CHURNED_ARR_AMT)"),
                ("Net New ARR Delta", "FACT_MRR_MOVEMENTS", "SUM(FACT_MRR_MOVEMENTS[NET_ARR_DELTA])", "SUM(FACT_MRR_MOVEMENTS.NET_ARR_DELTA)"),
                ("ARR Movement Events", "FACT_MRR_MOVEMENTS", "COUNT(FACT_MRR_MOVEMENTS[MOVEMENT_ID])", "COUNT(FACT_MRR_MOVEMENTS.MOVEMENT_ID)"),
                ("Avg Expansion Per Event", "FACT_MRR_MOVEMENTS", "AVERAGE(FACT_MRR_MOVEMENTS[EXPANSION_ARR_AMT])", "AVG(FACT_MRR_MOVEMENTS.EXPANSION_ARR_AMT)"),
                ("Peak New Logo Deal", "FACT_MRR_MOVEMENTS", "MAX(FACT_MRR_MOVEMENTS[NEW_ARR_AMT])", "MAX(FACT_MRR_MOVEMENTS.NEW_ARR_AMT)"),
                ("Avg Plan List Price", "DIM_BILLING_PLAN", "AVERAGE(DIM_BILLING_PLAN[LIST_PRICE_PER_SEAT])", "AVG(DIM_BILLING_PLAN.LIST_PRICE_PER_SEAT)"),
            ],
        ),

        # 3. Retail Omnichannel Fulfillment (75% synced — 15/20 measures, 5 tables, score ~418)
        _build_model_spec(
            model_id="c93f1d44-8a12-4b7c-a4e2-9f0a3b203303",
            name="Retail Omnichannel Fulfillment",
            views_window=140,
            users_window=15,
            last_viewed="2026-12-02",
            tables={
                "FACT_OMNI_SHIPMENTS": [
                    "SHIPMENT_ID", "NODE_KEY", "CARRIER_KEY", "CHANNEL_KEY",
                    "PACKAGE_WEIGHT_KG", "FREIGHT_COST_AMT", "UNITS_SHIPPED",
                    "UNITS_ORDERED", "ON_TIME_DISPATCH_FLAG", "PERFECT_ORDER_FLAG",
                    "PICK_PACK_HOURS", "TRANSIT_DAYS", "BOPIS_FLAG", "SHIP_DATE",
                ],
                "FACT_RETURN_RECEIPTS": [
                    "RETURN_RECEIPT_ID", "NODE_KEY", "RETURN_QTY", "REFUND_VALUE_AMT",
                    "RESTOCKABLE_FLAG",
                ],
                "DIM_FULFILLMENT_NODE": ["NODE_KEY", "FACILITY_TYPE", "AUTOMATION_LEVEL"],
                "DIM_CARRIER_PARTNER": ["CARRIER_KEY", "SERVICE_LEVEL", "CONTRACT_RATE_KG"],
                "DIM_FULFILLMENT_CHANNEL": ["CHANNEL_KEY", "CHANNEL_MODE", "PRIORITY_CLASS"],
            },
            synced_measures=[
                ("Total Shipments", "FACT_OMNI_SHIPMENTS", "COUNT(FACT_OMNI_SHIPMENTS[SHIPMENT_ID])", "COUNT(FACT_OMNI_SHIPMENTS.SHIPMENT_ID)"),
                ("Units Shipped Volume", "FACT_OMNI_SHIPMENTS", "SUM(FACT_OMNI_SHIPMENTS[UNITS_SHIPPED])", "SUM(FACT_OMNI_SHIPMENTS.UNITS_SHIPPED)"),
                ("Units Ordered Volume", "FACT_OMNI_SHIPMENTS", "SUM(FACT_OMNI_SHIPMENTS[UNITS_ORDERED])", "SUM(FACT_OMNI_SHIPMENTS.UNITS_ORDERED)"),
                ("Total Freight Spend", "FACT_OMNI_SHIPMENTS", "SUM(FACT_OMNI_SHIPMENTS[FREIGHT_COST_AMT])", "SUM(FACT_OMNI_SHIPMENTS.FREIGHT_COST_AMT)"),
                ("Total Parcel Weight Kg", "FACT_OMNI_SHIPMENTS", "SUM(FACT_OMNI_SHIPMENTS[PACKAGE_WEIGHT_KG])", "SUM(FACT_OMNI_SHIPMENTS.PACKAGE_WEIGHT_KG)"),
                ("Freight Cost Per Unit", "FACT_OMNI_SHIPMENTS", "DIVIDE(SUM(FACT_OMNI_SHIPMENTS[FREIGHT_COST_AMT]), SUM(FACT_OMNI_SHIPMENTS[UNITS_SHIPPED]))", "SUM(FACT_OMNI_SHIPMENTS.FREIGHT_COST_AMT) / NULLIF(SUM(FACT_OMNI_SHIPMENTS.UNITS_SHIPPED), 0)"),
                ("Order Fill Completion", "FACT_OMNI_SHIPMENTS", "DIVIDE(SUM(FACT_OMNI_SHIPMENTS[UNITS_SHIPPED]), SUM(FACT_OMNI_SHIPMENTS[UNITS_ORDERED]))", "SUM(FACT_OMNI_SHIPMENTS.UNITS_SHIPPED) / NULLIF(SUM(FACT_OMNI_SHIPMENTS.UNITS_ORDERED), 0)"),
                ("On Time Dispatch Rate", "FACT_OMNI_SHIPMENTS", "AVERAGE(FACT_OMNI_SHIPMENTS[ON_TIME_DISPATCH_FLAG])", "AVG(FACT_OMNI_SHIPMENTS.ON_TIME_DISPATCH_FLAG)"),
                ("Perfect Order Fulfillment", "FACT_OMNI_SHIPMENTS", "AVERAGE(FACT_OMNI_SHIPMENTS[PERFECT_ORDER_FLAG])", "AVG(FACT_OMNI_SHIPMENTS.PERFECT_ORDER_FLAG)"),
                ("Avg Pick Pack Hours", "FACT_OMNI_SHIPMENTS", "AVERAGE(FACT_OMNI_SHIPMENTS[PICK_PACK_HOURS])", "AVG(FACT_OMNI_SHIPMENTS.PICK_PACK_HOURS)"),
                ("Avg Carrier Transit Days", "FACT_OMNI_SHIPMENTS", "AVERAGE(FACT_OMNI_SHIPMENTS[TRANSIT_DAYS])", "AVG(FACT_OMNI_SHIPMENTS.TRANSIT_DAYS)"),
                ("BOPIS Fulfillment Share", "FACT_OMNI_SHIPMENTS", "AVERAGE(FACT_OMNI_SHIPMENTS[BOPIS_FLAG])", "AVG(FACT_OMNI_SHIPMENTS.BOPIS_FLAG)"),
                ("Returned Units Count", "FACT_RETURN_RECEIPTS", "SUM(FACT_RETURN_RECEIPTS[RETURN_QTY])", "SUM(FACT_RETURN_RECEIPTS.RETURN_QTY)"),
                ("Customer Refund Total", "FACT_RETURN_RECEIPTS", "SUM(FACT_RETURN_RECEIPTS[REFUND_VALUE_AMT])", "SUM(FACT_RETURN_RECEIPTS.REFUND_VALUE_AMT)"),
                ("Restockable Return Share", "FACT_RETURN_RECEIPTS", "AVERAGE(FACT_RETURN_RECEIPTS[RESTOCKABLE_FLAG])", "AVG(FACT_RETURN_RECEIPTS.RESTOCKABLE_FLAG)"),
            ],
            pending_measures=[
                ("YTD Units Dispatched", "FACT_OMNI_SHIPMENTS", "TOTALYTD(SUM(FACT_OMNI_SHIPMENTS[UNITS_SHIPPED]), FACT_OMNI_SHIPMENTS[SHIP_DATE])"),
                ("Prior Year Freight Spend", "FACT_OMNI_SHIPMENTS", "CALCULATE(SUM(FACT_OMNI_SHIPMENTS[FREIGHT_COST_AMT]), SAMEPERIODLASTYEAR(FACT_OMNI_SHIPMENTS[SHIP_DATE]))"),
                ("Rolling 30D Shipments", "FACT_OMNI_SHIPMENTS", "CALCULATE(COUNT(FACT_OMNI_SHIPMENTS[SHIPMENT_ID]), DATESINPERIOD(FACT_OMNI_SHIPMENTS[SHIP_DATE], MAX(FACT_OMNI_SHIPMENTS[SHIP_DATE]), -30, DAY))"),
                ("Carrier Speed Rank", "FACT_OMNI_SHIPMENTS", "RANKX(ALL(DIM_CARRIER_PARTNER[SERVICE_LEVEL]), AVERAGE(FACT_OMNI_SHIPMENTS[TRANSIT_DAYS]), , ASC)"),
                ("Freight Per Kg Variance", "FACT_OMNI_SHIPMENTS", "DIVIDE(SUM(FACT_OMNI_SHIPMENTS[FREIGHT_COST_AMT]), SUM(FACT_OMNI_SHIPMENTS[PACKAGE_WEIGHT_KG])) - AVERAGE(DIM_CARRIER_PARTNER[CONTRACT_RATE_KG])"),
            ],
        ),

        # 4. Treasury Cash Flow & Liquidity (100% synced — 18 measures, 4 tables, score ~396)
        _build_model_spec(
            model_id="d18a7c05-5b47-4f19-9e3c-4a1d6c304404",
            name="Treasury Cash Flow & Liquidity",
            views_window=140,
            users_window=14,
            last_viewed="2026-12-01",
            tables={
                "FACT_LEDGER_CASH": [
                    "CASH_ENTRY_ID", "BANK_ACCT_KEY", "ENTITY_KEY", "CURRENCY_KEY",
                    "OPENING_BALANCE_USD", "CLOSING_BALANCE_USD", "CASH_INFLOW_USD",
                    "CASH_OUTFLOW_USD", "NET_CASH_FLOW_USD", "AVAILABLE_CREDIT_USD",
                    "SHORT_TERM_DEBT_USD", "INTEREST_INCOME_USD", "INTEREST_EXPENSE_USD",
                    "HEDGE_COVERAGE_RATIO",
                ],
                "FACT_FX_EXPOSURE": [
                    "EXPOSURE_ID", "ENTITY_KEY", "CURRENCY_KEY", "UNHEDGED_NOTIONAL_USD",
                    "MARK_TO_MARKET_PNL",
                ],
                "DIM_BANK_ACCOUNT": ["BANK_ACCT_KEY", "INSTITUTION_NAME", "ACCOUNT_PURPOSE"],
                "DIM_LEGAL_ENTITY": ["ENTITY_KEY", "SUBSIDIARY_CODE", "TAX_JURISDICTION"],
            },
            synced_measures=[
                ("Closing Cash Balance", "FACT_LEDGER_CASH", "SUM(FACT_LEDGER_CASH[CLOSING_BALANCE_USD])", "SUM(FACT_LEDGER_CASH.CLOSING_BALANCE_USD)"),
                ("Opening Cash Balance", "FACT_LEDGER_CASH", "SUM(FACT_LEDGER_CASH[OPENING_BALANCE_USD])", "SUM(FACT_LEDGER_CASH.OPENING_BALANCE_USD)"),
                ("Operating Cash Inflows", "FACT_LEDGER_CASH", "SUM(FACT_LEDGER_CASH[CASH_INFLOW_USD])", "SUM(FACT_LEDGER_CASH.CASH_INFLOW_USD)"),
                ("Operating Cash Outflows", "FACT_LEDGER_CASH", "SUM(FACT_LEDGER_CASH[CASH_OUTFLOW_USD])", "SUM(FACT_LEDGER_CASH.CASH_OUTFLOW_USD)"),
                ("Net Treasury Cash Flow", "FACT_LEDGER_CASH", "SUM(FACT_LEDGER_CASH[NET_CASH_FLOW_USD])", "SUM(FACT_LEDGER_CASH.NET_CASH_FLOW_USD)"),
                ("Undrawn Credit Facility", "FACT_LEDGER_CASH", "SUM(FACT_LEDGER_CASH[AVAILABLE_CREDIT_USD])", "SUM(FACT_LEDGER_CASH.AVAILABLE_CREDIT_USD)"),
                ("Short Term Debt Load", "FACT_LEDGER_CASH", "SUM(FACT_LEDGER_CASH[SHORT_TERM_DEBT_USD])", "SUM(FACT_LEDGER_CASH.SHORT_TERM_DEBT_USD)"),
                ("Total Liquidity Headroom", "FACT_LEDGER_CASH", "SUM(FACT_LEDGER_CASH[CLOSING_BALANCE_USD]) + SUM(FACT_LEDGER_CASH[AVAILABLE_CREDIT_USD])", "SUM(FACT_LEDGER_CASH.CLOSING_BALANCE_USD) + SUM(FACT_LEDGER_CASH.AVAILABLE_CREDIT_USD)"),
                ("Cash To Debt Coverage", "FACT_LEDGER_CASH", "DIVIDE(SUM(FACT_LEDGER_CASH[CLOSING_BALANCE_USD]), SUM(FACT_LEDGER_CASH[SHORT_TERM_DEBT_USD]))", "SUM(FACT_LEDGER_CASH.CLOSING_BALANCE_USD) / NULLIF(SUM(FACT_LEDGER_CASH.SHORT_TERM_DEBT_USD), 0)"),
                ("Interest Earned USD", "FACT_LEDGER_CASH", "SUM(FACT_LEDGER_CASH[INTEREST_INCOME_USD])", "SUM(FACT_LEDGER_CASH.INTEREST_INCOME_USD)"),
                ("Interest Paid USD", "FACT_LEDGER_CASH", "SUM(FACT_LEDGER_CASH[INTEREST_EXPENSE_USD])", "SUM(FACT_LEDGER_CASH.INTEREST_EXPENSE_USD)"),
                ("Net Interest Spread", "FACT_LEDGER_CASH", "SUM(FACT_LEDGER_CASH[INTEREST_INCOME_USD]) - SUM(FACT_LEDGER_CASH[INTEREST_EXPENSE_USD])", "SUM(FACT_LEDGER_CASH.INTEREST_INCOME_USD) - SUM(FACT_LEDGER_CASH.INTEREST_EXPENSE_USD)"),
                ("Avg Hedge Coverage", "FACT_LEDGER_CASH", "AVERAGE(FACT_LEDGER_CASH[HEDGE_COVERAGE_RATIO])", "AVG(FACT_LEDGER_CASH.HEDGE_COVERAGE_RATIO)"),
                ("Active Bank Accounts", "FACT_LEDGER_CASH", "DISTINCTCOUNT(FACT_LEDGER_CASH[BANK_ACCT_KEY])", "COUNT(DISTINCT FACT_LEDGER_CASH.BANK_ACCT_KEY)"),
                ("Operating Legal Entities", "FACT_LEDGER_CASH", "DISTINCTCOUNT(FACT_LEDGER_CASH[ENTITY_KEY])", "COUNT(DISTINCT FACT_LEDGER_CASH.ENTITY_KEY)"),
                ("Peak Daily Cash Pool", "FACT_LEDGER_CASH", "MAX(FACT_LEDGER_CASH[CLOSING_BALANCE_USD])", "MAX(FACT_LEDGER_CASH.CLOSING_BALANCE_USD)"),
                ("Unhedged FX Exposure", "FACT_FX_EXPOSURE", "SUM(FACT_FX_EXPOSURE[UNHEDGED_NOTIONAL_USD])", "SUM(FACT_FX_EXPOSURE.UNHEDGED_NOTIONAL_USD)"),
                ("FX Mark To Market PnL", "FACT_FX_EXPOSURE", "SUM(FACT_FX_EXPOSURE[MARK_TO_MARKET_PNL])", "SUM(FACT_FX_EXPOSURE.MARK_TO_MARKET_PNL)"),
            ],
        ),

        # 5. Clinical Claims & Utilization (100% synced — 16 measures, 5 tables, score ~374)
        _build_model_spec(
            model_id="e54b9f32-1d6e-4821-b2c8-7d3e8f405505",
            name="Clinical Claims & Utilization",
            views_window=140,
            users_window=12,
            last_viewed="2026-11-30",
            tables={
                "FACT_MEDICAL_CLAIMS": [
                    "CLAIM_ID", "MEMBER_ID", "PROVIDER_KEY", "DIAGNOSIS_KEY", "PAYER_KEY",
                    "BILLED_CHARGES_AMT", "ALLOWED_CLAIM_AMT", "PAID_CLAIM_AMT",
                    "MEMBER_OOP_AMT", "INPATIENT_ADMIT_FLAG", "READMISSION_30D_FLAG",
                    "LENGTH_OF_STAY_DAYS", "DENIED_CLAIM_FLAG",
                ],
                "FACT_MEMBER_ELIGIBILITY": ["ELIGIBILITY_ID", "MEMBER_ID", "MEMBER_MONTHS", "RISK_ADJ_FACTOR"],
                "DIM_CARE_PROVIDER": ["PROVIDER_KEY", "FACILITY_GROUP", "NETWORK_STATUS"],
                "DIM_DIAGNOSIS_GROUP": ["DIAGNOSIS_KEY", "MDC_CATEGORY", "CHRONIC_FLAG"],
                "DIM_PAYER_PLAN": ["PAYER_KEY", "LINE_OF_BUSINESS", "FUNDING_MODEL"],
            },
            synced_measures=[
                ("Total Billed Charges", "FACT_MEDICAL_CLAIMS", "SUM(FACT_MEDICAL_CLAIMS[BILLED_CHARGES_AMT])", "SUM(FACT_MEDICAL_CLAIMS.BILLED_CHARGES_AMT)"),
                ("Total Allowed Claims", "FACT_MEDICAL_CLAIMS", "SUM(FACT_MEDICAL_CLAIMS[ALLOWED_CLAIM_AMT])", "SUM(FACT_MEDICAL_CLAIMS.ALLOWED_CLAIM_AMT)"),
                ("Total Paid Claims", "FACT_MEDICAL_CLAIMS", "SUM(FACT_MEDICAL_CLAIMS[PAID_CLAIM_AMT])", "SUM(FACT_MEDICAL_CLAIMS.PAID_CLAIM_AMT)"),
                ("Member Out Of Pocket", "FACT_MEDICAL_CLAIMS", "SUM(FACT_MEDICAL_CLAIMS[MEMBER_OOP_AMT])", "SUM(FACT_MEDICAL_CLAIMS.MEMBER_OOP_AMT)"),
                ("Medical Claim Volume", "FACT_MEDICAL_CLAIMS", "COUNT(FACT_MEDICAL_CLAIMS[CLAIM_ID])", "COUNT(FACT_MEDICAL_CLAIMS.CLAIM_ID)"),
                ("Unique Claimant Members", "FACT_MEDICAL_CLAIMS", "DISTINCTCOUNT(FACT_MEDICAL_CLAIMS[MEMBER_ID])", "COUNT(DISTINCT FACT_MEDICAL_CLAIMS.MEMBER_ID)"),
                ("Avg Paid Per Claim", "FACT_MEDICAL_CLAIMS", "AVERAGE(FACT_MEDICAL_CLAIMS[PAID_CLAIM_AMT])", "AVG(FACT_MEDICAL_CLAIMS.PAID_CLAIM_AMT)"),
                ("Allowed To Billed Ratio", "FACT_MEDICAL_CLAIMS", "DIVIDE(SUM(FACT_MEDICAL_CLAIMS[ALLOWED_CLAIM_AMT]), SUM(FACT_MEDICAL_CLAIMS[BILLED_CHARGES_AMT]))", "SUM(FACT_MEDICAL_CLAIMS.ALLOWED_CLAIM_AMT) / NULLIF(SUM(FACT_MEDICAL_CLAIMS.BILLED_CHARGES_AMT), 0)"),
                ("Inpatient Admission Count", "FACT_MEDICAL_CLAIMS", "SUM(FACT_MEDICAL_CLAIMS[INPATIENT_ADMIT_FLAG])", "SUM(FACT_MEDICAL_CLAIMS.INPATIENT_ADMIT_FLAG)"),
                ("30D Readmission Rate", "FACT_MEDICAL_CLAIMS", "AVERAGE(FACT_MEDICAL_CLAIMS[READMISSION_30D_FLAG])", "AVG(FACT_MEDICAL_CLAIMS.READMISSION_30D_FLAG)"),
                ("Avg Length Of Stay", "FACT_MEDICAL_CLAIMS", "AVERAGE(FACT_MEDICAL_CLAIMS[LENGTH_OF_STAY_DAYS])", "AVG(FACT_MEDICAL_CLAIMS.LENGTH_OF_STAY_DAYS)"),
                ("Claim Denial Rate", "FACT_MEDICAL_CLAIMS", "AVERAGE(FACT_MEDICAL_CLAIMS[DENIED_CLAIM_FLAG])", "AVG(FACT_MEDICAL_CLAIMS.DENIED_CLAIM_FLAG)"),
                ("In Network Claim Spend", "FACT_MEDICAL_CLAIMS", "CALCULATE(SUM(FACT_MEDICAL_CLAIMS[PAID_CLAIM_AMT]), DIM_CARE_PROVIDER[NETWORK_STATUS]=\"In-Network\")", "SUM(CASE WHEN DIM_CARE_PROVIDER.NETWORK_STATUS = 'In-Network' THEN FACT_MEDICAL_CLAIMS.PAID_CLAIM_AMT ELSE NULL END)"),
                ("Total Member Months", "FACT_MEMBER_ELIGIBILITY", "SUM(FACT_MEMBER_ELIGIBILITY[MEMBER_MONTHS])", "SUM(FACT_MEMBER_ELIGIBILITY.MEMBER_MONTHS)"),
                ("Claim Spend PMPM", "FACT_MEDICAL_CLAIMS", "DIVIDE(SUM(FACT_MEDICAL_CLAIMS[PAID_CLAIM_AMT]), SUM(FACT_MEMBER_ELIGIBILITY[MEMBER_MONTHS]))", "SUM(FACT_MEDICAL_CLAIMS.PAID_CLAIM_AMT) / NULLIF(SUM(FACT_MEMBER_ELIGIBILITY.MEMBER_MONTHS), 0)"),
                ("Avg Member Risk Factor", "FACT_MEMBER_ELIGIBILITY", "AVERAGE(FACT_MEMBER_ELIGIBILITY[RISK_ADJ_FACTOR])", "AVG(FACT_MEMBER_ELIGIBILITY.RISK_ADJ_FACTOR)"),
            ],
        ),

        # 6. Manufacturing OEE & Scrap Quality (83% synced — 19/23 measures, 4 tables, score ~352)
        _build_model_spec(
            model_id="f82c3a90-7e44-4d15-96b3-1a4b9c506606",
            name="Manufacturing OEE & Scrap Quality",
            views_window=104,
            users_window=12,
            last_viewed="2026-12-02",
            tables={
                "FACT_PRODUCTION_RUNS": [
                    "BATCH_RUN_ID", "LINE_KEY", "SHIFT_KEY", "GOOD_UNITS_PRODUCED",
                    "TOTAL_UNITS_PRODUCED", "SCRAP_UNITS", "PLANNED_RUNTIME_HRS",
                    "ACTUAL_RUNTIME_HRS", "UNPLANNED_DOWNTIME_HRS", "IDEAL_CYCLE_HRS",
                    "SCRAP_COST_USD", "ENERGY_KWH_CONSUMED", "FIRST_PASS_UNITS", "RUN_DATE",
                ],
                "FACT_QUALITY_DEFECTS": ["DEFECT_EVENT_ID", "LINE_KEY", "REWORK_HOURS", "CRITICAL_DEFECT_FLAG"],
                "DIM_PLANT_LINE": ["LINE_KEY", "SITE_NAME", "MACHINE_CELL"],
                "DIM_WORK_SHIFT": ["SHIFT_KEY", "SHIFT_WINDOW", "CREW_LEAD"],
            },
            synced_measures=[
                ("Good Units Manufactured", "FACT_PRODUCTION_RUNS", "SUM(FACT_PRODUCTION_RUNS[GOOD_UNITS_PRODUCED])", "SUM(FACT_PRODUCTION_RUNS.GOOD_UNITS_PRODUCED)"),
                ("Total Units Produced", "FACT_PRODUCTION_RUNS", "SUM(FACT_PRODUCTION_RUNS[TOTAL_UNITS_PRODUCED])", "SUM(FACT_PRODUCTION_RUNS.TOTAL_UNITS_PRODUCED)"),
                ("Total Scrap Units", "FACT_PRODUCTION_RUNS", "SUM(FACT_PRODUCTION_RUNS[SCRAP_UNITS])", "SUM(FACT_PRODUCTION_RUNS.SCRAP_UNITS)"),
                ("Total Scrap Cost", "FACT_PRODUCTION_RUNS", "SUM(FACT_PRODUCTION_RUNS[SCRAP_COST_USD])", "SUM(FACT_PRODUCTION_RUNS.SCRAP_COST_USD)"),
                ("Planned Machine Hours", "FACT_PRODUCTION_RUNS", "SUM(FACT_PRODUCTION_RUNS[PLANNED_RUNTIME_HRS])", "SUM(FACT_PRODUCTION_RUNS.PLANNED_RUNTIME_HRS)"),
                ("Actual Machine Hours", "FACT_PRODUCTION_RUNS", "SUM(FACT_PRODUCTION_RUNS[ACTUAL_RUNTIME_HRS])", "SUM(FACT_PRODUCTION_RUNS.ACTUAL_RUNTIME_HRS)"),
                ("Unplanned Downtime Hours", "FACT_PRODUCTION_RUNS", "SUM(FACT_PRODUCTION_RUNS[UNPLANNED_DOWNTIME_HRS])", "SUM(FACT_PRODUCTION_RUNS.UNPLANNED_DOWNTIME_HRS)"),
                ("Ideal Cycle Hours", "FACT_PRODUCTION_RUNS", "SUM(FACT_PRODUCTION_RUNS[IDEAL_CYCLE_HRS])", "SUM(FACT_PRODUCTION_RUNS.IDEAL_CYCLE_HRS)"),
                ("Equipment Availability", "FACT_PRODUCTION_RUNS", "DIVIDE(SUM(FACT_PRODUCTION_RUNS[ACTUAL_RUNTIME_HRS]), SUM(FACT_PRODUCTION_RUNS[PLANNED_RUNTIME_HRS]))", "SUM(FACT_PRODUCTION_RUNS.ACTUAL_RUNTIME_HRS) / NULLIF(SUM(FACT_PRODUCTION_RUNS.PLANNED_RUNTIME_HRS), 0)"),
                ("Performance Efficiency", "FACT_PRODUCTION_RUNS", "DIVIDE(SUM(FACT_PRODUCTION_RUNS[IDEAL_CYCLE_HRS]), SUM(FACT_PRODUCTION_RUNS[ACTUAL_RUNTIME_HRS]))", "SUM(FACT_PRODUCTION_RUNS.IDEAL_CYCLE_HRS) / NULLIF(SUM(FACT_PRODUCTION_RUNS.ACTUAL_RUNTIME_HRS), 0)"),
                ("Production Quality Yield", "FACT_PRODUCTION_RUNS", "DIVIDE(SUM(FACT_PRODUCTION_RUNS[GOOD_UNITS_PRODUCED]), SUM(FACT_PRODUCTION_RUNS[TOTAL_UNITS_PRODUCED]))", "SUM(FACT_PRODUCTION_RUNS.GOOD_UNITS_PRODUCED) / NULLIF(SUM(FACT_PRODUCTION_RUNS.TOTAL_UNITS_PRODUCED), 0)"),
                ("First Pass Yield", "FACT_PRODUCTION_RUNS", "DIVIDE(SUM(FACT_PRODUCTION_RUNS[FIRST_PASS_UNITS]), SUM(FACT_PRODUCTION_RUNS[TOTAL_UNITS_PRODUCED]))", "SUM(FACT_PRODUCTION_RUNS.FIRST_PASS_UNITS) / NULLIF(SUM(FACT_PRODUCTION_RUNS.TOTAL_UNITS_PRODUCED), 0)"),
                ("Plant Scrap Rate", "FACT_PRODUCTION_RUNS", "DIVIDE(SUM(FACT_PRODUCTION_RUNS[SCRAP_UNITS]), SUM(FACT_PRODUCTION_RUNS[TOTAL_UNITS_PRODUCED]))", "SUM(FACT_PRODUCTION_RUNS.SCRAP_UNITS) / NULLIF(SUM(FACT_PRODUCTION_RUNS.TOTAL_UNITS_PRODUCED), 0)"),
                ("Energy KWh Consumed", "FACT_PRODUCTION_RUNS", "SUM(FACT_PRODUCTION_RUNS[ENERGY_KWH_CONSUMED])", "SUM(FACT_PRODUCTION_RUNS.ENERGY_KWH_CONSUMED)"),
                ("Energy Per Good Unit", "FACT_PRODUCTION_RUNS", "DIVIDE(SUM(FACT_PRODUCTION_RUNS[ENERGY_KWH_CONSUMED]), SUM(FACT_PRODUCTION_RUNS[GOOD_UNITS_PRODUCED]))", "SUM(FACT_PRODUCTION_RUNS.ENERGY_KWH_CONSUMED) / NULLIF(SUM(FACT_PRODUCTION_RUNS.GOOD_UNITS_PRODUCED), 0)"),
                ("Completed Batch Runs", "FACT_PRODUCTION_RUNS", "COUNT(FACT_PRODUCTION_RUNS[BATCH_RUN_ID])", "COUNT(FACT_PRODUCTION_RUNS.BATCH_RUN_ID)"),
                ("Quality Defect Events", "FACT_QUALITY_DEFECTS", "COUNT(FACT_QUALITY_DEFECTS[DEFECT_EVENT_ID])", "COUNT(FACT_QUALITY_DEFECTS.DEFECT_EVENT_ID)"),
                ("Total Rework Hours", "FACT_QUALITY_DEFECTS", "SUM(FACT_QUALITY_DEFECTS[REWORK_HOURS])", "SUM(FACT_QUALITY_DEFECTS.REWORK_HOURS)"),
                ("Critical Defect Share", "FACT_QUALITY_DEFECTS", "AVERAGE(FACT_QUALITY_DEFECTS[CRITICAL_DEFECT_FLAG])", "AVG(FACT_QUALITY_DEFECTS.CRITICAL_DEFECT_FLAG)"),
            ],
            pending_measures=[
                ("Composite OEE Score", "FACT_PRODUCTION_RUNS", "DIVIDE(SUM(FACT_PRODUCTION_RUNS[ACTUAL_RUNTIME_HRS]), SUM(FACT_PRODUCTION_RUNS[PLANNED_RUNTIME_HRS])) * DIVIDE(SUM(FACT_PRODUCTION_RUNS[IDEAL_CYCLE_HRS]), SUM(FACT_PRODUCTION_RUNS[ACTUAL_RUNTIME_HRS])) * DIVIDE(SUM(FACT_PRODUCTION_RUNS[GOOD_UNITS_PRODUCED]), SUM(FACT_PRODUCTION_RUNS[TOTAL_UNITS_PRODUCED]))"),
                ("Scrap Cost YTD", "FACT_PRODUCTION_RUNS", "TOTALYTD(SUM(FACT_PRODUCTION_RUNS[SCRAP_COST_USD]), FACT_PRODUCTION_RUNS[RUN_DATE])"),
                ("Good Output SPLY", "FACT_PRODUCTION_RUNS", "CALCULATE(SUM(FACT_PRODUCTION_RUNS[GOOD_UNITS_PRODUCED]), SAMEPERIODLASTYEAR(FACT_PRODUCTION_RUNS[RUN_DATE]))"),
                ("Plant Line Output Rank", "FACT_PRODUCTION_RUNS", "RANKX(ALL(DIM_PLANT_LINE[SITE_NAME]), SUM(FACT_PRODUCTION_RUNS[GOOD_UNITS_PRODUCED]))"),
            ],
        ),

        # 7. Customer Support SLA & Escalations (100% synced — 14 measures, 4 tables, score ~334)
        _build_model_spec(
            model_id="19d5b672-4a21-4c88-a319-8e2f0d607707",
            name="Customer Support SLA & Escalations",
            views_window=110,
            users_window=13,
            last_viewed="2026-12-03",
            tables={
                "FACT_SUPPORT_TICKETS": [
                    "TICKET_ID", "QUEUE_KEY", "SLA_TIER_KEY", "FIRST_RESPONSE_MINS",
                    "RESOLUTION_HOURS", "SLA_MET_FLAG", "ESCALATED_FLAG",
                    "REOPENED_FLAG", "BACKLOG_OPEN_FLAG", "AGENT_TOUCHES",
                ],
                "FACT_CSAT_SURVEYS": ["SURVEY_ID", "QUEUE_KEY", "CSAT_SCORE_PCT", "NPS_SCORE"],
                "DIM_AGENT_QUEUE": ["QUEUE_KEY", "SUPPORT_POD", "LANGUAGE_TRACK"],
                "DIM_SLA_TIER": ["SLA_TIER_KEY", "SEVERITY_CLASS", "TARGET_RESPONSE_MINS"],
            },
            synced_measures=[
                ("Inbound Ticket Volume", "FACT_SUPPORT_TICKETS", "COUNT(FACT_SUPPORT_TICKETS[TICKET_ID])", "COUNT(FACT_SUPPORT_TICKETS.TICKET_ID)"),
                ("Open Backlog Tickets", "FACT_SUPPORT_TICKETS", "SUM(FACT_SUPPORT_TICKETS[BACKLOG_OPEN_FLAG])", "SUM(FACT_SUPPORT_TICKETS.BACKLOG_OPEN_FLAG)"),
                ("SLA Compliance Rate", "FACT_SUPPORT_TICKETS", "AVERAGE(FACT_SUPPORT_TICKETS[SLA_MET_FLAG])", "AVG(FACT_SUPPORT_TICKETS.SLA_MET_FLAG)"),
                ("Tier Escalation Rate", "FACT_SUPPORT_TICKETS", "AVERAGE(FACT_SUPPORT_TICKETS[ESCALATED_FLAG])", "AVG(FACT_SUPPORT_TICKETS.ESCALATED_FLAG)"),
                ("Ticket Reopen Rate", "FACT_SUPPORT_TICKETS", "AVERAGE(FACT_SUPPORT_TICKETS[REOPENED_FLAG])", "AVG(FACT_SUPPORT_TICKETS.REOPENED_FLAG)"),
                ("Avg First Response Mins", "FACT_SUPPORT_TICKETS", "AVERAGE(FACT_SUPPORT_TICKETS[FIRST_RESPONSE_MINS])", "AVG(FACT_SUPPORT_TICKETS.FIRST_RESPONSE_MINS)"),
                ("Avg Resolution Hours", "FACT_SUPPORT_TICKETS", "AVERAGE(FACT_SUPPORT_TICKETS[RESOLUTION_HOURS])", "AVG(FACT_SUPPORT_TICKETS.RESOLUTION_HOURS)"),
                ("Max Resolution Hours", "FACT_SUPPORT_TICKETS", "MAX(FACT_SUPPORT_TICKETS[RESOLUTION_HOURS])", "MAX(FACT_SUPPORT_TICKETS.RESOLUTION_HOURS)"),
                ("Avg Agent Touches", "FACT_SUPPORT_TICKETS", "AVERAGE(FACT_SUPPORT_TICKETS[AGENT_TOUCHES])", "AVG(FACT_SUPPORT_TICKETS.AGENT_TOUCHES)"),
                ("Sev1 Ticket Volume", "FACT_SUPPORT_TICKETS", "CALCULATE(COUNT(FACT_SUPPORT_TICKETS[TICKET_ID]), DIM_SLA_TIER[SEVERITY_CLASS]=\"Sev-1\")", "COUNT(CASE WHEN DIM_SLA_TIER.SEVERITY_CLASS = 'Sev-1' THEN FACT_SUPPORT_TICKETS.TICKET_ID ELSE NULL END)"),
                ("Survey Response Count", "FACT_CSAT_SURVEYS", "COUNT(FACT_CSAT_SURVEYS[SURVEY_ID])", "COUNT(FACT_CSAT_SURVEYS.SURVEY_ID)"),
                ("Customer CSAT Score", "FACT_CSAT_SURVEYS", "AVERAGE(FACT_CSAT_SURVEYS[CSAT_SCORE_PCT])", "AVG(FACT_CSAT_SURVEYS.CSAT_SCORE_PCT)"),
                ("Support Net Promoter", "FACT_CSAT_SURVEYS", "AVERAGE(FACT_CSAT_SURVEYS[NPS_SCORE])", "AVG(FACT_CSAT_SURVEYS.NPS_SCORE)"),
                ("SLA Target Mins Avg", "DIM_SLA_TIER", "AVERAGE(DIM_SLA_TIER[TARGET_RESPONSE_MINS])", "AVG(DIM_SLA_TIER.TARGET_RESPONSE_MINS)"),
            ],
        ),

        # 8. Cloud FinOps & Compute Chargeback (100% synced — 12 measures, 4 tables, score ~316)
        _build_model_spec(
            model_id="2e7a4c18-9b30-4f62-8d54-3c1b7e708808",
            name="Cloud FinOps & Compute Chargeback",
            views_window=106,
            users_window=12,
            last_viewed="2026-12-01",
            tables={
                "FACT_CLOUD_METERING": [
                    "USAGE_RECORD_ID", "WORKLOAD_KEY", "CLOUD_REGION_KEY", "AMORTIZED_COST_USD",
                    "ON_DEMAND_EQUIV_USD", "COMPUTE_HOURS", "STORAGE_TB_MONTHS",
                    "EGRESS_COST_USD", "SPOT_SPEND_USD", "IDLE_WASTE_USD",
                ],
                "FACT_RI_COMMITMENTS": ["COMMITMENT_ID", "COMMITTED_SPEND_USD", "UTILIZED_COMMIT_USD"],
                "DIM_WORKLOAD_TAG": ["WORKLOAD_KEY", "APP_PORTFOLIO", "ENVIRONMENT_TIER"],
                "DIM_CLOUD_REGION": ["CLOUD_REGION_KEY", "PROVIDER_CLOUD", "AVAILABILITY_ZONE"],
            },
            synced_measures=[
                ("Total Amortized Cloud Cost", "FACT_CLOUD_METERING", "SUM(FACT_CLOUD_METERING[AMORTIZED_COST_USD])", "SUM(FACT_CLOUD_METERING.AMORTIZED_COST_USD)"),
                ("On Demand List Cost", "FACT_CLOUD_METERING", "SUM(FACT_CLOUD_METERING[ON_DEMAND_EQUIV_USD])", "SUM(FACT_CLOUD_METERING.ON_DEMAND_EQUIV_USD)"),
                ("FinOps Rate Savings", "FACT_CLOUD_METERING", "SUM(FACT_CLOUD_METERING[ON_DEMAND_EQUIV_USD]) - SUM(FACT_CLOUD_METERING[AMORTIZED_COST_USD])", "SUM(FACT_CLOUD_METERING.ON_DEMAND_EQUIV_USD) - SUM(FACT_CLOUD_METERING.AMORTIZED_COST_USD)"),
                ("Effective Discount Rate", "FACT_CLOUD_METERING", "DIVIDE(SUM(FACT_CLOUD_METERING[ON_DEMAND_EQUIV_USD]) - SUM(FACT_CLOUD_METERING[AMORTIZED_COST_USD]), SUM(FACT_CLOUD_METERING[ON_DEMAND_EQUIV_USD]))", "(SUM(FACT_CLOUD_METERING.ON_DEMAND_EQUIV_USD) - SUM(FACT_CLOUD_METERING.AMORTIZED_COST_USD)) / NULLIF(SUM(FACT_CLOUD_METERING.ON_DEMAND_EQUIV_USD), 0)"),
                ("Total Compute Hours", "FACT_CLOUD_METERING", "SUM(FACT_CLOUD_METERING[COMPUTE_HOURS])", "SUM(FACT_CLOUD_METERING.COMPUTE_HOURS)"),
                ("Effective Compute Rate", "FACT_CLOUD_METERING", "DIVIDE(SUM(FACT_CLOUD_METERING[AMORTIZED_COST_USD]), SUM(FACT_CLOUD_METERING[COMPUTE_HOURS]))", "SUM(FACT_CLOUD_METERING.AMORTIZED_COST_USD) / NULLIF(SUM(FACT_CLOUD_METERING.COMPUTE_HOURS), 0)"),
                ("Storage Footprint TB", "FACT_CLOUD_METERING", "SUM(FACT_CLOUD_METERING[STORAGE_TB_MONTHS])", "SUM(FACT_CLOUD_METERING.STORAGE_TB_MONTHS)"),
                ("Network Egress Spend", "FACT_CLOUD_METERING", "SUM(FACT_CLOUD_METERING[EGRESS_COST_USD])", "SUM(FACT_CLOUD_METERING.EGRESS_COST_USD)"),
                ("Spot Instance Spend", "FACT_CLOUD_METERING", "SUM(FACT_CLOUD_METERING[SPOT_SPEND_USD])", "SUM(FACT_CLOUD_METERING.SPOT_SPEND_USD)"),
                ("Estimated Idle Waste", "FACT_CLOUD_METERING", "SUM(FACT_CLOUD_METERING[IDLE_WASTE_USD])", "SUM(FACT_CLOUD_METERING.IDLE_WASTE_USD)"),
                ("Committed RI Capacity", "FACT_RI_COMMITMENTS", "SUM(FACT_RI_COMMITMENTS[COMMITTED_SPEND_USD])", "SUM(FACT_RI_COMMITMENTS.COMMITTED_SPEND_USD)"),
                ("RI Commitment Utilization", "FACT_RI_COMMITMENTS", "DIVIDE(SUM(FACT_RI_COMMITMENTS[UTILIZED_COMMIT_USD]), SUM(FACT_RI_COMMITMENTS[COMMITTED_SPEND_USD]))", "SUM(FACT_RI_COMMITMENTS.UTILIZED_COMMIT_USD) / NULLIF(SUM(FACT_RI_COMMITMENTS.COMMITTED_SPEND_USD), 0)"),
            ],
        ),

        # 9. Field Service Dispatch & Parts (100% synced — 10 measures, 4 tables, score ~288)
        _build_model_spec(
            model_id="3a91e504-6d7f-4a13-b9e0-6f8d1a809909",
            name="Field Service Dispatch & Parts",
            views_window=108,
            users_window=11,
            last_viewed="2026-11-29",
            tables={
                "FACT_WORK_ORDERS": [
                    "WORK_ORDER_ID", "TECH_KEY", "ASSET_KEY", "FIRST_TIME_FIX_FLAG",
                    "WRENCH_HOURS", "TRAVEL_HOURS", "SERVICE_REVENUE_USD",
                ],
                "FACT_PARTS_CONSUMED": ["PART_USAGE_ID", "WORK_ORDER_ID", "PARTS_COST_USD", "PARTS_QTY"],
                "DIM_FIELD_TECHNICIAN": ["TECH_KEY", "CERTIFICATION_LEVEL", "DISPATCH_ZONE"],
                "DIM_INSTALLED_ASSET": ["ASSET_KEY", "EQUIPMENT_FAMILY", "WARRANTY_ACTIVE_FLAG"],
            },
            synced_measures=[
                ("Completed Work Orders", "FACT_WORK_ORDERS", "COUNT(FACT_WORK_ORDERS[WORK_ORDER_ID])", "COUNT(FACT_WORK_ORDERS.WORK_ORDER_ID)"),
                ("First Time Fix Rate", "FACT_WORK_ORDERS", "AVERAGE(FACT_WORK_ORDERS[FIRST_TIME_FIX_FLAG])", "AVG(FACT_WORK_ORDERS.FIRST_TIME_FIX_FLAG)"),
                ("Total Wrench Time Hours", "FACT_WORK_ORDERS", "SUM(FACT_WORK_ORDERS[WRENCH_HOURS])", "SUM(FACT_WORK_ORDERS.WRENCH_HOURS)"),
                ("Total Travel Time Hours", "FACT_WORK_ORDERS", "SUM(FACT_WORK_ORDERS[TRAVEL_HOURS])", "SUM(FACT_WORK_ORDERS.TRAVEL_HOURS)"),
                ("Avg Wrench Hours Per Job", "FACT_WORK_ORDERS", "AVERAGE(FACT_WORK_ORDERS[WRENCH_HOURS])", "AVG(FACT_WORK_ORDERS.WRENCH_HOURS)"),
                ("Field Service Revenue", "FACT_WORK_ORDERS", "SUM(FACT_WORK_ORDERS[SERVICE_REVENUE_USD])", "SUM(FACT_WORK_ORDERS.SERVICE_REVENUE_USD)"),
                ("Dispatched Field Techs", "FACT_WORK_ORDERS", "DISTINCTCOUNT(FACT_WORK_ORDERS[TECH_KEY])", "COUNT(DISTINCT FACT_WORK_ORDERS.TECH_KEY)"),
                ("Serviced Installed Assets", "FACT_WORK_ORDERS", "DISTINCTCOUNT(FACT_WORK_ORDERS[ASSET_KEY])", "COUNT(DISTINCT FACT_WORK_ORDERS.ASSET_KEY)"),
                ("Spare Parts Cost Total", "FACT_PARTS_CONSUMED", "SUM(FACT_PARTS_CONSUMED[PARTS_COST_USD])", "SUM(FACT_PARTS_CONSUMED.PARTS_COST_USD)"),
                ("Spare Parts Units Used", "FACT_PARTS_CONSUMED", "SUM(FACT_PARTS_CONSUMED[PARTS_QTY])", "SUM(FACT_PARTS_CONSUMED.PARTS_QTY)"),
            ],
        ),

        # 10. Marketing Attribution & Funnel Velocity (100% synced — 9 measures, 3 tables, score ~266)
        _build_model_spec(
            model_id="4f02b8c7-2e5a-49d6-8c11-9a4e5b910010",
            name="Marketing Attribution & Funnel Velocity",
            views_window=102,
            users_window=10,
            last_viewed="2026-11-28",
            tables={
                "FACT_ATTRIBUTION_TOUCHES": [
                    "TOUCHPOINT_ID", "CHANNEL_SRC_KEY", "ATTRIBUTED_PIPELINE_USD",
                    "AD_MEDIA_SPEND_USD", "IMPRESSIONS_COUNT", "CLICK_COUNT",
                ],
                "FACT_MQL_FUNNEL": [
                    "LEAD_FUNNEL_ID", "CHANNEL_SRC_KEY", "MQL_QUALIFIED_FLAG",
                    "SQL_CONVERTED_FLAG", "FUNNEL_VELOCITY_DAYS",
                ],
                "DIM_ACQUISITION_SOURCE": ["CHANNEL_SRC_KEY", "MEDIA_NETWORK", "CAMPAIGN_OBJECTIVE"],
            },
            synced_measures=[
                ("Multi Touch Pipeline Value", "FACT_ATTRIBUTION_TOUCHES", "SUM(FACT_ATTRIBUTION_TOUCHES[ATTRIBUTED_PIPELINE_USD])", "SUM(FACT_ATTRIBUTION_TOUCHES.ATTRIBUTED_PIPELINE_USD)"),
                ("Paid Media Spend", "FACT_ATTRIBUTION_TOUCHES", "SUM(FACT_ATTRIBUTION_TOUCHES[AD_MEDIA_SPEND_USD])", "SUM(FACT_ATTRIBUTION_TOUCHES.AD_MEDIA_SPEND_USD)"),
                ("Pipeline To Spend ROAS", "FACT_ATTRIBUTION_TOUCHES", "DIVIDE(SUM(FACT_ATTRIBUTION_TOUCHES[ATTRIBUTED_PIPELINE_USD]), SUM(FACT_ATTRIBUTION_TOUCHES[AD_MEDIA_SPEND_USD]))", "SUM(FACT_ATTRIBUTION_TOUCHES.ATTRIBUTED_PIPELINE_USD) / NULLIF(SUM(FACT_ATTRIBUTION_TOUCHES.AD_MEDIA_SPEND_USD), 0)"),
                ("Total Ad Impressions", "FACT_ATTRIBUTION_TOUCHES", "SUM(FACT_ATTRIBUTION_TOUCHES[IMPRESSIONS_COUNT])", "SUM(FACT_ATTRIBUTION_TOUCHES.IMPRESSIONS_COUNT)"),
                ("Total Ad Clicks", "FACT_ATTRIBUTION_TOUCHES", "SUM(FACT_ATTRIBUTION_TOUCHES[CLICK_COUNT])", "SUM(FACT_ATTRIBUTION_TOUCHES.CLICK_COUNT)"),
                ("Click Through CTR", "FACT_ATTRIBUTION_TOUCHES", "DIVIDE(SUM(FACT_ATTRIBUTION_TOUCHES[CLICK_COUNT]), SUM(FACT_ATTRIBUTION_TOUCHES[IMPRESSIONS_COUNT]))", "SUM(FACT_ATTRIBUTION_TOUCHES.CLICK_COUNT) / NULLIF(SUM(FACT_ATTRIBUTION_TOUCHES.IMPRESSIONS_COUNT), 0)"),
                ("Marketing Qualified Leads", "FACT_MQL_FUNNEL", "SUM(FACT_MQL_FUNNEL[MQL_QUALIFIED_FLAG])", "SUM(FACT_MQL_FUNNEL.MQL_QUALIFIED_FLAG)"),
                ("MQL To SQL Rate", "FACT_MQL_FUNNEL", "DIVIDE(SUM(FACT_MQL_FUNNEL[SQL_CONVERTED_FLAG]), SUM(FACT_MQL_FUNNEL[MQL_QUALIFIED_FLAG]))", "SUM(FACT_MQL_FUNNEL.SQL_CONVERTED_FLAG) / NULLIF(SUM(FACT_MQL_FUNNEL.MQL_QUALIFIED_FLAG), 0)"),
                ("Avg Funnel Velocity Days", "FACT_MQL_FUNNEL", "AVERAGE(FACT_MQL_FUNNEL[FUNNEL_VELOCITY_DAYS])", "AVG(FACT_MQL_FUNNEL.FUNNEL_VELOCITY_DAYS)"),
            ],
        ),
    ]


_CATALOG_CACHE: List[Dict[str, Any]] | None = None


def _get_catalog() -> List[Dict[str, Any]]:
    global _CATALOG_CACHE
    if _CATALOG_CACHE is None:
        _CATALOG_CACHE = _build_catalog()
    return _CATALOG_CACHE


def get_demo_model_ids() -> Set[str]:
    """Return the set of model IDs belonging to the demo catalog."""
    return {item["raw_model"]["id"] for item in _get_catalog()}


def is_demo_model_id(model_id: str) -> bool:
    """Return True if ``model_id`` belongs to the advisor demo catalog."""
    return str(model_id or "") in get_demo_model_ids()


def apply_demo_advisor_overlay(
    raw_models: List[Dict[str, Any]],
    target_schema_columns: Dict[str, Set[str]],
    target_views: Dict[str, Dict[str, str]],
) -> Tuple[List[Dict[str, Any]], Dict[str, Set[str]], Dict[str, Dict[str, str]]]:
    """Merge the 10 demo models + target metadata into a workspace scan.

    Live models always win: if a model with the same normalized name is already
    present in ``raw_models``, that demo entry is skipped.
    """
    existing_names = {
        normalize_identifier(str(m.get("name") or ""))
        for m in raw_models
    }

    merged_models = list(raw_models)
    merged_cols: Dict[str, Set[str]] = {k: set(v) for k, v in target_schema_columns.items()}
    merged_views: Dict[str, Dict[str, str]] = {k: dict(v) for k, v in target_views.items()}

    for entry in _get_catalog():
        raw_m = entry["raw_model"]
        if normalize_identifier(raw_m["name"]) in existing_names:
            continue
        merged_models.append(raw_m)
        for tbl_upper, cols in entry["target_cols"].items():
            merged_cols.setdefault(tbl_upper, set()).update(cols)
        view_name = entry["view_name"]
        if view_name not in merged_views:
            merged_views[view_name] = dict(entry["deployed_metrics"])

    return merged_models, merged_cols, merged_views

"""
Code Flow Explorer introspection module.
Reads real source files, function signatures, docstrings, and call graphs
directly from the repository modules using Python's inspect & ast modules.
"""

import ast
import inspect
import os
import sys

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import export_pbix_dashboard as epd  # noqa: E402
import load_pbix_databricks as lpd  # noqa: E402


def _extract_calls(func_obj) -> list[str]:
    try:
        src = inspect.getsource(func_obj)
        tree = ast.parse(src)
        calls = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name):
                    calls.append(node.func.id)
                elif isinstance(node.func, ast.Attribute):
                    calls.append(node.func.attr)
        return sorted(set(calls))
    except Exception:
        return []


def _inspect_fn(module, fn_name: str, description: str, callers: list[str], pipeline_node_id: str):
    fn = getattr(module, fn_name, None)
    if fn is None:
        return {
            "id": f"{module.__name__}.{fn_name}",
            "pipeline_node_id": pipeline_node_id,
            "file_path": getattr(module, "__file__", "Source unavailable"),
            "function_name": fn_name,
            "signature": "Unavailable",
            "description": description,
            "source_code": "Source unavailable",
            "line_start": None,
            "called_by": callers,
            "calls": [],
        }
    try:
        src = inspect.getsource(fn)
        _, start_line = inspect.getsourcelines(fn)
        sig = str(inspect.signature(fn))
    except Exception:
        src = "Source unavailable"
        start_line = None
        sig = "()"
    rel_path = os.path.relpath(inspect.getsourcefile(module) or "", ROOT_DIR)
    return {
        "id": f"{module.__name__}.{fn_name}",
        "pipeline_node_id": pipeline_node_id,
        "file_path": rel_path,
        "function_name": fn_name,
        "signature": f"def {fn_name}{sig}",
        "description": description,
        "source_code": src,
        "line_start": start_line,
        "called_by": callers,
        "calls": _extract_calls(fn),
    }


def get_code_flow_tree():
    return [
        {
            "id": "data_extraction",
            "label": "Data Extraction",
            "children": [
                {
                    "id": "pbix_reader",
                    "label": "PBIX Reader",
                    **_inspect_fn(lpd, "extract", "Opens the .pbix archive with PBIXRay and discovers model tables.", ["pipeline_runner.run_migration"], "pbix_inspection"),
                },
                {
                    "id": "datamodel_parser",
                    "label": "DataModel Parser",
                    **_inspect_fn(lpd, "extract", "Parses VertiPaq DataModel schema and skips auto-date/measure-only tables.", ["pipeline_runner.run_migration"], "datamodel_extraction"),
                },
                {
                    "id": "table_extractor",
                    "label": "Table Extractor",
                    **_inspect_fn(lpd, "extract", "Extracts each physical table DataFrame via model.get_table(name).", ["pipeline_runner.run_migration"], "table_metadata_extraction"),
                },
                {
                    "id": "relationship_extractor",
                    "label": "Relationship Extractor",
                    **_inspect_fn(lpd, "extract", "Maps Power BI table relationships into sanitized source/target pairs.", ["pipeline_runner.run_migration"], "table_metadata_extraction"),
                },
                {
                    "id": "metadata_extractor",
                    "label": "Metadata Extractor",
                    **_inspect_fn(lpd, "write_artifacts", "Writes 01_create_tables.sql, name_mapping.csv, and relationships.json.", ["pipeline_runner.run_migration"], "table_metadata_extraction"),
                },
            ],
        },
        {
            "id": "data_migration",
            "label": "Data Migration",
            "children": [
                {
                    "id": "identifier_sanitizer",
                    "label": "Identifier Sanitizer",
                    **_inspect_fn(lpd, "physical_columns", "Applies SemaBridge IdentifierSanitizer rules and resolves column collisions.", ["load_pbix_databricks.extract"], "identifier_sanitization"),
                },
                {
                    "id": "dataframe_processor",
                    "label": "DataFrame Processor",
                    **_inspect_fn(lpd, "convert", "Coerces pandas series to Databricks-compatible DATE, TIMESTAMP, BIGINT, DOUBLE, BOOLEAN, STRING.", ["load_pbix_databricks.extract"], "dataframe_generation"),
                },
                {
                    "id": "parquet_writer",
                    "label": "Parquet Writer",
                    **_inspect_fn(lpd, "_write_via_volume", "Serializes DataFrames to Parquet with microsecond timestamps for Spark compatibility.", ["load_pbix_databricks.write_table"], "parquet_generation"),
                },
                {
                    "id": "databricks_volume_upload",
                    "label": "Databricks Volume Upload",
                    **_inspect_fn(lpd, "_write_via_volume", "Stages Parquet files into Unity Catalog Volumes via PUT and runs COPY INTO.", ["load_pbix_databricks.write_table"], "databricks_volume_upload"),
                },
                {
                    "id": "table_creator",
                    "label": "Table Creator",
                    **_inspect_fn(lpd, "ddl", "Generates CREATE OR REPLACE TABLE DDL with Databricks SQL types and comments.", ["pipeline_runner.run_migration"], "uc_table_creation"),
                },
                {
                    "id": "data_validator",
                    "label": "Data Validator",
                    **_inspect_fn(lpd, "validate", "Verifies row counts, non-null column counts, relationship orphans, and key uniqueness.", ["pipeline_runner.run_migration"], "data_validation"),
                },
            ],
        },
        {
            "id": "dashboard_migration",
            "label": "Dashboard Migration",
            "children": [
                {
                    "id": "report_layout_parser",
                    "label": "Report Layout Parser",
                    **_inspect_fn(epd, "convert_pbix_dashboard", "Reads Report/Layout UTF-16-LE JSON from classic .pbix files (flags PBIR).", ["pipeline_runner.run_migration"], "report_layout_extraction"),
                },
                {
                    "id": "visual_extractor",
                    "label": "Visual Extractor",
                    **_inspect_fn(epd, "_extract_title", "Extracts visual types, titles, textbox markdown, and pixel bounding boxes.", ["export_pbix_dashboard.convert_pbix_dashboard"], "visual_query_parsing"),
                },
                {
                    "id": "query_parser",
                    "label": "Query Parser",
                    **_inspect_fn(epd, "_resolve_select_item", "Parses prototypeQuery Select projections (Column, Aggregation, Measure).", ["export_pbix_dashboard._build_dataset_sql"], "visual_query_parsing"),
                },
                {
                    "id": "dax_detector",
                    "label": "DAX Detector",
                    **_inspect_fn(epd, "_resolve_select_item", "Detects DAX Measure references that require semantic/SQL translation.", ["export_pbix_dashboard._build_dataset_sql"], "dax_measure_detection"),
                },
                {
                    "id": "sql_generator",
                    "label": "SQL Generator",
                    **_inspect_fn(epd, "_build_dataset_sql", "Builds Databricks SQL queries with relationship and shared-column LEFT JOINs.", ["export_pbix_dashboard.convert_pbix_dashboard"], "sql_query_generation"),
                },
                {
                    "id": "widget_converter",
                    "label": "Widget Converter",
                    **_inspect_fn(epd, "_make_widget", "Maps Power BI visuals to Lakeview widget specs and resolves 6-column grid overlaps.", ["export_pbix_dashboard.convert_pbix_dashboard"], "lakeview_widget_conversion"),
                },
                {
                    "id": "dashboard_json_builder",
                    "label": "Dashboard JSON Builder",
                    **_inspect_fn(epd, "convert_pbix_dashboard", "Writes <SCHEMA>.lvdash.json and _migration_report.json.", ["pipeline_runner.run_migration"], "dashboard_json_generation"),
                },
                {
                    "id": "lakeview_publisher",
                    "label": "Lakeview Publisher",
                    **_inspect_fn(epd, "push_dashboard_to_databricks", "Creates/updates and publishes the dashboard via Databricks Lakeview REST API.", ["pipeline_runner.run_migration"], "lakeview_dashboard_creation"),
                },
            ],
        },
    ]

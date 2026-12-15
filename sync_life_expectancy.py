#!/usr/bin/env python3
"""
Sync Life Expectancy Model Data to Snowflake
=============================================
Dataset: Life expectancy v202009.pbix
Target:  SEMABRIDGE.TESTING_SEMABRIDGE

Tables Created (with LE_ prefix to prevent table collisions):
  - LE_INDICATORS (72,645 rows)
  - LE_POPULATION (46,883 rows)
  - LE_COUNTRY (248 rows)
  - LE_YEAR (221 rows)
  - LE_FLAGS (206 rows)
  - LE_VARIANCE_ANALYSIS (193 rows)
  - LE_BUCKETS (6 rows)
  - LE_SEX (3 rows)
  - LE_LEGEND (1 row)

Usage:
  python sync_life_expectancy.py --dry-run
  python sync_life_expectancy.py --execute
"""

import os
import sys
import json
import time
import argparse
import pandas as pd
import snowflake.connector
from snowflake.connector.pandas_tools import write_pandas

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_PBIX_PATH = r"C:\Users\manoj.s\Downloads\PBIX Files\Life expectancy v202009.pbix"
DEFAULT_CONFIG_PATH = os.path.join(SCRIPT_DIR, "snowflake_config.json")

SCHEMA_CONFIG = {
    "Buckets": {
        "sf_table": "LE_BUCKETS",
        "rows": 6,
        "columns": {
            "BUCKET": {
                "source": "Bucket",
                "type": "VARCHAR(500)"
            },
            "CATEGORY": {
                "source": "Category",
                "type": "NUMBER(15,0)"
            },
            "BUCKET_SORT": {
                "source": "Bucket Sort",
                "type": "NUMBER(15,0)"
            },
            "BUCKET_2": {
                "source": "Bucket_2",
                "type": "VARCHAR(500)"
            }
        }
    },
    "Country": {
        "sf_table": "LE_COUNTRY",
        "rows": 248,
        "columns": {
            "COUNTRY": {
                "source": "Country",
                "type": "VARCHAR(500)"
            },
            "COUNTRY_CODE": {
                "source": "Country Code",
                "type": "VARCHAR(500)"
            },
            "REGION": {
                "source": "Region",
                "type": "VARCHAR(500)"
            },
            "CONTINENT": {
                "source": "Continent",
                "type": "VARCHAR(500)"
            },
            "WORLD": {
                "source": "World",
                "type": "VARCHAR(500)"
            }
        }
    },
    "Flags": {
        "sf_table": "LE_FLAGS",
        "rows": 206,
        "columns": {
            "COUNTRY_CODE": {
                "source": "Country Code",
                "type": "VARCHAR(500)"
            },
            "COUNTRY": {
                "source": "Country",
                "type": "VARCHAR(500)"
            },
            "IMAGES_FILE_NAME": {
                "source": "Images File Name",
                "type": "VARCHAR(500)"
            },
            "IMAGEURL": {
                "source": "ImageURL",
                "type": "VARCHAR(500)"
            }
        }
    },
    "Indicators": {
        "sf_table": "LE_INDICATORS",
        "rows": 72645,
        "columns": {
            "YEAR": {
                "source": "Year",
                "type": "NUMBER(15,0)"
            },
            "REGION": {
                "source": "Region",
                "type": "VARCHAR(500)"
            },
            "COUNTRY_CODE": {
                "source": "Country Code",
                "type": "VARCHAR(500)"
            },
            "COUNTRY": {
                "source": "Country",
                "type": "VARCHAR(500)"
            },
            "SEX": {
                "source": "Sex",
                "type": "VARCHAR(500)"
            },
            "CHOLERA_CASE_FATALITY_RATE": {
                "source": "Cholera case fatality rate",
                "type": "NUMBER(15,0)"
            },
            "NUMBER_OF_NEONATAL_DEATHS_THOUSANDS": {
                "source": "Number of neonatal deaths (thousands)",
                "type": "NUMBER(15,0)"
            },
            "MALARIA_NUMBER_OF_REPORTED_DEATHS": {
                "source": "Malaria - number of reported deaths",
                "type": "NUMBER(15,0)"
            },
            "ESTIMATED_NUMBER_OF_MALARIA_DEATHS": {
                "source": "Estimated number of malaria deaths",
                "type": "NUMBER(15,0)"
            },
            "UNDER_FIVE_MORTALITY_RATE_PROBABILITY_OF_DYING_BY_AGE_5_PER_1000_LIVE_BIRTHS": {
                "source": "Under-five mortality rate (probability of dying by age 5 per 1000 live births)",
                "type": "NUMBER(15,0)"
            },
            "CHILDREN_AGED_LT_5_YEARS_SLEEPING_UNDER_INSECTICIDE_TREATED_NETS_PCT": {
                "source": "Children aged <5 years sleeping under insecticide-treated nets (%)",
                "type": "NUMBER(15,0)"
            },
            "INCIDENCE_OF_TUBERCULOSIS_PER_100_000_POPULATION_PER_YEAR": {
                "source": "Incidence of tuberculosis (per 100 000 population per year)",
                "type": "NUMBER(15,0)"
            },
            "PREVALENCE_OF_TUBERCULOSIS_PER_100_000_POPULATION": {
                "source": "Prevalence of tuberculosis (per 100 000 population)",
                "type": "NUMBER(15,0)"
            },
            "BIRTHS_ATTENDED_BY_SKILLED_HEALTH_PERSONNEL_AMONG_GIRLS_AGED_15_19_PCT": {
                "source": "Births attended by skilled health personnel, among girls aged 15-19 (%)",
                "type": "NUMBER(15,0)"
            },
            "MATERNAL_MORTALITY_RATIO_PER_100_000_LIVE_BIRTHS": {
                "source": "Maternal mortality ratio (per 100 000 live births)",
                "type": "NUMBER(15,0)"
            },
            "LIFE_EXPECTANCY_AT_BIRTH_YEARS": {
                "source": "Life expectancy at birth (years)",
                "type": "NUMBER(15,0)"
            },
            "NEONATAL_MORTALITY_RATE_PER_1000_LIVE_BIRTHS": {
                "source": "Neonatal mortality rate (per 1000 live births)",
                "type": "NUMBER(15,0)"
            },
            "LIFE_EXPECTANCY_AT_AGE_60_YEARS": {
                "source": "Life expectancy at age 60 (years)",
                "type": "NUMBER(15,0)"
            },
            "HEPATITIS_B_HEPB3_IMMUNIZATION_COVERAGE_AMONG_1_YEAR_OLDS_PCT": {
                "source": "Hepatitis B (HepB3) immunization coverage among 1-year-olds (%)",
                "type": "NUMBER(15,0)"
            },
            "HIB_HIB3_IMMUNIZATION_COVERAGE_AMONG_1_YEAR_OLDS_PCT": {
                "source": "Hib (Hib3) immunization coverage among 1-year-olds (%)",
                "type": "NUMBER(15,0)"
            },
            "HOSPITAL_BEDS_PER_10_000_POPULATION": {
                "source": "Hospital beds (per 10 000 population)",
                "type": "NUMBER(15,0)"
            },
            "GENERAL_GOVERNMENT_EXPENDITURE_ON_HEALTH_AS_A_PERCENTAGE_OF_TOTAL_GOVERNMENT_EXPENDITURE": {
                "source": "General government expenditure on health as a percentage of total government expenditure",
                "type": "NUMBER(15,0)"
            },
            "GENERAL_GOVERNMENT_EXPENDITURE_ON_HEALTH_AS_A_PERCENTAGE_OF_TOTAL_EXPENDITURE_ON_HEALTH": {
                "source": "General government expenditure on health as a percentage of total expenditure on health",
                "type": "NUMBER(15,0)"
            },
            "MEASLES_CONTAINING_VACCINE_FIRST_DOSE_MCV1_IMMUNIZATION_COVERAGE_AMONG_1_YEAR_OLDS_PCT": {
                "source": "Measles-containing-vaccine first-dose (MCV1) immunization coverage among 1-year-olds (%)",
                "type": "NUMBER(15,0)"
            },
            "GROSS_NATIONAL_INCOME_PER_CAPITA_PPP_INT_USD": {
                "source": "Gross national income per capita (PPP int. $)",
                "type": "NUMBER(15,0)"
            },
            "NUMBER_OF_COMMUNITY_HEALTH_WORKERS": {
                "source": "Number of community health workers",
                "type": "NUMBER(15,0)"
            },
            "COMMUNITY_HEALTH_WORKERS_DENSITY_PER_10_000_POPULATION": {
                "source": "Community health workers density (per 10 000 population)",
                "type": "NUMBER(15,0)"
            },
            "CHILDREN_AGED_LT_5_YEARS_WITH_ARI_SYMPTOMS_WHO_TOOK_ANTIBIOTIC_TREATMENT_PCT": {
                "source": "Children aged <5 years with ARI symptoms who took antibiotic treatment (%)",
                "type": "NUMBER(15,0)"
            },
            "INCOME_SHARE_HELD_BY_LOWEST_20PCT": {
                "source": "Income share held by lowest 20%",
                "type": "FLOAT"
            },
            "PCT_OF_POPULATION_LIVING_ON_LESS_THAN_USD1_90_PER_DAY": {
                "source": "% of population living on less than $1.90 per day",
                "type": "FLOAT"
            },
            "NET_NATIONAL_INCOME_PER_CAPITA": {
                "source": "Net national income per capita",
                "type": "FLOAT"
            },
            "GDP_PER_CAPITA_CURRENT_USUSD": {
                "source": "GDP per capita (current US$)",
                "type": "FLOAT"
            },
            "PERCENTAGE_OF_FEMALE_POPULATION_WITH_NO_EDUCATION": {
                "source": "Percentage of female population with no education",
                "type": "FLOAT"
            },
            "FEMALE_PUPILS_BELOW_MINIMUM_READING_PROFICIENCY_AT_END_OF_PRIMARY_PCT": {
                "source": "Female pupils below minimum reading proficiency at end of primary (%)",
                "type": "VARCHAR(500)"
            },
            "LIFE_EXPECTANCY_YRS": {
                "source": "Life expectancy (yrs)",
                "type": "FLOAT"
            },
            "GDP_PER_CAPITA_US_USD": {
                "source": "GDP per capita (US $)",
                "type": "FLOAT"
            },
            "INCOME_SHARE_HELD_BY_LOWEST_20PCT_BINS": {
                "source": "Income share held by lowest 20% (bins)",
                "type": "FLOAT"
            },
            "GENERAL_GOVERNMENT_EXPENDITURE_ON_HEALTH_AS_A_PERCENTAGE_OF_TOTAL_EXPENDITURE_ON_HEALTH_BINS": {
                "source": "General government expenditure on health as a percentage of total expenditure on health (bins)",
                "type": "FLOAT"
            },
            "HIGH_LOW": {
                "source": "High/Low",
                "type": "VARCHAR(500)"
            },
            "GDP_PER_CAPITA_CURRENT_US_USD_BINS": {
                "source": "GDP per capita (current US $) (bins)",
                "type": "FLOAT"
            },
            "PEOPLE_USING_AT_LEAST_BASIC_DRINKING_WATER_SERVICES_PCT_OF_POPULATION": {
                "source": "People using at least basic drinking water services (% of population)",
                "type": "FLOAT"
            },
            "PEOPLE_USING_SAFELY_MANAGED_DRINKING_WATER_SERVICES_PCT_OF_POPULATION": {
                "source": "People using safely managed drinking water services (% of population)",
                "type": "FLOAT"
            },
            "PCT_OF_INCOME_HELD_BY_POOREST_20PCT": {
                "source": "% of income held by poorest 20%",
                "type": "VARCHAR(500)"
            },
            "BASIC_DRINKING_WATER_SERVICES_PCT_OF_POPULATION": {
                "source": "Basic drinking water services (% of population)",
                "type": "VARCHAR(500)"
            },
            "SAFE_DRINKING_WATER_SERVICES_PCT_OF_POPULATION": {
                "source": "Safe drinking water services (% of population)",
                "type": "VARCHAR(500)"
            },
            "HOSPITAL_BEDS_PER_10_000_PEOPLE": {
                "source": "Hospital beds per 10,000 people",
                "type": "VARCHAR(500)"
            },
            "HIB3_IMMUNIZATION_COVERAGE_AMONG_1_YEAR_OLDS_PCT": {
                "source": "Hib3 immunization coverage among 1 year olds (%)",
                "type": "VARCHAR(500)"
            },
            "LIFE_EXP_BUCKETS": {
                "source": "Life Exp Buckets",
                "type": "NUMBER(15,0)"
            },
            "ALL_CELLS": {
                "source": "All Cells",
                "type": "VARCHAR(500)"
            },
            "MEASLES_NUMBER_OF_REPORTED_CASES": {
                "source": "Measles - number of reported cases",
                "type": "NUMBER(15,0)"
            },
            "DIPHTHERIA_TETANUS_TOXOID_AND_PERTUSSIS_DTP3_IMMUNIZATION_COVERAGE_AMONG_1_YEAR_OLDS_PCT": {
                "source": "Diphtheria tetanus toxoid and pertussis (DTP3) immunization coverage among 1-year-olds (%)",
                "type": "NUMBER(15,0)"
            }
        }
    },
    "Legend": {
        "sf_table": "LE_LEGEND",
        "rows": 1,
        "columns": {
            "METRIC": {
                "source": "Metric",
                "type": "VARCHAR(500)"
            },
            "BUBBLE01": {
                "source": "Bubble01",
                "type": "NUMBER(15,0)"
            },
            "BUBBLE02": {
                "source": "Bubble02",
                "type": "NUMBER(15,0)"
            },
            "BUBBLE03": {
                "source": "Bubble03",
                "type": "NUMBER(15,0)"
            },
            "BUBBLE04": {
                "source": "Bubble04",
                "type": "NUMBER(15,0)"
            },
            "BUBBLE05": {
                "source": "Bubble05",
                "type": "NUMBER(15,0)"
            }
        }
    },
    "Population": {
        "sf_table": "LE_POPULATION",
        "rows": 46883,
        "columns": {
            "ENTITY": {
                "source": "Entity",
                "type": "VARCHAR(500)"
            },
            "CODE": {
                "source": "Code",
                "type": "VARCHAR(500)"
            },
            "YEAR": {
                "source": "Year",
                "type": "NUMBER(15,0)"
            },
            "POPULATION": {
                "source": "Population",
                "type": "NUMBER(15,0)"
            }
        }
    },
    "Sex": {
        "sf_table": "LE_SEX",
        "rows": 3,
        "columns": {
            "SEX": {
                "source": "Sex",
                "type": "VARCHAR(500)"
            }
        }
    },
    "Variance Analysis": {
        "sf_table": "LE_VARIANCE_ANALYSIS",
        "rows": 193,
        "columns": {
            "MATERNAL_MORTALITY_CHANGE": {
                "source": "Maternal Mortality Change",
                "type": "NUMBER(15,0)"
            },
            "MATERNAL_MORTALITY": {
                "source": "Maternal Mortality",
                "type": "VARCHAR(500)"
            },
            "MALARIA_CASES_CHANGE": {
                "source": "Malaria Cases Change",
                "type": "NUMBER(15,0)"
            },
            "MALARIA_CASES": {
                "source": "Malaria Cases",
                "type": "VARCHAR(500)"
            },
            "NEONATAL_MORTALITY_CHANGE": {
                "source": "Neonatal Mortality Change",
                "type": "NUMBER(15,0)"
            },
            "NEONATAL_MORTALITY": {
                "source": "Neonatal Mortality",
                "type": "VARCHAR(500)"
            },
            "GDP_CHANGE": {
                "source": "GDP Change",
                "type": "FLOAT"
            },
            "GDP_PER_CAPITA": {
                "source": "GDP per capita",
                "type": "VARCHAR(500)"
            },
            "PUPIL_TEACHER_RATIO": {
                "source": "Pupil Teacher Ratio",
                "type": "VARCHAR(500)"
            },
            "PUPIL_TEACHER_RATIO_CHANGE": {
                "source": "Pupil Teacher Ratio Change",
                "type": "NUMBER(15,0)"
            },
            "TUBERCULOSIS_INCIDENTS_CHANGE": {
                "source": "Tuberculosis Incidents Change",
                "type": "NUMBER(15,0)"
            },
            "TUBERCULOSIS_INCIDENTS": {
                "source": "Tuberculosis Incidents",
                "type": "VARCHAR(500)"
            },
            "COUNTRY": {
                "source": "Country",
                "type": "VARCHAR(500)"
            },
            "MEASLES_VACCINE": {
                "source": "Measles Vaccine",
                "type": "VARCHAR(500)"
            },
            "MEASLES_VACCINES": {
                "source": "Measles Vaccines",
                "type": "VARCHAR(500)"
            },
            "HIB3_IMMUNIZATIONS_PCT": {
                "source": "Hib3 Immunizations %",
                "type": "VARCHAR(500)"
            },
            "HIB3_IMMUNIZATIONS": {
                "source": "Hib3 Immunizations",
                "type": "VARCHAR(500)"
            },
            "WATER_SERVICES": {
                "source": "Water Services",
                "type": "VARCHAR(500)"
            },
            "WATER_SERVICES_ACCESS": {
                "source": "Water Services Access",
                "type": "VARCHAR(500)"
            }
        }
    },
    "Year": {
        "sf_table": "LE_YEAR",
        "rows": 221,
        "columns": {
            "YEAR": {
                "source": "Year",
                "type": "NUMBER(15,0)"
            },
            "DATE": {
                "source": "Date",
                "type": "DATE"
            }
        }
    }
}

def load_config(config_path):
    if not os.path.exists(config_path):
        raise FileNotFoundError(f"Config file not found: {config_path}")
    with open(config_path, "r") as f:
        return json.load(f)

def get_snowflake_connection(config):
    conn_params = {
        "account": config.get("account"),
        "user": config.get("user"),
        "warehouse": config.get("warehouse"),
        "database": config.get("database"),
        "schema": config.get("schema"),
        "role": config.get("role"),
        "login_timeout": 300,
        "client_store_temporary_credential": True,
    }
    if config.get("password") and config["password"] != "<your_password>":
        conn_params["password"] = config["password"]
    else:
        conn_params["authenticator"] = config.get("authenticator", "externalbrowser")
        print("[*] Launching system default browser for SSO login...")

    conn = snowflake.connector.connect(**conn_params)
    print(f"[+] Successfully connected to Snowflake: {config['database']}.{config['schema']}\n")
    return conn

def extract_and_transform_table(model, pbix_table_name, cfg):
    print(f"[*] Extracting '{pbix_table_name}' from PBIX...")
    df = model.get_table(pbix_table_name)
    print(f"    Raw rows: {len(df):,}, columns: {len(df.columns)}")

    # Mapping source column name to target column name
    col_mapping = {meta["source"]: col_clean for col_clean, meta in cfg["columns"].items()}
    df = df.rename(columns=col_mapping)

    # Keep only target columns
    target_cols = [c for c in cfg["columns"].keys() if c in df.columns]
    df = df[target_cols].copy()

    # Type normalizations
    for col_clean, meta in cfg["columns"].items():
        if col_clean not in df.columns:
            continue
        sql_type = meta["type"]
        if sql_type == "DATE":
            df[col_clean] = pd.to_datetime(df[col_clean], errors="coerce").dt.date
        elif sql_type.startswith("NUMBER"):
            df[col_clean] = pd.to_numeric(df[col_clean], errors="coerce").astype("Int64")
        elif sql_type == "FLOAT":
            df[col_clean] = pd.to_numeric(df[col_clean], errors="coerce").astype(float)
        else:
            df[col_clean] = df[col_clean].astype(str).where(pd.notnull(df[col_clean]), None)

    return df

def build_create_table_ddl(database, schema, table_name, cfg):
    col_lines = []
    for col_name, meta in cfg["columns"].items():
        col_lines.append(f"    {col_name} {meta['type']}")
    cols_sql = ",\n".join(col_lines)
    return f"""CREATE OR REPLACE TABLE {database}.{schema}.{table_name} (
{cols_sql}
);"""

def sync_tables(pbix_path, config_path, execute=False, selected_tables=None, chunk_size=100000):
    import pbixray

    print("=" * 70)
    print(" PBIX to Snowflake Sync Process (Life Expectancy)")
    print(f" PBIX Model: {pbix_path}")
    print(f" Config    : {config_path}")
    print(f" Mode      : {'EXECUTION' if execute else 'DRY-RUN INSPECTION'}")
    print("=" * 70)

    if not os.path.exists(pbix_path):
        raise FileNotFoundError(f"PBIX file not found: {pbix_path}")

    model = pbixray.PBIXRay(pbix_path)
    tables_to_process = SCHEMA_CONFIG
    if selected_tables:
        tables_to_process = {k: v for k, v in SCHEMA_CONFIG.items() if v["sf_table"] in selected_tables or k in selected_tables}

    print("\n[Step 1] Previewing Tables and Row Counts:")
    table_previews = {}
    for pbix_name, cfg in tables_to_process.items():
        df = extract_and_transform_table(model, pbix_name, cfg)
        table_previews[pbix_name] = df
        print(f"  -> {cfg['sf_table']:<22}: {len(df):>8,} rows, {len(df.columns)} cols")

    if not execute:
        print("\n" + "=" * 70)
        print(" DRY-RUN COMPLETE")
        print(" Run with --execute to create tables and load data into Snowflake.")
        print("=" * 70)
        return

    config = load_config(config_path)
    conn = get_snowflake_connection(config)
    database = config["database"]
    schema = config["schema"]
    cursor = conn.cursor()

    try:
        cursor.execute(f"CREATE SCHEMA IF NOT EXISTS {database}.{schema}")
        cursor.execute(f"USE DATABASE {database}")
        cursor.execute(f"USE SCHEMA {schema}")
        cursor.execute(f"USE WAREHOUSE {config['warehouse']}")

        load_summary = []
        print("\n[Step 2] Creating Tables and Loading Data via write_pandas...")
        for pbix_name, cfg in tables_to_process.items():
            sf_table = cfg["sf_table"]
            full_table_name = f"{database}.{schema}.{sf_table}"
            df = table_previews[pbix_name]
            num_rows = len(df)

            print(f"\n--- Processing: {sf_table} ({num_rows:,} rows) ---")
            ddl_sql = build_create_table_ddl(database, schema, sf_table, cfg)
            cursor.execute(ddl_sql)

            start_time = time.time()
            write_pandas(
                conn=conn,
                df=df,
                table_name=sf_table,
                database=database,
                schema=schema,
                chunk_size=chunk_size,
                quote_identifiers=True,
                auto_create_table=False,
                overwrite=False,
                parallel=4
            )
            elapsed = time.time() - start_time

            cursor.execute(f"SELECT COUNT(*) FROM {full_table_name}")
            sf_count = cursor.fetchone()[0]
            status = "SUCCESS" if sf_count == num_rows else "COUNT_MISMATCH"
            print(f"  [+] {sf_table}: {sf_count:,} rows in Snowflake (took {elapsed:.2f}s) - {status}")

            load_summary.append({
                "Table": sf_table,
                "PBIX_Rows": num_rows,
                "Snowflake_Rows": sf_count,
                "Elapsed_Sec": round(elapsed, 2),
                "Status": status
            })

        print("\n" + "=" * 70)
        print(" FINAL SYNC VERIFICATION SUMMARY")
        print("=" * 70)
        summary_df = pd.DataFrame(load_summary)
        print(summary_df.to_string(index=False))
        print("=" * 70)

    finally:
        cursor.close()
        conn.close()

def main():
    parser = argparse.ArgumentParser(description="Sync Life Expectancy PBIX model to Snowflake.")
    parser.add_argument("--pbix", default=DEFAULT_PBIX_PATH, help="Path to .pbix file")
    parser.add_argument("--config", default=DEFAULT_CONFIG_PATH, help="Path to snowflake_config.json")
    parser.add_argument("--dry-run", action="store_true", help="Inspect without loading")
    parser.add_argument("--execute", action="store_true", help="Execute load directly without prompt")
    parser.add_argument("--tables", nargs="*", help="Optional list of specific tables to sync")
    parser.add_argument("--chunk-size", type=int, default=100000, help="Chunk size for write_pandas")

    args = parser.parse_args()
    execute_flag = args.execute and not args.dry_run

    sync_tables(
        pbix_path=args.pbix,
        config_path=args.config,
        execute=execute_flag,
        selected_tables=args.tables,
        chunk_size=args.chunk_size
    )

if __name__ == "__main__":
    main()

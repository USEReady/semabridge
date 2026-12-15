# Standalone Snowflake NULL-Fix Data Loading Script

This is a standalone, one-off Python script to fix 100% NULL key/foreign-key and attribute columns in Snowflake (`PRODUCT`, `DATE`, and `MANUFACTURER` tables) using extracted reference data directly from:
`C:\Users\charank\Downloads\Competitive Marketing Analysis (More Synonyms)_updated.pbix`

---

## 🔐 Authentication (Company SSO / Key-Pair - NO Password Required)

This script uses **Company SSO Browser Authentication** (`authenticator="externalbrowser"`) by default.
No plain password is required or requested. When run, it opens a web browser window to complete your company's identity provider SSO login.

Alternatively, if you prefer Key-Pair authentication, you can pass `"private_key_path": "path/to/rsa_key.p8"` in `snowflake_config.json`.

---

## 🎯 Confirmed Scope

| Table | Matching Natural Key / Strategy | Target Columns Updated (0% -> 100% Populated) | Untouched Columns |
| :--- | :--- | :--- | :--- |
| **`PRODUCT`** | 1-to-1 Ordinal Sequence + Name Cross-Check | `PRODUCTID`, `CATEGORY`, `SEGMENT`, `MANUFACTURERID`, `MANUFACTURER`, `ISVANARSDEL`, `ISCOMPETE` | `PRODUCT` |
| **`MANUFACTURER`** | `MANUFACTURER` (100% Unique Name) | `MFGISVANARSDEL` | `MANUFACTURER`, `MANUFACTURERID` |
| **`DATE`** | 1-to-1 Chronological Sequence + `MONTH` Cross-Validation | `COL_DATE`, `MONTHNO`, `MONTHNAME`, `MONTHID`, `QUARTER`, `YEAR`, `MONTHINDEX` | `MONTH` |

---

## 📋 Prerequisites & Installation

Ensure Python 3.11+ is installed. Install required packages using `requirements.txt`:

```bash
pip install -r requirements.txt
```

---

## 🔑 Snowflake Configuration Options

### Option 1: `snowflake_config.json` (Recommended)
Configure `snowflake_config.json`:
```json
{
  "account": "IJEBJJZ-USEREADY",
  "user": "CHARANK@USEREADY.COM",
  "warehouse": "DI_OTH_POC_WH",
  "database": "SEMABRIDGE",
  "schema": "SEMABRIDGE_WORKSPACE",
  "role": "SEMABRIDGE_DEVELOPER",
  "authenticator": "externalbrowser"
}
```

### Option 2: Environment Variables
```bash
export SF_ACCOUNT="IJEBJJZ-USEREADY"
export SF_USER="CHARANK@USEREADY.COM"
export SF_WAREHOUSE="DI_OTH_POC_WH"
export SF_DATABASE="SEMABRIDGE"
export SF_SCHEMA="SEMABRIDGE_WORKSPACE"
export SF_ROLE="SEMABRIDGE_DEVELOPER"
export SF_AUTHENTICATOR="externalbrowser"
```

---

## 🚀 Running the Script

### 1. Run Dry-Run Inspection (Default)
```bash
python fix_snowflake_nulls.py
```
- Opens browser for company SSO login (if using `externalbrowser`).
- Performs live Snowflake NULL inspection and sequence validation.
- Displays sample before/after preview.
- Asks for explicit confirmation: `Proceed with updating Snowflake? [y/N]: `

### 2. Execute Update directly
```bash
python fix_snowflake_nulls.py --execute
```

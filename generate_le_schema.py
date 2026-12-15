import pbixray, re, json

pbix_path = r"C:\Users\manoj.s\Downloads\PBIX Files\Life expectancy v202009.pbix"
model = pbixray.PBIXRay(pbix_path)

def clean_col(c):
    c = c.replace('%', 'PCT').replace('$', 'USD').replace('<', 'LT_').replace('>', 'GT_')
    c = re.sub(r'[^a-zA-Z0-9_]', '_', c)
    c = re.sub(r'_+', '_', c).strip('_').upper()
    return c

tables = ['Buckets', 'Country', 'Flags', 'Indicators', 'Legend', 'Population', 'Sex', 'Variance Analysis', 'Year']
schema_def = {}

for t in tables:
    df = model.get_table(t)
    sf_name = "LE_" + clean_col(t)
    cols = {}
    for c in df.columns:
        dt = df[c].dtype
        col_clean = clean_col(c)
        if str(dt).startswith('int') or str(dt).startswith('Int'):
            sql_type = "NUMBER(15,0)"
        elif str(dt).startswith('float') or str(dt).startswith('Float') or 'decimal' in str(dt).lower():
            sql_type = "FLOAT"
        elif 'datetime' in str(dt).lower():
            sql_type = "DATE"
        else:
            sql_type = "VARCHAR(500)"
        cols[col_clean] = {"source": c, "type": sql_type}
    schema_def[t] = {
        "sf_table": sf_name,
        "rows": len(df),
        "columns": cols
    }

print("Schema generated for", len(schema_def), "tables.")
with open("le_schema.json", "w") as f:
    json.dump(schema_def, f, indent=2)
print("Saved to le_schema.json")

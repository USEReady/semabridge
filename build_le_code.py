import json

with open('le_schema.json', 'r') as f:
    le_schema = json.load(f)

le_code = 'SCHEMA_LIFE_EXPECTANCY = {\n'
for t, meta in le_schema.items():
    le_code += f'    "{t}": {{\n'
    le_code += f'        "sf_table": "{meta["sf_table"]}",\n'
    le_code += '        "columns": {\n'
    for col_clean, c_info in meta['columns'].items():
        le_code += f'            "{col_clean}": {{"source": "{c_info["source"]}", "type": "{c_info["type"]}"}},\n'
    le_code += '        },\n'
    le_code += '        "coercions": {},\n'
    le_code += '        "primary_key": [],\n'
    le_code += '        "foreign_keys": [],\n'
    le_code += f'        "comment": "Life Expectancy {t} table",\n'
    le_code += '    },\n'
le_code += '}\n'

with open('le_schema_code.py', 'w') as f:
    f.write(le_code)

print("Generated le_schema_code.py successfully.")

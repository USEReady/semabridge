import snowflake.connector

conn_params = {
    "account": "IJEBJJZ-USEREADY",
    "user": "MANOJ.S@USEREADY.COM",
    "warehouse": "DI_OTH_POC_WH",
    "database": "SEMABRIDGE",
    "schema": "TESTING_SEMABRIDGE",
    "role": "SEMABRIDGE_DEVELOPER",
    "authenticator": "externalbrowser"
}

print("Attempting connection with externalbrowser...")
conn = snowflake.connector.connect(**conn_params)
print("Connected successfully!")
cursor = conn.cursor()
cursor.execute("SELECT CURRENT_USER(), CURRENT_ROLE(), CURRENT_DATABASE(), CURRENT_SCHEMA()")
print("Session info:", cursor.fetchone())
cursor.close()
conn.close()

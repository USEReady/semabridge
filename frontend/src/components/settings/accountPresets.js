export const PLUGIN_PRESETS = {
  snowflake: {
    label: "Snowflake Data Cloud",
    authModes: ["externalbrowser", "key_pair", "oauth", "password"],
    configFields: [
      { key: "account", label: "Account Identifier", placeholder: "orgname-accountname" },
      { key: "user", label: "Username", placeholder: "SEMABRIDGE_SVC" },
      { key: "warehouse", label: "Warehouse", placeholder: "COMPUTE_WH" },
      { key: "role", label: "Role", placeholder: "SYSADMIN" },
      { key: "database", label: "Default Database", placeholder: "ANALYTICS" },
      { key: "schema", label: "Default Schema", placeholder: "SEMANTIC" },
    ],
    secretFields: [
      { key: "private_key_pem", label: "RSA Private Key PEM (Key-Pair)", textarea: true },
      { key: "access_token", label: "OAuth / Programmatic Access Token" },
      { key: "password", label: "Password (if password auth)" },
    ],
  },
  databricks: {
    label: "Databricks Unity Catalog",
    authModes: ["pat", "oauth_m2m"],
    configFields: [
      { key: "host", label: "Workspace Host", placeholder: "adb-123456.7.azuredatabricks.net" },
      { key: "http_path", label: "SQL Warehouse HTTP Path", placeholder: "/sql/1.0/warehouses/abc123" },
      { key: "catalog", label: "Default Unity Catalog", placeholder: "main" },
      { key: "schema", label: "Default Schema", placeholder: "semantic" },
      { key: "client_id", label: "OAuth Client ID (optional)" },
    ],
    secretFields: [
      { key: "access_token", label: "Personal Access Token (dapi...)" },
      { key: "client_secret", label: "OAuth M2M Client Secret" },
    ],
  },
  fabric: {
    label: "Microsoft Fabric / Power BI Service",
    authModes: ["service_principal", "oauth"],
    configFields: [
      { key: "tenant_id", label: "Entra Tenant ID", placeholder: "00000000-0000-0000-0000-000000000000" },
      { key: "workspace_id", label: "Default Fabric Workspace ID", placeholder: "workspace-guid" },
      { key: "client_id", label: "App Registration Client ID", placeholder: "app-client-guid" },
    ],
    secretFields: [
      { key: "client_secret", label: "Service Principal Client Secret" },
      { key: "access_token", label: "Delegated Bearer Token (optional)" },
    ],
  },
  tableau: {
    label: "Tableau Cloud / Server",
    authModes: ["pat"],
    configFields: [
      { key: "server_url", label: "Tableau Server / Pod URL", placeholder: "https://10ax.online.tableau.com" },
      { key: "site_id", label: "Site Content URL", placeholder: "enterprise-bi" },
      { key: "user", label: "PAT Token Name", placeholder: "semabridge-pat" },
    ],
    secretFields: [{ key: "access_token", label: "Personal Access Token Secret" }],
  },
};


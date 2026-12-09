/** Human-readable platform names shared across pages. */

export const PLATFORM_LABELS = {
  powerbi_fabric: "Microsoft Fabric",
  powerbi_desktop: "Power BI Desktop (.pbix)",
  snowflake: "Snowflake",
  databricks: "Databricks Unity Catalog",
};

const PLUGIN_SHORT = {
  powerbi_fabric: "Fabric",
  powerbi_desktop: "Pbix",
  snowflake: "Snowflake",
  databricks: "Databricks",
  tableau: "Tableau",
};

export function routeLabel(p) {
  const s = PLUGIN_SHORT[p.source_plugin] || p.source_plugin || "Source";
  const t = PLUGIN_SHORT[p.target_plugin] || p.target_plugin || "Target";
  return `${s} → ${t}`;
}

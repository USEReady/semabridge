import { useState } from "react";
import { advisorApi } from "../lib/advisorApi.js";
import { isCancelled } from "../lib/requestOptions.js";
import { useAbortableLoad } from "./useAbortableLoad.js";

const SCHEMA_PLATFORMS = new Set(["snowflake", "databricks"]);

/**
 * Schema names for a Snowflake database / Databricks catalog, refetched (and the
 * previous request aborted) whenever the platform or database changes.
 * Loading is derived from whether the stored result matches the current request.
 */
export function useSchemaList(platform, database) {
  const db = database?.trim() || "";
  const key = SCHEMA_PLATFORMS.has(platform) && db ? `${platform}:${db}` : "";
  const [result, setResult] = useState({ key: "", items: [] });

  useAbortableLoad(async (signal) => {
    if (!key) return;
    const extra = platform === "databricks" ? { catalog: db } : { database: db };
    try {
      const res = await advisorApi.getResources(platform, "schemas", extra, { signal });
      setResult({ key, items: (res?.items || []).map((i) => i.id) });
    } catch (err) {
      if (!isCancelled(err)) setResult({ key, items: [] });
    }
  }, key);

  const ready = result.key === key;
  return { schemas: key && ready ? result.items : [], loading: Boolean(key) && !ready };
}

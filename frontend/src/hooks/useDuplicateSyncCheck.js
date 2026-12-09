import { useState } from "react";
import { api } from "../lib/api.js";
import { isCancelled } from "../lib/requestOptions.js";
import { useAbortableLoad } from "./useAbortableLoad.js";

/**
 * Checks whether another project already syncs `modelKey` to `targetId`.
 * The result is tagged with its request so a stale answer is never shown,
 * and the in-flight check is aborted whenever the inputs change.
 */
export function useDuplicateSyncCheck(modelKey, targetId, excludeProjectId) {
  const [check, setCheck] = useState({ key: "", result: null });
  const key = modelKey && targetId ? JSON.stringify([modelKey, targetId, excludeProjectId]) : "";

  useAbortableLoad(async (signal) => {
    if (!key) return;
    try {
      const result = await api.checkDuplicateSync(
        { source_model_key: modelKey, target_plugin: targetId, exclude_project_id: excludeProjectId },
        { signal }
      );
      setCheck({ key, result });
    } catch (err) {
      if (!isCancelled(err)) setCheck({ key, result: null });
    }
  }, key);

  return key && check.key === key ? check.result : null;
}

import React from "react";
import { batchErrors } from "../../lib/parityFormat";

/** Shows batch-level live-query failures once for the whole parity list. */
export function ParityBatchErrors({ live }) {
  const { source, target } = batchErrors(live);
  if (!source && !target) return null;
  return (
    <div role="alert" className="px-4 py-2.5 rounded-lg border border-rose-600/40 bg-rose-950/40 text-[11px] text-rose-200 space-y-1">
      {source && <div>Source BI batch query failed for all metrics: {source}</div>}
      {target && <div>Target warehouse batch query failed for all metrics: {target}</div>}
    </div>
  );
}

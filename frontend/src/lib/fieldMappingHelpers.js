/**
 * Pure helpers for Step 4 field mapping collision detection & guaranteed-unique Resolve All.
 */

export function makeFieldBucketKey(row, ident, targetPlugin) {
  const norm = String(ident || "").toLowerCase();
  if (targetPlugin === "databricks") return `flat::${norm}`;
  return row.entity_kind === "column"
    ? `col::${row.table_id}::${norm}`
    : `met::${norm}`;
}

export function formatTableQualifiedIdent(row, targetPlugin) {
  const norm = (s) =>
    String(s || "")
      .trim()
      .replace(/[^A-Za-z0-9]+/g, "_")
      .replace(/^_+|_+$/g, "");
  const tbl = norm(row.table_name || row.table_id);
  const col = norm(row.default_target_field || row.source_field);
  const combined =
    tbl && !col.toLowerCase().startsWith(`${tbl.toLowerCase()}_`) ? `${tbl}_${col}` : col;
  return targetPlugin === "databricks" ? combined.toLowerCase() : combined.toUpperCase();
}

export function computeEffectiveMappingRows(mappingData, edits) {
  const baseRows = mappingData?.rows || [];
  const tPlugin = mappingData?.target_plugin || "snowflake";
  const updated = baseRows.map((r) => {
    const ov = edits[r.row_id];
    if (ov !== undefined && ov.trim() !== "" && ov.trim() !== r.default_target_field) {
      return {
        ...r,
        target_field: ov.trim(),
        is_manual: true,
        status: "manual",
        collision_reason: "",
      };
    }
    return { ...r, target_field: r.default_target_field, is_manual: false };
  });

  const buckets = {};
  updated.forEach((r) => {
    const key = makeFieldBucketKey(r, r.target_field, tPlugin);
    (buckets[key] = buckets[key] || []).push(r);
  });

  const takenKeys = new Set(Object.keys(buckets));
  Object.values(buckets).forEach((grp) => {
    if (grp.length > 1) {
      grp.slice(1).forEach((dup) => {
        dup.status = "collision";
        dup.collision_reason = `Target identifier '${dup.target_field}' collides with ${grp[0].table_name}.${grp[0].source_field}.`;
        let cand = dup.suggested_target_field;
        if (!cand || takenKeys.has(makeFieldBucketKey(dup, cand, tPlugin))) {
          let n = 2;
          while (takenKeys.has(makeFieldBucketKey(dup, `${dup.target_field}_${n}`, tPlugin))) {
            n += 1;
          }
          cand = `${dup.target_field}_${n}`;
        }
        dup.suggested_target_field = cand;
        takenKeys.add(makeFieldBucketKey(dup, cand, tPlugin));
      });
    }
  });
  return updated;
}

export function buildResolveAllEdits(effectiveRows, edits, targetPlugin) {
  const toFix = new Set();
  effectiveRows.forEach((r) => {
    if (r.status === "collision" || r.shared_name_tables?.length > 0 || r.same_name_as_metric) {
      toFix.add(r.row_id);
    }
  });
  const used = new Set();
  effectiveRows.forEach((r) => {
    if (!toFix.has(r.row_id)) {
      used.add(makeFieldBucketKey(r, r.target_field, targetPlugin));
    }
  });
  const next = { ...edits };
  effectiveRows.forEach((r) => {
    if (!toFix.has(r.row_id)) return;
    const base = formatTableQualifiedIdent(r, targetPlugin);
    let cand = base;
    let n = 2;
    while (used.has(makeFieldBucketKey(r, cand, targetPlugin))) {
      cand = `${base}_${n}`;
      n += 1;
    }
    used.add(makeFieldBucketKey(r, cand, targetPlugin));
    next[r.row_id] = cand;
  });
  return next;
}


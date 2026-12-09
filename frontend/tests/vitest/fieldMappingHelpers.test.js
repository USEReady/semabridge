// Ported from the legacy tests/resolveCollisions.test.js (which targeted the removed
// src/utils/collisionResolution.js) onto the current Step 4 helpers.
import { describe, expect, it } from "vitest";
import {
  buildResolveAllEdits,
  computeEffectiveMappingRows,
  formatTableQualifiedIdent,
} from "../../src/lib/fieldMappingHelpers.js";

const row = (row_id, table_name, source_field, extra = {}) => ({
  row_id,
  table_id: table_name,
  table_name,
  source_field,
  default_target_field: source_field,
  entity_kind: "column",
  status: "auto",
  ...extra,
});

describe("computeEffectiveMappingRows", () => {
  it("leaves rows untouched when no identifiers collide", () => {
    const rows = computeEffectiveMappingRows(
      { target_plugin: "databricks", rows: [row("1", "SALES", "AMOUNT"), row("2", "SALES", "DATE")] },
      {}
    );
    expect(rows.map((r) => r.status)).toEqual(["auto", "auto"]);
    expect(buildResolveAllEdits(rows, {}, "databricks")).toEqual({});
  });

  it("flags the second row of a flat (Databricks) identifier clash and suggests a free name", () => {
    const rows = computeEffectiveMappingRows(
      { target_plugin: "databricks", rows: [row("c1", "SALES", "AMOUNT"), row("c2", "RETURNS", "AMOUNT")] },
      {}
    );
    expect(rows[0].status).toBe("auto");
    expect(rows[1].status).toBe("collision");
    expect(rows[1].collision_reason).toContain("SALES.AMOUNT");
    expect(rows[1].suggested_target_field).toBe("AMOUNT_2");
  });

  it("treats a manual override as the row's target and clears its collision", () => {
    const rows = computeEffectiveMappingRows(
      { target_plugin: "databricks", rows: [row("c1", "SALES", "AMOUNT"), row("c2", "RETURNS", "AMOUNT")] },
      { c2: "RETURN_AMOUNT" }
    );
    expect(rows[1]).toMatchObject({ target_field: "RETURN_AMOUNT", is_manual: true, status: "manual" });
  });
});

describe("buildResolveAllEdits", () => {
  it("gives every colliding row a unique table-qualified name that avoids existing targets", () => {
    const mapping = {
      target_plugin: "databricks",
      rows: [
        row("c1", "SALES", "AMOUNT"),
        row("c2", "RETURNS", "AMOUNT"),
        row("ok1", "CUSTOMER", "CUSTOMER_ID"),
      ],
    };
    const rows = computeEffectiveMappingRows(mapping, {});
    const edits = buildResolveAllEdits(rows, {}, "databricks");
    expect(edits).toEqual({ c2: "returns_amount" });
    expect(edits.c2).not.toBe("customer_id");
  });

  it("numbers table-qualified names that are already taken", () => {
    const rows = computeEffectiveMappingRows(
      {
        target_plugin: "databricks",
        rows: [
          row("a", "SALES", "AMOUNT"),
          row("b", "SALES", "AMOUNT", { table_id: "SALES_2" }),
          row("c", "OTHER", "sales_amount"),
        ],
      },
      {}
    );
    const edits = buildResolveAllEdits(rows, {}, "databricks");
    expect(new Set(Object.values(edits)).size).toBe(Object.keys(edits).length);
    expect(edits.b).toBe("sales_amount_2");
  });
});

describe("formatTableQualifiedIdent", () => {
  it("prefixes the table once and follows the target's identifier case", () => {
    const r = row("x", "Fact Sales", "Amount");
    expect(formatTableQualifiedIdent(r, "snowflake")).toBe("FACT_SALES_AMOUNT");
    expect(formatTableQualifiedIdent(r, "databricks")).toBe("fact_sales_amount");
    expect(formatTableQualifiedIdent(row("y", "SALES", "SALES_AMOUNT"), "snowflake")).toBe("SALES_AMOUNT");
  });
});

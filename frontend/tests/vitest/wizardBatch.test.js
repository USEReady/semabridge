import { describe, expect, it } from "vitest";
import { multiModelScope } from "../../src/lib/wizardBatch.js";

describe("multiModelScope", () => {
  it("scopes Fabric selections to the workspace and Power BI to the local folder", () => {
    expect(multiModelScope("fabric", { workspace_id: "w1" })).toBe("fabric:w1");
    expect(multiModelScope("powerbi_fabric", {})).toBe("");
    expect(multiModelScope("powerbi", {})).toBe("powerbi");
    expect(multiModelScope("snowflake", { workspace_id: "w1" })).toBe("");
  });
});

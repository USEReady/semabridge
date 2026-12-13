import React from "react";

export default function GroupedProjectList({ projects = [], activeProjectId, onSelect }) {
  const groups = new Map();
  for (const p of projects) {
    const g = String(p.target_config?.project_group || "Standalone").trim();
    if (!groups.has(g)) groups.set(g, []);
    groups.get(g).push(p);
  }

  return (
    <select
      value={activeProjectId || ""}
      onChange={(e) => onSelect && onSelect(e.target.value)}
      className="rounded bg-slate-900 border border-slate-700 px-2.5 py-1.5 text-xs text-slate-100"
    >
      <option value="">Select project...</option>
      {Array.from(groups.entries()).map(([groupName, items]) => (
        <optgroup key={groupName} label={groupName}>
          {items.map((p) => (
            <option key={p.project_id} value={p.project_id}>
              {p.name} ({p.project_id} · {p.source_plugin} → {p.target_plugin})
            </option>
          ))}
        </optgroup>
      ))}
    </select>
  );
}

import React, { useState } from "react";

export default function GroupedSearchablePicker({ items = [], value = "", onChange, placeholder = "Select..." }) {
  const [query, setQuery] = useState("");
  const filtered = items.filter((item) =>
    String(item.label || item.value || "").toLowerCase().includes(query.trim().toLowerCase())
  );
  return (
    <div className="space-y-1">
      <input
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        placeholder={`Filter: ${placeholder}`}
        className="w-full rounded bg-slate-950 border border-slate-800 px-2.5 py-1 text-xs text-slate-200"
      />
      <select
        value={value}
        onChange={(e) => onChange && onChange(e.target.value)}
        className="w-full rounded bg-slate-900 border border-slate-700 px-2.5 py-1.5 text-xs text-slate-100"
      >
        <option value="">{placeholder}</option>
        {filtered.map((it) => (
          <option key={it.value} value={it.value}>
            {it.label || it.value}
          </option>
        ))}
      </select>
    </div>
  );
}

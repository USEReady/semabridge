import React from "react";

export default function DriftModeToggle({ direction, onChange }) {
  return (
    <div className="inline-flex rounded-md border border-slate-700 bg-slate-900 p-0.5 text-xs">
      {[
        ["bi_side", "BI Side (Source)"],
        ["data_side", "Warehouse Side (Target)"],
      ].map(([val, label]) => (
        <button
          key={val}
          type="button"
          onClick={() => onChange && onChange(val)}
          className={`px-2.5 py-1 rounded font-medium ${
            direction === val ? "bg-cyan-500/20 text-cyan-300" : "text-slate-400 hover:text-slate-200"
          }`}
        >
          {label}
        </button>
      ))}
    </div>
  );
}

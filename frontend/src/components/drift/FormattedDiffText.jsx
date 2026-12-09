import React from "react";

export default function FormattedDiffText({ items = [], title = "", tone = "amber" }) {
  if (!items || items.length === 0) return null;
  const color =
    tone === "rose"
      ? "text-rose-300 border-rose-500/30 bg-rose-500/10"
      : tone === "purple"
      ? "text-purple-300 border-purple-500/30 bg-purple-500/10"
      : "text-amber-300 border-amber-500/30 bg-amber-500/10";
  return (
    <div className="space-y-1">
      {title && <div className="text-[10px] font-semibold uppercase tracking-wide text-slate-400">{title}</div>}
      <div className={`rounded border px-2.5 py-1.5 font-mono text-[11px] leading-relaxed break-words ${color}`}>
        {items.join(" · ")}
      </div>
    </div>
  );
}

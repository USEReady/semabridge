import React from "react";
import { ArrowRight } from "lucide-react";

export function WizardStep1Endpoints({
  name,
  onChangeName,
  direction,
  onChangeDirection,
  sourceId,
  onChangeSourceId,
  targetId,
  onChangeTargetId,
  sourceOptions = [],
  targetOptions = [],
  onNext,
}) {
  return (
    <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-5 space-y-5">
      <div className="space-y-2">
        <label htmlFor="wiz1-project-name" className="block text-xs font-medium text-slate-300">Project Name</label>
        <input id="wiz1-project-name"
          type="text"
          value={name}
          onChange={(e) => onChangeName(e.target.value)}
          placeholder="e.g. Executive Marketing -> Snowflake"
          className="w-full rounded-md bg-slate-900 border border-slate-700 px-3 py-2 text-xs text-slate-100 focus:border-cyan-400 focus:outline-none"
        />
      </div>

      <div className="flex gap-3">
        {[
          [
            "bi_to_data",
            "BI Layer → Data Semantic Layer",
            "Compile Power BI, Fabric, or Tableau into Snowflake or Databricks",
          ],
          [
            "data_to_bi",
            "Data Semantic Layer → BI Layer",
            "Publish Snowflake or Databricks Semantic Views into Power BI / Fabric / Tableau",
          ],
        ].map(([dirKey, title, desc]) => (
          <button
            key={dirKey}
            type="button"
            onClick={() => onChangeDirection(dirKey)}
            className={`flex-1 p-3 rounded-md border text-left text-xs ${
              direction === dirKey
                ? "border-cyan-500 bg-cyan-500/10 text-cyan-200"
                : "border-slate-800 bg-slate-900 text-slate-400"
            }`}
          >
            <div className="font-semibold">{title}</div>
            <div className="text-[11px] opacity-80 mt-0.5">{desc}</div>
          </button>
        ))}
      </div>

      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        <div className="space-y-1.5">
          <label htmlFor="wiz1-source-endpoint" className="text-xs font-medium text-slate-300">Source Endpoint</label>
          <select id="wiz1-source-endpoint"
            value={sourceId}
            onChange={(e) => onChangeSourceId(e.target.value)}
            className="w-full rounded-md bg-slate-900 border border-slate-700 px-3 py-2 text-xs text-slate-100"
          >
            {sourceOptions.map((ep) => (
              <option key={ep.plugin_id} value={ep.plugin_id}>
                {ep.display_name}
              </option>
            ))}
          </select>
        </div>
        <div className="space-y-1.5">
          <label htmlFor="wiz1-target-endpoint" className="text-xs font-medium text-slate-300">Target Endpoint</label>
          <select id="wiz1-target-endpoint"
            value={targetId}
            onChange={(e) => onChangeTargetId(e.target.value)}
            className="w-full rounded-md bg-slate-900 border border-slate-700 px-3 py-2 text-xs text-slate-100"
          >
            {targetOptions.map((ep) => (
              <option key={ep.plugin_id} value={ep.plugin_id}>
                {ep.display_name}
              </option>
            ))}
          </select>
        </div>
      </div>

      <div className="flex justify-end">
        <button
          type="button"
          onClick={onNext}
          className="inline-flex items-center gap-1.5 px-4 py-2 rounded-md bg-cyan-500 hover:bg-cyan-400 text-slate-950 text-xs font-semibold"
        >
          Continue to Configuration
          <ArrowRight className="w-3.5 h-3.5" />
        </button>
      </div>
    </div>
  );
}


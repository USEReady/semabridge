import React, { useMemo, useState } from "react";
import { ReactFlow, Background, Controls } from "@xyflow/react";
import dagre from "dagre";
import { Search, Focus, Download } from "lucide-react";
import { api } from "../lib/api";
import { unlessCancelled } from "../lib/requestOptions";
import { useAbortableLoad } from "../hooks/useAbortableLoad";

function layoutGraph(rawNodes, rawEdges) {
  const g = new dagre.graphlib.Graph();
  g.setDefaultEdgeLabel(() => ({}));
  g.setGraph({ rankdir: "LR", nodesep: 42, ranksep: 120 });

  rawNodes.forEach((n) => g.setNode(n.id, { width: 210, height: 64 }));
  rawEdges.forEach((e) => g.setEdge(e.source, e.target));
  dagre.layout(g);

  const palette = {
    fact_table: { border: "#0ea5e9", bg: "#082f49", badge: "FACT" },
    dim_table: { border: "#64748b", bg: "#0f172a", badge: "DIM" },
    metric: { border: "#10b981", bg: "#064e3b", badge: "METRIC" },
    excluded_metric: { border: "#f59e0b", bg: "#422006", badge: "UI HELPER" },
  };

  const nodes = rawNodes.map((n) => {
    const pos = g.node(n.id) || { x: 0, y: 0 };
    const styleSpec = palette[n.kind] || palette.dim_table;
    return {
      id: n.id,
      position: { x: pos.x - 105, y: pos.y - 32 },
      data: {
        label: (
          <div className="text-left">
            <div className="text-[9px] font-mono tracking-wider opacity-75">
              {styleSpec.badge}
            </div>
            <div className="text-xs font-semibold truncate">{n.label}</div>
          </div>
        ),
      },
      style: {
        background: styleSpec.bg,
        color: "#f8fafc",
        border: `1px solid ${styleSpec.border}`,
        borderRadius: "8px",
        padding: "8px 10px",
        width: 210,
      },
    };
  });

  const edges = rawEdges.map((e) => ({
    id: e.id,
    source: e.source,
    target: e.target,
    label: e.label,
    style: { stroke: "#475569" },
    labelStyle: { fill: "#94a3b8", fontSize: 10 },
  }));

  return { nodes, edges };
}

export function SemanticMapPage({ activeProjectId }) {
  const [graph, setGraph] = useState({ nodes: [], edges: [] });
  const [query, setQuery] = useState("");
  const [focusedNodeId, setFocusedNodeId] = useState("");

  useAbortableLoad(async (signal) => {
    if (!activeProjectId) return;
    await api
      .getProjectGraph(activeProjectId, { signal })
      .then(setGraph, unlessCancelled(() => setGraph({ nodes: [], edges: [] })));
  }, activeProjectId);

  const filtered = useMemo(() => {
    let nodes = graph.nodes;
    let edges = graph.edges;

    if (query.trim()) {
      const q = query.trim().toLowerCase();
      const matchedIds = new Set(
        nodes.filter((n) => n.label.toLowerCase().includes(q)).map((n) => n.id)
      );
      if (focusedNodeId) matchedIds.add(focusedNodeId);
      edges = edges.filter((e) => matchedIds.has(e.source) || matchedIds.has(e.target));
      const keep = new Set([...matchedIds, ...edges.flatMap((e) => [e.source, e.target])]);
      nodes = nodes.filter((n) => keep.has(n.id));
    } else if (focusedNodeId) {
      // 1-hop neighbour focus isolation
      const keep = new Set([focusedNodeId]);
      edges.forEach((e) => {
        if (e.source === focusedNodeId) keep.add(e.target);
        if (e.target === focusedNodeId) keep.add(e.source);
      });
      nodes = nodes.filter((n) => keep.has(n.id));
      edges = edges.filter((e) => keep.has(e.source) && keep.has(e.target));
    }

    return layoutGraph(nodes, edges);
  }, [graph, query, focusedNodeId]);

  const handleExportSvg = () => {
    const lines = [
      '<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="700" style="background:#090d16;font-family:sans-serif">',
      ...filtered.nodes.map(
        (n, i) =>
          `<g transform="translate(${Math.max(20, n.position.x + 200)},${Math.max(20, n.position.y + 150)})"><rect width="190" height="44" rx="6" fill="#0f172a" stroke="#38bdf8"/><text x="10" y="26" fill="#f8fafc" font-size="12">${graph.nodes[i]?.label || n.id}</text></g>`
      ),
      "</svg>",
    ];
    const blob = new Blob([lines.join("\n")], { type: "image/svg+xml" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `semabridge-map-${activeProjectId || "model"}.svg`;
    a.click();
  };

  return (
    <div className="space-y-4 h-[calc(100vh-8.5rem)] flex flex-col">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-semibold text-slate-100">
            Semantic Connection &amp; Lineage Map
          </h1>
          <p className="text-xs text-slate-400">
            Click any node to isolate its 1-hop neighbours, search measures/tables, or export SVG.
          </p>
        </div>

        <div className="flex items-center gap-2">
          <div className="relative">
            <Search className="w-3.5 h-3.5 text-slate-400 absolute left-2.5 top-2.5" />
            <input aria-label="Search table or metric"
              type="text"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Search table or metric..."
              className="pl-8 pr-3 py-1.5 rounded-md bg-slate-900 border border-slate-700 text-xs text-slate-100 focus:border-cyan-400 focus:outline-none"
            />
          </div>
          {focusedNodeId && (
            <button
              type="button"
              onClick={() => setFocusedNodeId("")}
              className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-md bg-amber-500/15 border border-amber-500/40 text-amber-300 text-xs"
            >
              <Focus className="w-3.5 h-3.5" />
              Clear Focus
            </button>
          )}
          <button
            type="button"
            onClick={handleExportSvg}
            className="inline-flex items-center gap-1 px-3 py-1.5 rounded-md bg-slate-800 hover:bg-slate-700 border border-slate-700 text-xs text-slate-200"
          >
            <Download className="w-3.5 h-3.5 text-cyan-400" />
            Export SVG
          </button>
        </div>
      </div>

      <div className="flex-1 rounded-lg border border-slate-800 bg-slate-950 overflow-hidden">
        {filtered.nodes.length === 0 ? (
          <div className="h-full flex items-center justify-center text-xs text-slate-500">
            Sync the selected project once to visualize its SIR table, join, and metric lineage graph.
          </div>
        ) : (
          <ReactFlow
            nodes={filtered.nodes}
            edges={filtered.edges}
            onNodeClick={(_, node) =>
              setFocusedNodeId((prev) => (prev === node.id ? "" : node.id))
            }
            fitView
          >
            <Background color="#1e293b" gap={20} />
            <Controls />
          </ReactFlow>
        )}
      </div>
    </div>
  );
}


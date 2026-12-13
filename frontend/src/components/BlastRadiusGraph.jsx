import React, { useMemo } from "react";
import { ReactFlow, Background, Controls } from "@xyflow/react";
import dagre from "dagre";

export function BlastRadiusGraph({ targetObject, edges = [] }) {
  const { nodes, flowEdges } = useMemo(() => {
    const g = new dagre.graphlib.Graph();
    g.setDefaultEdgeLabel(() => ({}));
    g.setGraph({ rankdir: "LR", ranksep: 140, nodesep: 36 });

    const seen = new Set();
    const rawNodes = [];
    const addNode = (id, isRoot = false) => {
      if (!id || seen.has(id)) return;
      seen.add(id);
      g.setNode(id, { width: 180, height: 40 });
      rawNodes.push({ id, isRoot });
    };

    if (targetObject) addNode(targetObject, true);
    const flowEdgesList = (edges || []).map((e, idx) => {
      addNode(e.from, e.from === targetObject);
      addNode(e.to, false);
      g.setEdge(e.from, e.to);
      return {
        id: `e-${idx}`,
        source: e.from,
        target: e.to,
        label: (e.kind || "").replace(/_/g, " "),
        animated: true,
        style: { stroke: "#22d3ee" },
        labelStyle: { fill: "#cbd5e1", fontSize: 10 },
        labelBgStyle: { fill: "#0f172a", fillOpacity: 0.92 },
        labelBgPadding: [6, 3],
        labelBgBorderRadius: 4,
      };
    });

    dagre.layout(g);
    const laidOut = rawNodes.map((n) => {
      const pos = g.node(n.id) || { x: 0, y: 0 };
      return {
        id: n.id,
        position: { x: pos.x - 90, y: pos.y - 20 },
        data: { label: n.id },
        style: {
          background: n.isRoot ? "#78350f" : "#0f172a",
          color: "#f8fafc",
          border: n.isRoot ? "1px solid #f59e0b" : "1px solid #334155",
          borderRadius: 6,
          fontSize: 11,
          padding: "6px 10px",
          width: 180,
        },
      };
    });
    return { nodes: laidOut, flowEdges: flowEdgesList };
  }, [targetObject, edges]);

  if (!nodes.length) return null;

  return (
    <div className="h-64 w-full rounded border border-slate-800 bg-slate-950/70">
      <ReactFlow nodes={nodes} edges={flowEdges} fitView nodesDraggable={false}>
        <Background color="#1e293b" gap={16} />
        <Controls
          showInteractive={false}
          className="!bg-slate-900 !border-slate-700 !shadow-none [&>button]:!bg-slate-900 [&>button]:!border-slate-700 [&>button]:!fill-slate-200 [&>button]:!text-slate-200 hover:[&>button]:!bg-slate-800"
        />
      </ReactFlow>
    </div>
  );
}

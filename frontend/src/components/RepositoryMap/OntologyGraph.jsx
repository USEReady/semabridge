import React from "react";
import { ReactFlow, Background, Controls } from "@xyflow/react";

export default function OntologyGraph({ nodes = [], edges = [], onNodeClick }) {
  if (nodes.length === 0) {
    return (
      <div className="h-full flex items-center justify-center text-xs text-slate-500">
        Sync the selected project once to visualize its SIR table, join, and metric lineage graph.
      </div>
    );
  }
  return (
    <ReactFlow nodes={nodes} edges={edges} onNodeClick={onNodeClick} fitView>
      <Background color="#1e293b" gap={20} />
      <Controls />
    </ReactFlow>
  );
}

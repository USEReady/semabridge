import React, { useEffect, useState } from 'react';
import { ChevronDown, ChevronRight, Code2, FileCode, Terminal } from 'lucide-react';
import { api } from '../api';
import type { CodeGroup, CodeNode, MigrationRun } from '../types';
import { StatusBadge } from '../components/StatusBadge';

interface CodeExplorerPageProps {
  selectedRun: MigrationRun | null;
}

export function CodeExplorerPage({ selectedRun }: CodeExplorerPageProps) {
  const [tree, setTree] = useState<CodeGroup[]>([]);
  const [expanded, setExpanded] = useState<Record<string, boolean>>({
    data_extraction: true,
    data_migration: true,
    dashboard_migration: true,
  });
  const [activeNode, setActiveNode] = useState<CodeNode | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api
      .getCodeExplorer()
      .then((res) => {
        setTree(res.tree);
        if (res.tree[0]?.children[0]) {
          setActiveNode(res.tree[0].children[0]);
        }
      })
      .catch((e: unknown) => setError(e instanceof Error ? e.message : 'Failed to load code tree'));
  }, []);

  const matchedRunNode = selectedRun?.nodes.find(
    (n) => activeNode && n.id === activeNode.pipeline_node_id
  );

  if (error) {
    return (
      <div className="rounded-lg border border-rose-500/30 bg-rose-500/10 p-4 text-sm text-rose-300">
        {error}
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <div>
        <h2 className="text-lg font-semibold text-zinc-100">Code Flow Explorer</h2>
        <p className="text-xs text-zinc-400 mt-0.5">
          Live AST &amp; inspect introspection of actual repository Python modules, call graphs, and execution logs.
        </p>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        {/* Tree */}
        <div className="lg:col-span-4 rounded-lg border border-[#272d3a] bg-[#11141a] p-3 h-fit">
          <div className="text-xs font-semibold text-zinc-300 px-2 pb-2 border-b border-[#272d3a]">
            Migration
          </div>
          <div className="mt-2 space-y-2">
            {tree.map((grp) => {
              const isOpen = !!expanded[grp.id];
              return (
                <div key={grp.id}>
                  <button
                    onClick={() => setExpanded((p) => ({ ...p, [grp.id]: !p[grp.id] }))}
                    className="w-full flex items-center gap-1.5 px-2 py-1.5 rounded text-xs font-semibold text-zinc-200 hover:bg-[#161a22]"
                  >
                    {isOpen ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}
                    <span>{grp.label}</span>
                  </button>
                  {isOpen && (
                    <div className="ml-4 mt-1 space-y-0.5 border-l border-[#272d3a] pl-2">
                      {grp.children.map((child) => {
                        const isSel = activeNode?.id === child.id && activeNode?.label === child.label;
                        const runNode = selectedRun?.nodes.find((n) => n.id === child.pipeline_node_id);
                        return (
                          <button
                            key={`${grp.id}-${child.label}`}
                            onClick={() => setActiveNode(child)}
                            className={`w-full flex items-center justify-between gap-2 px-2.5 py-1.5 rounded text-xs transition-colors ${
                              isSel
                                ? 'bg-[#1c212b] text-orange-300 border border-[#353d4d]'
                                : 'text-zinc-400 hover:text-zinc-200 hover:bg-[#161a22] border border-transparent'
                            }`}
                          >
                            <span className="truncate">{child.label}</span>
                            {runNode && (
                              <span
                                className={`h-2 w-2 rounded-full shrink-0 ${
                                  runNode.status === 'Completed'
                                    ? 'bg-emerald-400'
                                    : runNode.status === 'Running'
                                    ? 'bg-sky-400 animate-pulse'
                                    : runNode.status === 'Failed'
                                    ? 'bg-rose-400'
                                    : 'bg-zinc-600'
                                }`}
                                title={runNode.status}
                              />
                            )}
                          </button>
                        );
                      })}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </div>

        {/* Source & Call Graph Inspector */}
        <div className="lg:col-span-8 space-y-4">
          {activeNode ? (
            <>
              <div className="rounded-lg border border-[#272d3a] bg-[#11141a] p-4 space-y-3">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div>
                    <div className="flex items-center gap-2">
                      <Code2 className="h-4 w-4 text-orange-400" />
                      <h3 className="text-sm font-semibold text-zinc-100">{activeNode.label}</h3>
                    </div>
                    <p className="text-xs text-zinc-400 mt-1">{activeNode.description}</p>
                  </div>
                  {matchedRunNode && <StatusBadge status={matchedRunNode.status} />}
                </div>

                <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-xs pt-2 border-t border-[#272d3a]">
                  <div>
                    <span className="text-zinc-500">Source File:</span>{' '}
                    <span className="font-mono text-zinc-200">
                      {activeNode.file_path}
                      {activeNode.line_start ? `:${activeNode.line_start}` : ''}
                    </span>
                  </div>
                  <div>
                    <span className="text-zinc-500">Function:</span>{' '}
                    <span className="font-mono text-orange-300">{activeNode.function_name}()</span>
                  </div>
                  <div className="md:col-span-2">
                    <span className="text-zinc-500">Signature:</span>{' '}
                    <span className="font-mono text-zinc-200">{activeNode.signature}</span>
                  </div>
                </div>

                <div className="grid grid-cols-1 md:grid-cols-2 gap-3 pt-2 border-t border-[#272d3a] text-xs">
                  <div>
                    <div className="text-zinc-500 mb-1">Called By</div>
                    <div className="flex flex-wrap gap-1.5">
                      {activeNode.called_by.length > 0 ? (
                        activeNode.called_by.map((c) => (
                          <span key={c} className="px-2 py-0.5 rounded bg-[#161a22] border border-[#272d3a] font-mono text-[11px] text-zinc-300">
                            {c}
                          </span>
                        ))
                      ) : (
                        <span className="text-zinc-500">Entry point</span>
                      )}
                    </div>
                  </div>
                  <div>
                    <div className="text-zinc-500 mb-1">Calls (AST)</div>
                    <div className="flex flex-wrap gap-1.5 max-h-20 overflow-y-auto">
                      {activeNode.calls.slice(0, 18).map((c) => (
                        <span key={c} className="px-2 py-0.5 rounded bg-[#161a22] border border-[#272d3a] font-mono text-[11px] text-sky-300">
                          {c}
                        </span>
                      ))}
                    </div>
                  </div>
                </div>
              </div>

              {/* Source Code */}
              <div className="rounded-lg border border-[#272d3a] bg-[#11141a] overflow-hidden">
                <div className="px-4 py-2.5 border-b border-[#272d3a] bg-[#161a22] flex items-center gap-2 text-xs font-medium text-zinc-300">
                  <FileCode className="h-3.5 w-3.5 text-zinc-400" />
                  Actual Repository Source Code
                </div>
                <pre className="p-4 text-[11px] leading-relaxed font-mono text-zinc-200 overflow-x-auto max-h-[420px] bg-[#0b0d10]">
                  {activeNode.source_code}
                </pre>
              </div>

              {/* Execution Logs & I/O for selected run */}
              {matchedRunNode && (
                <div className="rounded-lg border border-[#272d3a] bg-[#11141a] overflow-hidden">
                  <div className="px-4 py-2.5 border-b border-[#272d3a] bg-[#161a22] flex items-center justify-between text-xs font-medium text-zinc-300">
                    <span className="flex items-center gap-2">
                      <Terminal className="h-3.5 w-3.5 text-zinc-400" />
                      Run Execution Trace ({selectedRun?.run_id})
                    </span>
                    <StatusBadge status={matchedRunNode.status} />
                  </div>
                  <div className="p-4 space-y-3 text-xs">
                    {matchedRunNode.error && (
                      <div className="p-2.5 rounded border border-rose-500/30 bg-rose-500/10 text-rose-300 font-mono">
                        {matchedRunNode.error}
                      </div>
                    )}
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                      <div>
                        <div className="text-zinc-500 mb-1">Input</div>
                        <pre className="p-2.5 rounded bg-[#0b0d10] border border-[#272d3a] font-mono text-[11px] text-zinc-300 overflow-auto max-h-56">
                          {JSON.stringify(matchedRunNode.input, null, 2)}
                        </pre>
                      </div>
                      <div>
                        <div className="text-zinc-500 mb-1">Output</div>
                        <pre className="p-2.5 rounded bg-[#0b0d10] border border-[#272d3a] font-mono text-[11px] text-zinc-300 overflow-auto max-h-56">
                          {JSON.stringify(matchedRunNode.output, null, 2)}
                        </pre>
                      </div>
                    </div>
                    <div>
                      <div className="text-zinc-500 mb-1">Logs</div>
                      <pre className="p-2.5 rounded bg-[#0b0d10] border border-[#272d3a] font-mono text-[11px] text-zinc-300 overflow-auto max-h-56">
                        {matchedRunNode.logs.length > 0 ? matchedRunNode.logs.join('\n') : 'No logs recorded for this stage.'}
                      </pre>
                    </div>
                  </div>
                </div>
              )}
            </>
          ) : (
            <div className="text-sm text-zinc-400">Select a module from the tree to inspect its source code.</div>
          )}
        </div>
      </div>
    </div>
  );
}

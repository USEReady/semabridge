import React from 'react';
import {
  CheckCircle2,
  Circle,
  Loader2,
  SkipForward,
  XCircle,
  AlertTriangle,
} from 'lucide-react';

export function StatusBadge({ status }: { status: string }) {
  const s = (status || '').toLowerCase();
  if (s === 'completed' || s === 'verified' || s === 'published' || s === 'loaded' || s === 'created') {
    return (
      <span className="inline-flex items-center gap-1.5 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-0.5 text-xs font-medium text-emerald-300">
        <CheckCircle2 className="h-3.5 w-3.5" />
        {status}
      </span>
    );
  }
  if (s === 'running') {
    return (
      <span className="inline-flex items-center gap-1.5 rounded-full border border-sky-500/30 bg-sky-500/10 px-2.5 py-0.5 text-xs font-medium text-sky-300">
        <Loader2 className="h-3.5 w-3.5 animate-spin" />
        {status}
      </span>
    );
  }
  if (s === 'failed' || s === 'error') {
    return (
      <span className="inline-flex items-center gap-1.5 rounded-full border border-rose-500/30 bg-rose-500/10 px-2.5 py-0.5 text-xs font-medium text-rose-300">
        <XCircle className="h-3.5 w-3.5" />
        {status}
      </span>
    );
  }
  if (s === 'skipped' || s === 'not run' || s === 'not applicable' || s === 'cancelled') {
    return (
      <span className="inline-flex items-center gap-1.5 rounded-full border border-zinc-600/50 bg-zinc-800/70 px-2.5 py-0.5 text-xs font-medium text-zinc-400">
        <SkipForward className="h-3.5 w-3.5" />
        {status}
      </span>
    );
  }
  if (s.includes('partial') || s === 'draft' || s === 'warning') {
    return (
      <span className="inline-flex items-center gap-1.5 rounded-full border border-amber-500/30 bg-amber-500/10 px-2.5 py-0.5 text-xs font-medium text-amber-300">
        <AlertTriangle className="h-3.5 w-3.5" />
        {status}
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1.5 rounded-full border border-zinc-700 bg-zinc-800/50 px-2.5 py-0.5 text-xs font-medium text-zinc-400">
      <Circle className="h-3 w-3" />
      {status}
    </span>
  );
}

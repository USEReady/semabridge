import React, { useEffect, useState } from "react";
import { LogIn, ExternalLink, Copy, Check, Loader2, X } from "lucide-react";
import { api } from "../lib/api";

export function FabricDeviceLoginButton({ onAuthenticated }) {
  const [flow, setFlow] = useState(null);
  const [starting, setStarting] = useState(false);
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState("");

  const handleStart = async () => {
    setStarting(true);
    setError("");
    try {
      const res = await api.startDeviceOAuth("fabric", {});
      setFlow(res);
    } catch (err) {
      setError(err.message);
    } finally {
      setStarting(false);
    }
  };

  useEffect(() => {
    if (!flow?.flow_id) return;
    const controller = new AbortController();
    const timer = setInterval(async () => {
      try {
        const res = await api.pollDeviceOAuth("fabric", flow.flow_id, { signal: controller.signal });
        if (res.status === "succeeded" && res.account) {
          clearInterval(timer);
          setFlow(null);
          if (onAuthenticated) {
            await onAuthenticated(res.account);
          }
        } else if (res.status === "failed") {
          clearInterval(timer);
          setError(res.error || "Microsoft sign-in failed.");
          setFlow(null);
        }
      } catch {
        // Transient failure (or aborted on cleanup): keep polling until the flow ends.
      }
    }, 2500);
    return () => {
      clearInterval(timer);
      controller.abort();
    };
  }, [flow, onAuthenticated]);

  const handleCopyAndOpen = () => {
    if (!flow) return;
    navigator.clipboard?.writeText(flow.user_code);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
    window.open(flow.verification_uri, "_blank", "noopener,noreferrer");
  };

  return (
    <div className="inline-flex flex-col items-end gap-1.5">
      <button
        type="button"
        disabled={starting}
        onClick={handleStart}
        className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded bg-sky-500/20 hover:bg-sky-500/30 border border-sky-400/40 text-sky-200 text-xs font-medium shrink-0"
      >
        {starting ? (
          <Loader2 className="w-3.5 h-3.5 animate-spin" />
        ) : (
          <LogIn className="w-3.5 h-3.5 text-sky-300" />
        )}
        Sign in with Microsoft
      </button>

      {error && <div className="text-[11px] text-rose-300">{error}</div>}

      {flow && (
        <div className="w-full max-w-md p-3 rounded-lg bg-slate-950 border border-sky-500/50 text-xs space-y-2 shadow-lg">
          <div className="flex items-center justify-between gap-2">
            <span className="font-semibold text-sky-300 flex items-center gap-1.5">
              <Loader2 className="w-3.5 h-3.5 animate-spin" />
              Complete Microsoft Fabric Sign-In
            </span>
            <button
              type="button"
              onClick={() => setFlow(null)}
              className="text-slate-400 hover:text-slate-200"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          </div>
          <p className="text-[11px] text-slate-300">
            1. Copy your one-time code:{" "}
            <span className="px-2 py-0.5 rounded bg-slate-800 font-mono font-bold text-cyan-300">
              {flow.user_code}
            </span>
          </p>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={handleCopyAndOpen}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded bg-sky-500 hover:bg-sky-400 text-slate-950 font-semibold text-[11px]"
            >
              {copied ? <Check className="w-3.5 h-3.5" /> : <Copy className="w-3.5 h-3.5" />}
              {copied ? "Copied! Opening Microsoft..." : "Copy Code & Open Microsoft Login"}
              <ExternalLink className="w-3 h-3" />
            </button>
          </div>
        </div>
      )}
    </div>
  );
}


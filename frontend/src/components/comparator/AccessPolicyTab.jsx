import React, { useEffect, useState } from "react";
import { api } from "../../lib/api";

export default function AccessPolicyTab({ activeProjectId }) {
  const [securityReport, setSecurityReport] = useState(null);
  const [loading, setLoading] = useState(false);

  const loadSecurity = async () => {
    if (!activeProjectId) return;
    setLoading(true);
    try {
      setSecurityReport(await api.getSecurityPolicies(activeProjectId));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (!activeProjectId) return;
    let cancelled = false;
    api.getSecurityPolicies(activeProjectId).then(
      (res) => {
        if (!cancelled) setSecurityReport(res);
      },
      () => {
        if (!cancelled) setSecurityReport(null);
      }
    );
    return () => {
      cancelled = true;
    };
  }, [activeProjectId]);

  if (loading && !securityReport) {
    return <div className="text-xs text-slate-400">Loading SIR RLS policies...</div>;
  }

  return (
    <div className="space-y-1 text-xs">
      {!securityReport ? (
        <button type="button" onClick={loadSecurity} className="px-3 py-1.5 rounded bg-slate-800 text-slate-200">
          Load SIR RLS Policies
        </button>
      ) : securityReport.policies.length === 0 ? (
        <div className="text-slate-400">No RLS security policies defined in this model&apos;s SIR snapshot.</div>
      ) : (
        securityReport.policies.map((p, idx) => (
          <div key={idx} className="text-slate-300 font-mono">
            {p.role_name} on {p.table_id}
          </div>
        ))
      )}
    </div>
  );
}

/**
 * Check & plan tab data: the per-model check status, the selected model's active plan
 * and the check result behind it, and running a check (one model or all) through the
 * existing dry-run job API under the real project id. A running check survives a
 * page reload (its job id is kept per project) and its progress is polled.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '../../utils/api';
import { jobProgress } from '../../utils/projectCheck';
import { newerPlan } from '../../utils/databricksPlan';

const POLL_MS = 3000;
const EMPTY = { plan: null, result: null, cacheProjectId: null, columnReasons: [], renames: [] };
const jobKey = (projectId) => `sb_project_check_job:${projectId}`;

export function useProjectCheck(projectId, initialKey = null) {
  const [status, setStatus] = useState(null);
  const [statusError, setStatusError] = useState('');
  const [selectedKey, setSelectedKey] = useState(initialKey);
  const [detail, setDetail] = useState({ key: null, ...EMPTY, loading: false, error: '' });
  const [job, setJob] = useState(null);
  const [jobError, setJobError] = useState('');
  const [starting, setStarting] = useState(false);
  const alive = useRef(true);
  const detailSeq = useRef(0);

  useEffect(() => () => { alive.current = false; }, []);

  const loadStatus = useCallback(async () => {
    try {
      const s = await api.getProjectCheck(projectId);
      if (!alive.current) return null;
      setStatus(s);
      setStatusError('');
      setSelectedKey((k) => (k !== null && s.models.some((m) => m.model_key === k) ? k : (s.models[0]?.model_key ?? null)));
      return s;
    } catch (err) {
      if (alive.current) setStatusError(err?.message || 'The check status could not be read.');
      return null;
    }
  }, [projectId]);

  const loadDetail = useCallback(async (key) => {
    if (key === null || key === undefined) return;
    const seq = ++detailSeq.current;                       // an older answer never replaces a newer one
    setDetail((d) => ({ ...d, key, loading: true, error: '' }));
    try {
      const m = await api.getProjectCheckModel(projectId, key);
      let result = null;
      if (m?.job_file) {
        try {
          // The endpoint wraps the check's payload ({file_id, status, ..., result}); the page
          // needs the payload itself (mappings with DAX, table matches). An already
          // unwrapped answer is used as is.
          const file = await api.getDryRunJobFile(projectId, m.job_file.job_id, m.job_file.file_id);
          result = file && typeof file === 'object' && 'result' in file ? (file.result || null) : (file || null);
        } catch {
          result = null;                                   // the plan still shows; rows need a new check
        }
      }
      if (!alive.current || seq !== detailSeq.current) return;
      setDetail({
        key, plan: m?.plan || null, result, cacheProjectId: m?.cache_project_id || null,
        columnReasons: m?.column_reasons || [], renames: m?.renames || [], loading: false, error: '',
      });
    } catch (err) {
      if (!alive.current || seq !== detailSeq.current) return;
      setDetail({ key, ...EMPTY, loading: false, error: err?.message || 'The plan could not be read.' });
    }
  }, [projectId]);

  // Load on open and on model change (the loaders guard against late answers).
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { loadStatus(); }, [loadStatus]);
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { if (selectedKey !== null) loadDetail(selectedKey); }, [selectedKey, loadDetail]);

  // Poll a running check; resume one started before a reload.
  useEffect(() => {
    let stopped = false;
    let timer = null;
    const stored = (() => { try { return localStorage.getItem(jobKey(projectId)); } catch { return null; } })();
    const jobId = job?.job_id || stored;
    if (!jobId) return undefined;
    const tick = async () => {
      try {
        const j = await api.getDryRunJobStatus(projectId, jobId);
        if (stopped || !alive.current) return;
        setJob(j);
        setJobError('');
        if (jobProgress(j).running) {
          timer = setTimeout(tick, POLL_MS);
        } else {
          try { localStorage.removeItem(jobKey(projectId)); } catch { /* storage unavailable */ }
          await loadStatus();
          setSelectedKey((k) => { loadDetail(k); return k; });
        }
      } catch (err) {
        if (stopped || !alive.current) return;
        if (err?.status === 404) {
          try { localStorage.removeItem(jobKey(projectId)); } catch { /* storage unavailable */ }
          setJob(null);
          return;
        }
        setJobError(err?.message || 'The check progress could not be read.');
        timer = setTimeout(tick, POLL_MS * 2);
      }
    };
    tick();
    return () => { stopped = true; if (timer) clearTimeout(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, job?.job_id]);

  const start = useCallback(async (modelKeys = null) => {
    setStarting(true);
    setJobError('');
    try {
      const j = await api.startProjectCheck(projectId, modelKeys);
      try { localStorage.setItem(jobKey(projectId), j.job_id); } catch { /* storage unavailable */ }
      setJob(j);
    } catch (err) {
      setJobError(err?.message || 'The check could not be started.');
    } finally {
      setStarting(false);
    }
  }, [projectId]);

  const onPlanChange = useCallback((plan) => {
    setDetail((d) => ({ ...d, plan: newerPlan(d.plan, plan) }));
    loadStatus();
  }, [loadStatus]);

  return {
    status, statusError, reload: loadStatus, selectedKey, setSelectedKey, detail, reloadDetail: () => loadDetail(selectedKey),
    job, jobError, starting, start, onPlanChange, progress: job ? jobProgress(job) : null,
  };
}

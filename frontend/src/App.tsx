import React, { useCallback, useEffect, useState } from 'react';
import { api } from './api';
import { Layout } from './components/Layout';
import type { MigrationRun, NavPage } from './types';
import { OverviewPage } from './pages/OverviewPage';
import { NewMigrationPage } from './pages/NewMigrationPage';
import { BulkMigrationPage } from './pages/BulkMigrationPage';
import { PipelinePage } from './pages/PipelinePage';
import { CodeExplorerPage } from './pages/CodeExplorerPage';
import { DataExtractionPage } from './pages/DataExtractionPage';
import { DataTransferPage } from './pages/DataTransferPage';
import { DashboardConversionPage } from './pages/DashboardConversionPage';
import { DeploymentPage } from './pages/DeploymentPage';
import { ValidationReportPage } from './pages/ValidationReportPage';
import { HistoryPage } from './pages/HistoryPage';
import { SettingsPage } from './pages/SettingsPage';

export function App() {
  const [activePage, setActivePage] = useState<NavPage>('overview');
  const [runs, setRuns] = useState<MigrationRun[]>([]);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);

  const loadRuns = useCallback(async () => {
    try {
      const res = await api.listMigrations();
      setRuns(res.runs);
      setSelectedRunId((prev) => prev || res.runs[0]?.run_id || null);
    } catch {
      // ignore initial load error if backend starting
    }
  }, []);

  useEffect(() => {
    loadRuns();
  }, [loadRuns]);

  const selectedRun = runs.find((r) => r.run_id === selectedRunId) || runs[0] || null;

  // Real-time SSE subscription for running migration
  useEffect(() => {
    if (!selectedRun || selectedRun.status !== 'Running') return;
    const es = new EventSource(`/api/migrations/${selectedRun.run_id}/events`);
    es.onmessage = (ev) => {
      try {
        const snap = JSON.parse(ev.data) as MigrationRun;
        setRuns((prev) => {
          const exists = prev.some((r) => r.run_id === snap.run_id);
          return exists
            ? prev.map((r) => (r.run_id === snap.run_id ? snap : r))
            : [snap, ...prev];
        });
        if (snap.status !== 'Running') {
          es.close();
        }
      } catch {
        // ignore parse error
      }
    };
    es.onerror = () => {
      es.close();
    };
    return () => es.close();
  }, [selectedRun?.run_id, selectedRun?.status]);

  const handleRunCreatedOrUpdated = (run: MigrationRun) => {
    setRuns((prev) => [run, ...prev.filter((r) => r.run_id !== run.run_id)]);
    setSelectedRunId(run.run_id);
  };

  return (
    <Layout
      activePage={activePage}
      onNavigate={setActivePage}
      runs={runs}
      selectedRun={selectedRun}
      onSelectRun={(id) => setSelectedRunId(id)}
    >
      {activePage === 'overview' && (
        <OverviewPage
          onNavigate={setActivePage}
          onSelectRun={(id) => setSelectedRunId(id)}
        />
      )}
      {activePage === 'new-migration' && (
        <NewMigrationPage
          onRunCreated={handleRunCreatedOrUpdated}
          onNavigate={setActivePage}
        />
      )}
      {activePage === 'bulk-migration' && (
        <BulkMigrationPage
          onSelectRun={(id) => setSelectedRunId(id)}
          onNavigate={setActivePage}
          onRefreshRuns={loadRuns}
        />
      )}
      {activePage === 'pipeline' && (
        <PipelinePage
          run={selectedRun}
          onRunUpdated={handleRunCreatedOrUpdated}
          onNavigate={setActivePage}
        />
      )}
      {activePage === 'code-explorer' && <CodeExplorerPage selectedRun={selectedRun} />}
      {activePage === 'extraction' && <DataExtractionPage run={selectedRun} />}
      {activePage === 'transfer' && <DataTransferPage run={selectedRun} />}
      {activePage === 'dashboard' && <DashboardConversionPage run={selectedRun} />}
      {activePage === 'deployment' && <DeploymentPage run={selectedRun} />}
      {activePage === 'validation' && <ValidationReportPage run={selectedRun} />}
      {activePage === 'history' && (
        <HistoryPage
          runs={runs}
          onSelectRun={(id) => setSelectedRunId(id)}
          onNavigate={setActivePage}
          onRefresh={loadRuns}
        />
      )}
      {activePage === 'settings' && <SettingsPage />}
    </Layout>
  );
}

export default App;

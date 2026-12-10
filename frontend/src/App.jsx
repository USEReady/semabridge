import React, { useCallback, useState } from "react";
import { BrowserRouter, Routes, Route, Navigate } from "react-router-dom";
import { api } from "./lib/api";
import { isCancelled, unlessCancelled } from "./lib/requestOptions";
import { useAbortableLoad } from "./hooks/useAbortableLoad";
import { AppShell } from "./components/AppShell";
import { ProjectsOverviewPage } from "./pages/ProjectsOverviewPage";
import { CreateProjectWizardPage } from "./pages/CreateProjectWizardPage";
import { ProjectDetailPage } from "./pages/ProjectDetailPage";
import { RunsPage } from "./pages/RunsPage";
import { DriftMonitoringPage } from "./pages/DriftMonitoringPage";
import { OntologyExplorerPage } from "./pages/OntologyExplorerPage";
import { SemanticMapPage } from "./pages/SemanticMapPage";
import { GovernancePage } from "./pages/GovernancePage";
import { HistoryAndComparePage } from "./pages/HistoryAndComparePage";
import { AiAndAuditPage } from "./pages/AiAndAuditPage";
import { SettingsPage } from "./pages/SettingsPage";
import { MigrationAdvisorPage } from "./pages/MigrationAdvisorPage";
import { PowerQueryStudioPage } from "./pages/PowerQueryStudioPage";

export default function App() {
  const [runtime, setRuntime] = useState(null);
  const [projects, setProjects] = useState([]);
  const [activeProjectId, setActiveProjectId] = useState("");
  const [loadError, setLoadError] = useState("");

  const refreshProjects = useCallback(async (preferredId = "", signal) => {
    try {
      const list = await api.listProjects({ signal });
      setProjects(list);
      setLoadError("");
      if (preferredId) {
        setActiveProjectId(preferredId);
      } else if (list.length > 0) {
        setActiveProjectId((prev) =>
          prev && list.some((p) => p.project_id === prev) ? prev : list[0].project_id
        );
      } else {
        setActiveProjectId("");
      }
    } catch (err) {
      if (!isCancelled(err)) setLoadError(`Could not load projects: ${err?.message || err}`);
    }
  }, []);

  useAbortableLoad(async (signal) => {
    await Promise.all([
      api.getRuntime({ signal }).then(
        setRuntime,
        unlessCancelled((err) => setLoadError(`Runtime info unavailable: ${err?.message || err}`))
      ),
      refreshProjects("", signal),
    ]);
  }, "app");

  return (
    <BrowserRouter>
      <AppShell
        runtime={runtime}
        projects={projects}
        activeProjectId={activeProjectId}
        onSelectProject={setActiveProjectId}
        notice={loadError}
        onDismissNotice={() => setLoadError("")}
      >
        <Routes>
          <Route path="/" element={<Navigate to="/projects" replace />} />
          <Route
            path="/projects"
            element={
              <ProjectsOverviewPage
                projects={projects}
                onRefresh={refreshProjects}
                onSelectProject={setActiveProjectId}
              />
            }
          />
          <Route
            path="/projects/new"
            element={
              <CreateProjectWizardPage runtime={runtime} onCreated={refreshProjects} />
            }
          />
          <Route
            path="/projects/:projectId/wizard"
            element={
              <CreateProjectWizardPage runtime={runtime} onCreated={refreshProjects} />
            }
          />
          <Route path="/new" element={<Navigate to="/projects/new" replace />} />
          <Route
            path="/projects/:projectId"
            element={
              <ProjectDetailPage
                onRefresh={refreshProjects}
                onSelectProject={setActiveProjectId}
              />
            }
          />

          <Route
            path="/runs"
            element={<RunsPage activeProjectId={activeProjectId} projects={projects} />}
          />
          <Route
            path="/drift"
            element={
              <DriftMonitoringPage
                activeProjectId={activeProjectId}
                projects={projects}
              />
            }
          />
          <Route path="/drift-monitoring" element={<Navigate to="/drift" replace />} />
          <Route path="/advisor" element={<MigrationAdvisorPage />} />

          <Route
            path="/ask"
            element={<AiAndAuditPage activeProjectId={activeProjectId} />}
          />
          <Route path="/ai-audit" element={<Navigate to="/ask" replace />} />

          <Route
            path="/ontology"
            element={<OntologyExplorerPage activeProjectId={activeProjectId} />}
          />
          <Route
            path="/power-query"
            element={<PowerQueryStudioPage activeProjectId={activeProjectId} projects={projects} />}
          />
          <Route
            path="/metric-comparator"
            element={
              <GovernancePage
                activeProjectId={activeProjectId}
                projects={projects}
                initialTab="parity"
              />
            }
          />
          <Route
            path="/bi-truth"
            element={
              <GovernancePage
                activeProjectId={activeProjectId}
                projects={projects}
                initialTab="truth"
              />
            }
          />
          <Route
            path="/blast-radius"
            element={
              <GovernancePage
                activeProjectId={activeProjectId}
                projects={projects}
                initialTab="blast"
              />
            }
          />
          <Route
            path="/cross-platform"
            element={
              <GovernancePage
                activeProjectId={activeProjectId}
                projects={projects}
                initialTab="enterprise"
              />
            }
          />
          <Route
            path="/governance"
            element={
              <GovernancePage
                activeProjectId={activeProjectId}
                projects={projects}
                initialTab="parity"
              />
            }
          />

          <Route
            path="/map"
            element={<SemanticMapPage activeProjectId={activeProjectId} />}
          />
          <Route path="/explore" element={<Navigate to="/map" replace />} />

          <Route
            path="/history"
            element={
              <HistoryAndComparePage
                activeProjectId={activeProjectId}
                onRefresh={refreshProjects}
              />
            }
          />
          <Route
            path="/compare"
            element={
              <HistoryAndComparePage
                activeProjectId={activeProjectId}
                onRefresh={refreshProjects}
              />
            }
          />

          <Route path="/settings" element={<SettingsPage runtime={runtime} />} />
        </Routes>
      </AppShell>
    </BrowserRouter>
  );
}

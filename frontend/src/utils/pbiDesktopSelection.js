/**
 * Helper utilities for Power BI Desktop source selection, state management,
 * reconciliation, and configuration building.
 */

export function isDesktopInstanceSelected(instance, selectedFiles = []) {
  if (!instance || !selectedFiles) return false;
  const targetPath = (instance.file_path || '').toLowerCase();
  const targetName = (instance.file_name || '').toLowerCase();
  const targetPort = instance.port;
  const targetDb = instance.database_name;

  return selectedFiles.some((f) => {
    const fPath = (f.file_path || '').toLowerCase();
    const fName = (f.file_name || f.display_name || '').toLowerCase();
    if (fPath && targetPath && fPath === targetPath) return true;
    if (fName && targetName && fName === targetName) return true;
    if (targetPort && targetDb && f.port === targetPort && f.database_name === targetDb) return true;
    return false;
  });
}

export function toggleDesktopSelection(currentSelected = [], instance) {
  if (!instance || instance.is_live_connected) {
    return currentSelected; // Live-connected models cannot be selected
  }

  const isSelected = isDesktopInstanceSelected(instance, currentSelected);
  const targetPath = (instance.file_path || '').toLowerCase();
  const targetName = (instance.file_name || '').toLowerCase();
  const targetPort = instance.port;
  const targetDb = instance.database_name;

  if (isSelected) {
    return currentSelected.filter((f) => {
      const fPath = (f.file_path || '').toLowerCase();
      const fName = (f.file_name || f.display_name || '').toLowerCase();
      if (fPath && targetPath && fPath === targetPath) return false;
      if (fName && targetName && fName === targetName) return false;
      if (targetPort && targetDb && f.port === targetPort && f.database_name === targetDb) return false;
      return true;
    });
  }

  const newEntry = {
    file_path: instance.file_path || instance.file_name,
    file_name: instance.file_name,
    port: instance.port,
    database_name: instance.database_name,
    has_unsaved_changes: Boolean(instance.has_unsaved_changes),
  };

  return [...currentSelected, newEntry];
}

function normalizeDesktopPath(p) {
  return String(p || '').trim().replace(/\\/g, '/').toLowerCase();
}

function normalizeDesktopStem(val) {
  return String(val || '')
    .trim()
    .replace(/\\/g, '/')
    .split('/')
    .pop()
    .replace(/\.pbix$/i, '')
    .toLowerCase();
}

export function findMatchingDesktopInstance(savedEntry, currentInstances = []) {
  if (!savedEntry || !Array.isArray(currentInstances) || currentInstances.length === 0) {
    return null;
  }
  const sel = typeof savedEntry === 'string' ? { display_name: savedEntry } : savedEntry;
  const selPath = normalizeDesktopPath(sel.file_path);
  const selStem = normalizeDesktopStem(sel.file_name || sel.display_name || sel.file_path);

  return (
    currentInstances.find((inst) => {
      if (!inst) return false;
      const instPath = normalizeDesktopPath(inst.file_path);
      if (selPath && instPath) {
        return selPath === instPath;
      }
      const instStem = normalizeDesktopStem(inst.file_name || inst.display_name);
      if (selStem && instStem && selStem === instStem) {
        return true;
      }
      if (sel.port && sel.database_name && sel.port === inst.port && sel.database_name === inst.database_name) {
        return true;
      }
      return false;
    }) || null
  );
}

export function resolveDesktopModelsStatus(savedModels = [], runningInstances = []) {
  const models = Array.isArray(savedModels) ? savedModels : [];
  const instances = Array.isArray(runningInstances) ? runningInstances : [];
  if (models.length === 0) {
    return {
      connected: instances.length > 0,
      files: [],
    };
  }
  const files = models.map((entry) => {
    const raw = typeof entry === 'string' ? { display_name: entry } : (entry || {});
    const match = findMatchingDesktopInstance(raw, instances);
    return {
      label: raw.display_name || raw.file_name || raw.file_path || 'Desktop model',
      file_path: raw.file_path || null,
      open: Boolean(match),
      instance: match,
    };
  });
  return {
    connected: files.length > 0 && files.every((f) => f.open),
    files,
  };
}

export function reconcileDesktopSelections(selectedFiles = [], currentInstances = []) {
  const kept = [];
  const closed = [];

  for (const sel of selectedFiles) {
    const match = findMatchingDesktopInstance(sel, currentInstances);

    if (match) {
      kept.push({
        ...sel,
        file_path: match.file_path || sel.file_path,
        file_name: match.file_name || sel.file_name,
        port: match.port,
        database_name: match.database_name,
        has_unsaved_changes: match.has_unsaved_changes,
        is_live_connected: match.is_live_connected,
      });
    } else {
      closed.push(sel.file_name || sel.file_path || sel.display_name || 'Unknown file');
    }
  }

  const closedNotice = closed.length > 0
    ? `The following file(s) closed and were removed from selection: ${closed.join(', ')}`
    : '';

  return { kept, closed, closedNotice };
}

export function getDesktopStepState({ loading = false, error = '', instances = [] } = {}) {
  if (loading) return 'loading';
  if (error) return 'error';
  if (!instances || instances.length === 0) return 'empty';
  return 'list';
}

export function formatInspectSummary(summary) {
  if (!summary || summary.error) return null;
  return {
    tablesCount: summary.tables_count ?? 0,
    measuresCount: summary.measures_count ?? 0,
    relationshipsCount: summary.relationships_count ?? 0,
    tablesText: `${summary.tables_count ?? 0} Tables`,
    measuresText: `${summary.measures_count ?? 0} Measures`,
    relationshipsText: `${summary.relationships_count ?? 0} Relationships`,
  };
}

export function buildPbiDesktopSourceConfig(selectedFiles = []) {
  return {
    type: 'pbi_desktop',
    models: selectedFiles.map((f) => {
      const rawName = f.file_name || f.display_name || f.file_path.split(/[\\/]/).pop() || '';
      return {
        file_path: f.file_path,
        display_name: String(rawName).replace(/\.pbix$/i, ''),
      };
    }),
  };
}

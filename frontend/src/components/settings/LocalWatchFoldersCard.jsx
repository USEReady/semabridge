import React, { useState } from "react";
import { FolderPlus, Trash2 } from "lucide-react";
import { api } from "../../lib/api";

export function LocalWatchFoldersCard({ folders = [], isAdmin = false, onRefresh, onNotice, onError }) {
  const [folderLabel, setFolderLabel] = useState("");
  const [folderPath, setFolderPath] = useState("");

  const handleDelete = async (folderId) => {
    onError("");
    try {
      await api.deleteLocalFolder(folderId);
      await onRefresh();
    } catch (err) {
      onError(err.message);
    }
  };

  const handleAddFolder = async (e) => {
    e.preventDefault();
    onError("");
    try {
      await api.addLocalFolder({ label: folderLabel || "BI Models", folder_path: folderPath });
      setFolderLabel("");
      onNotice("Local watch folder registered and scanned for .pbix/.bim/.twb/.twbx models.");
      await onRefresh();
    } catch (err) {
      onError(err.message);
    }
  };

  return (
    <div className="rounded-lg border border-slate-800 bg-slate-900/40 p-5 space-y-4">
      <div>
        <h3 className="text-sm font-semibold text-slate-100">
          Local BI Model Watch Folders (.pbix · .bim · .twb · .twbx)
        </h3>
        <p className="text-xs text-slate-400">
          Register local directories to automatically discover Power BI and Tableau files inside the Sync Wizard.
          Folders must lie under the operator&apos;s allowed model roots (SEMABRIDGE_MODEL_ROOTS).
        </p>
        {!isAdmin && (
          <p className="text-[11px] text-amber-300">Only tenant administrators can register or remove watch folders.</p>
        )}
      </div>

      {isAdmin && (
      <form onSubmit={handleAddFolder} className="flex flex-wrap gap-2 text-xs">
        <input aria-label="Folder label"
          type="text"
          value={folderLabel}
          onChange={(e) => setFolderLabel(e.target.value)}
          placeholder="Label (e.g. Sample PBIX Repo)"
          className="rounded bg-slate-950 border border-slate-700 px-3 py-1.5 text-slate-100"
        />
        <input aria-label="Folder path"
          type="text"
          value={folderPath}
          onChange={(e) => setFolderPath(e.target.value)}
          placeholder="/path/to/models or Examples"
          className="flex-1 rounded bg-slate-950 border border-slate-700 px-3 py-1.5 font-mono text-slate-100"
        />
        <button
          type="submit"
          className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded bg-slate-800 hover:bg-slate-700 border border-slate-700 text-slate-100 font-medium"
        >
          <FolderPlus className="w-3.5 h-3.5 text-cyan-400" />
          Register Watch Folder
        </button>
      </form>
      )}

      {folders.length > 0 && (
        <div className="divide-y divide-slate-800 border border-slate-800 rounded text-xs">
          {folders.map((f) => (
            <div key={f.folder_id} className="p-3 flex items-start justify-between gap-4">
              <div className="space-y-1">
                <div className="font-semibold text-slate-200">
                  {f.label}{" "}
                  <span className="font-mono text-[11px] text-slate-400">({f.folder_path})</span>
                </div>
                <div className="text-[11px] font-mono text-cyan-300">
                  {f.discovered_files.length} discovered BI file(s)
                </div>
              </div>
              {isAdmin && (
                <button
                  type="button"
                  aria-label={`Remove ${f.label}`}
                  onClick={() => handleDelete(f.folder_id)}
                  className="p-1.5 rounded bg-rose-950/50 text-rose-300 hover:bg-rose-900/60"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                </button>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}


/**
 * Rows for the "PBIX source files" list (projects with several pbix models).
 */

/** Server files -> display rows: [{modelKey, fileName, uploaded, missing}]. */
export function pbixFileRows(files) {
  return (Array.isArray(files) ? files : []).map((f) => ({
    modelKey: String(f?.model_key || ''),
    fileName: String(f?.file_name || ''),
    uploaded: f?.uploaded_at ? `uploaded ${new Date(f.uploaded_at).toLocaleDateString()}` : '',
    missing: f?.exists === false,
  })).filter((r) => r.modelKey);
}

/** Does this settings form belong to a Databricks project with several pbix files? */
export function showsPbixFileList(form) {
  return String(form?.source_type || '').toLowerCase() === 'pbix'
    && String(form?.target_type || '').toLowerCase() === 'databricks'
    && Array.isArray(form?.pbix_models) && form.pbix_models.length > 0;
}

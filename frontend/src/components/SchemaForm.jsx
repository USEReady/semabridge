import React, { useId, useState } from "react";
import { Upload } from "lucide-react";
import { api } from "../lib/api";
import { SmartResourceField } from "./SmartResourceField";

/**
 * Renders any registered EndpointSchema's source_fields or target_fields dynamically,
 * using cascading dropdown discovery whenever field.resource_kind is declared.
 */
export function SchemaForm({
  pluginId = "",
  accountId = "",
  fields = [],
  values = {},
  onChange,
  sampleFiles = [],
}) {
  const [uploadingField, setUploadingField] = useState(null);
  const formId = useId();
  const controlId = (name) => `${formId}-${name}`;

  const handleSet = (name, val) => {
    // Clear dependent child fields if parent changed
    const next = { ...values, [name]: val };
    fields.forEach((f) => {
      if ((f.depends_on || []).includes(name) && values[name] && values[name] !== val) {
        next[f.name] = f.default ?? "";
      }
    });
    onChange(next);
  };

  const handleFileUpload = async (fieldName, file) => {
    if (!file) return;
    setUploadingField(fieldName);
    try {
      const res = await api.uploadFile(file);
      handleSet(fieldName, res.path);
    } finally {
      setUploadingField(null);
    }
  };

  if (!fields.length) {
    return (
      <p className="text-xs text-slate-400">
        No additional configuration fields required for this endpoint.
      </p>
    );
  }

  return (
    <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
      {fields.map((field) => {
        if (field.name === "genie_space_title" && !values.create_genie_space) {
          return null;
        }
        const currentVal = values[field.name] ?? field.default ?? "";
        if (field.field_type === "boolean") {
          const checked = Boolean(values[field.name] ?? field.default ?? false);
          return (
            <div key={field.name} className="md:col-span-2 min-w-0">
              <label className="flex items-start gap-3 rounded-lg border border-slate-700/80 bg-slate-900/50 px-3.5 py-3 cursor-pointer hover:border-cyan-500/60 transition-colors">
                <input
                  type="checkbox"
                  checked={checked}
                  onChange={(e) => handleSet(field.name, e.target.checked)}
                  className="mt-0.5 h-4 w-4 rounded border-slate-600 accent-cyan-500 cursor-pointer"
                />
                <span className="min-w-0 space-y-0.5">
                  <span className="block text-xs font-semibold text-slate-200">{field.label}</span>
                  {field.help_text && (
                    <span className="block text-[11px] text-slate-400 leading-relaxed">{field.help_text}</span>
                  )}
                </span>
              </label>
            </div>
          );
        }
        return (
          <div
            key={field.name}
            className={
              field.field_type === "file"
                ? "md:col-span-2 min-w-0 space-y-1.5"
                : "min-w-0 space-y-1.5"
            }
          >
            <label htmlFor={controlId(field.name)} className="block text-xs font-medium text-slate-300 truncate">
              {field.label}
              {field.required && <span className="text-amber-400 ml-1">*</span>}
            </label>

            {field.resource_kind ? (
              <SmartResourceField
                inputId={controlId(field.name)}
                pluginId={pluginId}
                accountId={accountId}
                field={field}
                allFields={fields}
                values={values}
                currentVal={currentVal}
                onSelectValue={(val) => handleSet(field.name, val)}
                sampleFiles={sampleFiles}
              />
            ) : field.field_type === "file" ? (
              <div className="flex gap-2">
                <input
                  id={controlId(field.name)}
                  type="text"
                  value={currentVal}
                  onChange={(e) => handleSet(field.name, e.target.value)}
                  placeholder={field.placeholder || "Select or upload model file..."}
                  className="flex-1 rounded-md bg-slate-900 border border-slate-700 px-3 py-2 text-xs font-mono text-slate-100 focus:border-cyan-400 focus:outline-none"
                />
                <label className="inline-flex items-center gap-1.5 px-3 py-2 rounded-md bg-slate-800 hover:bg-slate-700 border border-slate-700 text-xs font-medium text-slate-200 cursor-pointer focus-within:ring-2 focus-within:ring-cyan-400">
                  <Upload className="w-3.5 h-3.5 text-cyan-400" />
                  {uploadingField === field.name ? "Uploading..." : "Upload"}
                  <input
                    type="file"
                    aria-label={`Upload file for ${field.label}`}
                    className="sr-only"
                    accept=".pbix,.bim,.json,.twb,.twbx"
                    onChange={(e) => handleFileUpload(field.name, e.target.files?.[0])}
                  />
                </label>
              </div>
            ) : field.field_type === "select" && field.options?.length ? (
              <select
                id={controlId(field.name)}
                value={currentVal}
                onChange={(e) => handleSet(field.name, e.target.value)}
                className="w-full rounded-md bg-slate-900 border border-slate-700 px-3 py-2 text-xs text-slate-100 focus:border-cyan-400 focus:outline-none"
              >
                {field.options.map((opt) => (
                  <option key={opt} value={opt}>
                    {opt}
                  </option>
                ))}
              </select>
            ) : (
              <input
                id={controlId(field.name)}
                type={field.field_type === "password" ? "password" : "text"}
                value={currentVal}
                onChange={(e) => handleSet(field.name, e.target.value)}
                placeholder={field.placeholder || ""}
                className="w-full rounded-md bg-slate-900 border border-slate-700 px-3 py-2 text-xs text-slate-100 focus:border-cyan-400 focus:outline-none"
              />
            )}

            {field.help_text && (
              <p className="text-[11px] text-slate-500">{field.help_text}</p>
            )}
          </div>
        );
      })}
    </div>
  );
}

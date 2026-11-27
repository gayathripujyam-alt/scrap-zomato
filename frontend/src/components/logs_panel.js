import React from "react";

export default function LogsPanel({ logs }) {
  if (!logs || logs.length === 0) return null;
  return (
    <section className="bg-slate-900 border border-slate-800 rounded-xl p-5 space-y-2">
      <h3 className="text-sm font-bold text-slate-200">Extraction Logs</h3>
      <div className="max-h-64 overflow-y-auto space-y-1.5 text-xs font-mono">
        {logs.map((lg) => (
          <div key={lg.id} className="p-2 rounded bg-slate-950 border border-slate-800 flex flex-wrap gap-2">
            <span className="text-indigo-400">[{lg.status}]</span>
            <span className="text-slate-400">{lg.stage}:</span>
            <span className="text-slate-200">{lg.message}</span>
          </div>
        ))}
      </div>
    </section>
  );
}

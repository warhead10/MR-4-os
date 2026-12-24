import { useCallback, useEffect, useState } from "react";
import { apiFetch } from "../lib/api";
import { fmt } from "../lib/calc";

export default function HistoryView({ user, syncTick, onNotify }) {
  const [records, setRecords] = useState([]);
  const [search, setSearch] = useState("");
  const [showImport, setShowImport] = useState(false);
  const [importText, setImportText] = useState("");

  const load = useCallback(async () => {
    try {
      setRecords(await apiFetch("/api/closeout/records?limit=90"));
    } catch {}
  }, []);

  useEffect(() => { load(); }, [load, syncTick]);

  const handleImport = async () => {
    try {
      const parsed = JSON.parse(importText);
      if (!Array.isArray(parsed)) throw new Error("Paste the JSON array from old localStorage mr4_records.");
      const res = await apiFetch("/api/closeout/import-legacy", { method: "POST", body: JSON.stringify({ records: parsed }) });
      onNotify(`Imported ${res.imported} day(s), skipped ${res.skipped} duplicate(s).`);
      setShowImport(false);
      setImportText("");
      load();
    } catch (err) {
      onNotify(`Import error: ${err.message}`, true);
    }
  };

  const filtered = records.filter((r) => r.business_date.includes(search));

  return (
    <div>
      <div className="card" style={{ display: "flex", gap: 8, alignItems: "center" }}>
        <input className="input" placeholder="Search date (YYYY-MM-DD)…" value={search} onChange={(e) => setSearch(e.target.value)} />
        {user?.role === "owner" && (
          <button className="btn btn-ghost" style={{ whiteSpace: "nowrap" }} onClick={() => setShowImport((v) => !v)}>
            Import Old
          </button>
        )}
      </div>

      {showImport && (
        <div className="card">
          <div style={{ fontSize: 11, color: "var(--accent)", marginBottom: 6 }}>IMPORT LEGACY mr4_records JSON</div>
          <textarea className="input" rows={5} value={importText} onChange={(e) => setImportText(e.target.value)} placeholder='[{"date":"2026-12-19",...}]' />
          <button className="btn btn-accent" style={{ marginTop: 8, width: "100%" }} onClick={handleImport}>IMPORT RECORDS</button>
        </div>
      )}

      {filtered.length === 0 ? (
        <div className="card" style={{ textAlign: "center", color: "var(--muted)" }}>No saved closeouts yet.</div>
      ) : (
        filtered.map((r) => (
          <div key={r.business_date} className="card" style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <div>
              <div style={{ fontWeight: 700, fontSize: 14 }}>{r.business_date}</div>
              <div style={{ fontSize: 11, color: "var(--dim)" }}>
                Business ${fmt(r.total_business)} · Payouts ${fmt(r.lottery_payouts)}
              </div>
            </div>
            <div style={{ textAlign: "right" }}>
              <div style={{ fontSize: 18, fontWeight: 700, color: r.cash_to_deposit >= 0 ? "var(--green)" : "var(--red)" }}>
                ${fmt(r.cash_to_deposit)}
              </div>
              <div style={{ fontSize: 9, color: "var(--muted)" }}>CASH TO DEPOSIT</div>
            </div>
          </div>
        ))
      )}
    </div>
  );
}

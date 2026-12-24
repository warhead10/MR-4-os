import { useCallback, useEffect, useState } from "react";
import { apiFetch, downloadPrintableSheetPDF } from "../lib/api";

export default function LotteryView({ syncTick, onNotify }) {
  const [slots, setSlots] = useState([]);
  const [inventory, setInventory] = useState(null);
  const [lookupNo, setLookupNo] = useState("");
  const [lookupRes, setLookupRes] = useState(null);

  const load = useCallback(async () => {
    try {
      const [s, inv] = await Promise.all([
        apiFetch("/api/lottery/slots"),
        apiFetch("/api/lottery/inventory/latest"),
      ]);
      setSlots(s);
      setInventory(inv.snapshot);
    } catch {}
  }, []);

  useEffect(() => { load(); }, [load, syncTick]);

  const doLookup = async () => {
    if (!lookupNo) return;
    try {
      const res = await apiFetch(`/api/lottery/games/${encodeURIComponent(lookupNo)}/lookup`);
      setLookupRes(res);
      onNotify(`Found #${res.game_no}: ${res.name} ($${res.value}, ${res.pack_size}/pack)`);
    } catch (err) {
      onNotify(err.message, true);
    }
  };

  return (
    <div>
      <div className="card" style={{ display: "flex", gap: 8, flexWrap: "wrap", justifyContent: "space-between", alignItems: "center" }}>
        <div>
          <div style={{ fontSize: 12, fontWeight: 700, color: "var(--accent)" }}>Texas Lottery Hub</div>
          <div style={{ fontSize: 11, color: "var(--dim)" }}>Per-game pack sizes ($3: 75 vs 125), inventory & printable PDF</div>
        </div>
        <button className="btn btn-accent" onClick={() => downloadPrintableSheetPDF().catch((e) => onNotify(e.message, true))}>
          Download Clean Sheet PDF
        </button>
      </div>

      {/* Game # lookup */}
      <div className="card">
        <div style={{ fontSize: 11, color: "var(--accent)", marginBottom: 8, fontWeight: 700 }}>TEXAS LOTTERY GAME # LOOKUP</div>
        <div style={{ display: "flex", gap: 8 }}>
          <input className="input" inputMode="numeric" placeholder="Game # (e.g. 2613)" value={lookupNo} onChange={(e) => setLookupNo(e.target.value)} />
          <button className="btn btn-green" onClick={doLookup}>LOOKUP</button>
        </div>
        {lookupRes && (
          <div style={{ marginTop: 8, fontSize: 12 }}>
            <strong>#{lookupRes.game_no} {lookupRes.name}</strong> — ${lookupRes.value} · Pack Size: <strong>{lookupRes.pack_size}</strong>
            {lookupRes.guaranteed_prize_per_pack ? ` · Guaranteed: $${lookupRes.guaranteed_prize_per_pack}/pack` : ""}
          </div>
        )}
      </div>

      {/* Inventory alerts */}
      {inventory && (
        <div className="card">
          <div style={{ fontSize: 11, color: "var(--accent)", fontWeight: 700, marginBottom: 6 }}>
            LATEST INVENTORY SNAPSHOT ({inventory.business_date})
          </div>
          <div style={{ fontSize: 12, marginBottom: 8 }}>
            3WK SET: <strong>{inventory.total_3wk_set}</strong> · ACT: <strong>{inventory.total_act}</strong> · CON: <strong>{inventory.total_con}</strong> · ORD: <strong>{inventory.total_ord}</strong>
          </div>
          {inventory.low_stock?.length > 0 && (
            <div style={{ fontSize: 11, color: "var(--accent)" }}>
              Low Stock (order soon): {inventory.low_stock.map((i) => `#${i.game_no} ($${i.pp})`).join(", ")}
            </div>
          )}
          {inventory.out_of_stock?.length > 0 && (
            <div style={{ fontSize: 11, color: "var(--red)", marginTop: 4 }}>
              Out of Stock (0 ACT / 0 CON): {inventory.out_of_stock.map((i) => `#${i.game_no} ($${i.pp})`).join(", ")}
            </div>
          )}
        </div>
      )}

      {/* Slots 1-80 */}
      <div className="card">
        <div style={{ fontSize: 11, color: "var(--accent)", fontWeight: 700, marginBottom: 8 }}>SLOT REGISTRY (ACTIVE SLOTS)</div>
        <table>
          <thead><tr><th>Slot</th><th>$ Val</th><th>Game #</th><th>Name</th><th>Pack</th></tr></thead>
          <tbody>
            {slots.filter((s) => s.current_value > 0).map((s) => (
              <tr key={s.slot_no}>
                <td style={{ textAlign: "center" }}>{s.slot_no}</td>
                <td style={{ textAlign: "center" }}>${s.current_value}</td>
                <td style={{ textAlign: "center" }}>{s.current_game_no || "—"}</td>
                <td>{s.game_name || "—"}</td>
                <td style={{ textAlign: "center" }}>{s.pack_size || (s.current_value === 3 ? "⚠ 75/125" : "—")}</td>
              </tr>
            ))}
            {slots.every((s) => !s.current_value) && (
              <tr><td colSpan={5} style={{ textAlign: "center", color: "var(--muted)", padding: 14 }}>Upload a daily lottery sheet to populate slots automatically.</td></tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}

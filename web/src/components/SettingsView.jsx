import { useEffect, useState } from "react";
import { apiFetch, clearSession, flushOfflineQueue } from "../lib/api";
import { listOffline } from "../lib/offlineQueue";

export default function SettingsView({ user, isLight, setIsLight, onLogout, onNotify }) {
  const [health, setHealth] = useState(null);
  const [pending, setPending] = useState(0);
  const [newUser, setNewUser] = useState({ username: "", name: "", pin: "", role: "staff" });

  useEffect(() => {
    apiFetch("/api/health").then(setHealth).catch(() => {});
    listOffline().then((items) => setPending(items.length)).catch(() => {});
  }, []);

  const retryQueue = async () => {
    const res = await flushOfflineQueue();
    setPending(res.remaining);
    onNotify(`Synced ${res.sent} queued item(s). Remaining: ${res.remaining}`);
  };

  const addUser = async (e) => {
    e.preventDefault();
    try {
      await apiFetch("/api/auth/users", { method: "POST", body: JSON.stringify(newUser) });
      setNewUser({ username: "", name: "", pin: "", role: "staff" });
      onNotify("User created.");
    } catch (err) {
      onNotify(err.message, true);
    }
  };

  return (
    <div>
      <div className="card">
        <div style={{ fontSize: 11, color: "var(--accent)", fontWeight: 700, marginBottom: 8 }}>SERVER HEALTH (SWEETCHILLI)</div>
        {health ? (
          <div style={{ fontSize: 12, display: "grid", gap: 4 }}>
            <div>Status: <span className="badge badge-ok">{health.status}</span> · Date (CT): <strong>{health.business_date}</strong></div>
            <div>HEIC Support: <strong>{health.heif_enabled ? "YES" : "NO"}</strong> · Devices Live: <strong>{health.connected_devices}</strong></div>
            <div>Ollama: <strong>{health.ollama?.reachable ? health.ollama.configured_model : "Offline"}</strong> · OCR Queue: <strong>{health.ocr_pending}</strong></div>
          </div>
        ) : <div style={{ color: "var(--muted)", fontSize: 12 }}>Checking…</div>}
      </div>

      <div className="card" style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
        <div>
          <div style={{ fontSize: 12, fontWeight: 700 }}>Offline Queue</div>
          <div style={{ fontSize: 11, color: "var(--dim)" }}>{pending} pending item(s) — auto-retries every 2m when offline</div>
        </div>
        <button className="btn btn-accent" onClick={retryQueue}>RETRY NOW</button>
      </div>

      {user?.role === "owner" && (
        <div className="card">
          <div style={{ fontSize: 11, color: "var(--accent)", fontWeight: 700, marginBottom: 8 }}>ADD STAFF / OWNER ACCOUNT</div>
          <form onSubmit={addUser} style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8 }}>
            <input className="input" placeholder="Username" value={newUser.username} onChange={(e) => setNewUser((p) => ({ ...p, username: e.target.value }))} required />
            <input className="input" placeholder="Name" value={newUser.name} onChange={(e) => setNewUser((p) => ({ ...p, name: e.target.value }))} required />
            <input className="input" type="password" inputMode="numeric" placeholder="PIN" value={newUser.pin} onChange={(e) => setNewUser((p) => ({ ...p, pin: e.target.value }))} required />
            <select className="input" value={newUser.role} onChange={(e) => setNewUser((p) => ({ ...p, role: e.target.value }))}>
              <option value="staff">Staff (24h edit)</option>
              <option value="owner">Owner (full access)</option>
            </select>
            <button className="btn btn-green" style={{ gridColumn: "1 / -1" }} type="submit">ADD USER</button>
          </form>
        </div>
      )}

      <div className="card" style={{ display: "flex", gap: 8 }}>
        <button className="btn btn-ghost" style={{ flex: 1 }} onClick={() => setIsLight((v) => !v)}>
          {isLight ? "Dark Mode" : "Light Mode"}
        </button>
        <button className="btn btn-danger" style={{ flex: 1 }} onClick={() => { clearSession(); onLogout(); }}>
          Sign Out ({user?.username})
        </button>
      </div>
    </div>
  );
}

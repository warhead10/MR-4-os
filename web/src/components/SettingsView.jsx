import { useEffect, useState } from "react";
import { apiFetch, flushOfflineQueue, logoutSession } from "../lib/api";
import { listOffline } from "../lib/offlineQueue";

export default function SettingsView({ user, isLight, setIsLight, onLogout, onNotify }) {
  const [health, setHealth] = useState(null);
  const [pending, setPending] = useState(0);
  const [users, setUsers] = useState([]);
  const [newUser, setNewUser] = useState({ username: "", name: "", password: "", role: "staff" });
  const [pwdForm, setPwdForm] = useState({ current_password: "", new_password: "" });

  const loadAll = () => {
    apiFetch("/api/system/health").then(setHealth).catch(() => {});
    listOffline().then((items) => setPending(items.length)).catch(() => {});
    if (user?.role === "owner") {
      apiFetch("/api/auth/users").then(setUsers).catch(() => {});
    }
  };

  useEffect(loadAll, [user]);

  const retryQueue = async () => {
    const res = await flushOfflineQueue();
    setPending(res.remaining);
    onNotify(`Synced ${res.sent} queued item(s). Remaining: ${res.remaining}`);
  };

  const changePwd = async (e) => {
    e.preventDefault();
    try {
      await apiFetch("/api/auth/change-password", { method: "POST", body: JSON.stringify(pwdForm) });
      setPwdForm({ current_password: "", new_password: "" });
      onNotify("Password updated!");
    } catch (err) {
      onNotify(err.message, true);
    }
  };

  const addUser = async (e) => {
    e.preventDefault();
    try {
      await apiFetch("/api/auth/users", { method: "POST", body: JSON.stringify(newUser) });
      setNewUser({ username: "", name: "", password: "", role: "staff" });
      onNotify("User created.");
      loadAll();
    } catch (err) {
      onNotify(err.message, true);
    }
  };

  const toggleActive = async (u) => {
    try {
      await apiFetch(`/api/auth/users/${u.id}`, {
        method: "PATCH",
        body: JSON.stringify({ active: !u.active }),
      });
      onNotify(`${u.username} ${u.active ? "disabled" : "enabled"}.`);
      loadAll();
    } catch (err) {
      onNotify(err.message, true);
    }
  };

  return (
    <div>
      <div className="card">
        <div className="section-title">Server Health (sweetchilli)</div>
        {health ? (
          <div style={{ fontSize: 13, display: "grid", gap: 6 }}>
            <div>Status: <span className="badge badge-ok">{health.status}</span> · Date (CT): <strong className="mono">{health.business_date}</strong></div>
            <div>HEIC Support: <strong>{health.heif_enabled ? "Ready" : "Missing"}</strong> · Live Devices: <strong>{health.connected_devices}</strong></div>
            <div>Ollama AI: <strong>{health.ollama?.reachable ? health.ollama.configured_model : "Offline"}</strong> · OCR Queue: <strong>{health.ocr_pending}</strong></div>
          </div>
        ) : <div style={{ color: "var(--muted)", fontSize: 13 }}>Loading health…</div>}
      </div>

      <div className="card" style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10 }}>
        <div>
          <div style={{ fontSize: 13, fontWeight: 600 }}>Offline Outbox</div>
          <div style={{ fontSize: 12, color: "var(--dim)" }}>{pending} queued item(s) — auto-retries every 2m when offline</div>
        </div>
        <button className="btn btn-accent btn-sm" onClick={retryQueue}>Sync Now</button>
      </div>

      <div className="card">
        <div className="section-title">Change My Password</div>
        <form onSubmit={changePwd} className="form-grid">
          <input className="input" type="password" placeholder="Current password / PIN" value={pwdForm.current_password} onChange={(e) => setPwdForm((p) => ({ ...p, current_password: e.target.value }))} required />
          <input className="input" type="password" placeholder="New password (min 6 chars)" value={pwdForm.new_password} onChange={(e) => setPwdForm((p) => ({ ...p, new_password: e.target.value }))} required minLength={6} />
          <button className="btn btn-ghost" style={{ gridColumn: "1 / -1" }} type="submit">Update Password</button>
        </form>
      </div>

      {user?.role === "owner" && (
        <div className="card">
          <div className="section-title">Team Accounts</div>
          {users.length > 0 && (
            <div style={{ marginBottom: 12 }}>
              {users.map((u) => (
                <div key={u.id} style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "8px 0", borderBottom: "1px solid var(--border)" }}>
                  <div style={{ fontSize: 13 }}>
                    <strong>{u.username}</strong> <span style={{ color: "var(--dim)" }}>({u.name})</span>{" "}
                    <span className={`badge ${u.role === "owner" ? "badge-blue" : "badge-ok"}`}>{u.role}</span>
                    {!u.active && <span className="badge badge-err" style={{ marginLeft: 4 }}>disabled</span>}
                  </div>
                  {u.id !== user.id && (
                    <button className={`btn btn-sm ${u.active ? "btn-danger" : "btn-green"}`} onClick={() => toggleActive(u)}>
                      {u.active ? "Disable" : "Enable"}
                    </button>
                  )}
                </div>
              ))}
            </div>
          )}
          <form onSubmit={addUser} className="form-grid">
            <input className="input" placeholder="Username" autoCapitalize="none" autoCorrect="off" value={newUser.username} onChange={(e) => setNewUser((p) => ({ ...p, username: e.target.value }))} required />
            <input className="input" placeholder="Display Name" value={newUser.name} onChange={(e) => setNewUser((p) => ({ ...p, name: e.target.value }))} required />
            <input className="input" type="password" placeholder="Password / PIN (min 6)" value={newUser.password} onChange={(e) => setNewUser((p) => ({ ...p, password: e.target.value }))} required minLength={6} />
            <select className="input" value={newUser.role} onChange={(e) => setNewUser((p) => ({ ...p, role: e.target.value }))}>
              <option value="staff">Staff (24h edit)</option>
              <option value="owner">Owner (full access)</option>
            </select>
            <button className="btn btn-green" style={{ gridColumn: "1 / -1" }} type="submit">Add Team Member</button>
          </form>
        </div>
      )}

      <div className="card" style={{ display: "flex", gap: 10 }}>
        <button className="btn btn-ghost" style={{ flex: 1 }} onClick={() => setIsLight((v) => !v)}>
          {isLight ? "Dark Mode" : "Light Mode"}
        </button>
        <button className="btn btn-danger" style={{ flex: 1 }} onClick={() => logoutSession().then(onLogout)}>
          Sign Out ({user?.username})
        </button>
      </div>
    </div>
  );
}

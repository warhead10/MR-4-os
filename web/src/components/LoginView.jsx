import { useEffect, useState } from "react";
import { apiFetch, saveSession } from "../lib/api";

export default function LoginView({ onAuthed }) {
  const [initialized, setInitialized] = useState(true);
  const [loading, setLoading] = useState(true);
  const [username, setUsername] = useState("");
  const [name, setName] = useState("");
  const [pin, setPin] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    apiFetch("/api/auth/status")
      .then((s) => setInitialized(s.initialized))
      .catch(() => setError("Cannot reach sweetchilli right now — retrying automatically."))
      .finally(() => setLoading(false));
  }, []);

  const submit = async (e) => {
    e.preventDefault();
    setError("");
    try {
      const endpoint = initialized ? "/api/auth/login" : "/api/auth/setup-owner";
      const body = initialized ? { username, pin } : { username, name: name || username, pin };
      const res = await apiFetch(endpoint, { method: "POST", body: JSON.stringify(body) });
      saveSession(res.token, res.user);
      onAuthed(res.user);
    } catch (err) {
      setError(err.message);
    }
  };

  if (loading) {
    return <div className="container" style={{ textAlign: "center", paddingTop: 80, color: "var(--dim)" }}>Connecting to sweetchilli…</div>;
  }

  return (
    <div className="container" style={{ maxWidth: 420, paddingTop: 64 }}>
      <div className="card" style={{ padding: 24 }}>
        <div style={{ fontFamily: "var(--serif)", fontSize: 26, color: "var(--accent)", marginBottom: 4 }}>Mr4 Mart OS</div>
        <div style={{ fontSize: 12, color: "var(--dim)", marginBottom: 20 }}>
          {initialized ? "Sign in to sync with Mr 4 Food Mart" : "First-time setup — create Owner account"}
        </div>
        <form onSubmit={submit} style={{ display: "grid", gap: 12 }}>
          <input className="input" placeholder="Username" value={username} onChange={(e) => setUsername(e.target.value)} required autoComplete="username" />
          {!initialized && (
            <input className="input" placeholder="Full Name" value={name} onChange={(e) => setName(e.target.value)} required />
          )}
          <input className="input" type="password" inputMode="numeric" placeholder="PIN / Password" value={pin} onChange={(e) => setPin(e.target.value)} required autoComplete="current-password" />
          {error && <div className="badge badge-err" style={{ borderRadius: 8, padding: 8 }}>{error}</div>}
          <button className="btn btn-accent" type="submit">{initialized ? "SIGN IN" : "CREATE OWNER ACCOUNT"}</button>
        </form>
      </div>
    </div>
  );
}

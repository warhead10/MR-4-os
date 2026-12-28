import { useEffect, useState } from "react";
import { apiFetch, saveUser } from "../lib/api";

export default function LoginView({ onAuthed }) {
  const [initialized, setInitialized] = useState(true);
  const [needsToken, setNeedsToken] = useState(false);
  const [loading, setLoading] = useState(true);
  const [username, setUsername] = useState("");
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [setupToken, setSetupToken] = useState("");
  const [showPwd, setShowPwd] = useState(false);
  const [remember, setRemember] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    apiFetch("/api/auth/status")
      .then((s) => {
        setInitialized(Boolean(s.initialized));
        setNeedsToken(Boolean(s.requires_setup_token));
      })
      .catch(() => setError("Cannot reach sweetchilli right now. Check Tailscale or internet and retry."))
      .finally(() => setLoading(false));
  }, []);

  const submit = async (e) => {
    e.preventDefault();
    setError("");
    if (!username.trim()) return setError("Please enter your username.");
    if (!initialized && password.length < 6) {
      return setError("Password / PIN must be at least 6 characters.");
    }
    setSubmitting(true);
    try {
      const endpoint = initialized ? "/api/auth/login" : "/api/auth/setup-owner";
      const body = initialized
        ? { username: username.trim(), password, remember }
        : {
            username: username.trim(),
            name: (name || username).trim(),
            password,
            setup_token: needsToken ? setupToken.trim() : null,
            remember,
          };
      const res = await apiFetch(endpoint, { method: "POST", body: JSON.stringify(body) });
      saveUser(res.user);
      onAuthed(res.user);
    } catch (err) {
      setError(err.message);
    } finally {
      setSubmitting(false);
    }
  };

  if (loading) {
    return (
      <div className="login-shell">
        <div style={{ color: "var(--dim)", fontSize: 13 }}>Connecting to Mr 4 Food Mart server…</div>
      </div>
    );
  }

  return (
    <div className="login-shell">
      <div className="login-card">
        <div className="brand-row" style={{ marginBottom: 22 }}>
          <div className="brand-mark" style={{ width: 44, height: 44, fontSize: 16 }}>M4</div>
          <div>
            <div style={{ fontFamily: "var(--serif)", fontSize: 25, lineHeight: 1.05 }}>Mr4 Mart OS</div>
            <div className="brand-sub">Mr 4 Food Mart · Backoffice</div>
          </div>
        </div>

        <div style={{ fontSize: 13, color: "var(--dim)", marginBottom: 18 }}>
          {initialized
            ? "Sign in with your store username and password (or PIN)."
            : "First-time setup — create your Owner account."}
        </div>

        <form onSubmit={submit} style={{ display: "grid", gap: 13 }}>
          <div>
            <label className="field-label" htmlFor="login-username">Username</label>
            <input
              id="login-username"
              className="input"
              placeholder="e.g. warhead"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              autoCapitalize="none"
              autoCorrect="off"
              spellCheck="false"
              autoComplete="username"
              required
            />
          </div>

          {!initialized && (
            <div>
              <label className="field-label" htmlFor="login-name">Display Name</label>
              <input
                id="login-name"
                className="input"
                placeholder="Your name"
                value={name}
                onChange={(e) => setName(e.target.value)}
                required
              />
            </div>
          )}

          <div>
            <label className="field-label" htmlFor="login-password">
              Password / PIN {!initialized && <span style={{ color: "var(--muted)" }}>(min 6 chars)</span>}
            </label>
            <div className="pwd-wrap">
              <input
                id="login-password"
                className="input"
                type={showPwd ? "text" : "password"}
                placeholder={initialized ? "Enter password or PIN" : "Create a strong PIN / password"}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                autoComplete={initialized ? "current-password" : "new-password"}
                style={{ paddingRight: 58 }}
                required
              />
              <button
                type="button"
                className="pwd-toggle"
                onClick={() => setShowPwd((v) => !v)}
              >
                {showPwd ? "Hide" : "Show"}
              </button>
            </div>
          </div>

          {!initialized && needsToken && (
            <div>
              <label className="field-label" htmlFor="setup-token">Setup Token</label>
              <input
                id="setup-token"
                className="input"
                placeholder="From server .env"
                value={setupToken}
                onChange={(e) => setSetupToken(e.target.value)}
                required
              />
            </div>
          )}

          <label className="toggle-row">
            <span>Keep me signed in (30 days)</span>
            <input
              type="checkbox"
              checked={remember}
              onChange={(e) => setRemember(e.target.checked)}
              style={{ width: 17, height: 17, accentColor: "var(--accent)" }}
            />
          </label>

          {error && (
            <div className="badge badge-err" style={{ borderRadius: 10, padding: "10px 12px", fontSize: 12, lineHeight: 1.35 }}>
              {error}
            </div>
          )}

          <button className="btn btn-accent" type="submit" disabled={submitting} style={{ padding: 13, fontSize: 14, marginTop: 2 }}>
            {submitting ? "Please wait…" : initialized ? "Sign In" : "Create Owner Account"}
          </button>
        </form>

        <div style={{ marginTop: 18, fontSize: 11, color: "var(--muted)", textAlign: "center" }}>
          Protected by 5-attempt lockout &amp; encrypted HttpOnly session
        </div>
      </div>
    </div>
  );
}

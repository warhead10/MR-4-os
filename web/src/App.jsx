import { useCallback, useEffect, useRef, useState } from "react";
import { flushOfflineQueue, getSavedUser } from "./lib/api";
import LoginView from "./components/LoginView.jsx";
import DailyView from "./components/DailyView.jsx";
import HistoryView from "./components/HistoryView.jsx";
import LotteryView from "./components/LotteryView.jsx";
import SettingsView from "./components/SettingsView.jsx";

export default function App() {
  const [user, setUser] = useState(getSavedUser());
  const [tab, setTab] = useState("daily");
  const [online, setOnline] = useState(true);
  const [syncTick, setSyncTick] = useState(0);
  const [toast, setToast] = useState(null);
  const [isLight, setIsLight] = useState(() => localStorage.getItem("mr4_theme") === "light");
  const retryDelayRef = useRef(15000); // 15s -> 30s -> 60s -> 120s (every 2m)

  useEffect(() => {
    document.body.classList.toggle("light", isLight);
    localStorage.setItem("mr4_theme", isLight ? "light" : "dark");
  }, [isLight]);

  const notify = useCallback((msg, isError = false) => {
    setToast({ msg, isError });
    setTimeout(() => setToast(null), 4200);
  }, []);

  useEffect(() => {
    const onExpired = () => setUser(null);
    window.addEventListener("mr4-auth-expired", onExpired);
    return () => window.removeEventListener("mr4-auth-expired", onExpired);
  }, []);

  // Real-time SSE sync using HttpOnly session cookie (no JWT in URL!)
  useEffect(() => {
    if (!user) return;
    let es = null;
    let timer = null;
    let cancelled = false;

    const connect = () => {
      if (cancelled) return;
      es = new EventSource("/api/sync/stream", { withCredentials: true });
      es.addEventListener("connected", () => {
        setOnline(true);
        retryDelayRef.current = 15000;
        flushOfflineQueue().then((res) => {
          if (res.sent > 0) {
            notify(`Back online — synced ${res.sent} queued item(s)!`);
            setSyncTick((t) => t + 1);
          }
        });
      });
      ["ocr_job_updated", "closeout_updated", "closeout_deleted", "lottery_slot_updated", "lottery_game_updated"].forEach((ev) => {
        es.addEventListener(ev, () => setSyncTick((t) => t + 1));
      });
      es.onerror = () => {
        setOnline(false);
        es?.close();
        const delay = retryDelayRef.current;
        retryDelayRef.current = Math.min(delay * 2, 120000);
        timer = setTimeout(connect, delay);
      };
    };

    connect();
    const onOnline = () => {
      retryDelayRef.current = 15000;
      connect();
    };
    window.addEventListener("online", onOnline);
    return () => {
      cancelled = true;
      es?.close();
      clearTimeout(timer);
      window.removeEventListener("online", onOnline);
    };
  }, [user, notify]);

  if (!user) return <LoginView onAuthed={setUser} />;

  return (
    <div>
      <header className="app-header">
        <div className="header-inner">
          <div className="brand-row">
            <div className="brand-mark">M4</div>
            <div>
              <div className="brand-title">Mr4 Mart OS</div>
              <div className="brand-sub">{user.name || user.username} · {user.role}</div>
            </div>
          </div>
          <span className={`badge ${online ? "badge-ok" : "badge-warn"}`}>
            {online ? "● Live" : "● Offline (2m retry)"}
          </span>
        </div>
      </header>

      {toast && (
        <div style={{ position: "fixed", top: 68, left: "50%", transform: "translateX(-50%)", zIndex: 55, maxWidth: 440, width: "92%" }}>
          <div className={`badge ${toast.isError ? "badge-err" : "badge-ok"}`} style={{ width: "100%", padding: "11px 14px", borderRadius: 12, justifyContent: "center", fontSize: 12, boxShadow: "var(--shadow)" }}>
            {toast.msg}
          </div>
        </div>
      )}

      <main className="container">
        {/* Keep DailyView mounted so unsaved edits & lottery rows survive tab switching! */}
        <div style={{ display: tab === "daily" ? "block" : "none" }}>
          <DailyView syncTick={syncTick} onNotify={notify} />
        </div>
        {tab === "history" && <HistoryView user={user} syncTick={syncTick} onNotify={notify} />}
        {tab === "lottery" && <LotteryView syncTick={syncTick} onNotify={notify} />}
        {tab === "settings" && <SettingsView user={user} isLight={isLight} setIsLight={setIsLight} onLogout={() => setUser(null)} onNotify={notify} />}
      </main>

      <nav className="bottom-nav">
        <button className={tab === "daily" ? "active" : ""} onClick={() => setTab("daily")}><span>📸</span>Daily</button>
        <button className={tab === "history" ? "active" : ""} onClick={() => setTab("history")}><span>📋</span>History</button>
        <button className={tab === "lottery" ? "active" : ""} onClick={() => setTab("lottery")}><span>🎟️</span>Lottery</button>
        <button className={tab === "settings" ? "active" : ""} onClick={() => setTab("settings")}><span>⚙️</span>Settings</button>
      </nav>
    </div>
  );
}

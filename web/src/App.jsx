import { useCallback, useEffect, useRef, useState } from "react";
import { flushOfflineQueue, getSavedUser, getToken } from "./lib/api";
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
  const retryDelayRef = useRef(15000); // Backs off 15s -> 30s -> 60s -> 120s (every 2 mins!)

  useEffect(() => {
    document.body.classList.toggle("light", isLight);
    localStorage.setItem("mr4_theme", isLight ? "light" : "dark");
  }, [isLight]);

  const notify = useCallback((msg, isError = false) => {
    setToast({ msg, isError });
    setTimeout(() => setToast(null), 4000);
  }, []);

  useEffect(() => {
    const onExpired = () => setUser(null);
    window.addEventListener("mr4-auth-expired", onExpired);
    return () => window.removeEventListener("mr4-auth-expired", onExpired);
  }, []);

  // Real-time SSE sync + automatic reconnect & offline-queue flush (max 2-min interval)
  useEffect(() => {
    if (!user) return;
    let es = null;
    let timer = null;
    let cancelled = false;

    const connect = () => {
      if (cancelled) return;
      const token = getToken();
      if (!token) return;
      es = new EventSource(`/api/sync/stream?token=${encodeURIComponent(token)}`);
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
        retryDelayRef.current = Math.min(delay * 2, 120000); // Cap at 2 minutes!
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
      <header style={{ background: "var(--header)", borderBottom: "1px solid var(--border)", padding: "12px 14px", position: "sticky", top: 0, zIndex: 20 }}>
        <div style={{ maxWidth: 820, margin: "0 auto", display: "flex", justifyContent: "space-between", alignItems: "center" }}>
          <div>
            <div style={{ fontFamily: "var(--serif)", fontSize: 18, color: "var(--accent)" }}>Mr4 Mart OS</div>
            <div style={{ fontSize: 9, letterSpacing: 2, color: "var(--muted)" }}>MR 4 FOOD MART · {user.role.toUpperCase()}</div>
          </div>
          <span className={`badge ${online ? "badge-ok" : "badge-warn"}`}>
            {online ? "● Live" : "● Offline (retry 2m)"}
          </span>
        </div>
      </header>

      {toast && (
        <div style={{ position: "fixed", top: 64, left: "50%", transform: "translateX(-50%)", zIndex: 50, maxWidth: 420, width: "92%" }}>
          <div className={`badge ${toast.isError ? "badge-err" : "badge-ok"}`} style={{ width: "100%", padding: 10, borderRadius: 10, justifyContent: "center" }}>
            {toast.msg}
          </div>
        </div>
      )}

      <main className="container">
        {tab === "daily" && <DailyView syncTick={syncTick} onNotify={notify} />}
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

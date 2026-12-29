import { enqueueOffline, listOffline, removeOffline } from "./offlineQueue";

const USER_KEY = "mr4_user";
const RETRYABLE_HTTP = new Set([502, 503, 504]);

export const getSavedUser = () => {
  try { return JSON.parse(localStorage.getItem(USER_KEY) || "null"); } catch { return null; }
};
export const saveUser = (user) => {
  localStorage.setItem(USER_KEY, JSON.stringify(user));
};
export const clearUser = () => {
  localStorage.removeItem(USER_KEY);
  localStorage.removeItem("mr4_token"); // clean up legacy v1 token if present
};

function isNetworkOrGatewayError(err) {
  return err instanceof TypeError || (err && err.retryable === true);
}

export async function apiFetch(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (options.body && !(options.body instanceof FormData) && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }

  // Uses HttpOnly session cookie (same-origin) — no JWT sitting in localStorage or URLs!
  const resp = await fetch(path, { ...options, headers, credentials: "same-origin" });

  if (RETRYABLE_HTTP.has(resp.status)) {
    const err = new Error(`Server temporarily unavailable (${resp.status}) — queued for retry.`);
    err.status = resp.status;
    err.retryable = true;
    throw err;
  }

  if (resp.status === 401) {
    const isAuthRoute = path.startsWith("/api/auth/login") || path.startsWith("/api/auth/setup-owner");
    if (!isAuthRoute) {
      clearUser();
      window.dispatchEvent(new Event("mr4-auth-expired"));
    }
    let msg = "Incorrect username or password.";
    try { const j = await resp.json(); msg = j.detail || msg; } catch {}
    const err = new Error(msg);
    err.status = 401;
    throw err;
  }

  if (!resp.ok) {
    let msg = `Request failed (${resp.status})`;
    try { const j = await resp.json(); msg = j.detail || msg; } catch {}
    const err = new Error(msg);
    err.status = resp.status;
    throw err;
  }

  const ct = resp.headers.get("content-type") || "";
  if (ct.includes("application/json")) return resp.json();
  return resp;
}

function makeIdemKey() {
  if (typeof crypto !== "undefined" && crypto.randomUUID) return crypto.randomUUID();
  return `${Date.now()}-${Math.random().toString(36).slice(2, 12)}`;
}

export async function uploadOCR(docType, businessDate, files, idemKey = makeIdemKey()) {
  const form = new FormData();
  form.append("doc_type", docType);
  form.append("business_date", businessDate);
  files.forEach((f) => form.append("files", f, f.name));
  try {
    return await apiFetch("/api/ocr/upload", {
      method: "POST",
      body: form,
      headers: { "Idempotency-Key": idemKey },
    });
  } catch (err) {
    if (isNetworkOrGatewayError(err)) {
      await enqueueOffline({ kind: "ocr_upload", docType, businessDate, files, idemKey });
      return { queued_offline: true };
    }
    throw err;
  }
}

export async function saveCloseout(payload, idemKey = makeIdemKey()) {
  try {
    return await apiFetch("/api/closeout/save", {
      method: "POST",
      body: JSON.stringify(payload),
      headers: { "Idempotency-Key": idemKey },
    });
  } catch (err) {
    if (isNetworkOrGatewayError(err)) {
      await enqueueOffline({ kind: "closeout_save", payload, idemKey });
      return { queued_offline: true };
    }
    throw err;
  }
}

export async function flushOfflineQueue() {
  const items = await listOffline();
  let sent = 0;
  for (const item of items) {
    try {
      const headers = item.idemKey ? { "Idempotency-Key": item.idemKey } : {};
      if (item.kind === "ocr_upload") {
        const form = new FormData();
        form.append("doc_type", item.docType);
        form.append("business_date", item.businessDate);
        item.files.forEach((f) => form.append("files", f, f.name || "photo.jpg"));
        await apiFetch("/api/ocr/upload", { method: "POST", body: form, headers });
      } else if (item.kind === "closeout_save") {
        await apiFetch("/api/closeout/save", { method: "POST", body: JSON.stringify(item.payload), headers });
      }
      await removeOffline(item.id);
      sent += 1;
    } catch (err) {
      if (isNetworkOrGatewayError(err)) break;
      // Drop permanently rejected items (e.g. 409 conflict / 400 validation) so queue doesn't stall forever
      if (err && err.status && err.status >= 400 && err.status < 500) {
        await removeOffline(item.id);
      }
    }
  }
  return { sent, remaining: (await listOffline()).length };
}

export async function logoutSession() {
  try { await apiFetch("/api/auth/logout", { method: "POST" }); } catch {}
  clearUser();
}

export async function downloadPrintableSheetPDF() {
  const resp = await apiFetch("/api/lottery/printable-sheet.pdf");
  const blob = await resp.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = "mr4_daily_lottery_sheet.pdf";
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 4000);
}

import { enqueueOffline, listOffline, removeOffline } from "./offlineQueue";

const TOKEN_KEY = "mr4_token";
const USER_KEY = "mr4_user";

export const getToken = () => localStorage.getItem(TOKEN_KEY) || "";
export const getSavedUser = () => {
  try { return JSON.parse(localStorage.getItem(USER_KEY) || "null"); } catch { return null; }
};
export const saveSession = (token, user) => {
  localStorage.setItem(TOKEN_KEY, token);
  localStorage.setItem(USER_KEY, JSON.stringify(user));
};
export const clearSession = () => {
  localStorage.removeItem(TOKEN_KEY);
  localStorage.removeItem(USER_KEY);
};

export async function apiFetch(path, options = {}) {
  const token = getToken();
  const headers = { ...(options.headers || {}) };
  if (token) headers.Authorization = `Bearer ${token}`;
  if (options.body && !(options.body instanceof FormData) && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }
  const resp = await fetch(path, { ...options, headers });
  if (resp.status === 401) {
    clearSession();
    window.dispatchEvent(new Event("mr4-auth-expired"));
    throw new Error("Session expired — please sign in again.");
  }
  if (!resp.ok) {
    let msg = `HTTP ${resp.status}`;
    try { const j = await resp.json(); msg = j.detail || msg; } catch {}
    throw new Error(msg);
  }
  const ct = resp.headers.get("content-type") || "";
  if (ct.includes("application/json")) return resp.json();
  return resp;
}

export async function uploadOCR(docType, businessDate, files) {
  const form = new FormData();
  form.append("doc_type", docType);
  form.append("business_date", businessDate);
  files.forEach((f) => form.append("files", f, f.name));
  try {
    return await apiFetch("/api/ocr/upload", { method: "POST", body: form });
  } catch (err) {
    if (err instanceof TypeError) {
      await enqueueOffline({ kind: "ocr_upload", docType, businessDate, files });
      return { queued_offline: true };
    }
    throw err;
  }
}

export async function saveCloseout(payload) {
  try {
    return await apiFetch("/api/closeout/save", { method: "POST", body: JSON.stringify(payload) });
  } catch (err) {
    if (err instanceof TypeError) {
      await enqueueOffline({ kind: "closeout_save", payload });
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
      if (item.kind === "ocr_upload") {
        const form = new FormData();
        form.append("doc_type", item.docType);
        form.append("business_date", item.businessDate);
        item.files.forEach((f) => form.append("files", f, f.name || "photo.jpg"));
        await apiFetch("/api/ocr/upload", { method: "POST", body: form });
      } else if (item.kind === "closeout_save") {
        await apiFetch("/api/closeout/save", { method: "POST", body: JSON.stringify(item.payload) });
      }
      await removeOffline(item.id);
      sent += 1;
    } catch (err) {
      if (err instanceof TypeError) break; // Still offline
    }
  }
  return { sent, remaining: (await listOffline()).length };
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

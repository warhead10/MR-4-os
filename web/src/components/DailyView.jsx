import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { apiFetch, downloadPrintableSheetPDF, saveCloseout, uploadOCR } from "../lib/api";
import { calcCloseout, calcEntry, fmt, localBusinessDate, parseMoney } from "../lib/calc";
import { compressForUpload } from "../lib/compress";

const DOC_CARDS = [
  { key: "lottery_sheet", icon: "🎟️", label: "Lottery Sheet", hint: "Handwritten 1–80", multi: false },
  { key: "terminal_summary", icon: "🧾", label: "Lotto Summary", hint: "Thermal tape", multi: false },
  { key: "activated_packs", icon: "📦", label: "Activated Packs", hint: "Weekly report", multi: false },
  { key: "gas_report", icon: "⛽", label: "Gas Report", hint: "1–3 photos", multi: true },
  { key: "pos_report", icon: "💳", label: "POS Report", hint: "1–2 photos", multi: true },
  { key: "lottery_inventory", icon: "📊", label: "Lotto Inventory", hint: "3WK/ACT/CON/ORD", multi: false },
  { key: "cigarette_fill", icon: "🚬", label: "Cigs Fill Sheet", hint: "Daily cartons", multi: false },
];

const EMPTY_FORM = {
  taxable_sales: "",
  non_tax_sales: "",
  lotto_net_sales: "",
  gas_tank_sales: "",
  sales_tax: "",
  pos_credit_debit: "",
  offer_tenders_total: "",
  gas_outside_cc: "",
  lottery_payouts: "",
  vendor_cash_paid_out: "",
  vendor_paid_out_note: "",
  notes: "",
};

export default function DailyView({ syncTick, onNotify }) {
  const [date, setDate] = useState(localBusinessDate());
  const [jobs, setJobs] = useState([]);
  const [entries, setEntries] = useState([]);
  const [overrides, setOverrides] = useState([]);
  const [form, setForm] = useState(EMPTY_FORM);
  const [recordMeta, setRecordMeta] = useState(null);
  const [reconcile, setReconcile] = useState(null);
  const [uploading, setUploading] = useState("");
  const [saving, setSaving] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [remoteStale, setRemoteStale] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [photoModal, setPhotoModal] = useState(null);
  const dirtyRef = useRef(false);
  dirtyRef.current = dirty;

  const loadJobs = useCallback(async () => {
    try {
      const list = await apiFetch(`/api/ocr/jobs?business_date=${encodeURIComponent(date)}&limit=30`);
      setJobs(list);
    } catch {}
  }, [date]);

  const loadRecord = useCallback(async (force = false) => {
    if (!force && dirtyRef.current) {
      // NEVER wipe unsaved form or lottery rows on live SSE updates!
      setRemoteStale(true);
      return;
    }
    try {
      const data = await apiFetch(`/api/closeout/records/${encodeURIComponent(date)}`);
      const r = data.record;
      setLoadError("");
      setRecordMeta({ status: r.status, can_edit: r.can_edit, saved_at: r.saved_at, version: r.version });
      setForm({
        taxable_sales: r.taxable_sales ?? "",
        non_tax_sales: r.non_tax_sales ?? "",
        lotto_net_sales: r.lotto_net_sales ?? "",
        gas_tank_sales: r.gas_tank_sales ?? "",
        sales_tax: r.sales_tax ?? "",
        pos_credit_debit: r.pos_credit_debit ?? "",
        offer_tenders_total: r.offer_tenders_total ?? "",
        gas_outside_cc: r.gas_outside_cc ?? "",
        lottery_payouts: r.lottery_payouts ?? "",
        vendor_cash_paid_out: r.vendor_cash_paid_out || "",
        vendor_paid_out_note: r.vendor_paid_out_note || "",
        notes: r.notes || "",
      });
      setEntries((data.lottery_entries || []).map(calcEntry));
      setDirty(false);
      setRemoteStale(false);
    } catch (err) {
      // ONLY treat HTTP 404 as a brand-new blank day — never overwrite on network/500 errors!
      if (err?.status === 404) {
        setLoadError("");
        setRecordMeta(null);
        setForm(EMPTY_FORM);
        setEntries([]);
        setDirty(false);
        setRemoteStale(false);
      } else {
        setLoadError(err?.message || "Could not load this day from server.");
      }
    }
  }, [date]);

  // Changing date resets cleanly
  useEffect(() => {
    setDirty(false);
    setRemoteStale(false);
    loadJobs();
    loadRecord(true);
  }, [date, loadJobs, loadRecord]);

  // SSE ticks refresh OCR queue always, and only reload form if NOT dirty
  useEffect(() => {
    if (syncTick === 0) return;
    loadJobs();
    loadRecord(false);
  }, [syncTick, loadJobs, loadRecord]);

  const scratchTotal = useMemo(
    () => Math.round(entries.reduce((s, e) => s + Number(e.total || 0), 0) * 100) / 100,
    [entries]
  );

  const totals = useMemo(
    () => calcCloseout({ ...form, scratch_lottery_sales: scratchTotal }),
    [form, scratchTotal]
  );

  const locked = Boolean(loadError) || (recordMeta && recordMeta.can_edit === false);

  const setField = (key, value) => {
    setDirty(true);
    setForm((prev) => ({ ...prev, [key]: value }));
  };

  const handleUpload = async (docType, fileList) => {
    const rawFiles = Array.from(fileList || []);
    if (!rawFiles.length) return;
    setUploading(docType);
    try {
      const compressed = await Promise.all(rawFiles.map((f) => compressForUpload(f)));
      const res = await uploadOCR(docType, date, compressed);
      onNotify(res.queued_offline ? "Offline — photo saved & queued (retries every 2m)." : `Queued ${docType} (#${res.job_id})`);
      await loadJobs();
    } catch (err) {
      onNotify(`Upload failed: ${err.message}`, true);
    } finally {
      setUploading("");
    }
  };

  const applyJob = (job) => {
    const p = job.parsed;
    if (!p) return;
    setDirty(true);
    if (job.doc_type === "lottery_sheet") {
      setEntries((p.entries || []).map(calcEntry));
      setOverrides(p.value_overrides || []);
      onNotify(`Loaded ${p.entries?.length || 0} lottery rows.`);
    } else if (job.doc_type === "terminal_summary") {
      setForm((prev) => ({
        ...prev,
        lotto_net_sales: p.drw_gm_net_sales ?? prev.lotto_net_sales,
        lottery_payouts: p.lottery_payouts ?? prev.lottery_payouts,
      }));
      onNotify("Loaded Lotto Net Sales & Payouts (incl. credits).");
    } else if (job.doc_type === "gas_report") {
      setForm((prev) => ({
        ...prev,
        gas_tank_sales: p.tank_total_dollars ?? prev.gas_tank_sales,
        gas_outside_cc: p.outside_cc ?? prev.gas_outside_cc,
      }));
      onNotify("Loaded Gas Tank Total & Outside CC.");
    } else if (job.doc_type === "pos_report") {
      setForm((prev) => ({
        ...prev,
        taxable_sales: p.taxable_sales ?? prev.taxable_sales,
        non_tax_sales: p.non_tax_dept_only ?? prev.non_tax_sales,
        sales_tax: p.sales_tax ?? prev.sales_tax,
        pos_credit_debit: p.credit_debit ?? prev.pos_credit_debit,
        offer_tenders_total: p.offer_tenders_total ?? prev.offer_tenders_total,
      }));
      onNotify("Loaded POS dept Non-Tax, Taxable, Tax, CC & ALL offer tenders.");
    } else if (job.doc_type === "cigarette_fill" && p.vendor_paid_outs?.length) {
      const sum = p.vendor_paid_outs.reduce((s, v) => s + Number(v.amount || 0), 0);
      const note = p.vendor_paid_outs.map((v) => `${v.vendor} $${v.amount}${v.source ? ` (${v.source})` : ""}`).join(", ");
      setForm((prev) => ({ ...prev, vendor_cash_paid_out: sum, vendor_paid_out_note: note }));
      onNotify(`Loaded ${p.total_cartons || 0} cig cartons & paid-out note.`);
    } else {
      onNotify(`Stored ${job.doc_type} data in server history.`);
    }
  };

  const updateRow = (idx, patch) => {
    setDirty(true);
    setEntries((prev) =>
      prev.map((e, i) => {
        if (i !== idx) return e;
        // Clear stale pack_size_used whenever user changes $ value!
        const cleanPatch = patch.value !== undefined && patch.value !== e.value
          ? { ...patch, pack_size_used: null, game_no: null }
          : patch;
        return calcEntry({ ...e, ...cleanPatch });
      })
    );
  };

  const resolveSlash = (idx, mode) => {
    const e = entries[idx];
    const parts = String(e.raw_close || "").split("/").map((s) => Number(s.trim()));
    if (parts.length !== 2 || parts.some(Number.isNaN)) return;
    if (mode === "correction") {
      updateRow(idx, {
        slash_mode: "correction",
        open_val: parts[0],
        close_val: parts[1],
        flags: (e.flags || []).filter((f) => f !== "slash_needs_review"),
      });
    } else {
      updateRow(idx, {
        slash_mode: "dual_pack",
        close_val: parts[0],
        back_close_val: parts[1],
        back_open_val: e.back_open_val ?? 1,
        flags: (e.flags || []).filter((f) => f !== "slash_needs_review"),
      });
    }
  };

  const applyOverridesAndPrint = async () => {
    try {
      const res = await apiFetch("/api/lottery/slots/apply-overrides", {
        method: "POST",
        body: JSON.stringify({ overrides, changed_date: date }),
      });
      setOverrides([]);
      onNotify(`Updated ${res.applied} slot(s). Downloading clean printable sheet PDF…`);
      await downloadPrintableSheetPDF();
    } catch (err) {
      onNotify(err.message, true);
    }
  };

  const runRolloverCheck = async () => {
    try {
      const res = await apiFetch(`/api/closeout/reconcile/${encodeURIComponent(date)}`, {
        method: "POST",
        body: JSON.stringify(entries),
      });
      setReconcile(res);
    } catch (err) {
      onNotify(err.message, true);
    }
  };

  const handleSave = async (saveStatus = "saved") => {
    setSaving(true);
    try {
      const payload = {
        business_date: date,
        status: saveStatus,
        expected_version: recordMeta?.version ?? null,
        taxable_sales: parseMoney(form.taxable_sales),
        non_tax_sales: parseMoney(form.non_tax_sales),
        lotto_net_sales: parseMoney(form.lotto_net_sales),
        scratch_lottery_sales: scratchTotal,
        gas_tank_sales: parseMoney(form.gas_tank_sales),
        sales_tax: parseMoney(form.sales_tax),
        pos_credit_debit: parseMoney(form.pos_credit_debit),
        offer_tenders_total: parseMoney(form.offer_tenders_total),
        gas_outside_cc: parseMoney(form.gas_outside_cc),
        lottery_payouts: parseMoney(form.lottery_payouts),
        vendor_cash_paid_out: parseMoney(form.vendor_cash_paid_out),
        vendor_paid_out_note: form.vendor_paid_out_note || null,
        notes: form.notes || null,
        entries,
      };
      const res = await saveCloseout(payload);
      if (res.queued_offline) {
        onNotify("Server unreachable — saved locally & queued for auto-sync.");
      } else {
        setRecordMeta({ status: res.status, can_edit: res.can_edit, saved_at: res.saved_at, version: res.version });
        setDirty(false);
        setRemoteStale(false);
        onNotify(saveStatus === "draft" ? `Draft saved for ${date}.` : `Saved ${date} closeout (v${res.version})!`);
      }
    } catch (err) {
      if (err?.status === 409) {
        setRemoteStale(true);
        onNotify("Conflict: another device saved a newer version. Review or Reload Server Copy.", true);
      } else {
        onNotify(`Save failed: ${err.message}`, true);
      }
    } finally {
      setSaving(false);
    }
  };

  return (
    <div>
      {/* Sticky Day Header */}
      <div className="card" style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", alignItems: "center", gap: 12 }}>
        <div>
          <div className="field-label" style={{ marginBottom: 4 }}>Business Date (Central Time)</div>
          <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <input className="input mono" type="date" value={date} onChange={(e) => setDate(e.target.value)} style={{ width: 170 }} />
            {recordMeta && (
              <span className={`badge ${locked ? "badge-err" : recordMeta.status === "saved" ? "badge-ok" : "badge-warn"}`}>
                {locked ? "Locked (>24h)" : recordMeta.status}
              </span>
            )}
            {dirty && <span className="badge badge-warn">Unsaved edits</span>}
          </div>
        </div>
        <div style={{ textAlign: "right" }}>
          <div className="kpi-label" style={{ color: "var(--muted)" }}>Cash To Deposit</div>
          <div className="mono" style={{ fontSize: 28, fontWeight: 700, color: totals.cashToDeposit >= 0 ? "var(--green)" : "var(--red)" }}>
            ${fmt(totals.cashToDeposit)}
          </div>
        </div>
      </div>

      {/* Load error guard — prevents overwriting an existing day with a blank form */}
      {loadError && (
        <div className="card" style={{ background: "var(--red-bg)", borderColor: "var(--red)", display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10 }}>
          <span style={{ fontSize: 12, color: "var(--red)" }}>Could not load {date}: {loadError}. Saving is paused so nothing gets overwritten.</span>
          <button className="btn btn-danger btn-sm" onClick={() => loadRecord(true)}>Retry</button>
        </div>
      )}

      {/* Non-destructive remote update notice */}
      {remoteStale && (
        <div className="card" style={{ background: "var(--warn-bg)", borderColor: "var(--accent)", display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10 }}>
          <span style={{ fontSize: 12, color: "var(--accent)" }}>Another device updated {date}. Your unsaved edits were kept safe.</span>
          <button className="btn btn-accent btn-sm" onClick={() => loadRecord(true)}>Reload Server Copy</button>
        </div>
      )}

      {/* Photo Upload Grid */}
      <div className="card">
        <div className="section-title">1. Upload Daily Photos</div>
        <div className="upload-grid">
          {DOC_CARDS.map((c) => (
            <label key={c.key} className="upload-tile">
              <div style={{ fontSize: 17 }}>{c.icon}</div>
              <div style={{ fontSize: 12.5, fontWeight: 600, color: "var(--text)" }}>
                {uploading === c.key ? "Compressing…" : c.label}
              </div>
              <div style={{ fontSize: 10.5, color: "var(--muted)" }}>{c.hint}</div>
              <input
                type="file"
                accept="image/*"
                multiple={c.multi}
                style={{ display: "none" }}
                onChange={(e) => { handleUpload(c.key, e.target.files); e.target.value = ""; }}
              />
            </label>
          ))}
        </div>
      </div>

      {/* OCR Queue with Side-by-Side Photo Viewer */}
      {jobs.length > 0 && (
        <div className="card">
          <div className="section-title">2. OCR Queue ({jobs.length})</div>
          {jobs.map((j) => (
            <div key={j.id} style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", alignItems: "center", gap: 8, padding: "9px 0", borderBottom: "1px solid var(--border)" }}>
              <div style={{ minWidth: 180, flex: 1 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap", fontSize: 13 }}>
                  <strong>{j.doc_type}</strong>
                  <span className={`badge ${j.status === "completed" ? "badge-ok" : j.status === "failed" ? "badge-err" : "badge-warn"}`}>
                    {j.status}
                  </span>
                  {j.checksum_ok === true && <span className="badge badge-ok">Checksum OK</span>}
                  {j.checksum_ok === false && <span className="badge badge-err">Check math</span>}
                </div>
                {j.warnings?.length > 0 && <div style={{ fontSize: 11, color: "var(--accent)", marginTop: 3 }}>{j.warnings[0]}</div>}
                {j.error && <div style={{ fontSize: 11, color: "var(--red)", marginTop: 3 }}>{j.error}</div>}
              </div>
              <div style={{ display: "flex", gap: 6 }}>
                {j.media_urls?.length > 0 && (
                  <button className="btn btn-ghost btn-sm" onClick={() => setPhotoModal({ job: j, idx: 0 })}>
                    Photo{j.media_urls.length > 1 ? ` (${j.media_urls.length})` : ""}
                  </button>
                )}
                {j.parsed && !locked && (
                  <button className="btn btn-accent btn-sm" onClick={() => applyJob(j)}>
                    Use Data
                  </button>
                )}
              </div>
            </div>
          ))}
        </div>
      )}

      {/* Override Banner + Printable Sheet */}
      {overrides.length > 0 && (
        <div className="card" style={{ background: "var(--warn-bg)", borderColor: "var(--accent)" }}>
          <div style={{ fontSize: 12.5, color: "var(--accent)", marginBottom: 10 }}>
            <strong>{overrides.length}</strong> crossed-out Value change(s) detected: {overrides.map((o) => `#${o.slot_no} ($${o.old_value}→$${o.new_value})`).join(", ")}
          </div>
          <button className="btn btn-accent btn-sm" onClick={applyOverridesAndPrint}>
            Update Slots &amp; Download Clean Sheet PDF
          </button>
        </div>
      )}

      {/* Lottery Sheet Review */}
      {entries.length > 0 && (
        <div className="card">
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, marginBottom: 10, flexWrap: "wrap" }}>
            <div className="section-title" style={{ marginBottom: 0 }}>
              3. Lottery Sheet — <span style={{ color: "var(--green)" }}>${fmt(scratchTotal)}</span>
            </div>
            <button className="btn btn-ghost btn-sm" onClick={runRolloverCheck}>Verify Rollovers</button>
          </div>
          {reconcile && (
            <div style={{ marginBottom: 10, fontSize: 12 }}>
              <span className={`badge ${reconcile.verified ? "badge-ok" : "badge-warn"}`}>
                {reconcile.verified ? "Rollovers match Activated Packs" : `${reconcile.activated_count} activated vs ${reconcile.transition_count} sheet transitions`}
              </span>
              {reconcile.mismatches?.map((m, i) => <div key={i} style={{ color: "var(--accent)", marginTop: 4 }}>• {m}</div>)}
            </div>
          )}
          <div style={{ overflowX: "auto" }}>
            <table>
              <thead>
                <tr><th>#</th><th>Val</th><th>Open</th><th>Sh1</th><th>Close</th><th>Packs</th><th>Sold</th><th>Total</th></tr>
              </thead>
              <tbody>
                {entries.map((e, idx) => {
                  const needsSlash = e.flags?.includes("slash_needs_review");
                  const is3Warn = e.flags?.includes("confirm_3_dollar_pack_size_75_or_125");
                  return (
                    <tr key={e.slot_no} style={{ background: needsSlash ? "var(--warn-bg)" : undefined }}>
                      <td style={{ textAlign: "center" }}>{e.slot_no}</td>
                      <td><input className="input mono" disabled={locked} style={{ width: 52, padding: 5, textAlign: "center" }} inputMode="numeric" value={e.value} onChange={(ev) => updateRow(idx, { value: Number(ev.target.value) || 0 })} /></td>
                      <td><input className="input mono" disabled={locked} style={{ width: 48, padding: 5, textAlign: "center" }} inputMode="numeric" value={e.open_val ?? ""} onChange={(ev) => updateRow(idx, { open_val: ev.target.value === "" ? null : Number(ev.target.value) })} /></td>
                      <td><input className="input mono" disabled={locked} style={{ width: 48, padding: 5, textAlign: "center" }} inputMode="numeric" value={e.shift1_val ?? ""} onChange={(ev) => updateRow(idx, { shift1_val: ev.target.value === "" ? null : Number(ev.target.value) })} /></td>
                      <td>
                        {needsSlash ? (
                          <div style={{ display: "flex", gap: 4, alignItems: "center", justifyContent: "center" }}>
                            <span style={{ fontSize: 11, color: "var(--accent)" }}>{e.raw_close}</span>
                            <button className="btn btn-ghost btn-sm" style={{ padding: "2px 6px", fontSize: 10 }} onClick={() => resolveSlash(idx, "correction")}>Fix</button>
                            <button className="btn btn-accent btn-sm" style={{ padding: "2px 6px", fontSize: 10 }} onClick={() => resolveSlash(idx, "dual_pack")}>Dual</button>
                          </div>
                        ) : (
                          <input className="input mono" disabled={locked} style={{ width: 48, padding: 5, textAlign: "center" }} inputMode="numeric" value={e.close_val ?? ""} onChange={(ev) => updateRow(idx, { close_val: ev.target.value === "" ? null : Number(ev.target.value) })} />
                        )}
                      </td>
                      <td><input className="input mono" disabled={locked} style={{ width: 42, padding: 5, textAlign: "center" }} inputMode="numeric" value={e.packs_activated || 0} onChange={(ev) => updateRow(idx, { packs_activated: Number(ev.target.value) || 0 })} /></td>
                      <td style={{ textAlign: "center" }}>{e.sold}{is3Warn ? " ⚠" : ""}</td>
                      <td style={{ textAlign: "right", color: e.total > 0 ? "var(--green)" : "var(--muted)" }}>${fmt(e.total)}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* Closeout Form */}
      <div className="card">
        <div className="section-title">4. Daily Closeout</div>
        <div className="form-grid">
          {[
            ["taxable_sales", "Taxable Sales (POS)"],
            ["non_tax_sales", "Non-Tax Dept ONLY"],
            ["lotto_net_sales", "Lotto Net Sales (Terminal)"],
            ["gas_tank_sales", "Gas Tank Total"],
            ["sales_tax", "Sales Tax (POS)"],
            ["pos_credit_debit", "POS Credit / Debit"],
            ["offer_tenders_total", "Offers (altri/loyal/alpvd)"],
            ["gas_outside_cc", "Gas Outside CC"],
            ["lottery_payouts", "Lottery Payouts + Credits"],
            ["vendor_cash_paid_out", "Vendor Cash Paid Out (opt, −)"],
          ].map(([key, label]) => (
            <label key={key}>
              <span className="field-label">{label}</span>
              <input
                className="input mono"
                disabled={locked}
                inputMode="decimal"
                placeholder="0.00"
                value={form[key]}
                onChange={(e) => setField(key, e.target.value)}
              />
            </label>
          ))}
        </div>

        <div className="kpi-grid">
          <div className="kpi" style={{ background: "var(--blue-bg)" }}>
            <div className="kpi-label" style={{ color: "var(--blue-text)" }}>Total Business</div>
            <div className="kpi-value" style={{ color: "var(--blue-text)" }}>${fmt(totals.totalBusiness)}</div>
          </div>
          <div className="kpi" style={{ background: "var(--red-bg)" }}>
            <div className="kpi-label" style={{ color: "var(--red)" }}>Total CC / Offers</div>
            <div className="kpi-value" style={{ color: "var(--red)" }}>−${fmt(totals.totalCreditCard)}</div>
          </div>
          <div className="kpi" style={{ background: totals.cashToDeposit >= 0 ? "var(--green-bg)" : "var(--red-bg)" }}>
            <div className="kpi-label" style={{ color: totals.cashToDeposit >= 0 ? "var(--green)" : "var(--red)" }}>Cash To Deposit</div>
            <div className="kpi-value" style={{ color: totals.cashToDeposit >= 0 ? "var(--green)" : "var(--red)" }}>${fmt(totals.cashToDeposit)}</div>
          </div>
        </div>

        {!locked && (
          <div style={{ display: "flex", gap: 10, marginTop: 14 }}>
            <button
              className="btn btn-ghost"
              disabled={saving || recordMeta?.status === "saved"}
              onClick={() => handleSave("draft")}
            >
              Save Draft
            </button>
            <button className="btn btn-green" style={{ flex: 1 }} onClick={() => handleSave("saved")} disabled={saving}>
              {saving ? "Saving…" : "Save Day's Record"}
            </button>
          </div>
        )}
      </div>

      {/* Authenticated Original Receipt Photo Modal */}
      {photoModal && (
        <div className="modal-backdrop" onClick={() => setPhotoModal(null)}>
          <div className="modal-card" onClick={(e) => e.stopPropagation()}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 10 }}>
              <div style={{ fontWeight: 700, fontSize: 14 }}>
                {photoModal.job.doc_type} — Photo {photoModal.idx + 1} / {photoModal.job.media_urls.length}
              </div>
              <button className="btn btn-ghost btn-sm" onClick={() => setPhotoModal(null)}>Close</button>
            </div>
            {photoModal.job.media_urls.length > 1 && (
              <div style={{ display: "flex", gap: 6, marginBottom: 10 }}>
                {photoModal.job.media_urls.map((_, i) => (
                  <button
                    key={i}
                    className={`btn btn-sm ${photoModal.idx === i ? "btn-accent" : "btn-ghost"}`}
                    onClick={() => setPhotoModal((m) => ({ ...m, idx: i }))}
                  >
                    Page {i + 1}
                  </button>
                ))}
              </div>
            )}
            <img
              src={photoModal.job.media_urls[photoModal.idx]}
              alt="Receipt"
              style={{ width: "100%", borderRadius: 10, border: "1px solid var(--border)" }}
            />
          </div>
        </div>
      )}
    </div>
  );
}

import { useCallback, useEffect, useMemo, useState } from "react";
import { apiFetch, downloadPrintableSheetPDF, saveCloseout, uploadOCR } from "../lib/api";
import { calcCloseout, calcEntry, fmt, localBusinessDate } from "../lib/calc";
import { compressForUpload } from "../lib/compress";

const DOC_CARDS = [
  { key: "lottery_sheet", label: "Lottery Sheet", hint: "Handwritten 1–80", multi: false },
  { key: "terminal_summary", label: "Lotto Summary", hint: "Thermal tape", multi: false },
  { key: "activated_packs", label: "Activated Packs", hint: "Weekly report", multi: false },
  { key: "gas_report", label: "Gas Report", hint: "1–3 photos", multi: true },
  { key: "pos_report", label: "POS Report", hint: "1–2 photos", multi: true },
  { key: "lottery_inventory", label: "Lotto Inventory", hint: "3WK/ACT/CON/ORD", multi: false },
  { key: "cigarette_fill", label: "Cigs Fill Sheet", hint: "Daily cartons", multi: false },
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
  const [reconcile, setReconcile] = useState(null);
  const [uploading, setUploading] = useState("");
  const [saving, setSaving] = useState(false);

  const loadJobs = useCallback(async () => {
    try {
      const list = await apiFetch(`/api/ocr/jobs?business_date=${encodeURIComponent(date)}&limit=30`);
      setJobs(list);
    } catch {}
  }, [date]);

  const loadRecord = useCallback(async () => {
    try {
      const data = await apiFetch(`/api/closeout/records/${encodeURIComponent(date)}`);
      const r = data.record;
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
    } catch {
      // Fresh day
      setForm(EMPTY_FORM);
      setEntries([]);
    }
  }, [date]);

  useEffect(() => {
    loadJobs();
    loadRecord();
  }, [loadJobs, loadRecord, syncTick]);

  const scratchTotal = useMemo(
    () => Math.round(entries.reduce((s, e) => s + Number(e.total || 0), 0) * 100) / 100,
    [entries]
  );

  const totals = useMemo(
    () => calcCloseout({ ...form, scratch_lottery_sales: scratchTotal }),
    [form, scratchTotal]
  );

  const handleUpload = async (docType, fileList) => {
    const rawFiles = Array.from(fileList || []);
    if (!rawFiles.length) return;
    setUploading(docType);
    try {
      const compressed = await Promise.all(rawFiles.map((f) => compressForUpload(f)));
      const res = await uploadOCR(docType, date, compressed);
      onNotify(res.queued_offline ? "Offline — photo saved & will retry automatically (every 2m)." : `Queued ${docType} for OCR (#${res.job_id})`);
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
      onNotify(`Loaded ${p.total_cartons || 0} cig cartons & paid-out note: ${note}`);
    } else {
      onNotify(`Stored ${job.doc_type} data in server history.`);
    }
  };

  const updateRow = (idx, patch) => {
    setEntries((prev) => prev.map((e, i) => (i === idx ? calcEntry({ ...e, ...patch }) : e)));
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

  const handleSave = async () => {
    setSaving(true);
    try {
      const payload = {
        business_date: date,
        status: "saved",
        taxable_sales: Number(form.taxable_sales || 0),
        non_tax_sales: Number(form.non_tax_sales || 0),
        lotto_net_sales: Number(form.lotto_net_sales || 0),
        scratch_lottery_sales: scratchTotal,
        gas_tank_sales: Number(form.gas_tank_sales || 0),
        sales_tax: Number(form.sales_tax || 0),
        pos_credit_debit: Number(form.pos_credit_debit || 0),
        offer_tenders_total: Number(form.offer_tenders_total || 0),
        gas_outside_cc: Number(form.gas_outside_cc || 0),
        lottery_payouts: Number(form.lottery_payouts || 0),
        vendor_cash_paid_out: Number(form.vendor_cash_paid_out || 0),
        vendor_paid_out_note: form.vendor_paid_out_note || null,
        notes: form.notes || null,
        entries,
      };
      const res = await saveCloseout(payload);
      onNotify(res.queued_offline ? "Offline — closeout saved locally & will sync automatically." : `Saved ${date} closeout!`);
    } catch (err) {
      onNotify(`Save failed: ${err.message}`, true);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div>
      <div className="card" style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10 }}>
        <div>
          <div style={{ fontSize: 11, color: "var(--muted)" }}>BUSINESS DATE (CT)</div>
          <input className="input" type="date" value={date} onChange={(e) => setDate(e.target.value)} style={{ width: 170, marginTop: 4 }} />
        </div>
        <div style={{ textAlign: "right" }}>
          <div style={{ fontSize: 11, color: "var(--muted)" }}>CASH TO DEPOSIT</div>
          <div style={{ fontSize: 26, fontWeight: 700, color: totals.cashToDeposit >= 0 ? "var(--green)" : "var(--red)" }}>
            ${fmt(totals.cashToDeposit)}
          </div>
        </div>
      </div>

      {/* Photo Upload Grid */}
      <div className="card">
        <div style={{ fontSize: 11, color: "var(--accent)", marginBottom: 10, fontWeight: 700 }}>UPLOAD DAILY PHOTOS (AUTO-QUEUED TO SWEETCHILLI)</div>
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(150px, 1fr))", gap: 8 }}>
          {DOC_CARDS.map((c) => (
            <label key={c.key} className="btn btn-ghost" style={{ display: "block", textAlign: "left", padding: 10 }}>
              <div style={{ fontSize: 12, color: "var(--text)" }}>{uploading === c.key ? "Uploading…" : c.label}</div>
              <div style={{ fontSize: 10, color: "var(--muted)", marginTop: 2 }}>{c.hint}</div>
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

      {/* OCR Queue */}
      {jobs.length > 0 && (
        <div className="card">
          <div style={{ fontSize: 11, color: "var(--accent)", marginBottom: 8, fontWeight: 700 }}>OCR QUEUE ({jobs.length})</div>
          {jobs.map((j) => (
            <div key={j.id} style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, padding: "7px 0", borderBottom: "1px solid var(--border)" }}>
              <div>
                <div style={{ fontSize: 12 }}>
                  <strong>{j.doc_type}</strong>{" "}
                  <span className={`badge ${j.status === "completed" ? "badge-ok" : j.status === "failed" ? "badge-err" : "badge-warn"}`}>
                    {j.status}
                  </span>
                  {j.checksum_ok === true && <span className="badge badge-ok" style={{ marginLeft: 4 }}>checksum OK</span>}
                  {j.checksum_ok === false && <span className="badge badge-err" style={{ marginLeft: 4 }}>check math</span>}
                </div>
                {j.warnings?.length > 0 && <div style={{ fontSize: 10, color: "var(--accent)", marginTop: 2 }}>{j.warnings[0]}</div>}
                {j.error && <div style={{ fontSize: 10, color: "var(--red)", marginTop: 2 }}>{j.error}</div>}
              </div>
              {j.parsed && (
                <button className="btn btn-accent" style={{ padding: "6px 10px", fontSize: 11 }} onClick={() => applyJob(j)}>
                  USE
                </button>
              )}
            </div>
          ))}
        </div>
      )}

      {/* Override Banner + Printable Sheet */}
      {overrides.length > 0 && (
        <div className="card" style={{ background: "var(--warn-bg)", borderColor: "var(--accent)" }}>
          <div style={{ fontSize: 12, color: "var(--accent)", marginBottom: 8 }}>
            {overrides.length} crossed-out Value change(s) detected: {overrides.map((o) => `#${o.slot_no} ($${o.old_value}→$${o.new_value})`).join(", ")}
          </div>
          <button className="btn btn-accent" onClick={applyOverridesAndPrint}>
            UPDATE SLOTS & DOWNLOAD CLEAN SHEET PDF
          </button>
        </div>
      )}

      {/* Lottery Sheet Review */}
      {entries.length > 0 && (
        <div className="card">
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8 }}>
            <div style={{ fontSize: 11, color: "var(--accent)", fontWeight: 700 }}>
              LOTTERY REVIEW — SCRATCH TOTAL: <span style={{ color: "var(--green)" }}>${fmt(scratchTotal)}</span>
            </div>
            <button className="btn btn-ghost" style={{ padding: "5px 10px", fontSize: 11 }} onClick={runRolloverCheck}>
              VERIFY ROLLOVERS
            </button>
          </div>
          {reconcile && (
            <div style={{ marginBottom: 8, fontSize: 11 }}>
              <span className={`badge ${reconcile.verified ? "badge-ok" : "badge-warn"}`}>
                {reconcile.verified ? "Rollovers match Activated Packs" : `${reconcile.activated_count} activated vs ${reconcile.transition_count} sheet transitions`}
              </span>
              {reconcile.mismatches?.map((m, i) => <div key={i} style={{ color: "var(--accent)", marginTop: 3 }}>• {m}</div>)}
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
                      <td><input className="input" style={{ width: 48, padding: 4, textAlign: "center" }} inputMode="numeric" value={e.value} onChange={(ev) => updateRow(idx, { value: Number(ev.target.value) || 0 })} /></td>
                      <td><input className="input" style={{ width: 44, padding: 4, textAlign: "center" }} inputMode="numeric" value={e.open_val ?? ""} onChange={(ev) => updateRow(idx, { open_val: ev.target.value === "" ? null : Number(ev.target.value) })} /></td>
                      <td><input className="input" style={{ width: 44, padding: 4, textAlign: "center" }} inputMode="numeric" value={e.shift1_val ?? ""} onChange={(ev) => updateRow(idx, { shift1_val: ev.target.value === "" ? null : Number(ev.target.value) })} /></td>
                      <td>
                        {needsSlash ? (
                          <div style={{ display: "flex", gap: 3, alignItems: "center" }}>
                            <span style={{ fontSize: 10, color: "var(--accent)" }}>{e.raw_close}</span>
                            <button className="btn btn-ghost" style={{ padding: "2px 5px", fontSize: 9 }} onClick={() => resolveSlash(idx, "correction")}>Fix</button>
                            <button className="btn btn-accent" style={{ padding: "2px 5px", fontSize: 9 }} onClick={() => resolveSlash(idx, "dual_pack")}>Dual</button>
                          </div>
                        ) : (
                          <input className="input" style={{ width: 44, padding: 4, textAlign: "center" }} inputMode="numeric" value={e.close_val ?? ""} onChange={(ev) => updateRow(idx, { close_val: ev.target.value === "" ? null : Number(ev.target.value) })} />
                        )}
                      </td>
                      <td><input className="input" style={{ width: 38, padding: 4, textAlign: "center" }} inputMode="numeric" value={e.packs_activated || 0} onChange={(ev) => updateRow(idx, { packs_activated: Number(ev.target.value) || 0 })} /></td>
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
        <div style={{ fontSize: 11, color: "var(--accent)", marginBottom: 10, fontWeight: 700 }}>DAILY CLOSEOUT</div>
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8 }}>
          {[
            ["taxable_sales", "Taxable Sales (POS)"],
            ["non_tax_sales", "Non-Tax Dept ONLY ($123)"],
            ["lotto_net_sales", "Lotto Net Sales (Terminal)"],
            ["gas_tank_sales", "Gas Tank Total"],
            ["sales_tax", "Sales Tax (POS)"],
            ["pos_credit_debit", "POS Credit/Debit"],
            ["offer_tenders_total", "Offers (altri/loyal/alpvd)"],
            ["gas_outside_cc", "Gas Outside CC"],
            ["lottery_payouts", "Lottery Payouts + Credits"],
            ["vendor_cash_paid_out", "Vendor Cash Paid Out (opt)"],
          ].map(([key, label]) => (
            <label key={key} style={{ display: "grid", gap: 3 }}>
              <span style={{ fontSize: 10, color: "var(--dim)" }}>{label}</span>
              <input
                className="input"
                inputMode="decimal"
                placeholder="0.00"
                value={form[key]}
                onChange={(e) => setForm((prev) => ({ ...prev, [key]: e.target.value }))}
              />
            </label>
          ))}
        </div>
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr 1fr", gap: 8, marginTop: 12 }}>
          <div style={{ background: "var(--blue-bg)", padding: 10, borderRadius: 8 }}>
            <div style={{ fontSize: 10, color: "var(--blue-text)" }}>TOTAL BUSINESS</div>
            <div style={{ fontSize: 16, fontWeight: 700, color: "var(--blue-text)" }}>${fmt(totals.totalBusiness)}</div>
          </div>
          <div style={{ background: "var(--red-bg)", padding: 10, borderRadius: 8 }}>
            <div style={{ fontSize: 10, color: "var(--red)" }}>TOTAL CC / OFFERS</div>
            <div style={{ fontSize: 16, fontWeight: 700, color: "var(--red)" }}>−${fmt(totals.totalCreditCard)}</div>
          </div>
          <div style={{ background: totals.cashToDeposit >= 0 ? "var(--green-bg)" : "var(--red-bg)", padding: 10, borderRadius: 8 }}>
            <div style={{ fontSize: 10, color: totals.cashToDeposit >= 0 ? "var(--green)" : "var(--red)" }}>CASH TO DEPOSIT</div>
            <div style={{ fontSize: 16, fontWeight: 700, color: totals.cashToDeposit >= 0 ? "var(--green)" : "var(--red)" }}>${fmt(totals.cashToDeposit)}</div>
          </div>
        </div>
        <button className="btn btn-green" style={{ width: "100%", marginTop: 12 }} onClick={handleSave} disabled={saving}>
          {saving ? "SAVING…" : "SAVE DAY'S RECORD"}
        </button>
      </div>
    </div>
  );
}

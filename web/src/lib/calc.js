// Store-timezone math helpers mirroring server/app/utils/calc.py

export const DEFAULT_MAX = { 100: 15, 50: 20, 30: 25, 20: 25, 10: 50, 5: 75, 3: 125, 2: 125, 1: 150 };

// Strip commas / currency symbols before parsing (fixes parseFloat("1,234.50") === 1 bug!)
export function parseMoney(val) {
  if (val === null || val === undefined || val === "") return 0;
  const cleaned = String(val).replace(/[$,\s]/g, "");
  const n = Number(cleaned);
  return Number.isFinite(n) ? n : 0;
}

export const fmt = (v) =>
  parseMoney(v).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

export function localBusinessDate(cutoffHour = 4) {
  const now = new Date();
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "America/Chicago",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    hour12: false,
  }).formatToParts(now);
  const get = (t) => Number(parts.find((p) => p.type === t)?.value || 0);
  const d = new Date(Date.UTC(get("year"), get("month") - 1, get("day"), get("hour")));
  if (get("hour") < cutoffHour) d.setUTCDate(d.getUTCDate() - 1);
  return d.toISOString().slice(0, 10);
}

export function calcEntry(entry) {
  const val = Number(entry.value || 0);
  const maxC = Number(entry.pack_size_used || DEFAULT_MAX[val] || 0);
  if (entry.raw_close && !entry.slash_mode) {
    return { ...entry, sold: 0, total: 0 };
  }
  if (entry.slash_mode === "dual_pack") {
    const frontEnd = entry.close_val ?? entry.shift1_val;
    const backEnd = entry.back_close_val;
    const frontSold =
      frontEnd != null && entry.open_val != null
        ? Math.max(0, frontEnd >= entry.open_val ? frontEnd - entry.open_val : maxC - entry.open_val + frontEnd)
        : 0;
    const backSold =
      backEnd != null && entry.back_open_val != null
        ? Math.max(0, backEnd >= entry.back_open_val ? backEnd - entry.back_open_val : maxC - entry.back_open_val + backEnd)
        : 0;
    const sold = frontSold + backSold;
    return { ...entry, sold, total: Math.round(sold * val * 100) / 100 };
  }
  const endVal = entry.close_val ?? entry.shift1_val;
  if (endVal == null || val <= 0) return { ...entry, sold: 0, total: 0 };
  const o = Number(entry.open_val ?? 0);
  const e = Number(endVal);
  const p = Number(entry.packs_activated || 0);
  let sold = 0;
  if (p > 0) sold = maxC - o + maxC * (p - 1) + e;
  else if (e >= o) sold = e - o;
  else sold = maxC - o + e;
  sold = Math.max(0, sold);
  return { ...entry, sold, total: Math.round(sold * val * 100) / 100 };
}

export function calcCloseout(f) {
  const n = parseMoney;
  const totalCreditCard = Math.round((n(f.pos_credit_debit) + n(f.offer_tenders_total) + n(f.gas_outside_cc)) * 100) / 100;
  const totalBusiness = Math.round(
    (n(f.taxable_sales) + n(f.non_tax_sales) + n(f.lotto_net_sales) + n(f.scratch_lottery_sales) + n(f.gas_tank_sales) + n(f.sales_tax)) * 100
  ) / 100;
  const cashToDeposit = Math.round((totalBusiness - totalCreditCard - n(f.lottery_payouts) - n(f.vendor_cash_paid_out)) * 100) / 100;
  return { totalCreditCard, totalBusiness, cashToDeposit };
}

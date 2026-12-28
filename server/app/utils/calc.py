"""Pure domain calculations & receipt self-check checksums.

All formulas here mirror the locked Mr4 Mart OS specification.
"""
from __future__ import annotations

from typing import Any

# Fallback ONLY when a slot has no linked game_no in lottery_games.
# Always prefer lottery_games.pack_size (e.g. $3 games vary between 75 and 125!).
DEFAULT_MAX_COUNTER: dict[int, int] = {
    100: 15,
    50: 20,
    30: 25,
    20: 25,
    10: 50,
    5: 75,
    3: 125,
    2: 125,
    1: 150,
}


def r2(val: float | int | None) -> float:
    return round(float(val or 0.0), 2)


def calc_sold(
    open_val: int | None,
    end_val: int,
    face_value: int,
    packs_activated: int = 0,
    pack_size_override: int | None = None,
) -> tuple[int, int, list[str]]:
    """Compute tickets sold, pack size used, and any validation flags."""
    flags: list[str] = []
    max_c = pack_size_override or DEFAULT_MAX_COUNTER.get(int(face_value or 0), 0)

    if int(face_value or 0) == 3 and not pack_size_override:
        flags.append("confirm_3_dollar_pack_size_75_or_125")

    o = int(open_val) if open_val is not None else 0
    e = int(end_val)
    p = int(packs_activated or 0)

    if max_c and e > max_c:
        flags.append("end_exceeds_pack_size")
    if max_c and open_val is not None and o > max_c:
        flags.append("open_exceeds_pack_size")

    if p > 0:
        sold = (max_c - o) + (max_c * (p - 1)) + e
    elif e >= o:
        sold = e - o
    else:
        # Rollover (close < open)
        sold = (max_c - o) + e
        flags.append("rollover_detected")

    if sold < 0:
        flags.append("negative_sold")
        sold = 0

    return sold, max_c, flags


def calc_lottery_payouts(
    drw_gm_cashes: float = 0.0,
    scratch_cashes: float = 0.0,
    drw_gm_credit: float = 0.0,
    scratch_credit: float = 0.0,
    stolen_tkt_credit: float = 0.0,
    other_credits: float = 0.0,
) -> float:
    """Locked rule: Cashes + ALL credit lines on the Texas Lottery terminal summary."""
    return r2(
        abs(drw_gm_cashes)
        + abs(scratch_cashes)
        + abs(drw_gm_credit)
        + abs(scratch_credit)
        + abs(stolen_tkt_credit)
        + abs(other_credits)
    )


def calc_closeout(
    *,
    taxable_sales: float,
    non_tax_sales: float,
    lotto_net_sales: float,
    scratch_lottery_sales: float,
    gas_tank_sales: float,
    sales_tax: float,
    pos_credit_debit: float,
    offer_tenders_total: float,
    gas_outside_cc: float,
    lottery_payouts: float,
    vendor_cash_paid_out: float = 0.0,
) -> dict[str, float]:
    """Locked Mr4 Mart OS closeout calculation (zero double-counting)."""
    total_lottery = r2(scratch_lottery_sales + lotto_net_sales)
    total_credit_card = r2(pos_credit_debit + offer_tenders_total + gas_outside_cc)
    total_business = r2(
        taxable_sales
        + non_tax_sales
        + lotto_net_sales
        + scratch_lottery_sales
        + gas_tank_sales
        + sales_tax
    )
    cash_to_deposit = r2(total_business - total_credit_card - lottery_payouts - vendor_cash_paid_out)
    return {
        "total_lottery_and_lotto": total_lottery,
        "total_credit_card": total_credit_card,
        "total_business": total_business,
        "cash_to_deposit": cash_to_deposit,
    }


def check_terminal_summary_checksum(data: dict[str, Any], tol: float = 0.02) -> tuple[bool, float]:
    """Verify Texas Lottery summary:
    net - drw_cash - scratch_cash - drw_credit - scratch_credit - stolen_credit - other_credit
        + settlements - commissions + adjustments == balance
    """
    payouts = calc_lottery_payouts(
        drw_gm_cashes=float(data.get("drw_gm_cashes") or 0),
        scratch_cashes=float(data.get("scratch_cashes") or 0),
        drw_gm_credit=float(data.get("drw_gm_credit") or 0),
        scratch_credit=float(data.get("scratch_credit") or 0),
        stolen_tkt_credit=float(data.get("stolen_tkt_credit") or 0),
        other_credits=float(data.get("other_credits") or 0),
    )
    expected = r2(
        float(data.get("drw_gm_net_sales") or 0)
        - payouts
        + float(data.get("settlements") or 0)
        - abs(float(data.get("commissions") or 0))
        + float(data.get("adjustments") or 0)
    )
    reported = r2(data.get("balance") or 0)
    diff = r2(expected - reported)
    return abs(diff) <= tol, diff


def check_gas_report_checksum(data: dict[str, Any], tol: float = 0.02) -> tuple[bool, dict[str, float]]:
    """Verify Outside CC + Cash == Tank Total Dollars (and Tier/PR if present)."""
    tank_total = r2(data.get("tank_total_dollars") or 0)
    cc = r2(data.get("outside_cc") or 0)
    cash = r2(data.get("cash") or 0)
    mop_diff = r2((cc + cash) - tank_total)
    ok = abs(mop_diff) <= tol
    diffs: dict[str, float] = {"mop_vs_tank_diff": mop_diff}
    if data.get("tier_total_dollars") is not None:
        tier_diff = r2(float(data["tier_total_dollars"]) - tank_total)
        diffs["tier_vs_tank_diff"] = tier_diff
        ok = ok and abs(tier_diff) <= tol
    return ok, diffs


def check_pos_report_checksum(data: dict[str, Any], tol: float = 0.02) -> tuple[bool, dict[str, float]]:
    """Verify POS sales sum & tenders sum both match Gross Sales."""
    gross = r2(data.get("gross_sales") or 0)
    sales_sum = r2(
        float(data.get("taxable_sales") or 0)
        + float(data.get("taxable_other_sales") or 0)
        + float(data.get("sales_tax") or 0)
        + float(data.get("non_tax_product_line") or 0)
        + float(data.get("other_sales_general") or 0)
    )
    offer_sum = r2(sum(float(v or 0) for v in (data.get("offer_tenders") or {}).values()))
    tender_sum = r2(
        float(data.get("cash") or 0)
        + float(data.get("check") or 0)
        + float(data.get("credit_debit") or 0)
        + float(data.get("coupon") or 0)
        + offer_sum
    )
    sales_diff = r2(sales_sum - gross)
    tender_diff = r2(tender_sum - gross)
    ok = abs(sales_diff) <= tol and abs(tender_diff) <= tol
    return ok, {"sales_vs_gross_diff": sales_diff, "tenders_vs_gross_diff": tender_diff}

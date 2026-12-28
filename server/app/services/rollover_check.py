"""4-state rollover verification comparing daily lottery sheet vs Activated Pack Report."""
from __future__ import annotations

from typing import Any

from app.db import get_db


def verify_rollovers_for_date(business_date: str, entries: list[dict[str, Any]]) -> dict[str, Any]:
    with get_db() as conn:
        acts = conn.execute(
            """SELECT a.game_no, a.pack_no, a.game_pack_key, a.activated_date, a.matched_slot_no,
                      g.name AS game_name, g.value AS game_value, g.pack_size
               FROM lottery_pack_activations a
               LEFT JOIN lottery_games g ON g.game_no = a.game_no
               WHERE a.activated_date = ?
               ORDER BY a.id ASC""",
            (business_date,),
        ).fetchall()
    activations = [dict(a) for a in acts]

    transitions = [
        e
        for e in entries
        if "rollover_detected" in (e.get("flags") or [])
        or "dash_open_defaulted_to_1" in (e.get("flags") or [])
        or int(e.get("packs_activated") or 0) > 0
    ]

    act_by_val: dict[int, int] = {}
    for a in activations:
        v = int(a.get("game_value") or 0)
        act_by_val[v] = act_by_val.get(v, 0) + 1

    trans_by_val: dict[int, int] = {}
    for e in transitions:
        v = int(e.get("value") or 0)
        trans_by_val[v] = trans_by_val.get(v, 0) + 1

    mismatches: list[str] = []
    all_vals = sorted(set(act_by_val.keys()) | set(trans_by_val.keys()), reverse=True)
    for v in all_vals:
        if v == 0:
            a_unknown = act_by_val.get(0, 0)
            t_unknown = trans_by_val.get(0, 0)
            if a_unknown > 0:
                mismatches.append(f"{a_unknown} activated pack(s) have unknown $ value — lookup Game # first.")
            if t_unknown > 0:
                mismatches.append(f"{t_unknown} rollover/new-pack row(s) on sheet have $0 value — enter ticket Value.")
            continue
        a_cnt = act_by_val.get(v, 0)
        t_cnt = trans_by_val.get(v, 0)
        if a_cnt != t_cnt:
            mismatches.append(f"${v}: {a_cnt} activated pack(s) on terminal vs {t_cnt} rollover/new-pack row(s) on sheet.")

    return {
        "business_date": business_date,
        "activated_count": len(activations),
        "transition_count": len(transitions),
        "verified": len(mismatches) == 0 and (len(activations) == len(transitions)),
        "mismatches": mismatches,
        "activations": activations,
        "transitions": [{"slot_no": e["slot_no"], "value": e["value"], "flags": e.get("flags", [])} for e in transitions],
    }

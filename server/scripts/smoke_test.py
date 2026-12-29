#!/usr/bin/env python3
"""Zero-external-call smoke test verifying Phase 1 core on sweetchilli.

Tests:
  - SQLite WAL schema initialization, 80 seeded lottery slots, 6 seeded vendors
  - Auth PBKDF2 hashing + verify + JWT roundtrip
  - Store-timezone business date (12:02 AM CT -> prior day!)
  - Lottery calcSold (normal, rollover, activated pack, $3 75 vs 125 override!)
  - Exact 12/19/2026 sample receipt checksums (Terminal, Gas, POS)
  - Exact locked Closeout formula (zero double-counting!)
  - Online SQLite backup
"""
from __future__ import annotations

import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["DATA_DIR"] = tmp
        os.environ["JWT_SECRET"] = "smoke-test-secret-0123456789abcdef"
        # Isolate smoke test from any production .env values
        os.environ["COOKIE_SECURE"] = "false"
        os.environ["CORS_ORIGINS"] = "[]"
        os.environ["SETUP_TOKEN"] = "test-setup-token-xyz"
        os.environ["ALLOW_OPEN_SETUP"] = "false"
        os.environ["AUTH_MAX_ATTEMPTS"] = "5"

        from app.auth import create_token, hash_pin, verify_pin
        from app.db import get_db, init_db
        from app.services.backup import backup_database
        from app.utils.calc import (
            calc_closeout,
            calc_lottery_payouts,
            calc_sold,
            check_gas_report_checksum,
            check_pos_report_checksum,
            check_terminal_summary_checksum,
        )
        from app.utils.dates import current_business_date

        # 1. Init DB & seed checks
        init_db()
        with get_db() as conn:
            slots = conn.execute("SELECT COUNT(*) AS c FROM lottery_slots").fetchone()["c"]
            vendors = conn.execute("SELECT name FROM vendors ORDER BY name").fetchall()
            vendor_names = {r["name"] for r in vendors}
        assert slots == 80, f"Expected 80 seeded slots, got {slots}"
        assert {"Andrews", "Ben E. Keith", "Dr Pepper", "Pepsi", "Coca-Cola", "Everfresh"} <= vendor_names
        print("[OK] DB schema initialized, 80 slots & 6 vendors seeded.")

        # 2. Auth roundtrip (v2 tuple token + ttl)
        ph = hash_pin("482199")
        assert verify_pin("482199", ph) and not verify_pin("000000", ph)
        tok, ttl = create_token(1, "owner", "owner", remember=True)
        assert isinstance(tok, str) and len(tok) > 20 and ttl == 30 * 86400
        print("[OK] Auth PBKDF2 + JWT (v2 remember-device) working.")

        # 3. Midnight business date rollover + strict validator
        from app.utils.dates import validate_business_date
        late_dt = datetime(2026, 12, 20, 0, 2, 24, tzinfo=ZoneInfo("America/Chicago"))
        assert current_business_date(late_dt) == "2026-12-19"
        noon_dt = datetime(2026, 12, 20, 12, 0, 0, tzinfo=ZoneInfo("America/Chicago"))
        assert current_business_date(noon_dt) == "2026-12-20"
        assert validate_business_date("2026-12-21") == "2026-12-21"
        try:
            validate_business_date("banana")
            raise AssertionError("Expected ValueError for 'banana'")
        except ValueError:
            pass
        print("[OK] Business date cutoff & strict YYYY-MM-DD validator working.")

        # 4. Lottery calcSold including $3 pack size 75 vs 125
        sold, max_c, flags = calc_sold(open_val=48, end_val=8, face_value=10)
        assert sold == 10 and max_c == 50 and "rollover_detected" in flags
        sold3_75, max3_75, flags3_75 = calc_sold(open_val=70, end_val=5, face_value=3, pack_size_override=75)
        assert sold3_75 == 10 and max3_75 == 75 and "confirm_3_dollar_pack_size_75_or_125" not in flags3_75
        _, _, flags3_unlinked = calc_sold(open_val=10, end_val=15, face_value=3)
        assert "confirm_3_dollar_pack_size_75_or_125" in flags3_unlinked
        # Zero is real!
        sold_zero, _, _ = calc_sold(open_val=0, end_val=5, face_value=20)
        assert sold_zero == 5
        print("[OK] Lottery calcSold + $3 per-game pack_size override working.")

        # 5. Terminal summary checksum (IMG_9676.HEIC)
        term = {
            "drw_gm_net_sales": 372.00,
            "drw_gm_cashes": 37.00,
            "scratch_cashes": 2642.00,
            "drw_gm_credit": 1.00,
            "scratch_credit": 0.00,
            "stolen_tkt_credit": 0.00,
            "settlements": 1375.00,
            "commissions": 87.35,
            "adjustments": 0.00,
            "balance": -1020.35,
        }
        t_ok, t_diff = check_terminal_summary_checksum(term)
        assert t_ok, f"Terminal checksum failed: diff={t_diff}"
        payouts = calc_lottery_payouts(
            drw_gm_cashes=37.00,
            scratch_cashes=2642.00,
            drw_gm_credit=1.00,
        )
        assert payouts == 2680.00
        print("[OK] Terminal summary checksum & payouts ($2,680.00) exact.")

        # 6. Gas report checksum (IMG_9677 + IMG_9678)
        g_ok, g_diffs = check_gas_report_checksum(
            {"tank_total_dollars": 981.78, "outside_cc": 116.62, "cash": 865.16, "tier_total_dollars": 981.78}
        )
        assert g_ok, f"Gas checksum failed: {g_diffs}"
        print("[OK] Gas report checksum exact.")

        # 7. POS report checksum (IMG_9679 + IMG_9680)
        p_ok, p_diffs = check_pos_report_checksum(
            {
                "taxable_sales": 1582.35,
                "taxable_other_sales": 0.00,
                "sales_tax": 130.58,
                "non_tax_product_line": 3525.34,
                "other_sales_general": 3.79,
                "gross_sales": 5242.06,
                "cash": 2895.77,
                "check": 0.00,
                "credit_debit": 2325.84,
                "coupon": 0.00,
                "offer_tenders": {"altri": 14.30, "loyal": 4.40, "alpvd": 1.75},
            }
        )
        assert p_ok, f"POS checksum failed: {p_diffs}"
        print("[OK] POS report checksum exact.")

        # 8. Closeout math (using dept-only Non-Tax $123.34 — NO double counting!)
        res = calc_closeout(
            taxable_sales=1582.35,
            non_tax_sales=123.34,
            lotto_net_sales=372.00,
            scratch_lottery_sales=1000.00,  # placeholder for smoke test
            gas_tank_sales=981.78,
            sales_tax=130.58,
            pos_credit_debit=2325.84,
            offer_tenders_total=20.45,
            gas_outside_cc=116.62,
            lottery_payouts=2680.00,
        )
        assert res["total_credit_card"] == 2462.91
        assert res["total_business"] == 4190.05
        assert res["cash_to_deposit"] == -952.86
        # Verify optional vendor cash paid out subtracts from Cash to Deposit (e.g. Fellfree $432)
        res_po = calc_closeout(
            taxable_sales=1582.35, non_tax_sales=123.34, lotto_net_sales=372.00,
            scratch_lottery_sales=1000.00, gas_tank_sales=981.78, sales_tax=130.58,
            pos_credit_debit=2325.84, offer_tenders_total=20.45, gas_outside_cc=116.62,
            lottery_payouts=2680.00, vendor_cash_paid_out=432.00,
        )
        assert res_po["cash_to_deposit"] == -1384.86
        print("[OK] Closeout formula exact (incl. optional vendor cash paid out).")

        # 9. Verify all 7 OCR handlers register cleanly
        from app.ocr.handlers import HANDLERS, register_default_handlers
        HANDLERS.clear()
        register_default_handlers()
        expected_handlers = {
            "lottery_sheet", "terminal_summary", "activated_packs",
            "lottery_inventory", "gas_report", "pos_report", "cigarette_fill",
        }
        assert expected_handlers <= set(HANDLERS.keys()), f"Missing handlers: {expected_handlers - set(HANDLERS.keys())}"
        print(f"[OK] All {len(expected_handlers)} OCR plugin handlers registered.")

        # 10. Printable lottery sheet PDF generator (reportlab)
        from app.services.pdf_sheet import generate_printable_lottery_sheet_pdf
        pdf_bytes = generate_printable_lottery_sheet_pdf()
        assert pdf_bytes.startswith(b"%PDF") and len(pdf_bytes) > 1000
        print(f"[OK] Printable lottery sheet PDF generated ({len(pdf_bytes)} bytes).")

        # 11. Safe online SQLite backup
        bak = backup_database()
        assert bak.exists() and bak.stat().st_size > 0
        print(f"[OK] Online SQLite backup verified ({bak.stat().st_size} bytes).")

        # 12. 12/21/2026 real receipt checksums (IMG_9726, IMG_9729/30, IMG_9731)
        assert check_terminal_summary_checksum({
            "drw_gm_net_sales": 341.00, "drw_gm_cashes": 18.00, "scratch_cashes": 2492.00,
            "drw_gm_credit": 18.00, "scratch_credit": 0.00, "stolen_tkt_credit": 0.00,
            "settlements": 4375.00, "commissions": 235.80, "adjustments": 0.00, "balance": 1952.20,
        })[0]
        assert check_gas_report_checksum({
            "tank_total_dollars": 952.39, "outside_cc": 552.81, "cash": 399.58, "tier_total_dollars": 952.39,
        })[0]
        assert check_pos_report_checksum({
            "taxable_sales": 1663.94, "taxable_other_sales": 0.00, "sales_tax": 137.27,
            "non_tax_product_line": 4703.29, "other_sales_general": 0.00, "gross_sales": 6504.50,
            "cash": 4235.31, "check": 0.00, "credit_debit": 2221.04, "coupon": 0.00,
            "offer_tenders": {"altri": 32.25, "loyal": 10.40, "alpvd": 5.50},
        })[0]
        print("[OK] 12/21/2026 real receipt checksums verified to the penny.")

        # 13. Rollover check with $0 transition row must NOT crash (no KeyError 500!)
        from app.services.rollover_check import verify_rollovers_for_date
        rc = verify_rollovers_for_date("2026-12-21", [{"slot_no": 12, "value": 0, "flags": ["rollover_detected"]}])
        assert not rc["verified"] and any("$0" in m for m in rc["mismatches"])
        print("[OK] Rollover check handles $0 rows safely.")

        # 14. FastAPI security regression checks (path traversal, 404, auth lockout, bad date, lock bypass)
        from fastapi.testclient import TestClient
        from app.auth import reset_rate_limiter
        from app.main import app

        reset_rate_limiter()
        with TestClient(app) as client:
            # Traversal MUST be blocked
            assert client.get("/%2e%2e/.env").status_code == 404
            assert client.get("/..%2f.env").status_code == 404
            assert client.get("/api/does-not-exist").status_code == 404
            assert client.get("/media/secret.jpg").status_code == 404
            # Public health must NOT leak db_path
            h = client.get("/api/health").json()
            assert "db_path" not in h and h["status"] == "ok"
            # Finding 1: first-owner setup MUST reject missing/wrong setup token
            assert client.post("/api/auth/setup-owner", json={"username": "owner", "name": "Boss", "password": "secretpassword"}).status_code == 403
            assert client.post("/api/auth/setup-owner", json={"username": "owner", "name": "Boss", "password": "secretpassword", "setup_token": "wrong"}).status_code == 403
            r_setup = client.post("/api/auth/setup-owner", json={"username": "owner", "name": "Boss", "password": "secretpassword", "setup_token": "test-setup-token-xyz"})
            assert r_setup.status_code == 201 and "token" not in r_setup.json()
            # Test bad doc_type & bad date on OCR upload
            assert client.post("/api/ocr/upload", data={"doc_type": "../evil", "business_date": "2026-12-21"}, files={"files": ("a.jpg", b"x", "image/jpeg")}).status_code == 400
            assert client.post("/api/ocr/upload", data={"doc_type": "gas_report", "business_date": "banana"}, files={"files": ("a.jpg", b"x", "image/jpeg")}).status_code == 400
            # Finding 3: fake/corrupt image MUST be rejected (not saved!)
            assert client.post("/api/ocr/upload", data={"doc_type": "gas_report", "business_date": "2026-12-21"}, files={"files": ("fake.jpg", b"not-a-real-image", "image/jpeg")}).status_code == 400
            # Valid tiny JPEG upload + idempotency key returns SAME job_id
            import io
            from PIL import Image
            buf = io.BytesIO()
            Image.new("RGB", (4, 4), color="white").save(buf, format="JPEG")
            jpeg_bytes = buf.getvalue()
            u1 = client.post("/api/ocr/upload", data={"doc_type": "gas_report", "business_date": "2026-12-21"}, files={"files": ("ok.jpg", jpeg_bytes, "image/jpeg")}, headers={"Idempotency-Key": "idem-upload-1"})
            u2 = client.post("/api/ocr/upload", data={"doc_type": "gas_report", "business_date": "2026-12-21"}, files={"files": ("ok.jpg", jpeg_bytes, "image/jpeg")}, headers={"Idempotency-Key": "idem-upload-1"})
            assert u1.status_code == 202 and u2.status_code == 202 and u1.json()["job_id"] == u2.json()["job_id"]
            # Test bad date on closeout save
            assert client.post("/api/closeout/save", json={"business_date": "banana"}).status_code == 400
            # Finding 2: backend MUST ignore tampered sold/total and recompute authoritatively!
            tamp = client.post("/api/closeout/save", json={
                "business_date": "2026-12-18",
                "status": "saved",
                "entries": [{"slot_no": 1, "value": 10, "open_val": 5, "close_val": 7, "sold": 999, "total": 99999.0}],
            })
            assert tamp.status_code == 200 and tamp.json()["scratch_lottery_sales"] == 20.0
            # Finding 4: explicit empty entries=[] MUST delete stored lottery_entries!
            clr = client.post("/api/closeout/save", json={
                "business_date": "2026-12-18",
                "status": "saved",
                "expected_version": tamp.json()["version"],
                "entries": [],
            })
            assert clr.status_code == 200 and clr.json()["scratch_lottery_sales"] == 0.0
            assert len(client.get("/api/closeout/records/2026-12-18").json()["lottery_entries"]) == 0
            # Finding 5: stale expected_version MUST return HTTP 409 Conflict!
            assert client.post("/api/closeout/save", json={
                "business_date": "2026-12-18",
                "status": "saved",
                "expected_version": 1,
                "taxable_sales": 500,
            }).status_code == 409
            # Create staff user & test 24h lock immutability + draft revert block
            assert client.post("/api/auth/users", json={"username": "staff1", "name": "Emp", "role": "staff", "password": "staffpassword"}).status_code == 201
            client.post("/api/auth/logout")
            assert client.post("/api/auth/login", json={"username": "staff1", "password": "staffpassword"}).status_code == 200
            s1 = client.post("/api/closeout/save", json={"business_date": "2026-12-20", "status": "saved", "taxable_sales": 100}).json()
            s2 = client.post("/api/closeout/save", json={"business_date": "2026-12-20", "status": "saved", "expected_version": s1["version"], "taxable_sales": 120}).json()
            assert s1["saved_at"] == s2["saved_at"], "saved_at must NOT reset on staff edit!"
            assert client.post("/api/closeout/save", json={"business_date": "2026-12-20", "status": "draft", "expected_version": s2["version"], "taxable_sales": 120}).status_code == 403
            # Lockout check after 5 wrong guesses — EVEN if X-Forwarded-For is spoofed each time!
            client.post("/api/auth/logout")
            codes = [
                client.post(
                    "/api/auth/login",
                    json={"username": "owner", "password": "wrong"},
                    headers={"X-Forwarded-For": f"10.0.0.{i}"},
                ).status_code
                for i in range(5)
            ]
            assert codes[-1] == 429, f"Expected 429 lockout on 5th failure (XFF ignored), got {codes}"
            # Token revocation check: old session token MUST stop working after password change!
            reset_rate_limiter()
            r_login = client.post("/api/auth/login", json={"username": "owner", "password": "secretpassword"})
            assert r_login.status_code == 200 and "token" not in r_login.json()
            old_cookie = r_login.cookies.get("mr4_session")
            assert old_cookie
            assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {old_cookie}"}).status_code == 200
            r_chg = client.post(
                "/api/auth/change-password",
                json={"current_password": "secretpassword", "new_password": "newsecretpassword"},
            )
            assert r_chg.status_code == 200
            client.cookies.clear()
            assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {old_cookie}"}).status_code == 401
        print("[OK] All security & integrity regression checks passed (setup token, fake image, idempotency, authoritative calc, empty replace, 409 lock, XFF lockout, token revocation).")

    print("\nALL PHASE 1 SMOKE TESTS PASSED!")


if __name__ == "__main__":
    main()

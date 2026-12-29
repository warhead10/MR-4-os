-- Mr4 Mart OS — SQLite Schema (WAL mode)
-- Designed upfront for Phases 1-5 so future features plug in without rewrites.

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- ── Users & Auth ─────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT NOT NULL UNIQUE COLLATE NOCASE,
    name          TEXT NOT NULL,
    role          TEXT NOT NULL CHECK (role IN ('owner', 'staff')),
    pin_hash      TEXT NOT NULL,
    token_version INTEGER NOT NULL DEFAULT 1,
    active        INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);

-- Persistent login brute-force protection (survives server restarts)
CREATE TABLE IF NOT EXISTS login_attempts (
    rate_key     TEXT PRIMARY KEY,
    attempts     INTEGER NOT NULL DEFAULT 0,
    window_start REAL NOT NULL,
    locked_until REAL NOT NULL DEFAULT 0
);

-- General audit trail for financial, lottery, and account mutations
CREATE TABLE IF NOT EXISTS audit_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER REFERENCES users(id),
    username    TEXT,
    action      TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id   TEXT,
    before_json TEXT,
    after_json  TEXT,
    reason      TEXT,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_entity ON audit_log(entity_type, entity_id, created_at);

-- Idempotency keys prevent duplicate OCR jobs / saves during offline retries
CREATE TABLE IF NOT EXISTS idempotency_keys (
    idem_key      TEXT NOT NULL,
    scope         TEXT NOT NULL,
    user_id       INTEGER REFERENCES users(id),
    status_code   INTEGER NOT NULL,
    response_json TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    PRIMARY KEY (idem_key, scope)
);

-- ── OCR Job Queue (Async Single-Worker for RTX 3070 8 GB) ────────────────────
CREATE TABLE IF NOT EXISTS ocr_jobs (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_type         TEXT NOT NULL,
    business_date    TEXT,
    photo_paths_json TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'queued'
                     CHECK (status IN ('queued', 'processing', 'needs_review', 'completed', 'failed')),
    model_used       TEXT,
    raw_response     TEXT,
    parsed_json      TEXT,
    warnings_json    TEXT,
    checksum_ok      INTEGER,
    error            TEXT,
    attempts         INTEGER NOT NULL DEFAULT 0,
    duration_ms      INTEGER,
    created_by       INTEGER REFERENCES users(id),
    created_at       TEXT NOT NULL,
    started_at       TEXT,
    finished_at      TEXT
);
CREATE INDEX IF NOT EXISTS idx_ocr_jobs_status ON ocr_jobs(status, created_at);
CREATE INDEX IF NOT EXISTS idx_ocr_jobs_date   ON ocr_jobs(business_date, doc_type);

-- ── Feature 1: Lottery Games, Slots (1-80) & Pack History ────────────────────
CREATE TABLE IF NOT EXISTS lottery_games (
    game_no                    INTEGER PRIMARY KEY,
    name                       TEXT,
    value                      INTEGER NOT NULL CHECK (value > 0),
    pack_size                  INTEGER NOT NULL CHECK (pack_size > 0),
    guaranteed_prize_per_pack  REAL,
    source_url                 TEXT,
    lookup_source              TEXT NOT NULL DEFAULT 'manual', -- 'texaslottery.com' | 'manual'
    fetched_at                 TEXT,
    active                     INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS lottery_slots (
    slot_no          INTEGER PRIMARY KEY CHECK (slot_no BETWEEN 1 AND 80),
    current_value    INTEGER NOT NULL DEFAULT 0,
    current_game_no  INTEGER REFERENCES lottery_games(game_no),
    notes            TEXT,
    updated_at       TEXT NOT NULL,
    updated_by       INTEGER REFERENCES users(id)
);

CREATE TABLE IF NOT EXISTS lottery_slot_history (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    slot_no       INTEGER NOT NULL REFERENCES lottery_slots(slot_no),
    old_value     INTEGER,
    new_value     INTEGER,
    old_game_no   INTEGER,
    new_game_no   INTEGER,
    changed_date  TEXT NOT NULL,
    reason        TEXT,
    changed_by    INTEGER REFERENCES users(id),
    created_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_slot_hist_slot ON lottery_slot_history(slot_no, created_at);

CREATE TABLE IF NOT EXISTS lottery_pack_activations (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    game_no          INTEGER NOT NULL,
    pack_no          TEXT NOT NULL,
    game_pack_key    TEXT NOT NULL UNIQUE, -- "{game_no}-{pack_no}"
    activated_date   TEXT NOT NULL,        -- YYYY-MM-DD
    type             TEXT NOT NULL DEFAULT 'RTLR',
    matched_slot_no  INTEGER REFERENCES lottery_slots(slot_no),
    verified         INTEGER NOT NULL DEFAULT 0,
    source_job_id    INTEGER REFERENCES ocr_jobs(id),
    created_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pack_act_date ON lottery_pack_activations(activated_date);
CREATE INDEX IF NOT EXISTS idx_pack_act_game ON lottery_pack_activations(game_no, activated_date);

CREATE TABLE IF NOT EXISTS lottery_inventory_snapshots (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    business_date     TEXT NOT NULL,
    printed_at        TEXT,
    total_3wk_set     INTEGER NOT NULL DEFAULT 0,
    total_act         INTEGER NOT NULL DEFAULT 0,
    total_con         INTEGER NOT NULL DEFAULT 0,
    total_ord         INTEGER NOT NULL DEFAULT 0,
    items_json        TEXT NOT NULL,  -- [{game_no, pp, pending_flag, wk3_set, act, con, ord}, ...]
    pp_summary_json   TEXT,           -- {"100": 9, "50": 22, ...}
    checksum_ok       INTEGER NOT NULL DEFAULT 0,
    source_job_id     INTEGER REFERENCES ocr_jobs(id),
    created_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_lotto_inv_date ON lottery_inventory_snapshots(business_date);

-- ── Feature 1: Daily Closeout & Source Reports ───────────────────────────────
CREATE TABLE IF NOT EXISTS daily_records (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    business_date           TEXT NOT NULL UNIQUE, -- YYYY-MM-DD (America/Chicago)
    status                  TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'saved', 'locked')),
    -- Sales components
    taxable_sales           REAL NOT NULL DEFAULT 0,
    non_tax_sales           REAL NOT NULL DEFAULT 0,  -- POS Net Product Sales -> Non-Taxable ONLY
    lotto_net_sales         REAL NOT NULL DEFAULT 0,  -- Texas Lottery DRW GM NET SALES
    scratch_lottery_sales   REAL NOT NULL DEFAULT 0,  -- Sum of slots 1-80 sold total
    gas_tank_sales          REAL NOT NULL DEFAULT 0,  -- Gas Report Tank Report TOTAL DOLLARS
    sales_tax               REAL NOT NULL DEFAULT 0,
    -- Deductions
    pos_credit_debit        REAL NOT NULL DEFAULT 0,
    offer_tenders_total     REAL NOT NULL DEFAULT 0,  -- Sum of altri, loyal, alpvd, etc.
    gas_outside_cc          REAL NOT NULL DEFAULT 0,
    total_credit_card       REAL NOT NULL DEFAULT 0,
    lottery_payouts         REAL NOT NULL DEFAULT 0,  -- Draw + Scratch Cashes + ALL Credit lines
    -- Optional register/vendor cash paid-out note (e.g. Fellfree $432 from M2)
    vendor_cash_paid_out    REAL NOT NULL DEFAULT 0,
    vendor_paid_out_note    TEXT,
    -- Computed totals
    total_business          REAL NOT NULL DEFAULT 0,
    cash_to_deposit         REAL NOT NULL DEFAULT 0,
    -- Audit & sync
    notes                   TEXT,
    saved_at                TEXT,
    locked_at               TEXT,
    version                 INTEGER NOT NULL DEFAULT 1,
    updated_at              TEXT NOT NULL,
    updated_by              INTEGER REFERENCES users(id)
);

CREATE TABLE IF NOT EXISTS lottery_entries (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    record_id        INTEGER NOT NULL REFERENCES daily_records(id) ON DELETE CASCADE,
    slot_no          INTEGER NOT NULL CHECK (slot_no BETWEEN 1 AND 80),
    game_no          INTEGER,
    value            INTEGER NOT NULL DEFAULT 0,
    value_overridden INTEGER NOT NULL DEFAULT 0, -- 1 if crossed-out/changed from slot registry
    open_val         INTEGER,
    shift1_val       INTEGER,
    close_val        INTEGER,
    raw_close        TEXT,                       -- Preserves slash text e.g. "6/7" or "7/9"
    slash_mode       TEXT,                       -- NULL | 'correction' | 'dual_pack'
    back_open_val    INTEGER,                    -- Used when slash_mode == 'dual_pack'
    back_close_val   INTEGER,
    packs_activated  INTEGER NOT NULL DEFAULT 0,
    pack_size_used   INTEGER,
    sold             INTEGER NOT NULL DEFAULT 0,
    total            REAL NOT NULL DEFAULT 0,
    flags_json       TEXT, -- e.g. ["slash_needs_review", "rollover_unverified"]
    UNIQUE(record_id, slot_no)
);

CREATE TABLE IF NOT EXISTS terminal_summaries (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    business_date      TEXT NOT NULL UNIQUE,
    retailer_id        TEXT,
    printed_at         TEXT,
    drw_gm_net_sales   REAL NOT NULL DEFAULT 0,
    drw_gm_cashes      REAL NOT NULL DEFAULT 0,
    scratch_cashes     REAL NOT NULL DEFAULT 0,
    drw_gm_credit      REAL NOT NULL DEFAULT 0,
    scratch_credit     REAL NOT NULL DEFAULT 0,
    stolen_tkt_credit  REAL NOT NULL DEFAULT 0,
    other_credits      REAL NOT NULL DEFAULT 0,
    settlements        REAL NOT NULL DEFAULT 0,
    commissions        REAL NOT NULL DEFAULT 0,
    adjustments        REAL NOT NULL DEFAULT 0,
    balance            REAL NOT NULL DEFAULT 0,
    draw_breakdown_json TEXT,
    checksum_ok        INTEGER NOT NULL DEFAULT 0,
    source_job_id      INTEGER REFERENCES ocr_jobs(id),
    created_at         TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS gas_reports (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    business_date       TEXT NOT NULL UNIQUE,
    register            TEXT,
    opened_at           TEXT,
    closed_at           TEXT,
    tank_total_dollars  REAL NOT NULL DEFAULT 0,
    tank_total_gallons  REAL NOT NULL DEFAULT 0,
    outside_cc          REAL NOT NULL DEFAULT 0,
    cash                REAL NOT NULL DEFAULT 0,
    breakdown_json      TEXT,
    checksum_ok         INTEGER NOT NULL DEFAULT 0,
    source_job_id       INTEGER REFERENCES ocr_jobs(id),
    created_at          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pos_reports (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    business_date         TEXT NOT NULL UNIQUE,
    terminal_id           TEXT,
    printed_at            TEXT,
    taxable_sales         REAL NOT NULL DEFAULT 0,
    sales_tax             REAL NOT NULL DEFAULT 0,
    non_tax_product_line  REAL NOT NULL DEFAULT 0, -- Audit only (contains Gas+Lottery+Lotto!)
    non_tax_dept_only     REAL NOT NULL DEFAULT 0, -- Used in Closeout!
    other_sales_general   REAL NOT NULL DEFAULT 0, -- Audit only (ignored in Closeout)
    gross_sales           REAL NOT NULL DEFAULT 0,
    cash                  REAL NOT NULL DEFAULT 0,
    credit_debit          REAL NOT NULL DEFAULT 0,
    offer_tenders_json    TEXT,                    -- {"altri": 14.30, "loyal": 4.40, "alpvd": 1.75}
    offer_tenders_total   REAL NOT NULL DEFAULT 0,
    lottery_redemption    REAL NOT NULL DEFAULT 0, -- Cross-check vs terminal_summaries payouts
    cancelled_baskets     REAL NOT NULL DEFAULT 0,
    voided_items          REAL NOT NULL DEFAULT 0,
    age_ver_total         INTEGER NOT NULL DEFAULT 0,
    age_ver_scanned       INTEGER NOT NULL DEFAULT 0,
    dept_sales_json       TEXT,                    -- Daily velocity: Beer, Cigarettes, Drinks, etc.
    checksum_ok           INTEGER NOT NULL DEFAULT 0,
    source_job_id         INTEGER REFERENCES ocr_jobs(id),
    created_at            TEXT NOT NULL
);

-- ── Features 2 & 3: Vendors, Products, Cigarette Fill Sheets, Invoices & POs ─
CREATE TABLE IF NOT EXISTS vendors (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    name                TEXT NOT NULL UNIQUE,
    category            TEXT NOT NULL, -- 'cigarettes','beer','drinks','e_cigarettes','tobacco','mixed'
    order_cadence_days  INTEGER,
    lead_time_days      INTEGER NOT NULL DEFAULT 1,
    contact_info        TEXT,
    active              INTEGER NOT NULL DEFAULT 1,
    created_at          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS products (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    vendor_id       INTEGER REFERENCES vendors(id),
    category        TEXT NOT NULL, -- 'cigarettes','beer','drinks','e_cigarettes','tobacco'
    sku             TEXT,
    upc             TEXT,
    name            TEXT NOT NULL,
    size_style      TEXT,          -- e.g. 'Box 100s', '24pk 12oz', '20oz'
    unit_type       TEXT NOT NULL DEFAULT 'case', -- 'carton' for cigarettes, 'case' for drinks/beer
    units_per_case  INTEGER NOT NULL DEFAULT 1,
    track_on_hand   INTEGER NOT NULL DEFAULT 0,   -- 1 for cigarettes (office-room cartons)
    on_hand_units   INTEGER NOT NULL DEFAULT 0,
    on_order_units  INTEGER NOT NULL DEFAULT 0,
    par_min_units   INTEGER,
    last_cost       REAL,
    promo_buydown   REAL NOT NULL DEFAULT 0,
    active          INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_products_cat    ON products(category, active);
CREATE INDEX IF NOT EXISTS idx_products_vendor ON products(vendor_id);

CREATE TABLE IF NOT EXISTS vendor_sku_aliases (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    vendor_id         INTEGER NOT NULL REFERENCES vendors(id),
    raw_invoice_text  TEXT NOT NULL,
    product_id        INTEGER NOT NULL REFERENCES products(id),
    created_at        TEXT NOT NULL,
    UNIQUE(vendor_id, raw_invoice_text)
);

CREATE TABLE IF NOT EXISTS cigarette_fill_sheets (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    business_date  TEXT NOT NULL,
    photo_path     TEXT,
    source         TEXT NOT NULL DEFAULT 'manual' CHECK (source IN ('ocr', 'manual')),
    ocr_job_id     INTEGER REFERENCES ocr_jobs(id),
    created_by     INTEGER REFERENCES users(id),
    created_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cigarette_fill_items (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    sheet_id        INTEGER NOT NULL REFERENCES cigarette_fill_sheets(id) ON DELETE CASCADE,
    product_id      INTEGER REFERENCES products(id),
    raw_text        TEXT,
    cartons_pulled  INTEGER NOT NULL CHECK (cartons_pulled > 0)
);

CREATE TABLE IF NOT EXISTS invoices (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    vendor_id       INTEGER REFERENCES vendors(id),
    invoice_number  TEXT,
    invoice_date    TEXT,
    subtotal        REAL NOT NULL DEFAULT 0,
    discounts       REAL NOT NULL DEFAULT 0,
    tax             REAL NOT NULL DEFAULT 0,
    total           REAL NOT NULL DEFAULT 0,
    checksum_ok     INTEGER NOT NULL DEFAULT 0,
    source_job_id   INTEGER REFERENCES ocr_jobs(id),
    status          TEXT NOT NULL DEFAULT 'needs_review'
                    CHECK (status IN ('needs_review', 'confirmed')),
    created_by      INTEGER REFERENCES users(id),
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS invoice_items (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_id     INTEGER NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
    product_id     INTEGER REFERENCES products(id),
    raw_sku        TEXT,
    raw_name       TEXT NOT NULL,
    qty            REAL NOT NULL DEFAULT 0,
    unit_cost      REAL NOT NULL DEFAULT 0,
    promo_discount REAL NOT NULL DEFAULT 0,
    line_total     REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS stock_movements (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id   INTEGER NOT NULL REFERENCES products(id),
    delta_units  INTEGER NOT NULL,
    reason       TEXT NOT NULL
                 CHECK (reason IN ('baseline', 'invoice', 'daily_fill', 'recount', 'vision_audit', 'adjustment')),
    ref_type     TEXT,
    ref_id       INTEGER,
    notes        TEXT,
    created_by   INTEGER REFERENCES users(id),
    created_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_stock_mov_prod ON stock_movements(product_id, created_at);

CREATE TABLE IF NOT EXISTS purchase_orders (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    vendor_id    INTEGER NOT NULL REFERENCES vendors(id),
    status       TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'ordered', 'received', 'cancelled')),
    target_date  TEXT,
    notes        TEXT,
    created_by   INTEGER REFERENCES users(id),
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS po_items (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    po_id          INTEGER NOT NULL REFERENCES purchase_orders(id) ON DELETE CASCADE,
    product_id     INTEGER NOT NULL REFERENCES products(id),
    suggested_qty  INTEGER NOT NULL DEFAULT 0,
    approved_qty   INTEGER NOT NULL DEFAULT 0,
    received_qty   INTEGER NOT NULL DEFAULT 0,
    est_unit_cost  REAL
);

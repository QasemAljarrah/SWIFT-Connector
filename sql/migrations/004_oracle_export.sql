-- Oracle export send log (created automatically on first use when the app role may create tables).
-- One row per screening result sent (or attempted) to the Oracle data warehouse.
CREATE TABLE IF NOT EXISTS public.oracle_export_log (
    result_id BIGINT PRIMARY KEY,
    message_reference VARCHAR(100),
    status VARCHAR(10) NOT NULL CHECK (status IN ('SENT','FAILED')),
    attempts INTEGER NOT NULL DEFAULT 0,
    customers INTEGER NOT NULL DEFAULT 0,
    matches INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    last_attempt_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    sent_at TIMESTAMPTZ,
    after_status VARCHAR(100),
    seq_last INTEGER,
    removed_at TIMESTAMPTZ,
    cus_num VARCHAR(200));

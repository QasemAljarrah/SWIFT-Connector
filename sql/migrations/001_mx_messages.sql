-- =============================================================================
-- Migration 001 · ISO 20022 (MX) support and status-sync fix
-- =============================================================================
-- Run once, as the owner of the SWIFT tables (postgres):
--
--   "C:\Program Files\PostgreSQL\17\bin\psql.exe" -h localhost -U postgres -d swift_screening -f sql/migrations/001_mx_messages.sql
--
-- Safe to run more than once. Everything happens in one transaction: if any
-- step fails, nothing is changed.
--
-- What it does
--   1. swift_messages        message_type widened to 20 chars (pacs.009COV),
--                            new message_family column ('MT' | 'MX').
--   2. swift_message_fields  new field_path column (full XML path of MX elements);
--                            legacy tag / matched_field_tag widened to 20 chars.
--   3. mx_messages           NEW table: one row per MX message with the
--                            ISO 20022 business header and payment data.
--   4. mt_screening_message_types  new message_family column.
--   5. fn_sync_swift_messages      fixed: current_status now follows
--                            message_status on UPDATE (it stayed RECEIVED).
--   6. Backfill current_status for existing rows.
--   7. Views recreated unchanged (plus message_family in the summary view).
-- =============================================================================

BEGIN;
SET LOCAL search_path TO public;

-- Views depend on swift_messages.message_type; recreate them after the change.
DROP VIEW IF EXISTS v_swift_screening_summary;
DROP VIEW IF EXISTS v_pending_compliance_reviews;

-- ── 1. swift_messages ───────────────────────────────────────────────────────
ALTER TABLE swift_messages ALTER COLUMN message_type TYPE VARCHAR(20);
ALTER TABLE swift_messages ADD COLUMN IF NOT EXISTS message_family VARCHAR(2) NOT NULL DEFAULT 'MT';
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_swift_messages_family') THEN
        ALTER TABLE swift_messages ADD CONSTRAINT ck_swift_messages_family CHECK (message_family IN ('MT', 'MX'));
    END IF;
END $$;
CREATE INDEX IF NOT EXISTS idx_swift_msg_family_type ON swift_messages (message_family, message_type);
COMMENT ON COLUMN swift_messages.message_family IS 'MT = SWIFT FIN, MX = ISO 20022 XML (details in mx_messages).';

-- ── 2. swift_message_fields ─────────────────────────────────────────────────
ALTER TABLE swift_message_fields ADD COLUMN IF NOT EXISTS field_path VARCHAR(500);
-- The sync triggers copy field_tag (VARCHAR 20) into these legacy columns,
-- which were only VARCHAR(10): MX element tags such as PmtId/EndToEndId failed.
ALTER TABLE swift_message_fields ALTER COLUMN tag TYPE VARCHAR(20);
ALTER TABLE screening_detections ALTER COLUMN matched_field_tag TYPE VARCHAR(20);
COMMENT ON COLUMN swift_message_fields.field_path IS 'MX only: full element path below <Document>, e.g. FIToFICstmrCdtTrf/CdtTrfTxInf/Dbtr/Nm.';

-- ── 3. mx_messages ──────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS mx_messages (
    message_id           BIGINT        PRIMARY KEY REFERENCES swift_messages (message_id) ON DELETE CASCADE,
    message_definition   VARCHAR(35)   NOT NULL,          -- pacs.008.001.08
    business_area        VARCHAR(4)    NOT NULL,          -- pacs | pain | camt ...
    business_service     VARCHAR(100),                    -- BAH BizSvc, e.g. swift.cbprplus.02
    biz_msg_idr          VARCHAR(35),                     -- BAH BizMsgIdr
    msg_id               VARCHAR(35),                     -- GrpHdr/MsgId
    creation_date_time   TIMESTAMPTZ,                     -- GrpHdr/CreDtTm
    number_of_txs        INTEGER,                         -- GrpHdr/NbOfTxs
    from_bic             VARCHAR(11),                     -- BAH Fr
    to_bic               VARCHAR(11),                     -- BAH To
    instructing_agent    VARCHAR(11),                     -- InstgAgt BICFI
    instructed_agent     VARCHAR(11),                     -- InstdAgt BICFI
    end_to_end_id        VARCHAR(35),                     -- first transaction
    uetr                 VARCHAR(36),
    debtor_name          VARCHAR(140),
    debtor_account       VARCHAR(34),
    debtor_country       VARCHAR(2),
    debtor_agent         VARCHAR(11),
    creditor_name        VARCHAR(140),
    creditor_account     VARCHAR(34),
    creditor_country     VARCHAR(2),
    creditor_agent       VARCHAR(11),
    settlement_amount    NUMERIC(18, 5),
    settlement_currency  VARCHAR(3),
    settlement_date      DATE,
    transactions         JSONB         NOT NULL DEFAULT '[]'::jsonb,  -- every transaction, summarised
    created_at           TIMESTAMPTZ   NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_mx_messages_definition ON mx_messages (message_definition);
CREATE INDEX IF NOT EXISTS idx_mx_messages_msg_id ON mx_messages (msg_id) WHERE msg_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_mx_messages_e2e ON mx_messages (end_to_end_id) WHERE end_to_end_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_mx_messages_uetr ON mx_messages (uetr) WHERE uetr IS NOT NULL;
COMMENT ON TABLE mx_messages IS 'ISO 20022 (MX) details for swift_messages rows with message_family = MX (1:1).';
GRANT SELECT, INSERT, UPDATE, DELETE ON mx_messages TO swift_app;

-- ── 4. Message rules: family column (the application also adds it) ─────────
ALTER TABLE IF EXISTS mt_screening_message_types ADD COLUMN IF NOT EXISTS message_family VARCHAR(2) NOT NULL DEFAULT 'MT';
UPDATE mt_screening_message_types SET message_family = 'MX'
 WHERE message_type ~ '^[a-z]{4}\.' OR message_type = 'MX-Other';

-- ── 5. Status-sync fix ──────────────────────────────────────────────────────
-- Before: on UPDATE, COALESCE kept the old current_status, so it never left
-- RECEIVED while message_status moved to HIT / CLEAR.
CREATE OR REPLACE FUNCTION fn_sync_swift_messages() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF NEW.message_status IS DISTINCT FROM OLD.message_status
           AND NEW.current_status IS NOT DISTINCT FROM OLD.current_status THEN
            NEW.current_status := NEW.message_status;
        ELSIF NEW.current_status IS DISTINCT FROM OLD.current_status
           AND NEW.message_status IS NOT DISTINCT FROM OLD.message_status THEN
            NEW.message_status := NEW.current_status;
        END IF;
    END IF;
    NEW.original_message := COALESCE(NEW.original_message, NEW.raw_message);
    NEW.raw_message := COALESCE(NEW.raw_message, NEW.original_message);
    NEW.transaction_reference := COALESCE(NEW.transaction_reference, NEW.message_reference);
    NEW.message_reference := COALESCE(NEW.message_reference, NEW.transaction_reference);
    NEW.current_status := COALESCE(NEW.current_status, NEW.message_status, 'RECEIVED');
    NEW.message_status := COALESCE(NEW.message_status, NEW.current_status, 'RECEIVED');
    NEW.updated_at := clock_timestamp();
    RETURN NEW;
END;
$$;

-- ── 6. Backfill (without firing the status-audit trigger) ──────────────────
ALTER TABLE swift_messages DISABLE TRIGGER trg_swift_message_status_audit;
UPDATE swift_messages SET current_status = message_status
 WHERE current_status IS DISTINCT FROM message_status;
ALTER TABLE swift_messages ENABLE TRIGGER trg_swift_message_status_audit;

-- ── 7. Views ────────────────────────────────────────────────────────────────
CREATE VIEW v_pending_compliance_reviews AS
 SELECT m.message_id,
    COALESCE(m.transaction_reference, m.message_reference) AS transaction_reference,
    m.uetr,
    m.message_type,
    m.sender_bic,
    m.receiver_bic,
    m.currency,
    m.amount,
    COALESCE(m.current_status, m.message_status) AS current_status,
    sr.result_id,
    sr.screening_reference,
    COALESCE(sr.max_matching_score, sr.maximum_score, 0.00) AS max_matching_score,
    sr.screened_at,
    sd.detection_id,
    sd.detection_reference,
    COALESCE(sd.matched_field_tag, sd.field_tag) AS matched_field_tag,
    sd.matched_field_name,
    COALESCE(sd.original_value, sd.normalized_value) AS original_value,
    sd.watchlist_id,
    sd.watchlist_name,
    COALESCE(sd.watchlist_entity_name, sd.matched_entity) AS watchlist_entity_name,
    sd.watchlist_entity_type,
    COALESCE(sd.matching_type, sd.match_type) AS matching_type,
    COALESCE(sd.matching_score, sd.match_score) AS matching_score,
    sd.matching_evidence,
    sd.disposition
   FROM ((screening_detections sd
     JOIN screening_results sr ON (((sd.screening_id = sr.result_id) OR (sd.result_id = sr.result_id))))
     JOIN swift_messages m ON (((sd.message_id = m.message_id) OR (sr.message_id = m.message_id))))
  WHERE ((sd.disposition)::text = 'PENDING_REVIEW'::text)
  ORDER BY COALESCE(sd.matching_score, sd.match_score) DESC NULLS LAST, m.received_at;

CREATE VIEW v_swift_screening_summary AS
 SELECT m.message_id,
    m.message_uuid,
    m.uetr,
    COALESCE(m.transaction_reference, m.message_reference) AS transaction_reference,
    m.message_reference,
    m.related_reference,
    m.message_type,
    m.direction,
    m.sender_bic,
    m.receiver_bic,
    m.currency,
    m.amount,
    m.value_date,
    COALESCE(m.current_status, m.message_status) AS message_status,
    m.received_at,
    sr.result_id,
    COALESCE(sr.screening_id, sr.result_id) AS screening_id,
    sr.screening_reference,
    sr.screening_status,
    COALESCE(sr.max_matching_score, sr.maximum_score, 0.00) AS max_matching_score,
    COALESCE(sr.total_screened_fields, sr.total_fields, 0) AS total_screened_fields,
    sr.total_detections,
    sr.screening_profile,
    sr.engine_version,
    sr.screened_at,
    ( SELECT count(*) AS count
           FROM screening_detections sd
          WHERE (((sd.screening_id = sr.result_id) OR (sd.result_id = sr.result_id)) AND ((sd.disposition)::text = 'PENDING_REVIEW'::text))) AS pending_detections_count,
    m.message_family
   FROM (swift_messages m
     LEFT JOIN LATERAL ( SELECT s.result_id, s.message_id, s.screening_reference, s.screening_status,
            s.maximum_score, s.total_fields, s.total_detections, s.screening_profile, s.engine_version,
            s.screened_at, s.screening_details, s.screening_id, s.max_matching_score,
            s.total_screened_fields, s.match_threshold, s.execution_duration_ms, s.screened_by,
            s.screening_metadata, s.created_at
           FROM screening_results s
          WHERE (s.message_id = m.message_id)
          ORDER BY s.screened_at DESC, s.result_id DESC
         LIMIT 1) sr ON (true));
COMMENT ON VIEW v_swift_screening_summary IS 'Real-time operational view joining each SWIFT transaction with its latest screening execution result.';
GRANT SELECT ON v_pending_compliance_reviews, v_swift_screening_summary TO swift_app;

-- ── Check ───────────────────────────────────────────────────────────────────
DO $$
DECLARE
    width integer;
BEGIN
    SELECT character_maximum_length INTO width FROM information_schema.columns
     WHERE table_schema = current_schema() AND table_name = 'swift_messages' AND column_name = 'message_type';
    IF width < 20 THEN RAISE EXCEPTION 'message_type is still VARCHAR(%)', width; END IF;
    IF to_regclass('mx_messages') IS NULL THEN RAISE EXCEPTION 'mx_messages was not created'; END IF;
    RAISE NOTICE 'Migration 001 applied: message_type VARCHAR(%), mx_messages ready.', width;
END $$;

COMMIT;

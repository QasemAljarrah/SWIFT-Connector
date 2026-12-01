-- =============================================================================
-- Migration 002 · Clean-up PROPOSAL. NOT run automatically. Review first.
-- =============================================================================
-- Your database holds two generations of the same schema. For most values
-- there are two columns (field_tag / tag, match_score / matching_score ...).
-- Triggers copy one into the other, and three views read the second set.
-- The application reads and writes only the first set.
--
-- This script removes the second set, the triggers that maintain it, the
-- unused views and duplicate indexes. Run 001_mx_messages.sql first, take a
-- backup, then run as postgres:
--
--   "C:\Program Files\PostgreSQL\17\bin\psql.exe" -h localhost -U postgres -d swift_screening -f sql/migrations/002_cleanup_PROPOSAL.sql
--
-- Comment out anything you want to keep. Everything runs in one transaction.
-- =============================================================================

BEGIN;
SET LOCAL search_path TO public;

-- ── A. Views: not used by the application (they read the legacy columns) ───
DROP VIEW IF EXISTS v_swift_screening_summary;
DROP VIEW IF EXISTS v_pending_compliance_reviews;
DROP VIEW IF EXISTS v_daily_screening_metrics;

-- ── B. Status-audit trigger: duplicates the app's SCREENING_BATCH_COMPLETED
--       event. Before 001 it only wrote "RECEIVED → RECEIVED" rows.
DROP TRIGGER IF EXISTS trg_swift_message_status_audit ON swift_messages;
DROP FUNCTION IF EXISTS fn_audit_swift_message_status();
DELETE FROM swift_message_history
 WHERE event_type = 'STATUS_CHANGE' AND old_status IS NOT DISTINCT FROM new_status;

-- ── C. Sync triggers: they only copy values into the duplicate columns ─────
DROP TRIGGER IF EXISTS trg_sync_swift_messages ON swift_messages;
DROP TRIGGER IF EXISTS trg_sync_swift_message_fields ON swift_message_fields;
DROP TRIGGER IF EXISTS trg_sync_swift_message_history ON swift_message_history;
DROP TRIGGER IF EXISTS trg_sync_screening_results ON screening_results;
DROP TRIGGER IF EXISTS trg_sync_screening_detections ON screening_detections;
DROP FUNCTION IF EXISTS fn_sync_swift_messages();
DROP FUNCTION IF EXISTS fn_sync_swift_message_fields();
DROP FUNCTION IF EXISTS fn_sync_swift_message_history();
DROP FUNCTION IF EXISTS fn_sync_screening_results();
DROP FUNCTION IF EXISTS fn_sync_screening_detections();
-- Keep fn_touch_updated_at: it maintains updated_at on swift_messages and risk_countries.

-- ── D. Duplicate / unused columns ──────────────────────────────────────────
-- swift_messages                    (kept twin in brackets)
ALTER TABLE swift_messages
    DROP COLUMN IF EXISTS original_message,       -- [raw_message]  doubles message storage
    DROP COLUMN IF EXISTS transaction_reference,  -- [message_reference]
    DROP COLUMN IF EXISTS current_status,         -- [message_status]
    DROP COLUMN IF EXISTS received_at,            -- [created_at]
    DROP COLUMN IF EXISTS message_uuid,           -- never read; message_id is the key
    DROP COLUMN IF EXISTS source_channel;         -- constant 'SWIFT_ALLIANCE_ACCESS'

-- swift_message_fields
ALTER TABLE swift_message_fields
    DROP COLUMN IF EXISTS tag,                    -- [field_tag]
    DROP COLUMN IF EXISTS original_value,         -- [field_value]
    DROP COLUMN IF EXISTS field_name,             -- always empty
    DROP COLUMN IF EXISTS qualifier,              -- always empty
    DROP COLUMN IF EXISTS parsed_components,      -- always '{}'
    DROP COLUMN IF EXISTS is_screenable;          -- trigger guess; the message rules decide

-- screening_results
ALTER TABLE screening_results
    DROP COLUMN IF EXISTS screening_id,           -- [result_id]
    DROP COLUMN IF EXISTS max_matching_score,     -- [maximum_score]
    DROP COLUMN IF EXISTS total_screened_fields,  -- [total_fields]
    DROP COLUMN IF EXISTS screening_metadata,     -- [screening_details]  doubles JSON storage
    DROP COLUMN IF EXISTS match_threshold,        -- constant 85, misleading (real score is in screening_details)
    DROP COLUMN IF EXISTS engine_version,         -- always empty
    DROP COLUMN IF EXISTS execution_duration_ms,  -- always empty
    DROP COLUMN IF EXISTS screened_by;            -- constant 'SYSTEM_CONNECTOR'

-- screening_detections
--   KEPT on purpose: disposition, disposition_notes, reviewed_by, reviewed_at
--   (empty today, but they are what a reviewer audit trail needs).
ALTER TABLE screening_detections
    DROP COLUMN IF EXISTS screening_id,           -- [result_id]
    DROP COLUMN IF EXISTS message_id,             -- derivable through result_id
    DROP COLUMN IF EXISTS matched_field_tag,      -- [field_tag]
    DROP COLUMN IF EXISTS watchlist_entity_name,  -- [matched_entity]
    DROP COLUMN IF EXISTS matching_type,          -- [match_type]
    DROP COLUMN IF EXISTS matching_score,         -- [match_score]
    DROP COLUMN IF EXISTS detected_at,            -- [created_at]
    DROP COLUMN IF EXISTS detection_reference,    -- random value, never read
    DROP COLUMN IF EXISTS matched_field_name,     -- always empty
    DROP COLUMN IF EXISTS watchlist_entity_id,    -- always empty
    DROP COLUMN IF EXISTS watchlist_entity_type;  -- always empty

-- swift_message_history
ALTER TABLE swift_message_history
    DROP COLUMN IF EXISTS error_description,      -- [description]
    DROP COLUMN IF EXISTS previous_status,        -- [old_status]
    DROP COLUMN IF EXISTS event_timestamp,        -- [event_at]
    DROP COLUMN IF EXISTS error_code;             -- always empty

-- ── E. Duplicate indexes (identical to a UNIQUE constraint's index) ────────
DROP INDEX IF EXISTS idx_risk_countries_iso2;    -- = risk_countries_iso_alpha2_key
DROP INDEX IF EXISTS idx_risk_countries_iso3;    -- = risk_countries_iso_alpha3_key
DROP INDEX IF EXISTS idx_scr_reference;          -- = screening_results_screening_reference_key
-- Indexes on dropped columns (idx_fields_tag, idx_fields_screenable,
-- idx_swift_msg_trn, idx_swift_msg_status_dir, idx_det_screening_id,
-- idx_det_pending_review) are removed automatically with their columns.
CREATE INDEX IF NOT EXISTS idx_swift_msg_status ON swift_messages (message_status);
CREATE INDEX IF NOT EXISTS idx_fields_message_tag ON swift_message_fields (message_id, field_tag);

COMMIT;

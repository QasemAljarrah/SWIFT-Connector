-- 006 · Performance: search indexes, polling indexes, duplicate clean-up.
-- Safe to run more than once. Run as the database owner (step 1 needs it); takes seconds at today's size.
-- Review first; nothing here changes data, only indexes.

-- 1. Fast "contains" search in the BIC Directory (today ~1.5 s per search, scanning 106k banks).
--    pg_trgm ships with PostgreSQL; creating it needs the CREATE privilege on the database.
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE INDEX IF NOT EXISTS idx_bic_name_trgm     ON public.swift_bic_directory USING gin (institution_name gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_bic_city_trgm     ON public.swift_bic_directory USING gin (city gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_bic_location_trgm ON public.swift_bic_directory USING gin (location gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_bic_country_trgm  ON public.swift_bic_directory USING gin (country_name gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_bic_full_trgm     ON public.swift_bic_directory USING gin (full_bic gin_trgm_ops);

-- 2. Case Results free-text search on the screened name (the app now searches this value only).
CREATE INDEX IF NOT EXISTS idx_scr_screened_name_trgm
    ON public.screening_results USING gin ((screening_details -> 'request_body' ->> 'name') gin_trgm_ops);

-- 3. Oracle export sender: it polls every few seconds for possible matches not yet sent.
CREATE INDEX IF NOT EXISTS idx_scr_hit_screened_at
    ON public.screening_results (screened_at) WHERE screening_status = 'HIT';
CREATE INDEX IF NOT EXISTS idx_oracle_log_sent
    ON public.oracle_export_log (status) WHERE removed_at IS NULL;

-- 4. Foreign key without an index (deleting message fields would scan every detection).
CREATE INDEX IF NOT EXISTS idx_det_field_id ON public.screening_detections (field_id);

-- 5. Duplicates and an unused index (they only slow down writes):
--    risk_countries already has unique indexes on iso_alpha2 and iso_alpha3;
--    no query uses the JSON index on detection evidence (1.3 MB, written on every screening).
DROP INDEX IF EXISTS public.idx_risk_countries_iso2;
DROP INDEX IF EXISTS public.idx_risk_countries_iso3;
DROP INDEX IF EXISTS public.idx_det_evidence_gin;

-- 6. Fresh planner statistics.
ANALYZE public.swift_bic_directory;
ANALYZE public.screening_results;
ANALYZE public.screening_detections;
ANALYZE public.oracle_export_log;

-- Server settings to review with the DBA (postgresql.conf; need a restart), for a dedicated server:
--   shared_buffers      128MB today -> about 25% of RAM (e.g. 2GB on 8GB)
--   random_page_cost    4 today     -> 1.1 on SSD storage
--   work_mem            4MB today   -> 16MB (sorting / grouping for reports)
--   install pg_stat_statements to see the slowest queries over time.
-- Housekeeping: app_login_events grows forever; keep e.g. 2 years:
--   DELETE FROM public.app_login_events WHERE created_at < now() - interval '2 years';

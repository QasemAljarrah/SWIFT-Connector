-- High-risk country automatic updates: run log and per-country changes.
-- Created automatically on first use when the app role may create tables.
CREATE TABLE IF NOT EXISTS public.risk_country_sync_runs (
    run_id BIGSERIAL PRIMARY KEY,
    started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at TIMESTAMPTZ,
    trigger VARCHAR(20) NOT NULL,              -- scheduled / manual
    requested_by VARCHAR(150),
    status VARCHAR(10) NOT NULL,               -- RUNNING / OK / PARTIAL / FAILED
    found INTEGER NOT NULL DEFAULT 0,
    added INTEGER NOT NULL DEFAULT 0,
    updated INTEGER NOT NULL DEFAULT 0,
    reactivated INTEGER NOT NULL DEFAULT 0,
    removed INTEGER NOT NULL DEFAULT 0,
    unchanged INTEGER NOT NULL DEFAULT 0,
    skipped INTEGER NOT NULL DEFAULT 0,
    sources JSONB NOT NULL DEFAULT '[]'::jsonb,
    error TEXT);
CREATE TABLE IF NOT EXISTS public.risk_country_sync_changes (
    change_id BIGSERIAL PRIMARY KEY,
    run_id BIGINT NOT NULL REFERENCES public.risk_country_sync_runs(run_id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    source_name VARCHAR(150),
    iso_alpha2 CHAR(2),
    country_name VARCHAR(150),
    action VARCHAR(12) NOT NULL,               -- ADDED / UPDATED / REACTIVATED / REMOVED / SKIPPED
    details JSONB NOT NULL DEFAULT '{}'::jsonb);
CREATE INDEX IF NOT EXISTS ix_risk_country_sync_changes_run ON public.risk_country_sync_changes (run_id);
CREATE INDEX IF NOT EXISTS ix_risk_country_sync_runs_started ON public.risk_country_sync_runs (started_at DESC);

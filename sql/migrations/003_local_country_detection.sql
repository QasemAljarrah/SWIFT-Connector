-- =============================================================================
-- 003 · Local Country Detection
--
-- Tables used by SWIFT Configuration > Local Country Detection. The application
-- creates them on first use (CREATE TABLE IF NOT EXISTS); run this script as a
-- DBA only if the application role is not allowed to create tables.
--
-- Reference data it reads (unchanged): risk_countries, swift_bic_directory.
-- Replace "public" with your PGSCHEMA if different.
-- =============================================================================

-- Settings: one JSON document per key (currently only 'config').
CREATE TABLE IF NOT EXISTS public.country_detection_settings (
    setting_key    VARCHAR(60)  PRIMARY KEY,
    setting_value  TEXT         NOT NULL,
    updated_by     VARCHAR(100),
    updated_at     TIMESTAMPTZ  NOT NULL DEFAULT now()
);

-- Extra names for risk countries: alternative spellings, cities, nationalities,
-- local-language names. Used together with the built-in aliases.
CREATE TABLE IF NOT EXISTS public.country_detection_aliases (
    alias_id          BIGSERIAL    PRIMARY KEY,
    iso_alpha2        CHAR(2)      NOT NULL CHECK (iso_alpha2 ~ '^[A-Z]{2}$'),
    alias             VARCHAR(150) NOT NULL,
    alias_normalized  VARCHAR(150) NOT NULL,
    alias_type        VARCHAR(20)  NOT NULL DEFAULT 'NAME'
                      CHECK (alias_type IN ('NAME', 'CITY', 'DEMONYM', 'CODE')),
    is_active         BOOLEAN      NOT NULL DEFAULT TRUE,
    created_by        VARCHAR(100),
    created_at        TIMESTAMPTZ  NOT NULL DEFAULT now(),
    CONSTRAINT uq_country_detection_alias UNIQUE (alias_normalized, iso_alpha2)
);

-- One row per risk country detected in a screened message.
CREATE TABLE IF NOT EXISTS public.country_detection_results (
    detection_id       BIGSERIAL    PRIMARY KEY,
    message_id         BIGINT,
    message_type       VARCHAR(40),
    message_reference  VARCHAR(100),
    iso_alpha2         CHAR(2)      NOT NULL,
    country_name       VARCHAR(150),
    risk_category      VARCHAR(50),
    risk_level         VARCHAR(20),
    confidence         SMALLINT     NOT NULL CHECK (confidence BETWEEN 0 AND 100),
    action             VARCHAR(10)  NOT NULL CHECK (action IN ('HOLD', 'FLAG', 'LOG')),
    sources            VARCHAR(200),
    evidence           JSONB        NOT NULL DEFAULT '[]'::jsonb,
    created_at         TIMESTAMPTZ  NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_country_detection_results_message ON public.country_detection_results (message_id);
CREATE INDEX IF NOT EXISTS ix_country_detection_results_created ON public.country_detection_results (created_at DESC);
CREATE INDEX IF NOT EXISTS ix_country_detection_results_country ON public.country_detection_results (iso_alpha2, created_at DESC);

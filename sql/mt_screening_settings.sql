-- MT screening settings: which message types are screened and which fields of each type.
-- The application creates these tables automatically on first use (CREATE TABLE IF NOT EXISTS).
-- If the application database role is not allowed to create tables, run this script once
-- as a DBA in the schema configured by PGSCHEMA (default public), then grant access:
--   GRANT SELECT, INSERT, UPDATE, DELETE ON mt_screening_message_types, mt_screening_fields, mt_screening_options TO swift_app;
--   GRANT USAGE ON SEQUENCE mt_screening_fields_setting_id_seq TO swift_app;

CREATE TABLE IF NOT EXISTS mt_screening_message_types (
    message_type  VARCHAR(20)  PRIMARY KEY,
    category      SMALLINT     NOT NULL,
    enabled       BOOLEAN      NOT NULL DEFAULT TRUE,
    updated_at    TIMESTAMPTZ  NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS mt_screening_fields (
    setting_id    BIGSERIAL    PRIMARY KEY,
    message_type  VARCHAR(20)  NOT NULL REFERENCES mt_screening_message_types(message_type) ON DELETE CASCADE,
    field_key     VARCHAR(40)  NOT NULL,
    field_tag     VARCHAR(10)  NOT NULL,
    field_part    VARCHAR(20)  NOT NULL,
    field_label   VARCHAR(300),
    updated_at    TIMESTAMPTZ  NOT NULL DEFAULT now(),
    CONSTRAINT uq_mt_screening_fields UNIQUE (message_type, field_key)
);

-- Minimum match score: global value (option_key = 'minimum_score') and optional per-type override.
CREATE TABLE IF NOT EXISTS mt_screening_options (
    option_key    VARCHAR(60)  PRIMARY KEY,
    option_value  VARCHAR(500) NOT NULL,
    updated_at    TIMESTAMPTZ  NOT NULL DEFAULT now()
);

ALTER TABLE mt_screening_message_types ADD COLUMN IF NOT EXISTS minimum_score SMALLINT;

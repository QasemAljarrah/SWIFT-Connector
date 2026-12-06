SWIFT Screening Connector: Oracle database scripts (generated from PostgreSQL schema public)

Run EITHER the complete install script OR the numbered files in order (01, 02, 03).
Connect as the schema owner (needs CREATE TABLE and a tablespace quota). Oracle 12c or later.

Files:
  swift_connector_oracle_install.sql     Everything in one file, in the right order. Run it in SQL Developer or SQL*Plus.
  01_tables.sql                          Tables with their columns, primary keys, unique keys and checks.
  02_indexes.sql                         Indexes for faster searches. Run after the tables.
  03_foreign_keys.sql                    Links between tables. Run last.
  99_rollback_drop_tables.sql            Drops the tables again, with their data. Only for undoing a test installation.

Not created the same way on Oracle:
  - risk_countries: index idx_risk_countries_active is partial in PostgreSQL; created on all rows in Oracle.
  - risk_countries: index idx_risk_countries_iso2 duplicates a key; skipped.
  - risk_countries: index idx_risk_countries_iso3 duplicates a key; skipped.
  - screening_detections: index idx_det_evidence_gin (gin) has no Oracle equivalent; skipped (use Oracle Text if needed).
  - screening_detections: index idx_det_matching_score is partial in PostgreSQL; created on all rows in Oracle.
  - screening_detections: index idx_det_message_id is partial in PostgreSQL; created on all rows in Oracle.
  - screening_detections: index idx_det_pending_review is partial in PostgreSQL; created on all rows in Oracle.
  - screening_results: index idx_scr_reference duplicates a key; skipped.
  - swift_bic_directory: index idx_bic_country_pattern duplicates a key; skipped.
  - swift_bic_directory: index idx_bic_full_pattern duplicates a key; skipped.
  - swift_message_fields: index idx_fields_screenable duplicates a key; skipped.
  - swift_messages: index idx_swift_msg_related_trn is partial in PostgreSQL; created on all rows in Oracle.
  - swift_messages: index idx_swift_msg_trn is partial in PostgreSQL; created on all rows in Oracle.
  - swift_messages: index idx_swift_msg_uetr is partial in PostgreSQL; created on all rows in Oracle.
  - swift_messages: index idx_swift_msg_valdate_curr is partial in PostgreSQL; created on all rows in Oracle.

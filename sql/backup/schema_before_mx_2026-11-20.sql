--
-- PostgreSQL database dump
--

\restrict njwseuWfz99d31LI6CKUF3CWL0PgeopguzQHKGRtfBOfaPFNKH6Tn8Nfcd563Ef

-- Dumped from database version 17.11
-- Dumped by pg_dump version 17.11

SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET transaction_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SELECT pg_catalog.set_config('search_path', '', false);
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

--
-- Name: fn_audit_swift_message_status(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.fn_audit_swift_message_status() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF (OLD.current_status IS DISTINCT FROM NEW.current_status) OR (OLD.message_status IS DISTINCT FROM NEW.message_status) THEN
        INSERT INTO swift_message_history (
            message_id,
            event_type,
            old_status,
            previous_status,
            new_status,
            description,
            error_description,
            details,
            actor,
            event_at,
            event_timestamp
        ) VALUES (
            NEW.message_id,
            'STATUS_CHANGE',
            OLD.current_status,
            OLD.current_status,
            NEW.current_status,
            'Automated lifecycle status transition via database trigger.',
            'Automated lifecycle status transition via database trigger.',
            jsonb_build_object(
                'source', 'DATABASE_AUDIT_TRIGGER',
                'updated_at', clock_timestamp()
            ),
            COALESCE(current_setting('app.current_user', true), current_user),
            clock_timestamp(),
            clock_timestamp()
        );
    END IF;
    RETURN NEW;
END;
$$;


--
-- Name: FUNCTION fn_audit_swift_message_status(); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.fn_audit_swift_message_status() IS 'Writes a STATUS_CHANGE history record whenever current_status or message_status changes on swift_messages.';


--
-- Name: fn_sync_screening_detections(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.fn_sync_screening_detections() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    NEW.screening_id := COALESCE(NEW.screening_id, NEW.result_id);
    NEW.result_id := COALESCE(NEW.result_id, NEW.screening_id);
    IF NEW.message_id IS NULL AND NEW.result_id IS NOT NULL THEN
        SELECT sr.message_id INTO NEW.message_id
        FROM screening_results sr
        WHERE sr.result_id = NEW.result_id;
    END IF;
    NEW.matched_field_tag := COALESCE(NEW.matched_field_tag, NEW.field_tag);
    NEW.field_tag := COALESCE(NEW.field_tag, NEW.matched_field_tag);
    NEW.watchlist_entity_name := COALESCE(NEW.watchlist_entity_name, NEW.matched_entity);
    NEW.matched_entity := COALESCE(NEW.matched_entity, NEW.watchlist_entity_name);
    NEW.matching_score := COALESCE(NEW.matching_score, NEW.match_score);
    NEW.match_score := COALESCE(NEW.match_score, NEW.matching_score);
    NEW.matching_type := COALESCE(NEW.matching_type, NEW.match_type, 'FUZZY_NAME');
    NEW.match_type := COALESCE(NEW.match_type, NEW.matching_type, 'FUZZY_NAME');
    IF NEW.detection_reference IS NULL THEN
        NEW.detection_reference := 'DET-' || substr(md5(random()::text), 1, 12);
    END IF;
    NEW.created_at := COALESCE(NEW.created_at, NEW.detected_at, clock_timestamp());
    NEW.detected_at := COALESCE(NEW.detected_at, NEW.created_at, clock_timestamp());
    RETURN NEW;
END;
$$;


--
-- Name: FUNCTION fn_sync_screening_detections(); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.fn_sync_screening_detections() IS 'Resolves aliased columns, auto-populates message_id from parent screening_result, and generates a detection_reference if absent.';


--
-- Name: fn_sync_screening_results(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.fn_sync_screening_results() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    NEW.screening_id := COALESCE(NEW.screening_id, NEW.result_id);
    NEW.max_matching_score := COALESCE(NEW.max_matching_score, NEW.maximum_score, 0.00);
    NEW.maximum_score := COALESCE(NEW.maximum_score, NEW.max_matching_score, 0.00);
    NEW.total_screened_fields := COALESCE(NEW.total_screened_fields, NEW.total_fields, 0);
    NEW.total_fields := COALESCE(NEW.total_fields, NEW.total_screened_fields, 0);
    NEW.screening_metadata := COALESCE(NEW.screening_metadata, NEW.screening_details, '{}'::jsonb);
    NEW.screening_details := COALESCE(NEW.screening_details, NEW.screening_metadata, '{}'::jsonb);
    NEW.screened_at := COALESCE(NEW.screened_at, clock_timestamp());
    RETURN NEW;
END;
$$;


--
-- Name: FUNCTION fn_sync_screening_results(); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.fn_sync_screening_results() IS 'Synchronises dual-named columns in screening_results and defaults screened_at to now on INSERT.';


--
-- Name: fn_sync_swift_message_fields(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.fn_sync_swift_message_fields() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    NEW.tag := COALESCE(NEW.tag, NEW.field_tag);
    NEW.field_tag := COALESCE(NEW.field_tag, NEW.tag);
    NEW.original_value := COALESCE(NEW.original_value, NEW.field_value);
    NEW.field_value := COALESCE(NEW.field_value, NEW.original_value);
    IF NEW.is_screenable IS NULL THEN
        NEW.is_screenable := (NEW.tag IN ('50K', '50A', '50F', '52A', '52D', '56A', '57A', '59', '59A', '59F', '70', '72'));
    END IF;
    RETURN NEW;
END;
$$;


--
-- Name: FUNCTION fn_sync_swift_message_fields(); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.fn_sync_swift_message_fields() IS 'Syncs tag/field_tag and original_value/field_value aliases; auto-classifies screenable SWIFT field tags on INSERT or UPDATE.';


--
-- Name: fn_sync_swift_message_history(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.fn_sync_swift_message_history() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    NEW.error_description := COALESCE(NEW.error_description, NEW.description);
    NEW.description := COALESCE(NEW.description, NEW.error_description);
    NEW.previous_status := COALESCE(NEW.previous_status, NEW.old_status);
    NEW.old_status := COALESCE(NEW.old_status, NEW.previous_status);
    NEW.event_timestamp := COALESCE(NEW.event_timestamp, NEW.event_at, clock_timestamp());
    NEW.event_at := COALESCE(NEW.event_at, NEW.event_timestamp, clock_timestamp());
    RETURN NEW;
END;
$$;


--
-- Name: FUNCTION fn_sync_swift_message_history(); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.fn_sync_swift_message_history() IS 'Keeps description/error_description and old_status/previous_status aliases in sync; defaults event timestamps on INSERT.';


--
-- Name: fn_sync_swift_messages(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.fn_sync_swift_messages() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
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


--
-- Name: FUNCTION fn_sync_swift_messages(); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.fn_sync_swift_messages() IS 'Keeps aliased columns (raw_message/original_message, transaction_reference/message_reference, current_status/message_status) in sync on every INSERT or UPDATE.';


--
-- Name: fn_touch_updated_at(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.fn_touch_updated_at() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    NEW.updated_at = clock_timestamp();
    RETURN NEW;
END;
$$;


--
-- Name: FUNCTION fn_touch_updated_at(); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.fn_touch_updated_at() IS 'Generic trigger function that stamps updated_at with the current clock on every row update.';


SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: app_login_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.app_login_events (
    event_id bigint NOT NULL,
    username character varying(64) NOT NULL,
    user_id bigint,
    event_type character varying(40) NOT NULL,
    success boolean DEFAULT true NOT NULL,
    detail character varying(400),
    ip_address character varying(64),
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: app_login_events_event_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.app_login_events_event_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: app_login_events_event_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.app_login_events_event_id_seq OWNED BY public.app_login_events.event_id;


--
-- Name: app_user_sessions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.app_user_sessions (
    session_key character(64) NOT NULL,
    user_id bigint,
    username character varying(64) NOT NULL,
    display_name character varying(150) DEFAULT ''::character varying NOT NULL,
    role character varying(20) DEFAULT 'analyst'::character varying NOT NULL,
    access_token text DEFAULT ''::text NOT NULL,
    auth_url text,
    expires_at timestamp with time zone NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    last_seen_at timestamp with time zone DEFAULT now() NOT NULL,
    ip_address character varying(64),
    user_agent character varying(300)
);


--
-- Name: app_users; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.app_users (
    user_id bigint NOT NULL,
    username character varying(64) NOT NULL,
    password_hash text NOT NULL,
    display_name character varying(150) DEFAULT ''::character varying NOT NULL,
    email character varying(254),
    role character varying(20) DEFAULT 'analyst'::character varying NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    failed_attempts smallint DEFAULT 0 NOT NULL,
    locked_until timestamp with time zone,
    last_login_at timestamp with time zone,
    password_changed_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_app_users_role CHECK (((role)::text = ANY ((ARRAY['admin'::character varying, 'analyst'::character varying, 'viewer'::character varying])::text[])))
);


--
-- Name: app_users_user_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.app_users_user_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: app_users_user_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.app_users_user_id_seq OWNED BY public.app_users.user_id;


--
-- Name: mt_screening_fields; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mt_screening_fields (
    setting_id bigint NOT NULL,
    message_type character varying(20) NOT NULL,
    field_key character varying(40) NOT NULL,
    field_tag character varying(10) NOT NULL,
    field_part character varying(20) NOT NULL,
    field_label character varying(300),
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: mt_screening_fields_setting_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.mt_screening_fields_setting_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: mt_screening_fields_setting_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.mt_screening_fields_setting_id_seq OWNED BY public.mt_screening_fields.setting_id;


--
-- Name: mt_screening_message_types; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mt_screening_message_types (
    message_type character varying(20) NOT NULL,
    category smallint NOT NULL,
    enabled boolean DEFAULT true NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    minimum_score smallint
);


--
-- Name: mt_screening_options; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mt_screening_options (
    option_key character varying(60) NOT NULL,
    option_value character varying(500) NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: risk_countries; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.risk_countries (
    country_id integer NOT NULL,
    country_name character varying(150) NOT NULL,
    country_code_numeric character(3),
    iso_alpha2 character(2) NOT NULL,
    iso_alpha3 character(3) NOT NULL,
    risk_category character varying(50) NOT NULL,
    risk_level character varying(20) NOT NULL,
    fatf_status character varying(150),
    action_required character varying(255),
    sanctions_regime character varying(255),
    is_active boolean DEFAULT true NOT NULL,
    source_url text,
    metadata jsonb DEFAULT '{}'::jsonb,
    created_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    updated_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT chk_risk_countries_iso2 CHECK ((iso_alpha2 ~ '^[A-Z]{2}$'::text)),
    CONSTRAINT chk_risk_countries_iso3 CHECK ((iso_alpha3 ~ '^[A-Z]{3}$'::text)),
    CONSTRAINT chk_risk_level CHECK (((risk_level)::text = ANY ((ARRAY['CRITICAL'::character varying, 'HIGH'::character varying, 'MEDIUM'::character varying, 'LOW'::character varying])::text[])))
);


--
-- Name: TABLE risk_countries; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.risk_countries IS 'Master reference of sanctioned and FATF high-risk jurisdictions for geographical screening.';


--
-- Name: risk_countries_country_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.risk_countries ALTER COLUMN country_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.risk_countries_country_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: screening_detections; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.screening_detections (
    detection_id bigint NOT NULL,
    result_id bigint NOT NULL,
    field_id bigint,
    field_tag character varying(20) NOT NULL,
    original_value text,
    normalized_value text,
    matched_entity character varying(500),
    watchlist_id character varying(100),
    watchlist_name character varying(200),
    match_score numeric(7,4),
    match_type character varying(30),
    matching_evidence jsonb,
    detected_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP,
    detection_reference character varying(64),
    screening_id bigint,
    message_id bigint,
    matched_field_tag character varying(10),
    matched_field_name character varying(100),
    watchlist_entity_name character varying(255),
    watchlist_entity_id character varying(64),
    watchlist_entity_type character varying(50),
    matching_type character varying(50),
    matching_score numeric(5,2),
    disposition character varying(30) DEFAULT 'PENDING_REVIEW'::character varying,
    disposition_notes text,
    reviewed_by character varying(100),
    reviewed_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT clock_timestamp()
);


--
-- Name: TABLE screening_detections; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.screening_detections IS 'Detailed individual hits identifying matched entities, scores, matching evidence, and compliance disposition.';


--
-- Name: COLUMN screening_detections.matching_evidence; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.screening_detections.matching_evidence IS 'JSONB payload storing token matches, algorithm scores, Levenshtein distance, aliases, and matched attributes.';


--
-- Name: screening_detections_detection_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.screening_detections ALTER COLUMN detection_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.screening_detections_detection_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: screening_results; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.screening_results (
    result_id bigint NOT NULL,
    message_id bigint NOT NULL,
    screening_reference character varying(100) NOT NULL,
    screening_status character varying(30) NOT NULL,
    maximum_score numeric(7,4),
    total_fields integer DEFAULT 0,
    total_detections integer DEFAULT 0,
    screening_profile character varying(100),
    engine_version character varying(50),
    screened_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP,
    screening_details jsonb,
    screening_id bigint,
    max_matching_score numeric(5,2) DEFAULT 0.00,
    total_screened_fields integer DEFAULT 0,
    match_threshold numeric(5,2) DEFAULT 85.00,
    execution_duration_ms integer,
    screened_by character varying(100) DEFAULT 'SYSTEM_CONNECTOR'::character varying,
    screening_metadata jsonb DEFAULT '{}'::jsonb,
    created_at timestamp with time zone DEFAULT clock_timestamp()
);


--
-- Name: TABLE screening_results; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.screening_results IS 'Audit log of screening engine execution passes, overall verdict, and aggregate risk metrics.';


--
-- Name: COLUMN screening_results.screening_status; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.screening_results.screening_status IS 'Overall screening verdict: CLEAR (no hits), HIT (confirmed/high confidence match), ERROR (engine failure).';


--
-- Name: screening_results_result_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.screening_results ALTER COLUMN result_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.screening_results_result_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: swift_bic_directory; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.swift_bic_directory (
    bic_id bigint NOT NULL,
    bic8 character varying(8) NOT NULL,
    branch_code character varying(3) NOT NULL,
    full_bic character varying(11) NOT NULL,
    iso_country character varying(2),
    institution_name character varying(200) NOT NULL,
    branch_info character varying(150),
    city character varying(100),
    country_name character varying(100),
    physical_address character varying(300),
    location character varying(150),
    pob_number character varying(50),
    pob_location character varying(100),
    subtype character varying(10),
    services character varying(50),
    extra_info character varying(50),
    created_at timestamp with time zone DEFAULT clock_timestamp()
);


--
-- Name: swift_bic_directory_bic_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.swift_bic_directory_bic_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: swift_bic_directory_bic_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.swift_bic_directory_bic_id_seq OWNED BY public.swift_bic_directory.bic_id;


--
-- Name: swift_message_fields; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.swift_message_fields (
    field_id bigint NOT NULL,
    message_id bigint NOT NULL,
    field_tag character varying(20) NOT NULL,
    field_option character varying(5),
    field_value text,
    normalized_value text,
    field_sequence integer NOT NULL,
    created_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP,
    tag character varying(10),
    original_value text,
    field_name character varying(100),
    qualifier character varying(35),
    parsed_components jsonb DEFAULT '{}'::jsonb,
    is_screenable boolean DEFAULT false
);


--
-- Name: TABLE swift_message_fields; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.swift_message_fields IS 'Decomposed SWIFT tags and parsed components for transaction processing and watchlist screening.';


--
-- Name: COLUMN swift_message_fields.normalized_value; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.swift_message_fields.normalized_value IS 'Sanitized, uppercase text stripped of formatting markers for deterministic fuzzy screening.';


--
-- Name: swift_message_fields_field_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.swift_message_fields ALTER COLUMN field_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.swift_message_fields_field_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: swift_message_history; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.swift_message_history (
    history_id bigint NOT NULL,
    message_id bigint NOT NULL,
    event_type character varying(100) NOT NULL,
    description text,
    old_status character varying(30),
    new_status character varying(30),
    event_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP,
    error_description text,
    previous_status character varying(50),
    error_code character varying(50),
    details jsonb DEFAULT '{}'::jsonb,
    actor character varying(100) DEFAULT 'SYSTEM'::character varying,
    event_timestamp timestamp with time zone DEFAULT clock_timestamp()
);


--
-- Name: TABLE swift_message_history; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.swift_message_history IS 'Immutable compliance audit trail tracking transaction lifecycle, state transitions, and exception events.';


--
-- Name: swift_message_history_history_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.swift_message_history ALTER COLUMN history_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.swift_message_history_history_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: swift_messages; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.swift_messages (
    message_id bigint NOT NULL,
    message_reference character varying(100),
    message_type character varying(10) NOT NULL,
    direction character varying(20) NOT NULL,
    sender_bic character varying(20),
    receiver_bic character varying(20),
    uetr character varying(100),
    raw_message text NOT NULL,
    message_hash character(64),
    message_status character varying(30) DEFAULT 'RECEIVED'::character varying,
    received_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP,
    created_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP,
    message_uuid uuid DEFAULT gen_random_uuid(),
    transaction_reference character varying(64),
    related_reference character varying(64),
    currency character varying(3),
    amount numeric(18,4),
    value_date date,
    original_message text,
    current_status character varying(30),
    source_channel character varying(50) DEFAULT 'SWIFT_ALLIANCE_ACCESS'::character varying,
    updated_at timestamp with time zone DEFAULT clock_timestamp()
);


--
-- Name: TABLE swift_messages; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.swift_messages IS 'Stores unaltered original SWIFT FIN/MX messages with primary transaction attributes and lifecycle status.';


--
-- Name: COLUMN swift_messages.uetr; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.swift_messages.uetr IS 'SWIFT Unique End-to-End Transaction Reference (RFC 4122 UUID).';


--
-- Name: COLUMN swift_messages.message_hash; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.swift_messages.message_hash IS 'SHA-256 cryptographic hash of original_message for tamper detection and integrity verification.';


--
-- Name: swift_messages_message_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.swift_messages ALTER COLUMN message_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.swift_messages_message_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: v_daily_screening_metrics; Type: VIEW; Schema: public; Owner: -
--

CREATE VIEW public.v_daily_screening_metrics AS
 SELECT date_trunc('day'::text, screened_at) AS screening_date,
    count(result_id) AS total_screened_messages,
    count(
        CASE
            WHEN ((screening_status)::text = 'CLEAR'::text) THEN 1
            ELSE NULL::integer
        END) AS total_clear,
    count(
        CASE
            WHEN ((screening_status)::text = 'HIT'::text) THEN 1
            ELSE NULL::integer
        END) AS total_hits,
    count(
        CASE
            WHEN ((screening_status)::text = 'ERROR'::text) THEN 1
            ELSE NULL::integer
        END) AS total_errors,
    round((((count(
        CASE
            WHEN ((screening_status)::text = 'HIT'::text) THEN 1
            ELSE NULL::integer
        END))::numeric / (NULLIF(count(result_id), 0))::numeric) * (100)::numeric), 2) AS hit_rate_percentage,
    round(avg(execution_duration_ms), 2) AS avg_duration_ms,
    max(COALESCE(max_matching_score, maximum_score, 0.00)) AS peak_matching_score
   FROM public.screening_results sr
  GROUP BY (date_trunc('day'::text, screened_at))
  ORDER BY (date_trunc('day'::text, screened_at)) DESC;


--
-- Name: VIEW v_daily_screening_metrics; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON VIEW public.v_daily_screening_metrics IS 'Daily transaction screening volumes, clear/hit rates, and processing latency aggregates.';


--
-- Name: v_pending_compliance_reviews; Type: VIEW; Schema: public; Owner: -
--

CREATE VIEW public.v_pending_compliance_reviews AS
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
   FROM ((public.screening_detections sd
     JOIN public.screening_results sr ON (((sd.screening_id = sr.result_id) OR (sd.result_id = sr.result_id))))
     JOIN public.swift_messages m ON (((sd.message_id = m.message_id) OR (sr.message_id = m.message_id))))
  WHERE ((sd.disposition)::text = 'PENDING_REVIEW'::text)
  ORDER BY COALESCE(sd.matching_score, sd.match_score) DESC NULLS LAST, m.received_at;


--
-- Name: VIEW v_pending_compliance_reviews; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON VIEW public.v_pending_compliance_reviews IS 'Triage workbench view displaying pending hits sorted by risk score for AML compliance officers.';


--
-- Name: v_swift_screening_summary; Type: VIEW; Schema: public; Owner: -
--

CREATE VIEW public.v_swift_screening_summary AS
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
           FROM public.screening_detections sd
          WHERE (((sd.screening_id = sr.result_id) OR (sd.result_id = sr.result_id)) AND ((sd.disposition)::text = 'PENDING_REVIEW'::text))) AS pending_detections_count
   FROM (public.swift_messages m
     LEFT JOIN LATERAL ( SELECT s.result_id,
            s.message_id,
            s.screening_reference,
            s.screening_status,
            s.maximum_score,
            s.total_fields,
            s.total_detections,
            s.screening_profile,
            s.engine_version,
            s.screened_at,
            s.screening_details,
            s.screening_id,
            s.max_matching_score,
            s.total_screened_fields,
            s.match_threshold,
            s.execution_duration_ms,
            s.screened_by,
            s.screening_metadata,
            s.created_at
           FROM public.screening_results s
          WHERE (s.message_id = m.message_id)
          ORDER BY s.screened_at DESC, s.result_id DESC
         LIMIT 1) sr ON (true));


--
-- Name: VIEW v_swift_screening_summary; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON VIEW public.v_swift_screening_summary IS 'Real-time operational view joining each SWIFT transaction with its latest screening execution result.';


--
-- Name: app_login_events event_id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.app_login_events ALTER COLUMN event_id SET DEFAULT nextval('public.app_login_events_event_id_seq'::regclass);


--
-- Name: app_users user_id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.app_users ALTER COLUMN user_id SET DEFAULT nextval('public.app_users_user_id_seq'::regclass);


--
-- Name: mt_screening_fields setting_id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mt_screening_fields ALTER COLUMN setting_id SET DEFAULT nextval('public.mt_screening_fields_setting_id_seq'::regclass);


--
-- Name: swift_bic_directory bic_id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.swift_bic_directory ALTER COLUMN bic_id SET DEFAULT nextval('public.swift_bic_directory_bic_id_seq'::regclass);


--
-- Name: app_login_events app_login_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.app_login_events
    ADD CONSTRAINT app_login_events_pkey PRIMARY KEY (event_id);


--
-- Name: app_user_sessions app_user_sessions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.app_user_sessions
    ADD CONSTRAINT app_user_sessions_pkey PRIMARY KEY (session_key);


--
-- Name: app_users app_users_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.app_users
    ADD CONSTRAINT app_users_pkey PRIMARY KEY (user_id);


--
-- Name: app_users app_users_username_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.app_users
    ADD CONSTRAINT app_users_username_key UNIQUE (username);


--
-- Name: mt_screening_fields mt_screening_fields_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mt_screening_fields
    ADD CONSTRAINT mt_screening_fields_pkey PRIMARY KEY (setting_id);


--
-- Name: mt_screening_message_types mt_screening_message_types_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mt_screening_message_types
    ADD CONSTRAINT mt_screening_message_types_pkey PRIMARY KEY (message_type);


--
-- Name: mt_screening_options mt_screening_options_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mt_screening_options
    ADD CONSTRAINT mt_screening_options_pkey PRIMARY KEY (option_key);


--
-- Name: risk_countries risk_countries_iso_alpha2_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.risk_countries
    ADD CONSTRAINT risk_countries_iso_alpha2_key UNIQUE (iso_alpha2);


--
-- Name: risk_countries risk_countries_iso_alpha3_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.risk_countries
    ADD CONSTRAINT risk_countries_iso_alpha3_key UNIQUE (iso_alpha3);


--
-- Name: risk_countries risk_countries_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.risk_countries
    ADD CONSTRAINT risk_countries_pkey PRIMARY KEY (country_id);


--
-- Name: screening_detections screening_detections_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.screening_detections
    ADD CONSTRAINT screening_detections_pkey PRIMARY KEY (detection_id);


--
-- Name: screening_results screening_results_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.screening_results
    ADD CONSTRAINT screening_results_pkey PRIMARY KEY (result_id);


--
-- Name: screening_results screening_results_screening_reference_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.screening_results
    ADD CONSTRAINT screening_results_screening_reference_key UNIQUE (screening_reference);


--
-- Name: swift_bic_directory swift_bic_directory_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.swift_bic_directory
    ADD CONSTRAINT swift_bic_directory_pkey PRIMARY KEY (bic_id);


--
-- Name: swift_message_fields swift_message_fields_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.swift_message_fields
    ADD CONSTRAINT swift_message_fields_pkey PRIMARY KEY (field_id);


--
-- Name: swift_message_history swift_message_history_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.swift_message_history
    ADD CONSTRAINT swift_message_history_pkey PRIMARY KEY (history_id);


--
-- Name: swift_messages swift_messages_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.swift_messages
    ADD CONSTRAINT swift_messages_pkey PRIMARY KEY (message_id);


--
-- Name: mt_screening_fields uq_mt_screening_fields; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mt_screening_fields
    ADD CONSTRAINT uq_mt_screening_fields UNIQUE (message_type, field_key);


--
-- Name: idx_app_events_username; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_app_events_username ON public.app_login_events USING btree (username, created_at DESC);


--
-- Name: idx_app_sessions_expires; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_app_sessions_expires ON public.app_user_sessions USING btree (expires_at);


--
-- Name: idx_app_sessions_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_app_sessions_user ON public.app_user_sessions USING btree (user_id);


--
-- Name: idx_bic8; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bic8 ON public.swift_bic_directory USING btree (bic8);


--
-- Name: idx_bic_branch_code; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bic_branch_code ON public.swift_bic_directory USING btree (branch_code);


--
-- Name: idx_bic_city_pattern; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bic_city_pattern ON public.swift_bic_directory USING btree (city varchar_pattern_ops);


--
-- Name: idx_bic_country; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bic_country ON public.swift_bic_directory USING btree (country_name);


--
-- Name: idx_bic_country_pattern; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bic_country_pattern ON public.swift_bic_directory USING btree (country_name varchar_pattern_ops);


--
-- Name: idx_bic_full; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bic_full ON public.swift_bic_directory USING btree (full_bic);


--
-- Name: idx_bic_full_pattern; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bic_full_pattern ON public.swift_bic_directory USING btree (full_bic varchar_pattern_ops);


--
-- Name: idx_bic_iso; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bic_iso ON public.swift_bic_directory USING btree (iso_country);


--
-- Name: idx_bic_name_pattern; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bic_name_pattern ON public.swift_bic_directory USING btree (institution_name varchar_pattern_ops);


--
-- Name: idx_det_evidence_gin; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_det_evidence_gin ON public.screening_detections USING gin (matching_evidence);


--
-- Name: idx_det_matching_score; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_det_matching_score ON public.screening_detections USING btree (matching_score DESC) WHERE (matching_score IS NOT NULL);


--
-- Name: idx_det_message_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_det_message_id ON public.screening_detections USING btree (message_id) WHERE (message_id IS NOT NULL);


--
-- Name: idx_det_pending_review; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_det_pending_review ON public.screening_detections USING btree (screening_id, matching_score DESC) WHERE ((disposition)::text = 'PENDING_REVIEW'::text);


--
-- Name: idx_det_result_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_det_result_id ON public.screening_detections USING btree (result_id);


--
-- Name: idx_det_screening_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_det_screening_id ON public.screening_detections USING btree (screening_id);


--
-- Name: idx_det_watchlist_entity; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_det_watchlist_entity ON public.screening_detections USING btree (watchlist_name, watchlist_id);


--
-- Name: idx_fields_msg_tag; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_fields_msg_tag ON public.swift_message_fields USING btree (message_id, tag);


--
-- Name: idx_fields_screenable; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_fields_screenable ON public.swift_message_fields USING btree (message_id, tag) WHERE (is_screenable IS TRUE);


--
-- Name: idx_fields_tag; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_fields_tag ON public.swift_message_fields USING btree (tag);


--
-- Name: idx_hist_event_timestamp; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_hist_event_timestamp ON public.swift_message_history USING btree (event_timestamp DESC);


--
-- Name: idx_hist_event_type; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_hist_event_type ON public.swift_message_history USING btree (event_type);


--
-- Name: idx_hist_msg_timeline; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_hist_msg_timeline ON public.swift_message_history USING btree (message_id, event_timestamp);


--
-- Name: idx_risk_countries_active; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_risk_countries_active ON public.risk_countries USING btree (risk_category, risk_level) WHERE (is_active IS TRUE);


--
-- Name: idx_risk_countries_iso2; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_risk_countries_iso2 ON public.risk_countries USING btree (iso_alpha2);


--
-- Name: idx_risk_countries_iso3; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_risk_countries_iso3 ON public.risk_countries USING btree (iso_alpha3);


--
-- Name: idx_scr_msg_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_scr_msg_id ON public.screening_results USING btree (message_id);


--
-- Name: idx_scr_profile_version; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_scr_profile_version ON public.screening_results USING btree (screening_profile, engine_version);


--
-- Name: idx_scr_reference; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_scr_reference ON public.screening_results USING btree (screening_reference);


--
-- Name: idx_scr_screened_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_scr_screened_at ON public.screening_results USING btree (screened_at DESC);


--
-- Name: idx_scr_status_score; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_scr_status_score ON public.screening_results USING btree (screening_status, max_matching_score DESC);


--
-- Name: idx_swift_msg_bics; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_swift_msg_bics ON public.swift_messages USING btree (sender_bic, receiver_bic);


--
-- Name: idx_swift_msg_hash; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_swift_msg_hash ON public.swift_messages USING btree (message_hash);


--
-- Name: idx_swift_msg_received_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_swift_msg_received_at ON public.swift_messages USING btree (received_at DESC);


--
-- Name: idx_swift_msg_related_trn; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_swift_msg_related_trn ON public.swift_messages USING btree (related_reference) WHERE (related_reference IS NOT NULL);


--
-- Name: idx_swift_msg_status_dir; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_swift_msg_status_dir ON public.swift_messages USING btree (current_status, direction);


--
-- Name: idx_swift_msg_trn; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_swift_msg_trn ON public.swift_messages USING btree (transaction_reference) WHERE (transaction_reference IS NOT NULL);


--
-- Name: idx_swift_msg_type; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_swift_msg_type ON public.swift_messages USING btree (message_type);


--
-- Name: idx_swift_msg_uetr; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_swift_msg_uetr ON public.swift_messages USING btree (uetr) WHERE (uetr IS NOT NULL);


--
-- Name: idx_swift_msg_valdate_curr; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_swift_msg_valdate_curr ON public.swift_messages USING btree (value_date, currency) WHERE (value_date IS NOT NULL);


--
-- Name: risk_countries trg_risk_countries_updated_at; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_risk_countries_updated_at BEFORE UPDATE ON public.risk_countries FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: swift_messages trg_swift_message_status_audit; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_swift_message_status_audit AFTER UPDATE OF current_status, message_status ON public.swift_messages FOR EACH ROW EXECUTE FUNCTION public.fn_audit_swift_message_status();


--
-- Name: swift_messages trg_swift_messages_updated_at; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_swift_messages_updated_at BEFORE UPDATE ON public.swift_messages FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at();


--
-- Name: screening_detections trg_sync_screening_detections; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_sync_screening_detections BEFORE INSERT OR UPDATE ON public.screening_detections FOR EACH ROW EXECUTE FUNCTION public.fn_sync_screening_detections();


--
-- Name: screening_results trg_sync_screening_results; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_sync_screening_results BEFORE INSERT OR UPDATE ON public.screening_results FOR EACH ROW EXECUTE FUNCTION public.fn_sync_screening_results();


--
-- Name: swift_message_fields trg_sync_swift_message_fields; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_sync_swift_message_fields BEFORE INSERT OR UPDATE ON public.swift_message_fields FOR EACH ROW EXECUTE FUNCTION public.fn_sync_swift_message_fields();


--
-- Name: swift_message_history trg_sync_swift_message_history; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_sync_swift_message_history BEFORE INSERT OR UPDATE ON public.swift_message_history FOR EACH ROW EXECUTE FUNCTION public.fn_sync_swift_message_history();


--
-- Name: swift_messages trg_sync_swift_messages; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_sync_swift_messages BEFORE INSERT OR UPDATE ON public.swift_messages FOR EACH ROW EXECUTE FUNCTION public.fn_sync_swift_messages();


--
-- Name: app_user_sessions app_user_sessions_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.app_user_sessions
    ADD CONSTRAINT app_user_sessions_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.app_users(user_id) ON DELETE CASCADE;


--
-- Name: mt_screening_fields mt_screening_fields_message_type_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mt_screening_fields
    ADD CONSTRAINT mt_screening_fields_message_type_fkey FOREIGN KEY (message_type) REFERENCES public.mt_screening_message_types(message_type) ON DELETE CASCADE;


--
-- Name: screening_detections screening_detections_field_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.screening_detections
    ADD CONSTRAINT screening_detections_field_id_fkey FOREIGN KEY (field_id) REFERENCES public.swift_message_fields(field_id);


--
-- Name: screening_detections screening_detections_result_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.screening_detections
    ADD CONSTRAINT screening_detections_result_id_fkey FOREIGN KEY (result_id) REFERENCES public.screening_results(result_id);


--
-- Name: screening_results screening_results_message_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.screening_results
    ADD CONSTRAINT screening_results_message_id_fkey FOREIGN KEY (message_id) REFERENCES public.swift_messages(message_id);


--
-- Name: swift_message_fields swift_message_fields_message_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.swift_message_fields
    ADD CONSTRAINT swift_message_fields_message_id_fkey FOREIGN KEY (message_id) REFERENCES public.swift_messages(message_id);


--
-- Name: swift_message_history swift_message_history_message_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.swift_message_history
    ADD CONSTRAINT swift_message_history_message_id_fkey FOREIGN KEY (message_id) REFERENCES public.swift_messages(message_id);


--
-- Name: SCHEMA public; Type: ACL; Schema: -; Owner: -
--

GRANT ALL ON SCHEMA public TO swift_app;


--
-- Name: FUNCTION fn_audit_swift_message_status(); Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON FUNCTION public.fn_audit_swift_message_status() TO swift_app;


--
-- Name: FUNCTION fn_sync_screening_detections(); Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON FUNCTION public.fn_sync_screening_detections() TO swift_app;


--
-- Name: FUNCTION fn_sync_screening_results(); Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON FUNCTION public.fn_sync_screening_results() TO swift_app;


--
-- Name: FUNCTION fn_sync_swift_message_fields(); Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON FUNCTION public.fn_sync_swift_message_fields() TO swift_app;


--
-- Name: FUNCTION fn_sync_swift_message_history(); Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON FUNCTION public.fn_sync_swift_message_history() TO swift_app;


--
-- Name: FUNCTION fn_sync_swift_messages(); Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON FUNCTION public.fn_sync_swift_messages() TO swift_app;


--
-- Name: FUNCTION fn_touch_updated_at(); Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON FUNCTION public.fn_touch_updated_at() TO swift_app;


--
-- Name: TABLE risk_countries; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.risk_countries TO swift_app;


--
-- Name: SEQUENCE risk_countries_country_id_seq; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON SEQUENCE public.risk_countries_country_id_seq TO swift_app;


--
-- Name: TABLE screening_detections; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.screening_detections TO swift_app;


--
-- Name: SEQUENCE screening_detections_detection_id_seq; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON SEQUENCE public.screening_detections_detection_id_seq TO swift_app;


--
-- Name: TABLE screening_results; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.screening_results TO swift_app;


--
-- Name: SEQUENCE screening_results_result_id_seq; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON SEQUENCE public.screening_results_result_id_seq TO swift_app;


--
-- Name: TABLE swift_message_fields; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.swift_message_fields TO swift_app;


--
-- Name: SEQUENCE swift_message_fields_field_id_seq; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON SEQUENCE public.swift_message_fields_field_id_seq TO swift_app;


--
-- Name: TABLE swift_message_history; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.swift_message_history TO swift_app;


--
-- Name: SEQUENCE swift_message_history_history_id_seq; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON SEQUENCE public.swift_message_history_history_id_seq TO swift_app;


--
-- Name: TABLE swift_messages; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.swift_messages TO swift_app;


--
-- Name: SEQUENCE swift_messages_message_id_seq; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON SEQUENCE public.swift_messages_message_id_seq TO swift_app;


--
-- Name: TABLE v_daily_screening_metrics; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.v_daily_screening_metrics TO swift_app;


--
-- Name: TABLE v_pending_compliance_reviews; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.v_pending_compliance_reviews TO swift_app;


--
-- Name: TABLE v_swift_screening_summary; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.v_swift_screening_summary TO swift_app;


--
-- Name: DEFAULT PRIVILEGES FOR SEQUENCES; Type: DEFAULT ACL; Schema: public; Owner: -
--

ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public GRANT ALL ON SEQUENCES TO swift_app;


--
-- Name: DEFAULT PRIVILEGES FOR FUNCTIONS; Type: DEFAULT ACL; Schema: public; Owner: -
--

ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public GRANT ALL ON FUNCTIONS TO swift_app;


--
-- Name: DEFAULT PRIVILEGES FOR TABLES; Type: DEFAULT ACL; Schema: public; Owner: -
--

ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public GRANT SELECT,INSERT,DELETE,UPDATE ON TABLES TO swift_app;


--
-- PostgreSQL database dump complete
--

\unrestrict njwseuWfz99d31LI6CKUF3CWL0PgeopguzQHKGRtfBOfaPFNKH6Tn8Nfcd563Ef


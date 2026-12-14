-- IMS fresh database: complete application schema (release e5170dd, = live Supabase after Gate 5C C6-C11).
-- Source: schema of the verified post-migration backup ims-backup-20261127-151649Z-027afc74.imsbak (41 tables),
-- restored locally and dumped schema-only. Adapted for PostgreSQL 13: removed 2 psql \restrict guards,
-- 1 PG17-only SET, CREATE SCHEMA/COMMENT public (2), and 150 policies
-- (rebuilt by 20_security.sql for the real runtime role). Everything else is byte-for-byte the live schema.
-- WHO: the database OWNER role (knowit_ims_owner), connected to the new, empty IMS database. Not the runtime role.
\set ON_ERROR_STOP on
BEGIN;
DO $empty$ BEGIN
  IF EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public') THEN
    RAISE EXCEPTION 'IMS_FRESH_INIT_REFUSED: schema public is not empty; this file only initializes a NEW database';
  END IF;
  IF current_setting('server_version_num')::int < 130000 THEN
    RAISE EXCEPTION 'IMS_FRESH_INIT_REFUSED: PostgreSQL 13 or newer required';
  END IF;
END $empty$;
--
-- PostgreSQL database dump
--


-- Dumped from database version 17.12
-- Dumped by pg_dump version 17.12

SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SELECT pg_catalog.set_config('search_path', '', false);
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;

--
-- Name: public; Type: SCHEMA; Schema: -; Owner: -
--



--
-- Name: SCHEMA public; Type: COMMENT; Schema: -; Owner: -
--



--
-- Name: ims_audit_log_append_only(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.ims_audit_log_append_only() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public'
    AS $$
BEGIN
  RAISE EXCEPTION 'IMS_AUDIT_LOG_APPEND_ONLY: audit_logs rows cannot be changed or removed (%)', TG_OP
    USING ERRCODE = 'insufficient_privilege';
END $$;


--
-- Name: ims_enforce_user_account_limit(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.ims_enforce_user_account_limit() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public'
    AS $$
DECLARE
    n integer;
    lim integer;
BEGIN
    PERFORM 1 FROM public.account_limits WHERE id = 1 FOR UPDATE;
    IF NEW.role = 'ADMIN' THEN
        SELECT max_admin INTO lim FROM public.account_limits WHERE id = 1;
    ELSE
        SELECT max_staff INTO lim FROM public.account_limits WHERE id = 1;
    END IF;
    SELECT count(*) INTO n
    FROM public.users
    WHERE role = NEW.role
      AND deleted_at IS NULL
      AND id IS DISTINCT FROM NEW.id;
    IF n >= lim THEN
        RAISE EXCEPTION 'IMS_ACCOUNT_LIMIT_REACHED role=% maximum=%', NEW.role, lim
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;


--
-- Name: ims_refuse_aadhaar_document(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.ims_refuse_aadhaar_document() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public'
    AS $_$
DECLARE label text;
BEGIN
  SELECT coalesce(NEW.document_type, '') || ' ' || coalesce(f.original_name, '') INTO label FROM public.files f WHERE f.id = NEW.file_id;
  label := coalesce(label, coalesce(NEW.document_type, ''));
  -- Udyog Aadhaar is an MSME business registration, not a person's Aadhaar: it is allowed.
  label := regexp_replace(label, 'udyog[^a-z]*(aadhaa?r|aadhar|adhaar|adhar)', ' ', 'gi');
  IF label ~* '(^|[^a-z])(aadhaa?r|aadhar|adhaar|adhar|uidai)(card)?([^a-z]|$)' THEN
    RAISE EXCEPTION 'IMS_AADHAAR_NOT_COLLECTED: Aadhaar documents are not collected by IMS'
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $_$;


--
-- Name: ims_refuse_aadhaar_file_name(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.ims_refuse_aadhaar_file_name() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public'
    AS $_$
BEGIN
  IF NEW.original_name IS DISTINCT FROM OLD.original_name
     AND regexp_replace(NEW.original_name, 'udyog[^a-z]*(aadhaa?r|aadhar|adhaar|adhar)', ' ', 'gi')
         ~* '(^|[^a-z])(aadhaa?r|aadhar|adhaar|adhar|uidai)(card)?([^a-z]|$)'
     AND EXISTS (SELECT 1 FROM public.service_job_documents d WHERE d.file_id = NEW.id) THEN
    RAISE EXCEPTION 'IMS_AADHAAR_NOT_COLLECTED: Aadhaar documents are not collected by IMS'
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $_$;


--
-- Name: ims_service_adjustment_append_only(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.ims_service_adjustment_append_only() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public'
    AS $$
BEGIN
  RAISE EXCEPTION 'IMS_ADJUSTMENT_APPEND_ONLY: service_bill_adjustments rows cannot be changed or removed (%)', TG_OP
    USING ERRCODE = 'insufficient_privilege';
END $$;


SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: account_limits; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.account_limits (
    id smallint DEFAULT 1 NOT NULL,
    max_admin integer DEFAULT 1 NOT NULL,
    max_staff integer DEFAULT 4 NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT account_limits_id_check CHECK ((id = 1)),
    CONSTRAINT account_limits_max_admin_check CHECK ((max_admin = 1)),
    CONSTRAINT account_limits_max_staff_check CHECK ((max_staff = 4))
);


--
-- Name: audit_logs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.audit_logs (
    id bigint NOT NULL,
    actor_id bigint,
    category character varying(30) DEFAULT 'Business'::character varying NOT NULL,
    action character varying(100) NOT NULL,
    entity_type character varying(100) NOT NULL,
    entity_id character varying(100),
    summary text,
    before_data jsonb,
    after_data jsonb,
    reason text,
    ip_address character varying(64),
    user_agent text,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: audit_logs_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.audit_logs ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.audit_logs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: backup_runs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.backup_runs (
    id bigint NOT NULL,
    started_at timestamp with time zone DEFAULT now() NOT NULL,
    finished_at timestamp with time zone,
    status character varying(30) DEFAULT 'Pending'::character varying NOT NULL,
    storage_key character varying(300),
    size_bytes bigint,
    created_by bigint,
    error_message text
);


--
-- Name: backup_runs_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.backup_runs ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.backup_runs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: course_subtypes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.course_subtypes (
    id bigint NOT NULL,
    course_id bigint NOT NULL,
    name character varying(150) NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    fee numeric(12,2),
    CONSTRAINT course_subtypes_fee_check CHECK (((fee >= (0)::numeric) AND (fee <> 'NaN'::numeric)))
);


--
-- Name: course_subtypes_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.course_subtypes ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.course_subtypes_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: courses; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.courses (
    id bigint NOT NULL,
    code character varying(32) NOT NULL,
    name character varying(160) NOT NULL,
    duration character varying(80),
    fee numeric(12,2) DEFAULT 0 NOT NULL,
    description text,
    is_active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted_at timestamp with time zone,
    CONSTRAINT courses_fee_check CHECK ((fee >= (0)::numeric))
);


--
-- Name: courses_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.courses ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.courses_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: customers; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.customers (
    id bigint NOT NULL,
    customer_code character varying(40) NOT NULL,
    full_name character varying(160) NOT NULL,
    mobile character varying(20) NOT NULL,
    whatsapp_number character varying(20),
    address text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted_at timestamp with time zone
);


--
-- Name: customers_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.customers ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.customers_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: enquiries; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.enquiries (
    id bigint NOT NULL,
    enquiry_code character varying(40) NOT NULL,
    student_name character varying(160) NOT NULL,
    guardian_name character varying(160),
    mobile character varying(20) NOT NULL,
    email character varying(255),
    address text,
    reference text,
    course_id bigint,
    course_subtype_id bigint,
    status character varying(20) DEFAULT 'New'::character varying NOT NULL,
    handling_staff_id bigint,
    created_by bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT enquiries_status_check CHECK (((status)::text = ANY (ARRAY[('New'::character varying)::text, ('Pending'::character varying)::text, ('Follow-Up'::character varying)::text, ('Converted'::character varying)::text])))
);


--
-- Name: enquiries_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.enquiries ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.enquiries_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: enquiry_activities; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.enquiry_activities (
    id bigint NOT NULL,
    enquiry_id bigint NOT NULL,
    actor_id bigint,
    old_status character varying(20),
    new_status character varying(20),
    note text,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: enquiry_activities_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.enquiry_activities ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.enquiry_activities_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: enquiry_course_subtypes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.enquiry_course_subtypes (
    enquiry_id bigint NOT NULL,
    course_subtype_id bigint NOT NULL
);


--
-- Name: expense_categories; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.expense_categories (
    id bigint NOT NULL,
    name character varying(160) NOT NULL,
    is_active boolean DEFAULT true NOT NULL
);


--
-- Name: expense_categories_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.expense_categories ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.expense_categories_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: expenses; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.expenses (
    id bigint NOT NULL,
    expense_code character varying(40) NOT NULL,
    expense_date date NOT NULL,
    category_id bigint NOT NULL,
    amount numeric(12,2) NOT NULL,
    payment_mode character varying(30) NOT NULL,
    description text NOT NULL,
    created_by bigint,
    attachment_file_id bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted_at timestamp with time zone,
    CONSTRAINT expenses_amount_check CHECK ((amount > (0)::numeric))
);


--
-- Name: expenses_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.expenses ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.expenses_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: fee_receipts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.fee_receipts (
    id bigint NOT NULL,
    receipt_code character varying(40) NOT NULL,
    payment_id bigint NOT NULL,
    student_id bigint NOT NULL,
    snapshot jsonb NOT NULL,
    next_payment_date_snapshot character varying(40) NOT NULL,
    issued_at timestamp with time zone DEFAULT now() NOT NULL,
    issued_by bigint
);


--
-- Name: fee_receipts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.fee_receipts ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.fee_receipts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: fee_reminder_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.fee_reminder_events (
    id bigint NOT NULL,
    student_id bigint NOT NULL,
    opened_by bigint,
    opened_at timestamp with time zone DEFAULT now() NOT NULL,
    channel character varying(20) DEFAULT 'WhatsApp'::character varying NOT NULL,
    note text
);


--
-- Name: fee_reminder_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.fee_reminder_events ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.fee_reminder_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: files; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.files (
    id bigint NOT NULL,
    storage_key character varying(300) NOT NULL,
    original_name character varying(255) NOT NULL,
    mime_type character varying(120) NOT NULL,
    size_bytes bigint NOT NULL,
    checksum character varying(128),
    uploaded_by bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted_at timestamp with time zone,
    CONSTRAINT files_size_bytes_check CHECK ((size_bytes >= 0))
);


--
-- Name: files_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.files ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.files_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: institute_settings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.institute_settings (
    id smallint DEFAULT 1 NOT NULL,
    name character varying(180),
    tagline character varying(255),
    address text,
    phone character varying(30),
    email character varying(255),
    fee_receipt_prefix character varying(20) DEFAULT 'RCP'::character varying NOT NULL,
    service_bill_prefix character varying(20) DEFAULT 'SB'::character varying NOT NULL,
    receipt_heading character varying(255),
    receipt_footer text,
    service_bill_footer text,
    service_bill_account_note text,
    timezone character varying(64) DEFAULT 'Asia/Kolkata'::character varying NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT institute_settings_id_check CHECK ((id = 1))
);


--
-- Name: login_attempts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.login_attempts (
    id bigint NOT NULL,
    username character varying(100) NOT NULL,
    succeeded boolean NOT NULL,
    attempted_at timestamp with time zone DEFAULT now() NOT NULL,
    ip_address character varying(64)
);


--
-- Name: login_attempts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.login_attempts ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.login_attempts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: number_sequences; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.number_sequences (
    id bigint NOT NULL,
    entity_type character varying(50) NOT NULL,
    period_key character varying(12) DEFAULT 'GLOBAL'::character varying NOT NULL,
    next_value bigint NOT NULL,
    prefix character varying(20) NOT NULL,
    width smallint DEFAULT 4 NOT NULL,
    CONSTRAINT number_sequences_next_value_check CHECK ((next_value > 0)),
    CONSTRAINT number_sequences_width_check CHECK (((width >= 1) AND (width <= 12)))
);


--
-- Name: number_sequences_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.number_sequences ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.number_sequences_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: permissions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.permissions (
    id bigint NOT NULL,
    code character varying(120) NOT NULL,
    description text,
    admin_only boolean DEFAULT false NOT NULL
);


--
-- Name: permissions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.permissions ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.permissions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: security_rate_limits; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.security_rate_limits (
    bucket character varying(40) NOT NULL,
    key_hash character varying(64) NOT NULL,
    window_start timestamp with time zone NOT NULL,
    hits integer NOT NULL,
    CONSTRAINT security_rate_limits_hits_check CHECK ((hits > 0))
);


--
-- Name: service_bill_adjustments; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.service_bill_adjustments (
    id bigint NOT NULL,
    kind character varying(20) NOT NULL,
    source_payment_id bigint NOT NULL,
    source_bill_id bigint NOT NULL,
    target_bill_id bigint,
    amount numeric(12,2) NOT NULL,
    payment_mode character varying(30),
    reference character varying(150),
    reason text NOT NULL,
    audit_log_id bigint NOT NULL,
    idempotency_key character varying(120) NOT NULL,
    created_by bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT service_bill_adjustments_amount_check CHECK ((amount > (0)::numeric)),
    CONSTRAINT service_bill_adjustments_kind_check CHECK (((kind)::text = ANY (ARRAY[('CARRY_OVER'::character varying)::text, ('REFUND'::character varying)::text]))),
    CONSTRAINT service_bill_adjustments_not_self_check CHECK ((target_bill_id IS DISTINCT FROM source_bill_id)),
    CONSTRAINT service_bill_adjustments_reason_check CHECK ((length(btrim(reason)) >= 5)),
    CONSTRAINT service_bill_adjustments_shape_check CHECK (((((kind)::text = 'CARRY_OVER'::text) AND (target_bill_id IS NOT NULL) AND (payment_mode IS NULL)) OR (((kind)::text = 'REFUND'::text) AND (target_bill_id IS NULL) AND (payment_mode IS NOT NULL))))
);


--
-- Name: service_bill_adjustments_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.service_bill_adjustments ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.service_bill_adjustments_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: service_bill_items; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.service_bill_items (
    id bigint NOT NULL,
    bill_id bigint NOT NULL,
    service_id bigint,
    service_name_snapshot character varying(160) NOT NULL,
    quantity integer NOT NULL,
    master_rate_snapshot numeric(12,2) NOT NULL,
    rate numeric(12,2) NOT NULL,
    line_amount numeric(12,2) NOT NULL,
    overridden_by bigint,
    CONSTRAINT service_bill_items_check CHECK ((line_amount = ((quantity)::numeric * rate))),
    CONSTRAINT service_bill_items_line_amount_check CHECK ((line_amount >= (0)::numeric)),
    CONSTRAINT service_bill_items_master_rate_snapshot_check CHECK ((master_rate_snapshot >= (0)::numeric)),
    CONSTRAINT service_bill_items_quantity_check CHECK ((quantity > 0)),
    CONSTRAINT service_bill_items_rate_check CHECK ((rate >= (0)::numeric))
);


--
-- Name: service_bill_items_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.service_bill_items ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.service_bill_items_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: service_bills; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.service_bills (
    id bigint NOT NULL,
    bill_code character varying(40) NOT NULL,
    job_id bigint NOT NULL,
    customer_id bigint NOT NULL,
    subtotal numeric(12,2) DEFAULT 0 NOT NULL,
    discount numeric(12,2) DEFAULT 0 NOT NULL,
    grand_total numeric(12,2) DEFAULT 0 NOT NULL,
    status character varying(20) DEFAULT 'Unpaid'::character varying NOT NULL,
    created_by bigint,
    paid_by bigint,
    paid_at timestamp with time zone,
    cancelled_by bigint,
    cancelled_at timestamp with time zone,
    cancellation_reason text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    service_login_username character varying(256),
    CONSTRAINT service_bills_check CHECK ((discount <= subtotal)),
    CONSTRAINT service_bills_check1 CHECK ((grand_total = (subtotal - discount))),
    CONSTRAINT service_bills_discount_check CHECK ((discount >= (0)::numeric)),
    CONSTRAINT service_bills_grand_total_check CHECK ((grand_total >= (0)::numeric)),
    CONSTRAINT service_bills_status_check CHECK (((status)::text = ANY (ARRAY[('Unpaid'::character varying)::text, ('Paid'::character varying)::text, ('Cancelled'::character varying)::text]))),
    CONSTRAINT service_bills_subtotal_check CHECK ((subtotal >= (0)::numeric))
);


--
-- Name: service_bills_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.service_bills ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.service_bills_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: service_categories; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.service_categories (
    id bigint NOT NULL,
    name character varying(160) NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: service_categories_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.service_categories ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.service_categories_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: service_job_documents; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.service_job_documents (
    id bigint NOT NULL,
    job_id bigint NOT NULL,
    file_id bigint NOT NULL,
    document_type character varying(100),
    uploaded_by bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted_at timestamp with time zone
);


--
-- Name: service_job_documents_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.service_job_documents ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.service_job_documents_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: service_job_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.service_job_events (
    id bigint NOT NULL,
    job_id bigint NOT NULL,
    old_status character varying(20),
    new_status character varying(20) NOT NULL,
    reason text,
    actor_id bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: service_job_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.service_job_events ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.service_job_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: service_job_items; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.service_job_items (
    id bigint NOT NULL,
    job_id bigint NOT NULL,
    service_id bigint NOT NULL,
    quantity integer DEFAULT 1 NOT NULL,
    rate_snapshot numeric(12,2) NOT NULL,
    CONSTRAINT service_job_items_quantity_check CHECK ((quantity > 0)),
    CONSTRAINT service_job_items_rate_snapshot_check CHECK ((rate_snapshot >= (0)::numeric))
);


--
-- Name: service_job_items_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.service_job_items ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.service_job_items_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: service_job_staff; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.service_job_staff (
    job_id bigint NOT NULL,
    user_id bigint NOT NULL,
    assigned_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: service_jobs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.service_jobs (
    id bigint NOT NULL,
    job_code character varying(40) NOT NULL,
    customer_id bigint NOT NULL,
    application_name character varying(200),
    service_date date NOT NULL,
    due_date date,
    notes text,
    status character varying(20) DEFAULT 'Pending'::character varying NOT NULL,
    priority character varying(40),
    created_by bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    completed_at timestamp with time zone,
    CONSTRAINT service_jobs_status_check CHECK (((status)::text = ANY (ARRAY[('Pending'::character varying)::text, ('In Process'::character varying)::text, ('On Hold'::character varying)::text, ('Completed'::character varying)::text, ('Cancelled'::character varying)::text])))
);


--
-- Name: service_jobs_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.service_jobs ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.service_jobs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: service_payments; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.service_payments (
    id bigint NOT NULL,
    bill_id bigint NOT NULL,
    amount numeric(12,2) NOT NULL,
    payment_mode character varying(30) NOT NULL,
    reference character varying(150),
    paid_by bigint,
    paid_at timestamp with time zone DEFAULT now() NOT NULL,
    idempotency_key character varying(120),
    CONSTRAINT service_payments_amount_check CHECK ((amount >= (0)::numeric))
);


--
-- Name: service_payments_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.service_payments ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.service_payments_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: services; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.services (
    id bigint NOT NULL,
    service_code character varying(40),
    category_id bigint NOT NULL,
    name character varying(160) NOT NULL,
    customer_price numeric(12,2) NOT NULL,
    service_cost numeric(12,2),
    estimated_minutes integer,
    is_active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT services_customer_price_check CHECK ((customer_price >= (0)::numeric)),
    CONSTRAINT services_estimated_minutes_check CHECK ((estimated_minutes >= 0)),
    CONSTRAINT services_service_cost_check CHECK (((service_cost IS NULL) OR (service_cost >= (0)::numeric)))
);


--
-- Name: services_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.services ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.services_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: student_course_subtypes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.student_course_subtypes (
    student_id bigint NOT NULL,
    course_subtype_id bigint NOT NULL
);


--
-- Name: student_installments; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.student_installments (
    id bigint NOT NULL,
    student_id bigint NOT NULL,
    installment_no integer NOT NULL,
    due_date date NOT NULL,
    amount numeric(12,2) NOT NULL,
    paid_amount numeric(12,2) DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT student_installments_amount_check CHECK ((amount >= (0)::numeric)),
    CONSTRAINT student_installments_check CHECK ((paid_amount <= amount)),
    CONSTRAINT student_installments_installment_no_check CHECK ((installment_no > 0)),
    CONSTRAINT student_installments_paid_amount_check CHECK ((paid_amount >= (0)::numeric))
);


--
-- Name: student_installments_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.student_installments ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.student_installments_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: student_payment_allocations; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.student_payment_allocations (
    payment_id bigint NOT NULL,
    installment_id bigint NOT NULL,
    allocated_amount numeric(12,2) NOT NULL,
    CONSTRAINT student_payment_allocations_allocated_amount_check CHECK ((allocated_amount > (0)::numeric))
);


--
-- Name: student_payments; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.student_payments (
    id bigint NOT NULL,
    student_id bigint NOT NULL,
    amount numeric(12,2) NOT NULL,
    payment_mode character varying(30) NOT NULL,
    payment_reference character varying(150),
    remarks text,
    status character varying(20) DEFAULT 'Valid'::character varying NOT NULL,
    received_at timestamp with time zone DEFAULT now() NOT NULL,
    collected_by bigint,
    reversed_by bigint,
    reversed_at timestamp with time zone,
    reversal_reason text,
    idempotency_key character varying(120),
    CONSTRAINT student_payments_amount_check CHECK ((amount > (0)::numeric)),
    CONSTRAINT student_payments_status_check CHECK (((status)::text = ANY (ARRAY[('Valid'::character varying)::text, ('Reversed'::character varying)::text])))
);


--
-- Name: student_payments_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.student_payments ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.student_payments_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: student_time_slot_history; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.student_time_slot_history (
    id bigint NOT NULL,
    student_id bigint NOT NULL,
    old_time_slot_id bigint,
    new_time_slot_id bigint NOT NULL,
    changed_by bigint,
    reason text,
    changed_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: student_time_slot_history_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.student_time_slot_history ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.student_time_slot_history_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: students; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.students (
    id bigint NOT NULL,
    student_code character varying(40) NOT NULL,
    enquiry_id bigint NOT NULL,
    full_name character varying(160) NOT NULL,
    guardian_name character varying(160) NOT NULL,
    dob date NOT NULL,
    gender character varying(40),
    mobile character varying(20) NOT NULL,
    whatsapp_number character varying(20),
    email character varying(255),
    address text NOT NULL,
    education_qualification character varying(200),
    photo_file_id bigint,
    course_id bigint NOT NULL,
    course_subtype_id bigint,
    time_slot_id bigint NOT NULL,
    admission_date date NOT NULL,
    reference text,
    remark text,
    status character varying(20) DEFAULT 'Active'::character varying NOT NULL,
    agreed_fee numeric(12,2) NOT NULL,
    discount numeric(12,2) DEFAULT 0 NOT NULL,
    net_fee numeric(12,2) NOT NULL,
    created_by bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted_at timestamp with time zone,
    CONSTRAINT students_agreed_fee_check CHECK ((agreed_fee >= (0)::numeric)),
    CONSTRAINT students_check CHECK ((discount <= agreed_fee)),
    CONSTRAINT students_check1 CHECK ((net_fee = (agreed_fee - discount))),
    CONSTRAINT students_discount_check CHECK ((discount >= (0)::numeric)),
    CONSTRAINT students_net_fee_check CHECK ((net_fee >= (0)::numeric)),
    CONSTRAINT students_status_check CHECK (((status)::text = ANY (ARRAY[('Active'::character varying)::text, ('Completed'::character varying)::text, ('Left'::character varying)::text])))
);


--
-- Name: students_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.students ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.students_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: time_slots; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.time_slots (
    id bigint NOT NULL,
    course_id bigint NOT NULL,
    name character varying(120) NOT NULL,
    start_time time without time zone NOT NULL,
    end_time time without time zone NOT NULL,
    days_of_week character varying(100) NOT NULL,
    faculty_name character varying(140),
    capacity integer NOT NULL,
    start_date date,
    end_date date,
    is_active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    course_subtype_id bigint,
    CONSTRAINT time_slots_capacity_check CHECK ((capacity > 0)),
    CONSTRAINT time_slots_check CHECK (((start_time >= '08:00:00'::time without time zone) AND (end_time <= '21:00:00'::time without time zone) AND (end_time > start_time)))
);


--
-- Name: time_slots_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.time_slots ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.time_slots_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: user_permissions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.user_permissions (
    user_id bigint NOT NULL,
    permission_id bigint NOT NULL,
    granted_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: user_sessions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.user_sessions (
    id bigint NOT NULL,
    user_id bigint NOT NULL,
    token_hash character varying(200) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    revoked_at timestamp with time zone,
    last_activity_at timestamp with time zone
);


--
-- Name: user_sessions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.user_sessions ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.user_sessions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: users; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.users (
    id bigint NOT NULL,
    username character varying(100) NOT NULL,
    full_name character varying(160) NOT NULL,
    mobile character varying(20),
    designation character varying(120),
    role character varying(12) NOT NULL,
    password_hash text,
    is_active boolean DEFAULT true NOT NULL,
    failed_attempts integer DEFAULT 0 NOT NULL,
    locked_until timestamp with time zone,
    last_login_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted_at timestamp with time zone,
    must_change_password boolean DEFAULT false NOT NULL,
    recovery_key_hash text,
    CONSTRAINT users_role_check CHECK (((role)::text = ANY (ARRAY[('ADMIN'::character varying)::text, ('STAFF'::character varying)::text])))
);


--
-- Name: users_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.users ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.users_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: whatsapp_document_deliveries; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.whatsapp_document_deliveries (
    id uuid NOT NULL,
    document_type character varying(12) NOT NULL,
    document_code character varying(40) NOT NULL,
    recipient character varying(15) NOT NULL,
    consent_by bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    provider_timestamp bigint,
    provider_message_id character varying(255),
    status character varying(12) NOT NULL,
    result_code character varying(50),
    CONSTRAINT whatsapp_delivery_document_type CHECK (((document_type)::text = ANY (ARRAY[('receipt'::character varying)::text, ('bill'::character varying)::text]))),
    CONSTRAINT whatsapp_delivery_recipient CHECK (((recipient)::text ~ '^[1-9][0-9]{7,14}$'::text)),
    CONSTRAINT whatsapp_delivery_status CHECK (((status)::text = ANY (ARRAY[('pending'::character varying)::text, ('submitted'::character varying)::text, ('sent'::character varying)::text, ('delivered'::character varying)::text, ('read'::character varying)::text, ('failed'::character varying)::text])))
);


--
-- Name: account_limits account_limits_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_limits
    ADD CONSTRAINT account_limits_pkey PRIMARY KEY (id);


--
-- Name: audit_logs audit_logs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.audit_logs
    ADD CONSTRAINT audit_logs_pkey PRIMARY KEY (id);


--
-- Name: backup_runs backup_runs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.backup_runs
    ADD CONSTRAINT backup_runs_pkey PRIMARY KEY (id);


--
-- Name: course_subtypes course_subtypes_course_id_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.course_subtypes
    ADD CONSTRAINT course_subtypes_course_id_id_key UNIQUE (course_id, id);


--
-- Name: course_subtypes course_subtypes_course_id_name_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.course_subtypes
    ADD CONSTRAINT course_subtypes_course_id_name_key UNIQUE (course_id, name);


--
-- Name: course_subtypes course_subtypes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.course_subtypes
    ADD CONSTRAINT course_subtypes_pkey PRIMARY KEY (id);


--
-- Name: courses courses_code_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.courses
    ADD CONSTRAINT courses_code_key UNIQUE (code);


--
-- Name: courses courses_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.courses
    ADD CONSTRAINT courses_pkey PRIMARY KEY (id);


--
-- Name: customers customers_customer_code_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.customers
    ADD CONSTRAINT customers_customer_code_key UNIQUE (customer_code);


--
-- Name: customers customers_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.customers
    ADD CONSTRAINT customers_pkey PRIMARY KEY (id);


--
-- Name: enquiries enquiries_enquiry_code_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.enquiries
    ADD CONSTRAINT enquiries_enquiry_code_key UNIQUE (enquiry_code);


--
-- Name: enquiries enquiries_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.enquiries
    ADD CONSTRAINT enquiries_pkey PRIMARY KEY (id);


--
-- Name: enquiry_activities enquiry_activities_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.enquiry_activities
    ADD CONSTRAINT enquiry_activities_pkey PRIMARY KEY (id);


--
-- Name: enquiry_course_subtypes enquiry_course_subtypes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.enquiry_course_subtypes
    ADD CONSTRAINT enquiry_course_subtypes_pkey PRIMARY KEY (enquiry_id, course_subtype_id);


--
-- Name: expense_categories expense_categories_name_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.expense_categories
    ADD CONSTRAINT expense_categories_name_key UNIQUE (name);


--
-- Name: expense_categories expense_categories_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.expense_categories
    ADD CONSTRAINT expense_categories_pkey PRIMARY KEY (id);


--
-- Name: expenses expenses_expense_code_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.expenses
    ADD CONSTRAINT expenses_expense_code_key UNIQUE (expense_code);


--
-- Name: expenses expenses_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.expenses
    ADD CONSTRAINT expenses_pkey PRIMARY KEY (id);


--
-- Name: fee_receipts fee_receipts_payment_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.fee_receipts
    ADD CONSTRAINT fee_receipts_payment_id_key UNIQUE (payment_id);


--
-- Name: fee_receipts fee_receipts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.fee_receipts
    ADD CONSTRAINT fee_receipts_pkey PRIMARY KEY (id);


--
-- Name: fee_receipts fee_receipts_receipt_code_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.fee_receipts
    ADD CONSTRAINT fee_receipts_receipt_code_key UNIQUE (receipt_code);


--
-- Name: fee_reminder_events fee_reminder_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.fee_reminder_events
    ADD CONSTRAINT fee_reminder_events_pkey PRIMARY KEY (id);


--
-- Name: files files_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.files
    ADD CONSTRAINT files_pkey PRIMARY KEY (id);


--
-- Name: files files_storage_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.files
    ADD CONSTRAINT files_storage_key_key UNIQUE (storage_key);


--
-- Name: institute_settings institute_settings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.institute_settings
    ADD CONSTRAINT institute_settings_pkey PRIMARY KEY (id);


--
-- Name: login_attempts login_attempts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.login_attempts
    ADD CONSTRAINT login_attempts_pkey PRIMARY KEY (id);


--
-- Name: number_sequences number_sequences_entity_type_period_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.number_sequences
    ADD CONSTRAINT number_sequences_entity_type_period_key_key UNIQUE (entity_type, period_key);


--
-- Name: number_sequences number_sequences_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.number_sequences
    ADD CONSTRAINT number_sequences_pkey PRIMARY KEY (id);


--
-- Name: permissions permissions_code_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.permissions
    ADD CONSTRAINT permissions_code_key UNIQUE (code);


--
-- Name: permissions permissions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.permissions
    ADD CONSTRAINT permissions_pkey PRIMARY KEY (id);


--
-- Name: security_rate_limits security_rate_limits_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.security_rate_limits
    ADD CONSTRAINT security_rate_limits_pkey PRIMARY KEY (bucket, key_hash);


--
-- Name: service_bill_adjustments service_bill_adjustments_idempotency_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_bill_adjustments
    ADD CONSTRAINT service_bill_adjustments_idempotency_key_key UNIQUE (idempotency_key, source_payment_id);


--
-- Name: service_bill_adjustments service_bill_adjustments_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_bill_adjustments
    ADD CONSTRAINT service_bill_adjustments_pkey PRIMARY KEY (id);


--
-- Name: service_bill_items service_bill_items_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_bill_items
    ADD CONSTRAINT service_bill_items_pkey PRIMARY KEY (id);


--
-- Name: service_bills service_bills_bill_code_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_bills
    ADD CONSTRAINT service_bills_bill_code_key UNIQUE (bill_code);


--
-- Name: service_bills service_bills_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_bills
    ADD CONSTRAINT service_bills_pkey PRIMARY KEY (id);


--
-- Name: service_categories service_categories_name_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_categories
    ADD CONSTRAINT service_categories_name_key UNIQUE (name);


--
-- Name: service_categories service_categories_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_categories
    ADD CONSTRAINT service_categories_pkey PRIMARY KEY (id);


--
-- Name: service_job_documents service_job_documents_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_job_documents
    ADD CONSTRAINT service_job_documents_pkey PRIMARY KEY (id);


--
-- Name: service_job_events service_job_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_job_events
    ADD CONSTRAINT service_job_events_pkey PRIMARY KEY (id);


--
-- Name: service_job_items service_job_items_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_job_items
    ADD CONSTRAINT service_job_items_pkey PRIMARY KEY (id);


--
-- Name: service_job_staff service_job_staff_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_job_staff
    ADD CONSTRAINT service_job_staff_pkey PRIMARY KEY (job_id, user_id);


--
-- Name: service_jobs service_jobs_job_code_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_jobs
    ADD CONSTRAINT service_jobs_job_code_key UNIQUE (job_code);


--
-- Name: service_jobs service_jobs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_jobs
    ADD CONSTRAINT service_jobs_pkey PRIMARY KEY (id);


--
-- Name: service_payments service_payments_bill_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_payments
    ADD CONSTRAINT service_payments_bill_id_key UNIQUE (bill_id);


--
-- Name: service_payments service_payments_idempotency_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_payments
    ADD CONSTRAINT service_payments_idempotency_key_key UNIQUE (idempotency_key);


--
-- Name: service_payments service_payments_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_payments
    ADD CONSTRAINT service_payments_pkey PRIMARY KEY (id);


--
-- Name: services services_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.services
    ADD CONSTRAINT services_pkey PRIMARY KEY (id);


--
-- Name: services services_service_code_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.services
    ADD CONSTRAINT services_service_code_key UNIQUE (service_code);


--
-- Name: student_course_subtypes student_course_subtypes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.student_course_subtypes
    ADD CONSTRAINT student_course_subtypes_pkey PRIMARY KEY (student_id, course_subtype_id);


--
-- Name: student_installments student_installments_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.student_installments
    ADD CONSTRAINT student_installments_pkey PRIMARY KEY (id);


--
-- Name: student_installments student_installments_student_id_installment_no_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.student_installments
    ADD CONSTRAINT student_installments_student_id_installment_no_key UNIQUE (student_id, installment_no);


--
-- Name: student_payment_allocations student_payment_allocations_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.student_payment_allocations
    ADD CONSTRAINT student_payment_allocations_pkey PRIMARY KEY (payment_id, installment_id);


--
-- Name: student_payments student_payments_idempotency_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.student_payments
    ADD CONSTRAINT student_payments_idempotency_key_key UNIQUE (idempotency_key);


--
-- Name: student_payments student_payments_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.student_payments
    ADD CONSTRAINT student_payments_pkey PRIMARY KEY (id);


--
-- Name: student_time_slot_history student_time_slot_history_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.student_time_slot_history
    ADD CONSTRAINT student_time_slot_history_pkey PRIMARY KEY (id);


--
-- Name: students students_enquiry_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.students
    ADD CONSTRAINT students_enquiry_id_key UNIQUE (enquiry_id);


--
-- Name: students students_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.students
    ADD CONSTRAINT students_pkey PRIMARY KEY (id);


--
-- Name: students students_student_code_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.students
    ADD CONSTRAINT students_student_code_key UNIQUE (student_code);


--
-- Name: time_slots time_slots_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.time_slots
    ADD CONSTRAINT time_slots_pkey PRIMARY KEY (id);


--
-- Name: user_permissions user_permissions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_permissions
    ADD CONSTRAINT user_permissions_pkey PRIMARY KEY (user_id, permission_id);


--
-- Name: user_sessions user_sessions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_sessions
    ADD CONSTRAINT user_sessions_pkey PRIMARY KEY (id);


--
-- Name: user_sessions user_sessions_token_hash_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_sessions
    ADD CONSTRAINT user_sessions_token_hash_key UNIQUE (token_hash);


--
-- Name: users users_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.users
    ADD CONSTRAINT users_pkey PRIMARY KEY (id);


--
-- Name: users users_username_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.users
    ADD CONSTRAINT users_username_key UNIQUE (username);


--
-- Name: whatsapp_document_deliveries whatsapp_document_deliveries_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.whatsapp_document_deliveries
    ADD CONSTRAINT whatsapp_document_deliveries_pkey PRIMARY KEY (id);


--
-- Name: whatsapp_document_deliveries whatsapp_document_deliveries_provider_message_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.whatsapp_document_deliveries
    ADD CONSTRAINT whatsapp_document_deliveries_provider_message_id_key UNIQUE (provider_message_id);


--
-- Name: idx_audit_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_audit_created ON public.audit_logs USING btree (created_at);


--
-- Name: idx_audit_entity; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_audit_entity ON public.audit_logs USING btree (entity_type, entity_id);


--
-- Name: idx_enquiries_mobile; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_enquiries_mobile ON public.enquiries USING btree (mobile);


--
-- Name: idx_enquiries_status_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_enquiries_status_created ON public.enquiries USING btree (status, created_at);


--
-- Name: idx_expenses_date; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_expenses_date ON public.expenses USING btree (expense_date);


--
-- Name: idx_installments_student_due; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_installments_student_due ON public.student_installments USING btree (student_id, due_date);


--
-- Name: idx_payments_student_date; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_payments_student_date ON public.student_payments USING btree (student_id, received_at);


--
-- Name: idx_security_rate_limits_window; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_security_rate_limits_window ON public.security_rate_limits USING btree (window_start);


--
-- Name: idx_service_bill_adjustments_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_service_bill_adjustments_created ON public.service_bill_adjustments USING btree (created_at);


--
-- Name: idx_service_bill_adjustments_source; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_service_bill_adjustments_source ON public.service_bill_adjustments USING btree (source_payment_id);


--
-- Name: idx_service_bill_adjustments_target; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_service_bill_adjustments_target ON public.service_bill_adjustments USING btree (target_bill_id);


--
-- Name: idx_service_bills_status_date; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_service_bills_status_date ON public.service_bills USING btree (status, paid_at);


--
-- Name: idx_service_jobs_customer; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_service_jobs_customer ON public.service_jobs USING btree (customer_id);


--
-- Name: idx_service_jobs_status_due; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_service_jobs_status_due ON public.service_jobs USING btree (status, due_date);


--
-- Name: idx_students_course_slot; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_students_course_slot ON public.students USING btree (course_id, time_slot_id);


--
-- Name: idx_students_mobile; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_students_mobile ON public.students USING btree (mobile);


--
-- Name: idx_users_role; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_users_role ON public.users USING btree (role);


--
-- Name: one_non_cancelled_bill_per_job; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX one_non_cancelled_bill_per_job ON public.service_bills USING btree (job_id) WHERE ((status)::text <> 'Cancelled'::text);


--
-- Name: whatsapp_delivery_active_doc; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX whatsapp_delivery_active_doc ON public.whatsapp_document_deliveries USING btree (document_type, document_code) WHERE ((status)::text <> 'failed'::text);


--
-- Name: whatsapp_delivery_history; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX whatsapp_delivery_history ON public.whatsapp_document_deliveries USING btree (document_type, document_code, created_at);


--
-- Name: users ims_account_cap_before_insert; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER ims_account_cap_before_insert BEFORE INSERT ON public.users FOR EACH ROW EXECUTE FUNCTION public.ims_enforce_user_account_limit();


--
-- Name: users ims_account_cap_before_role_update; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER ims_account_cap_before_role_update BEFORE UPDATE OF role ON public.users FOR EACH ROW WHEN (((old.role)::text IS DISTINCT FROM (new.role)::text)) EXECUTE FUNCTION public.ims_enforce_user_account_limit();


--
-- Name: audit_logs ims_audit_log_no_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER ims_audit_log_no_truncate BEFORE TRUNCATE ON public.audit_logs FOR EACH STATEMENT EXECUTE FUNCTION public.ims_audit_log_append_only();


--
-- Name: audit_logs ims_audit_log_no_update_delete; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER ims_audit_log_no_update_delete BEFORE DELETE OR UPDATE ON public.audit_logs FOR EACH ROW EXECUTE FUNCTION public.ims_audit_log_append_only();


--
-- Name: service_job_documents ims_refuse_aadhaar_document; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER ims_refuse_aadhaar_document BEFORE INSERT OR UPDATE OF document_type, file_id ON public.service_job_documents FOR EACH ROW EXECUTE FUNCTION public.ims_refuse_aadhaar_document();


--
-- Name: files ims_refuse_aadhaar_file_name; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER ims_refuse_aadhaar_file_name BEFORE UPDATE OF original_name ON public.files FOR EACH ROW EXECUTE FUNCTION public.ims_refuse_aadhaar_file_name();


--
-- Name: service_bill_adjustments ims_service_adjustment_no_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER ims_service_adjustment_no_truncate BEFORE TRUNCATE ON public.service_bill_adjustments FOR EACH STATEMENT EXECUTE FUNCTION public.ims_service_adjustment_append_only();


--
-- Name: service_bill_adjustments ims_service_adjustment_no_update_delete; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER ims_service_adjustment_no_update_delete BEFORE DELETE OR UPDATE ON public.service_bill_adjustments FOR EACH ROW EXECUTE FUNCTION public.ims_service_adjustment_append_only();


--
-- Name: audit_logs audit_logs_actor_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.audit_logs
    ADD CONSTRAINT audit_logs_actor_id_fkey FOREIGN KEY (actor_id) REFERENCES public.users(id);


--
-- Name: backup_runs backup_runs_created_by_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.backup_runs
    ADD CONSTRAINT backup_runs_created_by_fkey FOREIGN KEY (created_by) REFERENCES public.users(id);


--
-- Name: course_subtypes course_subtypes_course_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.course_subtypes
    ADD CONSTRAINT course_subtypes_course_id_fkey FOREIGN KEY (course_id) REFERENCES public.courses(id);


--
-- Name: enquiries enquiries_course_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.enquiries
    ADD CONSTRAINT enquiries_course_id_fkey FOREIGN KEY (course_id) REFERENCES public.courses(id);


--
-- Name: enquiries enquiries_course_subtype_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.enquiries
    ADD CONSTRAINT enquiries_course_subtype_id_fkey FOREIGN KEY (course_subtype_id) REFERENCES public.course_subtypes(id);


--
-- Name: enquiries enquiries_created_by_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.enquiries
    ADD CONSTRAINT enquiries_created_by_fkey FOREIGN KEY (created_by) REFERENCES public.users(id);


--
-- Name: enquiries enquiries_handling_staff_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.enquiries
    ADD CONSTRAINT enquiries_handling_staff_id_fkey FOREIGN KEY (handling_staff_id) REFERENCES public.users(id);


--
-- Name: enquiry_activities enquiry_activities_actor_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.enquiry_activities
    ADD CONSTRAINT enquiry_activities_actor_id_fkey FOREIGN KEY (actor_id) REFERENCES public.users(id);


--
-- Name: enquiry_activities enquiry_activities_enquiry_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.enquiry_activities
    ADD CONSTRAINT enquiry_activities_enquiry_id_fkey FOREIGN KEY (enquiry_id) REFERENCES public.enquiries(id);


--
-- Name: enquiry_course_subtypes enquiry_course_subtypes_course_subtype_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.enquiry_course_subtypes
    ADD CONSTRAINT enquiry_course_subtypes_course_subtype_id_fkey FOREIGN KEY (course_subtype_id) REFERENCES public.course_subtypes(id);


--
-- Name: enquiry_course_subtypes enquiry_course_subtypes_enquiry_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.enquiry_course_subtypes
    ADD CONSTRAINT enquiry_course_subtypes_enquiry_id_fkey FOREIGN KEY (enquiry_id) REFERENCES public.enquiries(id) ON DELETE CASCADE;


--
-- Name: expenses expenses_attachment_file_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.expenses
    ADD CONSTRAINT expenses_attachment_file_id_fkey FOREIGN KEY (attachment_file_id) REFERENCES public.files(id);


--
-- Name: expenses expenses_category_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.expenses
    ADD CONSTRAINT expenses_category_id_fkey FOREIGN KEY (category_id) REFERENCES public.expense_categories(id);


--
-- Name: expenses expenses_created_by_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.expenses
    ADD CONSTRAINT expenses_created_by_fkey FOREIGN KEY (created_by) REFERENCES public.users(id);


--
-- Name: fee_receipts fee_receipts_issued_by_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.fee_receipts
    ADD CONSTRAINT fee_receipts_issued_by_fkey FOREIGN KEY (issued_by) REFERENCES public.users(id);


--
-- Name: fee_receipts fee_receipts_payment_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.fee_receipts
    ADD CONSTRAINT fee_receipts_payment_id_fkey FOREIGN KEY (payment_id) REFERENCES public.student_payments(id);


--
-- Name: fee_receipts fee_receipts_student_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.fee_receipts
    ADD CONSTRAINT fee_receipts_student_id_fkey FOREIGN KEY (student_id) REFERENCES public.students(id);


--
-- Name: fee_reminder_events fee_reminder_events_opened_by_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.fee_reminder_events
    ADD CONSTRAINT fee_reminder_events_opened_by_fkey FOREIGN KEY (opened_by) REFERENCES public.users(id);


--
-- Name: fee_reminder_events fee_reminder_events_student_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.fee_reminder_events
    ADD CONSTRAINT fee_reminder_events_student_id_fkey FOREIGN KEY (student_id) REFERENCES public.students(id);


--
-- Name: files files_uploaded_by_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.files
    ADD CONSTRAINT files_uploaded_by_fkey FOREIGN KEY (uploaded_by) REFERENCES public.users(id);


--
-- Name: service_bill_adjustments service_bill_adjustments_audit_log_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_bill_adjustments
    ADD CONSTRAINT service_bill_adjustments_audit_log_id_fkey FOREIGN KEY (audit_log_id) REFERENCES public.audit_logs(id);


--
-- Name: service_bill_adjustments service_bill_adjustments_created_by_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_bill_adjustments
    ADD CONSTRAINT service_bill_adjustments_created_by_fkey FOREIGN KEY (created_by) REFERENCES public.users(id);


--
-- Name: service_bill_adjustments service_bill_adjustments_source_bill_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_bill_adjustments
    ADD CONSTRAINT service_bill_adjustments_source_bill_id_fkey FOREIGN KEY (source_bill_id) REFERENCES public.service_bills(id);


--
-- Name: service_bill_adjustments service_bill_adjustments_source_payment_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_bill_adjustments
    ADD CONSTRAINT service_bill_adjustments_source_payment_id_fkey FOREIGN KEY (source_payment_id) REFERENCES public.service_payments(id);


--
-- Name: service_bill_adjustments service_bill_adjustments_target_bill_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_bill_adjustments
    ADD CONSTRAINT service_bill_adjustments_target_bill_id_fkey FOREIGN KEY (target_bill_id) REFERENCES public.service_bills(id);


--
-- Name: service_bill_items service_bill_items_bill_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_bill_items
    ADD CONSTRAINT service_bill_items_bill_id_fkey FOREIGN KEY (bill_id) REFERENCES public.service_bills(id);


--
-- Name: service_bill_items service_bill_items_overridden_by_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_bill_items
    ADD CONSTRAINT service_bill_items_overridden_by_fkey FOREIGN KEY (overridden_by) REFERENCES public.users(id);


--
-- Name: service_bill_items service_bill_items_service_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_bill_items
    ADD CONSTRAINT service_bill_items_service_id_fkey FOREIGN KEY (service_id) REFERENCES public.services(id);


--
-- Name: service_bills service_bills_cancelled_by_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_bills
    ADD CONSTRAINT service_bills_cancelled_by_fkey FOREIGN KEY (cancelled_by) REFERENCES public.users(id);


--
-- Name: service_bills service_bills_created_by_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_bills
    ADD CONSTRAINT service_bills_created_by_fkey FOREIGN KEY (created_by) REFERENCES public.users(id);


--
-- Name: service_bills service_bills_customer_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_bills
    ADD CONSTRAINT service_bills_customer_id_fkey FOREIGN KEY (customer_id) REFERENCES public.customers(id);


--
-- Name: service_bills service_bills_job_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_bills
    ADD CONSTRAINT service_bills_job_id_fkey FOREIGN KEY (job_id) REFERENCES public.service_jobs(id);


--
-- Name: service_bills service_bills_paid_by_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_bills
    ADD CONSTRAINT service_bills_paid_by_fkey FOREIGN KEY (paid_by) REFERENCES public.users(id);


--
-- Name: service_job_documents service_job_documents_file_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_job_documents
    ADD CONSTRAINT service_job_documents_file_id_fkey FOREIGN KEY (file_id) REFERENCES public.files(id);


--
-- Name: service_job_documents service_job_documents_job_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_job_documents
    ADD CONSTRAINT service_job_documents_job_id_fkey FOREIGN KEY (job_id) REFERENCES public.service_jobs(id);


--
-- Name: service_job_documents service_job_documents_uploaded_by_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_job_documents
    ADD CONSTRAINT service_job_documents_uploaded_by_fkey FOREIGN KEY (uploaded_by) REFERENCES public.users(id);


--
-- Name: service_job_events service_job_events_actor_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_job_events
    ADD CONSTRAINT service_job_events_actor_id_fkey FOREIGN KEY (actor_id) REFERENCES public.users(id);


--
-- Name: service_job_events service_job_events_job_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_job_events
    ADD CONSTRAINT service_job_events_job_id_fkey FOREIGN KEY (job_id) REFERENCES public.service_jobs(id);


--
-- Name: service_job_items service_job_items_job_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_job_items
    ADD CONSTRAINT service_job_items_job_id_fkey FOREIGN KEY (job_id) REFERENCES public.service_jobs(id);


--
-- Name: service_job_items service_job_items_service_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_job_items
    ADD CONSTRAINT service_job_items_service_id_fkey FOREIGN KEY (service_id) REFERENCES public.services(id);


--
-- Name: service_job_staff service_job_staff_job_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_job_staff
    ADD CONSTRAINT service_job_staff_job_id_fkey FOREIGN KEY (job_id) REFERENCES public.service_jobs(id);


--
-- Name: service_job_staff service_job_staff_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_job_staff
    ADD CONSTRAINT service_job_staff_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id);


--
-- Name: service_jobs service_jobs_created_by_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_jobs
    ADD CONSTRAINT service_jobs_created_by_fkey FOREIGN KEY (created_by) REFERENCES public.users(id);


--
-- Name: service_jobs service_jobs_customer_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_jobs
    ADD CONSTRAINT service_jobs_customer_id_fkey FOREIGN KEY (customer_id) REFERENCES public.customers(id);


--
-- Name: service_payments service_payments_bill_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_payments
    ADD CONSTRAINT service_payments_bill_id_fkey FOREIGN KEY (bill_id) REFERENCES public.service_bills(id);


--
-- Name: service_payments service_payments_paid_by_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.service_payments
    ADD CONSTRAINT service_payments_paid_by_fkey FOREIGN KEY (paid_by) REFERENCES public.users(id);


--
-- Name: services services_category_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.services
    ADD CONSTRAINT services_category_id_fkey FOREIGN KEY (category_id) REFERENCES public.service_categories(id);


--
-- Name: student_course_subtypes student_course_subtypes_course_subtype_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.student_course_subtypes
    ADD CONSTRAINT student_course_subtypes_course_subtype_id_fkey FOREIGN KEY (course_subtype_id) REFERENCES public.course_subtypes(id);


--
-- Name: student_course_subtypes student_course_subtypes_student_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.student_course_subtypes
    ADD CONSTRAINT student_course_subtypes_student_id_fkey FOREIGN KEY (student_id) REFERENCES public.students(id) ON DELETE CASCADE;


--
-- Name: student_installments student_installments_student_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.student_installments
    ADD CONSTRAINT student_installments_student_id_fkey FOREIGN KEY (student_id) REFERENCES public.students(id);


--
-- Name: student_payment_allocations student_payment_allocations_installment_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.student_payment_allocations
    ADD CONSTRAINT student_payment_allocations_installment_id_fkey FOREIGN KEY (installment_id) REFERENCES public.student_installments(id);


--
-- Name: student_payment_allocations student_payment_allocations_payment_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.student_payment_allocations
    ADD CONSTRAINT student_payment_allocations_payment_id_fkey FOREIGN KEY (payment_id) REFERENCES public.student_payments(id);


--
-- Name: student_payments student_payments_collected_by_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.student_payments
    ADD CONSTRAINT student_payments_collected_by_fkey FOREIGN KEY (collected_by) REFERENCES public.users(id);


--
-- Name: student_payments student_payments_reversed_by_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.student_payments
    ADD CONSTRAINT student_payments_reversed_by_fkey FOREIGN KEY (reversed_by) REFERENCES public.users(id);


--
-- Name: student_payments student_payments_student_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.student_payments
    ADD CONSTRAINT student_payments_student_id_fkey FOREIGN KEY (student_id) REFERENCES public.students(id);


--
-- Name: student_time_slot_history student_time_slot_history_changed_by_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.student_time_slot_history
    ADD CONSTRAINT student_time_slot_history_changed_by_fkey FOREIGN KEY (changed_by) REFERENCES public.users(id);


--
-- Name: student_time_slot_history student_time_slot_history_new_time_slot_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.student_time_slot_history
    ADD CONSTRAINT student_time_slot_history_new_time_slot_id_fkey FOREIGN KEY (new_time_slot_id) REFERENCES public.time_slots(id);


--
-- Name: student_time_slot_history student_time_slot_history_old_time_slot_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.student_time_slot_history
    ADD CONSTRAINT student_time_slot_history_old_time_slot_id_fkey FOREIGN KEY (old_time_slot_id) REFERENCES public.time_slots(id);


--
-- Name: student_time_slot_history student_time_slot_history_student_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.student_time_slot_history
    ADD CONSTRAINT student_time_slot_history_student_id_fkey FOREIGN KEY (student_id) REFERENCES public.students(id);


--
-- Name: students students_course_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.students
    ADD CONSTRAINT students_course_id_fkey FOREIGN KEY (course_id) REFERENCES public.courses(id);


--
-- Name: students students_course_subtype_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.students
    ADD CONSTRAINT students_course_subtype_id_fkey FOREIGN KEY (course_subtype_id) REFERENCES public.course_subtypes(id);


--
-- Name: students students_created_by_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.students
    ADD CONSTRAINT students_created_by_fkey FOREIGN KEY (created_by) REFERENCES public.users(id);


--
-- Name: students students_enquiry_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.students
    ADD CONSTRAINT students_enquiry_id_fkey FOREIGN KEY (enquiry_id) REFERENCES public.enquiries(id);


--
-- Name: students students_photo_file_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.students
    ADD CONSTRAINT students_photo_file_id_fkey FOREIGN KEY (photo_file_id) REFERENCES public.files(id);


--
-- Name: students students_time_slot_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.students
    ADD CONSTRAINT students_time_slot_id_fkey FOREIGN KEY (time_slot_id) REFERENCES public.time_slots(id);


--
-- Name: time_slots time_slots_course_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.time_slots
    ADD CONSTRAINT time_slots_course_id_fkey FOREIGN KEY (course_id) REFERENCES public.courses(id);


--
-- Name: time_slots time_slots_course_subtype_fk; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.time_slots
    ADD CONSTRAINT time_slots_course_subtype_fk FOREIGN KEY (course_id, course_subtype_id) REFERENCES public.course_subtypes(course_id, id);


--
-- Name: user_permissions user_permissions_permission_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_permissions
    ADD CONSTRAINT user_permissions_permission_id_fkey FOREIGN KEY (permission_id) REFERENCES public.permissions(id) ON DELETE CASCADE;


--
-- Name: user_permissions user_permissions_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_permissions
    ADD CONSTRAINT user_permissions_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- Name: user_sessions user_sessions_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_sessions
    ADD CONSTRAINT user_sessions_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id);


--
-- Name: whatsapp_document_deliveries whatsapp_document_deliveries_consent_by_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.whatsapp_document_deliveries
    ADD CONSTRAINT whatsapp_document_deliveries_consent_by_fkey FOREIGN KEY (consent_by) REFERENCES public.users(id);


--
-- Name: account_limits; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.account_limits ENABLE ROW LEVEL SECURITY;

--
-- Name: audit_logs; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.audit_logs ENABLE ROW LEVEL SECURITY;

--
-- Name: backup_runs; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.backup_runs ENABLE ROW LEVEL SECURITY;

--
-- Name: course_subtypes; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.course_subtypes ENABLE ROW LEVEL SECURITY;

--
-- Name: courses; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.courses ENABLE ROW LEVEL SECURITY;

--
-- Name: customers; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.customers ENABLE ROW LEVEL SECURITY;

--
-- Name: enquiries; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.enquiries ENABLE ROW LEVEL SECURITY;

--
-- Name: enquiry_activities; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.enquiry_activities ENABLE ROW LEVEL SECURITY;

--
-- Name: enquiry_course_subtypes; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.enquiry_course_subtypes ENABLE ROW LEVEL SECURITY;

--
-- Name: expense_categories; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.expense_categories ENABLE ROW LEVEL SECURITY;

--
-- Name: expenses; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.expenses ENABLE ROW LEVEL SECURITY;

--
-- Name: fee_receipts; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.fee_receipts ENABLE ROW LEVEL SECURITY;

--
-- Name: fee_reminder_events; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.fee_reminder_events ENABLE ROW LEVEL SECURITY;

--
-- Name: files; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.files ENABLE ROW LEVEL SECURITY;

--
-- Name: enquiry_course_subtypes ims_api_delete; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: security_rate_limits ims_api_delete; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: service_bill_items ims_api_delete; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: service_categories ims_api_delete; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: service_job_staff ims_api_delete; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: student_course_subtypes ims_api_delete; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: student_installments ims_api_delete; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: student_payment_allocations ims_api_delete; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: user_permissions ims_api_delete; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: audit_logs ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: course_subtypes ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: courses ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: customers ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: enquiries ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: enquiry_activities ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: enquiry_course_subtypes ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: expense_categories ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: expenses ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: fee_receipts ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: fee_reminder_events ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: files ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: institute_settings ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: login_attempts ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: number_sequences ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: permissions ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: security_rate_limits ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: service_bill_adjustments ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: service_bill_items ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: service_bills ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: service_categories ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: service_job_documents ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: service_job_events ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: service_job_items ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: service_job_staff ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: service_jobs ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: service_payments ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: services ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: student_course_subtypes ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: student_installments ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: student_payment_allocations ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: student_payments ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: student_time_slot_history ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: students ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: time_slots ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: user_permissions ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: user_sessions ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: users ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: whatsapp_document_deliveries ims_api_insert; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: account_limits ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: audit_logs ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: backup_runs ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: course_subtypes ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: courses ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: customers ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: enquiries ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: enquiry_activities ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: enquiry_course_subtypes ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: expense_categories ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: expenses ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: fee_receipts ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: fee_reminder_events ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: files ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: institute_settings ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: login_attempts ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: number_sequences ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: permissions ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: security_rate_limits ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: service_bill_adjustments ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: service_bill_items ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: service_bills ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: service_categories ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: service_job_documents ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: service_job_events ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: service_job_items ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: service_job_staff ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: service_jobs ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: service_payments ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: services ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: student_course_subtypes ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: student_installments ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: student_payment_allocations ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: student_payments ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: student_time_slot_history ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: students ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: time_slots ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: user_permissions ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: user_sessions ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: users ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: whatsapp_document_deliveries ims_api_select; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: account_limits ims_api_update; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: course_subtypes ims_api_update; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: courses ims_api_update; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: customers ims_api_update; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: enquiries ims_api_update; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: expense_categories ims_api_update; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: expenses ims_api_update; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: files ims_api_update; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: institute_settings ims_api_update; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: number_sequences ims_api_update; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: security_rate_limits ims_api_update; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: service_bills ims_api_update; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: service_categories ims_api_update; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: service_job_documents ims_api_update; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: service_jobs ims_api_update; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: services ims_api_update; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: student_installments ims_api_update; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: student_payments ims_api_update; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: students ims_api_update; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: time_slots ims_api_update; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: user_sessions ims_api_update; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: users ims_api_update; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: whatsapp_document_deliveries ims_api_update; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: account_limits ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: audit_logs ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: backup_runs ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: course_subtypes ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: courses ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: customers ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: enquiries ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: enquiry_activities ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: enquiry_course_subtypes ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: expense_categories ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: expenses ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: fee_receipts ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: fee_reminder_events ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: files ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: institute_settings ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: login_attempts ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: number_sequences ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: permissions ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: service_bill_items ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: service_bills ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: service_categories ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: service_job_documents ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: service_job_events ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: service_job_items ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: service_job_staff ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: service_jobs ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: service_payments ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: services ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: student_course_subtypes ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: student_installments ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: student_payment_allocations ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: student_payments ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: student_time_slot_history ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: students ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: time_slots ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: user_permissions ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: user_sessions ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: users ims_developer_sql_access; Type: POLICY; Schema: public; Owner: -
--



--
-- Name: institute_settings; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.institute_settings ENABLE ROW LEVEL SECURITY;

--
-- Name: login_attempts; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.login_attempts ENABLE ROW LEVEL SECURITY;

--
-- Name: number_sequences; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.number_sequences ENABLE ROW LEVEL SECURITY;

--
-- Name: permissions; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.permissions ENABLE ROW LEVEL SECURITY;

--
-- Name: security_rate_limits; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.security_rate_limits ENABLE ROW LEVEL SECURITY;

--
-- Name: service_bill_adjustments; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.service_bill_adjustments ENABLE ROW LEVEL SECURITY;

--
-- Name: service_bill_items; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.service_bill_items ENABLE ROW LEVEL SECURITY;

--
-- Name: service_bills; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.service_bills ENABLE ROW LEVEL SECURITY;

--
-- Name: service_categories; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.service_categories ENABLE ROW LEVEL SECURITY;

--
-- Name: service_job_documents; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.service_job_documents ENABLE ROW LEVEL SECURITY;

--
-- Name: service_job_events; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.service_job_events ENABLE ROW LEVEL SECURITY;

--
-- Name: service_job_items; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.service_job_items ENABLE ROW LEVEL SECURITY;

--
-- Name: service_job_staff; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.service_job_staff ENABLE ROW LEVEL SECURITY;

--
-- Name: service_jobs; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.service_jobs ENABLE ROW LEVEL SECURITY;

--
-- Name: service_payments; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.service_payments ENABLE ROW LEVEL SECURITY;

--
-- Name: services; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.services ENABLE ROW LEVEL SECURITY;

--
-- Name: student_course_subtypes; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.student_course_subtypes ENABLE ROW LEVEL SECURITY;

--
-- Name: student_installments; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.student_installments ENABLE ROW LEVEL SECURITY;

--
-- Name: student_payment_allocations; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.student_payment_allocations ENABLE ROW LEVEL SECURITY;

--
-- Name: student_payments; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.student_payments ENABLE ROW LEVEL SECURITY;

--
-- Name: student_time_slot_history; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.student_time_slot_history ENABLE ROW LEVEL SECURITY;

--
-- Name: students; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.students ENABLE ROW LEVEL SECURITY;

--
-- Name: time_slots; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.time_slots ENABLE ROW LEVEL SECURITY;

--
-- Name: user_permissions; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.user_permissions ENABLE ROW LEVEL SECURITY;

--
-- Name: user_sessions; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.user_sessions ENABLE ROW LEVEL SECURITY;

--
-- Name: users; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.users ENABLE ROW LEVEL SECURITY;

--
-- Name: whatsapp_document_deliveries; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.whatsapp_document_deliveries ENABLE ROW LEVEL SECURITY;

--
-- PostgreSQL database dump complete
--



COMMIT;

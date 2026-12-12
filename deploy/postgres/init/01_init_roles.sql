-- Evidence OS PostgreSQL role & schema initialization (Layer 2 NL-to-SQL isolation)
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_textsearch;

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'evidence_app') THEN
        CREATE ROLE evidence_app LOGIN PASSWORD 'evidence_app_dev' NOSUPERUSER NOCREATEDB NOCREATEROLE;
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'analytics_reader') THEN
        CREATE ROLE analytics_reader LOGIN PASSWORD 'analytics_reader_dev' NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
    END IF;
END
$$;

-- Application database ownership & privileges
GRANT CONNECT ON DATABASE evidence_os TO evidence_app, analytics_reader;
REVOKE CREATE, TEMP ON DATABASE evidence_os FROM PUBLIC;
REVOKE CREATE, TEMP ON DATABASE evidence_os FROM analytics_reader;
GRANT CREATE, TEMP ON DATABASE evidence_os TO evidence_app;

-- Dedicated analytics schema for user-uploaded CSV/XLSX datasets
CREATE SCHEMA IF NOT EXISTS analytics AUTHORIZATION evidence_app;

-- Restrict public schema from analytics_reader
REVOKE ALL ON SCHEMA public FROM PUBLIC;
REVOKE ALL ON SCHEMA public FROM analytics_reader;
GRANT ALL ON SCHEMA public TO evidence_app;

-- Grant analytics_reader strictly USAGE on analytics (SELECT is granted per approved security_invoker view)
REVOKE ALL ON SCHEMA analytics FROM PUBLIC;
REVOKE ALL ON SCHEMA analytics FROM analytics_reader;
GRANT USAGE ON SCHEMA analytics TO analytics_reader;
GRANT ALL ON SCHEMA analytics TO evidence_app;

-- Pin defaults on analytics_reader role (defense-in-depth even if app session forgets)
ALTER ROLE analytics_reader SET search_path = analytics;
ALTER ROLE analytics_reader SET default_transaction_read_only = on;
ALTER ROLE analytics_reader SET statement_timeout = '5000ms';
ALTER ROLE analytics_reader SET lock_timeout = '1000ms';
ALTER ROLE analytics_reader SET idle_in_transaction_session_timeout = '10000ms';
ALTER ROLE analytics_reader SET work_mem = '16MB';
ALTER ROLE analytics_reader SET temp_file_limit = '32MB';

-- Revoke dangerous built-in functions from PUBLIC and analytics_reader
DO $$
DECLARE
    fn_sig TEXT;
BEGIN
    FOREACH fn_sig IN ARRAY ARRAY[
        'pg_catalog.pg_sleep(double precision)',
        'pg_catalog.pg_sleep_for(interval)',
        'pg_catalog.pg_sleep_until(timestamp with time zone)',
        'pg_catalog.pg_read_file(text)',
        'pg_catalog.pg_read_file(text, bigint, bigint)',
        'pg_catalog.pg_read_file(text, bigint, bigint, boolean)',
        'pg_catalog.pg_read_binary_file(text)',
        'pg_catalog.pg_read_binary_file(text, bigint, bigint)',
        'pg_catalog.pg_read_binary_file(text, bigint, bigint, boolean)',
        'pg_catalog.pg_ls_dir(text)',
        'pg_catalog.pg_stat_file(text)',
        'pg_catalog.lo_import(text)',
        'pg_catalog.lo_import(text, oid)',
        'pg_catalog.lo_export(oid, text)',
        'pg_catalog.lo_get(oid)',
        'pg_catalog.lo_put(oid, bigint, bytea)',
        'pg_catalog.pg_terminate_backend(integer, bigint)',
        'pg_catalog.pg_cancel_backend(integer)'
    ]
    LOOP
        BEGIN
            EXECUTE format('REVOKE EXECUTE ON FUNCTION %s FROM PUBLIC', fn_sig);
            EXECUTE format('REVOKE EXECUTE ON FUNCTION %s FROM analytics_reader', fn_sig);
        EXCEPTION WHEN undefined_function THEN
            NULL;
        END;
    END LOOP;
END
$$;


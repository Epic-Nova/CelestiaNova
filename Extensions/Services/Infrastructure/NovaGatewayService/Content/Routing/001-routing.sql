\set ON_ERROR_STOP on
-- Run as DBA on the writer after applying the KeyForge routing bundle.
BEGIN;
SET LOCAL search_path = pg_catalog;
SELECT pg_advisory_xact_lock(184636, 2);
SELECT current_database() || '_store' AS owner,
       current_database() || '_publisher' AS publisher,
       current_database() || '_reader' AS reader,
       to_regnamespace('gateway_routing') IS NULL AS first
\gset
DO $$
BEGIN
    IF current_database() !~ '^nova_routing_[a-z0-9]{1,24}$' OR NOT EXISTS (
        SELECT FROM pg_database d JOIN pg_roles r ON r.oid=d.datdba
        WHERE d.datname=current_database() AND r.rolname=d.datname
    ) THEN
        RAISE EXCEPTION 'Expected the dedicated KeyForge routing database';
    END IF;
END $$;

\if :first
-- Fail on pre-existing roles instead of inheriting unknown memberships.
CREATE ROLE :"owner" NOLOGIN;
CREATE ROLE :"publisher" NOLOGIN;
CREATE ROLE :"reader" NOLOGIN;
SELECT format('REVOKE ALL ON DATABASE %I FROM PUBLIC', current_database()) \gexec
SELECT format('GRANT CONNECT ON DATABASE %I TO %I,%I', current_database(), :'publisher', :'reader') \gexec
CREATE SCHEMA gateway_routing AUTHORIZATION :"owner";
SET LOCAL ROLE :"owner";
REVOKE ALL ON SCHEMA gateway_routing FROM PUBLIC;
ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
CREATE TABLE gateway_routing.migrations(version integer PRIMARY KEY);
CREATE TABLE gateway_routing.manifest (
    revision bigint PRIMARY KEY CHECK (revision > 0),
    payload bytea NOT NULL CHECK (octet_length(payload) BETWEEN 1 AND 65536),
    digest text GENERATED ALWAYS AS (encode(sha256(payload),'hex')) STORED UNIQUE,
    submitted_by name NOT NULL DEFAULT session_user,
    submitted_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE FUNCTION gateway_routing.publish(expected bigint, pin text, document bytea)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    head bigint;
    prior text;
    inventory jsonb;
BEGIN
    IF document IS NULL OR octet_length(document) NOT BETWEEN 1 AND 65536
       OR pin IS DISTINCT FROM encode(sha256(document),'hex') THEN
        RAISE EXCEPTION 'Invalid manifest digest or length';
    END IF;
    inventory := convert_from(document,'UTF8')::jsonb;
    IF inventory->'schema_version' IS DISTINCT FROM '1'::jsonb
       OR jsonb_typeof(inventory->'instances') IS DISTINCT FROM 'array' THEN
        RAISE EXCEPTION 'Invalid manifest';
    END IF;
    -- Serialize concurrent publishers, including two competing first seeds.
    LOCK TABLE gateway_routing.manifest IN SHARE ROW EXCLUSIVE MODE;
    SELECT revision,digest INTO head,prior FROM gateway_routing.manifest ORDER BY revision DESC LIMIT 1;
    head := coalesce(head,0);
    IF pin=prior AND expected IN (head-1,head) THEN RETURN head; END IF;
    IF expected IS DISTINCT FROM head THEN RAISE EXCEPTION 'Stale routing revision'; END IF;
    INSERT INTO gateway_routing.manifest(revision,payload) VALUES(head+1,document);
    RETURN head+1;
END $$;

CREATE FUNCTION gateway_routing.latest()
RETURNS TABLE(revision bigint, digest text, payload bytea)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT revision,digest,payload FROM gateway_routing.manifest ORDER BY revision DESC LIMIT 1
$$;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA gateway_routing FROM PUBLIC;
GRANT USAGE ON SCHEMA gateway_routing TO :"publisher", :"reader";
GRANT EXECUTE ON FUNCTION gateway_routing.publish(bigint,text,bytea) TO :"publisher";
GRANT EXECUTE ON FUNCTION gateway_routing.latest() TO :"reader";
INSERT INTO gateway_routing.migrations VALUES (1);
\else
DO $$
BEGIN
    IF (SELECT array_agg(version) FROM gateway_routing.migrations) IS DISTINCT FROM ARRAY[1]
       OR to_regclass('gateway_routing.manifest') IS NULL
       OR to_regprocedure('gateway_routing.publish(bigint,text,bytea)') IS NULL
       OR to_regprocedure('gateway_routing.latest()') IS NULL THEN
        RAISE EXCEPTION 'Unknown or incomplete routing migration';
    END IF;
END $$;
\endif
COMMIT;

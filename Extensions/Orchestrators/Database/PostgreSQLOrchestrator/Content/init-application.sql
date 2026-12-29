-- The PostgreSQL image runs this on a new volume. An explicit replay of
-- the same initializer must preserve both the login and application data.
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL search_path = pg_catalog;
SET LOCAL password_encryption = 'scram-sha-256';
SELECT pg_advisory_xact_lock(hashtextextended('celestia', 0));
SELECT NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'celestia') AS new_login
\gset
\if :new_login
    \set application_password `/bin/cat /run/private/application`
    CREATE ROLE celestia LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD :'application_password';
    COMMENT ON ROLE celestia IS 'Celestia managed application';
    \unset application_password
\endif
DO $$
BEGIN
    IF current_database() <> 'celestia' OR NOT EXISTS (
        SELECT FROM pg_authid r
        WHERE rolname = 'celestia' AND rolcanlogin
          AND rolpassword LIKE 'SCRAM-SHA-256$%'
          AND shobj_description(oid, 'pg_authid') = 'Celestia managed application'
          AND NOT (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls)
          AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member = r.oid OR roleid = r.oid)
    ) THEN
        RAISE EXCEPTION 'Unexpected database or managed application role';
    END IF;
END $$;
REVOKE ALL ON DATABASE celestia FROM PUBLIC;
GRANT CONNECT, TEMPORARY ON DATABASE celestia TO celestia;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE, CREATE ON SCHEMA public TO celestia;
COMMIT;

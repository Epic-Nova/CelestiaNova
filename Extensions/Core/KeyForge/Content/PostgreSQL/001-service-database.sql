-- Applied by psql against the local postgres database. KeyForge supplies
-- service-specific variables and a non-secret identifier for this bundle.
SET search_path = pg_catalog;
SELECT pg_advisory_lock(hashtextextended(:'database', 0));
BEGIN;
SET LOCAL password_encryption = 'scram-sha-256';
SELECT NOT EXISTS (SELECT FROM pg_roles WHERE rolname = :'database') AS create_roles
\gset
\if :create_roles
    \if :dns
        CREATE ROLE :"database" NOLOGIN;
        CREATE ROLE :"reader" LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD :'reader_password';
        CREATE ROLE :"writer" LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD :'writer_password';
        COMMENT ON ROLE :"reader" IS :'bundle';
        COMMENT ON ROLE :"writer" IS :'bundle';
    \else
        CREATE ROLE :"database" LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD :'application_password';
    \endif
    COMMENT ON ROLE :"database" IS :'bundle';
\endif

-- Never adopt unrelated accounts or silently change live credentials.
SELECT count(*) = CASE WHEN :dns THEN 3 ELSE 1 END
       AND bool_and(shobj_description(oid, 'pg_authid') IS NOT DISTINCT FROM :'bundle'
                    AND rolcanlogin = (NOT :dns OR rolname <> :'database')
                    AND NOT (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls)
                    AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member = r.oid OR roleid = r.oid))
       AND NOT EXISTS (SELECT FROM pg_database
                       WHERE datname = :'database' AND datdba <> :'database'::regrole)
       AS compatible
FROM pg_roles r
WHERE rolname = :'database'
   OR (:dns AND rolname IN (:'database' || '_reader', :'database' || '_writer'))
\gset
\if :compatible
\else
    DO $$ BEGIN RAISE EXCEPTION 'Unexpected database owner, role privileges or KeyForge bundle'; END $$;
\endif
COMMIT;

-- CREATE DATABASE cannot run inside a transaction. An interrupted install
-- resumes with the same roles and role markers on the next run.
SELECT format('CREATE DATABASE %I OWNER %I', :'database', :'database')
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = :'database')
\gexec
REVOKE ALL ON DATABASE :"database" FROM PUBLIC;
\connect :database
BEGIN;
SET LOCAL search_path = pg_catalog;
SELECT pg_advisory_xact_lock(hashtextextended(current_database(), 0));
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
\if :dns
    GRANT CONNECT ON DATABASE :"database" TO :"reader", :"writer";
    SET LOCAL ROLE :"database";
\else
    GRANT USAGE, CREATE ON SCHEMA public TO :"database";
\endif

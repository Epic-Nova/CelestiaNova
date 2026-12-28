-- Executed once by the PostgreSQL image against a new volume.
\set application_password `/bin/cat /run/private/application`
CREATE ROLE celestia LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD :'application_password';
REVOKE ALL ON DATABASE celestia FROM PUBLIC;
GRANT CONNECT, TEMPORARY ON DATABASE celestia TO celestia;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE, CREATE ON SCHEMA public TO celestia;

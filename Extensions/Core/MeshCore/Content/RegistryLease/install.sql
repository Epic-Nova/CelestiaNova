\set ON_ERROR_STOP 1
-- One isolated writer DB per election scope. Run once as DBA.
BEGIN;
CREATE ROLE mesh_lease_owner NOLOGIN;
CREATE ROLE mesh_lease_client NOLOGIN;
CREATE SCHEMA mesh_lease AUTHORIZATION mesh_lease_owner;
SET LOCAL ROLE mesh_lease_owner;
REVOKE ALL ON SCHEMA mesh_lease FROM PUBLIC;

CREATE TABLE mesh_lease.member (
    role_id regrole PRIMARY KEY,
    login name NOT NULL UNIQUE,
    node text NOT NULL UNIQUE CHECK (node ~ '^[a-z0-9][a-z0-9.-]{0,62}$'),
    candidate boolean NOT NULL DEFAULT false
);

CREATE TABLE mesh_lease.authority (
    singleton boolean PRIMARY KEY CHECK (singleton),
    holder text,
    term bigint NOT NULL CHECK (term >= 0),
    expires_at bigint NOT NULL
);
INSERT INTO mesh_lease.authority VALUES (true, NULL, 0, 0);

-- No caller-supplied identity, term, time, duration or table writes.
CREATE FUNCTION mesh_lease.tick() RETURNS json
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    caller mesh_lease.member%ROWTYPE;
    lease mesh_lease.authority%ROWTYPE;
    ts bigint;
BEGIN
    IF pg_is_in_recovery() OR current_setting('transaction_read_only')::boolean THEN
        RAISE EXCEPTION 'Mesh lease requires a writable primary';
    END IF;
    SELECT * INTO STRICT caller FROM mesh_lease.member
      WHERE login = session_user AND role_id = session_user::regrole;
    IF caller.candidate THEN
        SELECT * INTO STRICT lease FROM mesh_lease.authority WHERE singleton FOR UPDATE;
    ELSE
        -- Host and replica observers read only committed state, without
        -- serializing every Fleet node behind a candidate's update.
        SELECT * INTO STRICT lease FROM mesh_lease.authority WHERE singleton;
    END IF;
    ts := floor(extract(epoch FROM clock_timestamp()));
    IF lease.expires_at <= ts THEN
        IF NOT caller.candidate THEN
            RAISE EXCEPTION 'Mesh leader unavailable';
        END IF;
        lease.term := lease.term + 1;
        lease.holder := caller.node;
    END IF;
    IF caller.candidate AND lease.holder = caller.node THEN
        lease.expires_at := ts + 15;
        UPDATE mesh_lease.authority SET holder=lease.holder, term=lease.term,
            expires_at=lease.expires_at WHERE singleton;
    END IF;
    RETURN json_build_object('primary', lease.holder, 'term', lease.term,
        'expires_at', lease.expires_at, 'requester', caller.node, 'now', ts);
END;
$$;
REVOKE ALL ON FUNCTION mesh_lease.tick() FROM PUBLIC;
GRANT USAGE ON SCHEMA mesh_lease TO mesh_lease_client;
GRANT EXECUTE ON FUNCTION mesh_lease.tick() TO mesh_lease_client;
COMMIT;

\set ON_ERROR_STOP 1
-- Install once as DBA on a single writable PostgreSQL primary.
BEGIN;
CREATE ROLE gateway_workload_owner NOLOGIN;
CREATE ROLE gateway_workload_node NOLOGIN;
CREATE SCHEMA gateway_workload AUTHORIZATION gateway_workload_owner;
SET LOCAL ROLE gateway_workload_owner;
REVOKE ALL ON SCHEMA gateway_workload FROM PUBLIC;
ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;

-- Login and OID must both match. Recreating a login never recovers its old binding.
CREATE TABLE gateway_workload.member (
    role_id regrole PRIMARY KEY,
    login name NOT NULL UNIQUE,
    cluster text COLLATE "C" NOT NULL CHECK (cluster ~ '^[a-z0-9][a-z0-9.-]{0,62}$')
);
CREATE TABLE gateway_workload.record (
    cluster text COLLATE "C" NOT NULL CHECK (cluster ~ '^[a-z0-9][a-z0-9.-]{0,62}$'),
    shard text COLLATE "C" NOT NULL CHECK (shard ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,254}$'),
    revision bigint NOT NULL CHECK (revision BETWEEN 1 AND 9007199254740991),
    cpu_millicores bigint NOT NULL CHECK (cpu_millicores BETWEEN 1 AND 9007199254740991),
    memory_bytes bigint NOT NULL CHECK (memory_bytes BETWEEN 1 AND 9007199254740991),
    PRIMARY KEY (cluster, shard)
);

CREATE FUNCTION gateway_workload.ready(scope text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF pg_is_in_recovery() OR current_setting('transaction_read_only')::boolean
       OR current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'A read-committed writable primary is required';
    END IF;
    -- Serialize membership changes with in-flight operations, not with other gateways.
    PERFORM 1 FROM gateway_workload.member m JOIN pg_catalog.pg_roles r ON r.oid=m.role_id
        WHERE m.login=session_user AND m.cluster=scope AND r.rolname=session_user
          AND r.rolcanlogin AND NOT r.rolsuper
          AND pg_has_role(r.oid, 'gateway_workload_node'::regrole, 'USAGE')
        FOR SHARE OF m;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Unregistered gateway for this cluster' USING ERRCODE='42501';
    END IF;
    RETURN true;
END;
$$;

CREATE FUNCTION gateway_workload.apply(scope text, shard_id text, expected bigint,
                                       cpu bigint, memory bigint) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    rec gateway_workload.record;
    max_int constant bigint := 9007199254740991;
BEGIN
    PERFORM gateway_workload.ready(scope);
    IF shard_id IS NULL OR shard_id COLLATE "C" !~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,254}$' THEN
        RAISE EXCEPTION 'Invalid shard';
    END IF;
    IF expected IS NULL AND cpu IS NULL AND memory IS NULL THEN
        SELECT * INTO rec FROM gateway_workload.record WHERE cluster=scope AND shard=shard_id;
        IF NOT FOUND THEN
            RETURN jsonb_build_object('revision',0,'configuration',NULL);
        END IF;
    ELSE
        IF expected IS NULL OR cpu IS NULL OR memory IS NULL OR expected NOT BETWEEN 0 AND max_int
            OR cpu NOT BETWEEN 1 AND max_int OR memory NOT BETWEEN 1 AND max_int THEN
            RAISE EXCEPTION 'Invalid workload update';
        END IF;
        IF expected=0 THEN
            -- The unique key arbitrates concurrent first writes. A competing insert
            -- becomes visible to the next statement under READ COMMITTED.
            INSERT INTO gateway_workload.record VALUES (scope,shard_id,1,cpu,memory)
                ON CONFLICT DO NOTHING RETURNING * INTO rec;
        END IF;
        IF rec.revision IS NULL THEN
            SELECT * INTO rec FROM gateway_workload.record
                WHERE cluster=scope AND shard=shard_id FOR UPDATE;
            IF rec.revision IS DISTINCT FROM expected THEN
                RETURN jsonb_build_object('error','revision_conflict',
                                          'current_revision',coalesce(rec.revision,0));
            END IF;
            IF rec.cpu_millicores<>cpu OR rec.memory_bytes<>memory THEN
                IF rec.revision=max_int THEN
                    RETURN jsonb_build_object('error','revision_exhausted');
                END IF;
                UPDATE gateway_workload.record SET revision=revision+1,
                    cpu_millicores=cpu, memory_bytes=memory
                    WHERE cluster=scope AND shard=shard_id RETURNING * INTO rec;
            END IF;
        END IF;
    END IF;
    RETURN jsonb_build_object('revision',rec.revision,
        'configuration',jsonb_build_object('cpu_millicores',rec.cpu_millicores,
                                            'memory_bytes',rec.memory_bytes));
END;
$$;

REVOKE ALL ON ALL FUNCTIONS IN SCHEMA gateway_workload FROM PUBLIC;
GRANT USAGE ON SCHEMA gateway_workload TO gateway_workload_node;
GRANT EXECUTE ON FUNCTION gateway_workload.ready(text),
    gateway_workload.apply(text,text,bigint,bigint,bigint) TO gateway_workload_node;
COMMIT;

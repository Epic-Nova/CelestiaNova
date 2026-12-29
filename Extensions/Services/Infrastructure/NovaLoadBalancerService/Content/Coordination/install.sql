\set ON_ERROR_STOP 1
-- Run once on a private single-writer PostgreSQL database as DBA.
BEGIN;
CREATE ROLE gateway_coord_owner NOLOGIN;
CREATE ROLE gateway_coord_node NOLOGIN;
CREATE ROLE gateway_coord_admin NOLOGIN;
CREATE SCHEMA gateway_coord AUTHORIZATION gateway_coord_owner;
SET LOCAL ROLE gateway_coord_owner;
REVOKE ALL ON SCHEMA gateway_coord FROM PUBLIC;
ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;

CREATE TABLE gateway_coord.pool (
    cluster text PRIMARY KEY CHECK (cluster ~ '^[a-z0-9][a-z0-9.-]{0,62}$'),
    generation bigint NOT NULL DEFAULT 0,
    holder text, term bigint NOT NULL DEFAULT 0,
    deadline timestamptz NOT NULL DEFAULT '-infinity',
    requested bigint NOT NULL DEFAULT 0,
    published bigint NOT NULL DEFAULT 0, published_term bigint NOT NULL DEFAULT 0
);

-- No client supplies an identity on behalf of another node. Bind login name AND OID.
CREATE TABLE gateway_coord.member (
    role_id regrole PRIMARY KEY, login name NOT NULL UNIQUE,
    cluster text NOT NULL REFERENCES gateway_coord.pool(cluster),
    node text NOT NULL CHECK (node ~ '^[a-z0-9][a-z0-9.-]{0,62}$'),
    kind text NOT NULL CHECK (kind IN ('voter','observer','admin')),
    cpu_cap integer, ram_cap integer,
    UNIQUE (cluster,node),
    CHECK (kind <> 'voter' OR (cpu_cap IS NOT NULL AND ram_cap IS NOT NULL
           AND cpu_cap BETWEEN 1 AND 10000000 AND ram_cap BETWEEN 1 AND 1000000000))
);

CREATE TABLE gateway_coord.ballot (
    role_id regrole PRIMARY KEY REFERENCES gateway_coord.member(role_id) ON DELETE CASCADE,
    generation bigint NOT NULL, seen timestamptz NOT NULL,
    cpu_milli integer NOT NULL, ram_mib integer NOT NULL, choice text
);

CREATE TABLE gateway_coord.policy (
    cluster text NOT NULL REFERENCES gateway_coord.pool(cluster),
    revision bigint NOT NULL, submitted_by name NOT NULL, submitted_at timestamptz NOT NULL,
    min_inflight integer NOT NULL CHECK (min_inflight BETWEEN 1 AND 4096),
    max_inflight integer NOT NULL CHECK (max_inflight BETWEEN min_inflight AND 4096),
    target_ms integer NOT NULL CHECK (target_ms BETWEEN 5 AND 60000),
    PRIMARY KEY (cluster,revision)
);
CREATE TABLE gateway_coord.publication (
    cluster text NOT NULL, term bigint NOT NULL, revision bigint NOT NULL,
    coordinator name NOT NULL, published_at timestamptz NOT NULL,
    FOREIGN KEY (cluster,revision) REFERENCES gateway_coord.policy(cluster,revision),
    PRIMARY KEY (cluster,term,revision)
);

-- A changed electorate invalidates all preceding ballots and leases in that scope.
CREATE FUNCTION gateway_coord.membership_change() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    UPDATE gateway_coord.pool SET generation=generation+1, holder=NULL, deadline='-infinity'
        WHERE cluster IN (OLD.cluster,NEW.cluster);
    RETURN NULL;
END;
$$;
CREATE TRIGGER invalidate_votes AFTER INSERT OR UPDATE OR DELETE ON gateway_coord.member
FOR EACH ROW EXECUTE FUNCTION gateway_coord.membership_change();

CREATE FUNCTION gateway_coord.identity_for(scope text, actor text)
RETURNS gateway_coord.member LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE person gateway_coord.member;
BEGIN
    IF pg_is_in_recovery() OR current_setting('transaction_read_only')::boolean
        OR current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'A read-committed writable primary is required';
    END IF;
    SELECT * INTO STRICT person FROM gateway_coord.member
        WHERE role_id=session_user::regrole AND login=session_user AND cluster=scope AND node=actor;
    RETURN person;
END;
$$;

-- Capacity is bounded by the DBA's enrollment. One balanced unit is one CPU + 2 GiB.
-- Each poll casts only the caller's ballot. Offline members still count in the denominator.
CREATE FUNCTION gateway_coord.election(p gateway_coord.pool, tick timestamptz)
RETURNS TABLE(winner text, votes bigint, needed bigint)
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
    WITH eligible AS (
        SELECT m.node, b.choice, b.cpu_milli, b.ram_mib
          FROM gateway_coord.member m JOIN gateway_coord.ballot b USING(role_id)
          WHERE m.cluster=p.cluster AND m.kind='voter' AND b.generation=p.generation
            AND b.seen BETWEEN tick-interval '9 seconds' AND tick
    ), ranked AS (
        SELECT node FROM eligible
        ORDER BY least(cpu_milli::bigint*2048,ram_mib::bigint*1000) DESC,
                 cpu_milli DESC,ram_mib DESC,node COLLATE "C" LIMIT 1
    )
    SELECT (SELECT node FROM ranked),
           (SELECT count(*) FROM eligible WHERE choice=(SELECT node FROM ranked)),
           (SELECT count(*)/2+1 FROM gateway_coord.member WHERE cluster=p.cluster AND kind='voter');
$$;

CREATE FUNCTION gateway_coord.status(scope text, actor text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE p gateway_coord.pool; e record; tick timestamptz; live boolean; doc jsonb;
BEGIN
    PERFORM gateway_coord.identity_for(scope,actor);
    SELECT * INTO STRICT p FROM gateway_coord.pool WHERE cluster=scope;
    tick := clock_timestamp();
    SELECT * INTO e FROM gateway_coord.election(p,tick);
    live := p.deadline > tick AND p.holder=e.winner AND e.votes>=e.needed;
    IF live AND p.published_term=p.term THEN
        SELECT jsonb_build_object('schema_version',1,'cluster',scope,'term',p.term,'revision',revision,
                'min_inflight',min_inflight,'max_inflight',max_inflight,'target_ms',target_ms)
            INTO doc FROM gateway_coord.policy WHERE cluster=scope AND revision=p.published;
    END IF;
    RETURN jsonb_build_object('cluster',scope,'node',actor,'candidate',e.winner,
        'votes',e.votes,'needed',e.needed,'term',p.term,'requested',p.requested,
        'coordinator',CASE WHEN live THEN p.holder END,'policy',doc,
        'now',floor(extract(epoch FROM tick))::bigint,
        'expires_at',CASE WHEN live THEN floor(extract(epoch FROM p.deadline))::bigint ELSE 0 END);
END;
$$;

CREATE FUNCTION gateway_coord.poll(scope text, actor text, cpu integer, ram integer) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE m gateway_coord.member; p gateway_coord.pool; e record; tick timestamptz;
BEGIN
    m := gateway_coord.identity_for(scope,actor);
    IF m.kind='observer' THEN RETURN gateway_coord.status(scope,actor); END IF;
    IF m.kind<>'voter' OR cpu IS NULL OR ram IS NULL OR cpu<1 OR ram<1 THEN
        RAISE EXCEPTION 'Invalid member or capacity';
    END IF;
    SELECT * INTO STRICT p FROM gateway_coord.pool WHERE cluster=scope FOR UPDATE;
    m := gateway_coord.identity_for(scope,actor);
    IF m.kind<>'voter' THEN RAISE EXCEPTION 'Membership changed'; END IF;
    tick := clock_timestamp();
    INSERT INTO gateway_coord.ballot VALUES
        (m.role_id,p.generation,tick,least(cpu,m.cpu_cap),least(ram,m.ram_cap),NULL)
        ON CONFLICT(role_id) DO UPDATE SET generation=excluded.generation,seen=excluded.seen,
            cpu_milli=excluded.cpu_milli,ram_mib=excluded.ram_mib;
    SELECT * INTO e FROM gateway_coord.election(p,tick);
    UPDATE gateway_coord.ballot SET choice=e.winner WHERE role_id=m.role_id;
    SELECT * INTO e FROM gateway_coord.election(p,tick);
    IF e.winner=actor AND e.votes>=e.needed AND (p.deadline<=tick OR p.holder=actor) THEN
        UPDATE gateway_coord.pool SET holder=actor,deadline=tick+interval '12 seconds',
            term=p.term+CASE WHEN p.deadline<=tick THEN 1 ELSE 0 END WHERE cluster=scope;
    END IF;
    RETURN gateway_coord.status(scope,actor);
END;
$$;

-- An administrator appends an immutable proposal, never a live policy.
CREATE FUNCTION gateway_coord.propose(scope text, actor text, expected bigint,
                                      minimum integer, maximum integer, target integer) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE p gateway_coord.pool;
BEGIN
    PERFORM gateway_coord.identity_for(scope,actor);
    SELECT * INTO STRICT p FROM gateway_coord.pool WHERE cluster=scope FOR UPDATE;
    IF (gateway_coord.identity_for(scope,actor)).kind <> 'admin' OR p.requested IS DISTINCT FROM expected THEN
        RAISE EXCEPTION 'Unauthorized or stale proposal';
    END IF;
    INSERT INTO gateway_coord.policy VALUES
        (scope,expected+1,session_user,clock_timestamp(),minimum,maximum,target);
    UPDATE gateway_coord.pool SET requested=expected+1 WHERE cluster=scope;
    RETURN gateway_coord.status(scope,actor);
END;
$$;

-- A delayed former coordinator, stale term or obsolete proposal can never promote a policy.
CREATE FUNCTION gateway_coord.publish(scope text, actor text, fence bigint, wanted bigint) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE p gateway_coord.pool; e record; tick timestamptz;
BEGIN
    PERFORM gateway_coord.identity_for(scope,actor);
    SELECT * INTO STRICT p FROM gateway_coord.pool WHERE cluster=scope FOR UPDATE;
    tick := clock_timestamp();
    SELECT * INTO e FROM gateway_coord.election(p,tick);
    IF (gateway_coord.identity_for(scope,actor)).kind<>'voter' OR p.holder IS DISTINCT FROM actor
       OR p.term IS DISTINCT FROM fence OR p.requested IS DISTINCT FROM wanted OR wanted<1
       OR p.deadline<=tick OR e.winner IS DISTINCT FROM actor OR e.votes<e.needed THEN
        RAISE EXCEPTION 'No valid coordinator lease, quorum or revision';
    END IF;
    INSERT INTO gateway_coord.publication VALUES (scope,fence,wanted,session_user,tick)
        ON CONFLICT DO NOTHING;
    UPDATE gateway_coord.pool SET published=wanted,published_term=fence WHERE cluster=scope;
    RETURN gateway_coord.status(scope,actor);
END;
$$;

REVOKE ALL ON ALL FUNCTIONS IN SCHEMA gateway_coord FROM PUBLIC;
GRANT USAGE ON SCHEMA gateway_coord TO gateway_coord_node, gateway_coord_admin;
GRANT EXECUTE ON FUNCTION gateway_coord.status(text,text) TO gateway_coord_node, gateway_coord_admin;
GRANT EXECUTE ON FUNCTION gateway_coord.poll(text,text,integer,integer),
    gateway_coord.publish(text,text,bigint,bigint) TO gateway_coord_node;
GRANT EXECUTE ON FUNCTION gateway_coord.propose(text,text,bigint,integer,integer,integer) TO gateway_coord_admin;
COMMIT;

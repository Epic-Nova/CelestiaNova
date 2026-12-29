-- The NOLOGIN database owner owns the catalog. Only a publisher can update
-- the revision and the two representations of an already validated plan.
CREATE SCHEMA IF NOT EXISTS dns;
CREATE TABLE IF NOT EXISTS dns.catalog (
    singleton boolean PRIMARY KEY CHECK (singleton),
    revision integer NOT NULL CHECK (revision BETWEEN 0 AND 2147483646),
    zones jsonb NOT NULL CHECK (jsonb_typeof(zones) = 'array'),
    rendered jsonb NOT NULL CHECK (jsonb_typeof(rendered) = 'object')
);
GRANT USAGE ON SCHEMA dns TO :"reader", :"writer";
GRANT SELECT ON dns.catalog TO :"reader", :"writer";
GRANT UPDATE (revision, zones, rendered) ON dns.catalog TO :"writer";

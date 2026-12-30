-- Run via psql only after staging application migrations.
BEGIN;
DO $guard$
BEGIN
    IF left(lower(current_database()), 8) <> 'staging_' THEN
        RAISE EXCEPTION 'Select a staging_ database first';
    END IF;
END
$guard$;
CREATE TABLE IF NOT EXISTS public.celestia_staging_target (
    environment VARCHAR(16) PRIMARY KEY CHECK (environment = 'staging'),
    target_id VARCHAR(36) NOT NULL UNIQUE,
    consumed_at TIMESTAMPTZ
);
INSERT INTO public.celestia_staging_target (environment, target_id)
VALUES ('staging', gen_random_uuid()::text) ON CONFLICT DO NOTHING;
SELECT target_id, consumed_at FROM public.celestia_staging_target;
COMMIT;

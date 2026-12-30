-- Apply only to a new dedicated staging DB after staging.postgresql.sql.
BEGIN;
DO $guard$
BEGIN
    IF left(lower(current_database()), 8) <> 'staging_' OR NOT EXISTS (
        SELECT 1 FROM public.celestia_staging_target WHERE environment='staging') THEN
        RAISE EXCEPTION 'Staging target required';
    END IF;
END
$guard$;
CREATE TABLE IF NOT EXISTS public.celestia_staging_mirror (
    target_id VARCHAR(36) PRIMARY KEY REFERENCES public.celestia_staging_target(target_id),
    mirror_id VARCHAR(36) NOT NULL UNIQUE,
    generation BIGINT NOT NULL DEFAULT 0,
    policy_id VARCHAR(64),
    refreshed_at TIMESTAMPTZ
);
INSERT INTO public.celestia_staging_mirror (target_id, mirror_id)
    SELECT target_id, gen_random_uuid()::text FROM public.celestia_staging_target
    WHERE consumed_at IS NULL ON CONFLICT DO NOTHING;
SELECT target_id, mirror_id, generation FROM public.celestia_staging_mirror;
COMMIT;

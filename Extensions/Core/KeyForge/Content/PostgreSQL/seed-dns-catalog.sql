-- Revision zero is the empty catalog expected by the primary on first join.
-- Publish the reviewed site-specific zones with --coredns-expect 0.
INSERT INTO dns.catalog (singleton, revision, zones, rendered)
VALUES (true, 0, '[]', '{}')
ON CONFLICT (singleton) DO NOTHING;

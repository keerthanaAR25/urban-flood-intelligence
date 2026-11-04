-- Functional GiST indexes on the geography cast, so ST_DWithin(geom::geography, ..., metres)
-- uses an index directly (previously a sequential scan: road-to-facility search timed out on full Harris County data).
CREATE INDEX IF NOT EXISTS ix_roads_geog  ON core.roads USING GIST ((geom::geography));
CREATE INDEX IF NOT EXISTS ix_fac_geog    ON core.facilities USING GIST ((geom::geography));
CREATE INDEX IF NOT EXISTS ix_flood_geog  ON core.flood_extents USING GIST ((geom::geography));
ANALYZE core.roads;
ANALYZE core.facilities;
ANALYZE core.flood_extents;
INSERT INTO meta.schema_version (version, description) VALUES (2, 'geography functional indexes for metric distance queries')
ON CONFLICT (version) DO NOTHING;

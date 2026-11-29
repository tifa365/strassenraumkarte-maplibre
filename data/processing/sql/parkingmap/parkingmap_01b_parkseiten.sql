-- Parkraumkarte, Munich only: merge the city's surveyed kerb sides ("Parkseiten",
-- data/munich/parkseiten.geojson -> public.muc_parkseiten) into the lanes.
--   * each Parkseite is assigned to the OSM way sides it runs along (overlap of the line with a
--     12 m buffer of the road, left/right from the cross product at its midpoint); its space
--     count is apportioned by overlap;
--   * way sides that already have OSM-derived lanes get the surveyed total as way_capacity
--     (capacity_source 'survey') and the surveyed regulation as condition_class; their space
--     points are reweighted so the density uses the surveyed number;
--   * Parkseiten on sides without OSM-derived lanes are inserted as lanes of source_type
--     'parkseite' (orientation unknown -> parallel; 0 spaces -> position 'no');
--   * streets a survey covers leave parkingmap_nodata.
-- Variables: schema, utm_srid. Requires parkingmap_01_lanes.sql.

CREATE OR REPLACE FUNCTION pg_temp.regulation_class(g text) RETURNS text LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE
    WHEN g ILIKE 'Bewohnerparken%' THEN 'residents'
    WHEN g ILIKE 'Mischparken%' OR g ILIKE 'Altstadt%' THEN 'mixed'
    WHEN g ILIKE 'Kurzzeitparken%' THEN 'short_term'
    WHEN g ILIKE '%Halteverbot%temporär%' THEN 'temporary_restriction'
    WHEN g ILIKE 'Absolutes Halteverbot%' THEN 'no_stopping'
    WHEN g ILIKE 'Eingeschränktes Halteverbot%' THEN 'no_parking'
    WHEN g ILIKE 'E-Parken%' THEN 'charging'
    WHEN g ILIKE 'Carsharing%' THEN 'car_sharing'
    WHEN g ILIKE 'Behindertenparken%' THEN 'disabled'
    WHEN g ILIKE 'Taxi%' THEN 'taxi'
    WHEN g ILIKE 'Busparken%' THEN 'bus'
    ELSE 'managed' END $$;

-- Parkseiten of the imported extent in UTM, indexed (an inline ST_Transform defeats the index)
DROP TABLE IF EXISTS ps;
CREATE TEMP TABLE ps AS
SELECT gid, COALESCE(angebot::int, 0) AS n, parkregel_gruppe AS regulation, parkregel_name, prm_name, strasse,
       ST_Transform(geom, :utm_srid)::geometry(LineString, :utm_srid) AS g
FROM muc_parkseiten
WHERE geom && (SELECT ST_SetSRID(ST_Extent(geom), 3857) FROM building)
  AND GeometryType(geom) = 'LINESTRING' AND ST_Length(geom) > 0;
CREATE INDEX ON ps USING gist (g);
ANALYZE ps;

-- carriageway candidates within 12 m: source_roads also holds footways, paths and steps,
-- which run closer to a kerb-side line than the road itself
DROP TABLE IF EXISTS cand;
CREATE TEMP TABLE cand AS
SELECT ps.gid, r.osm_id, r.geom_utm AS rg, ST_LineInterpolatePoint(ps.g, 0.5) AS m,
       ST_Length(r.geom_utm) AS road_m,
       ST_Length(ST_Intersection(ps.g, ST_Buffer(r.geom_utm, 12))) AS overlap_m,
       ST_Length(ps.g) AS ps_m
FROM ps JOIN :"schema".source_roads r ON r.geom_utm && ST_Expand(ps.g, 12) AND ST_DWithin(r.geom_utm, ps.g, 12)
WHERE GeometryType(r.geom_utm) = 'LINESTRING'
  AND r.highway IN ('primary', 'primary_link', 'secondary', 'secondary_link', 'tertiary', 'tertiary_link',
                    'residential', 'living_street', 'unclassified', 'road', 'service', 'pedestrian');
ANALYZE cand;

DROP TABLE IF EXISTS public.parkingmap_parkseiten;
CREATE TABLE public.parkingmap_parkseiten AS
WITH sided AS (
  SELECT c.gid, c.osm_id, c.overlap_m / NULLIF(c.ps_m, 0) AS share, c.overlap_m, c.road_m, ST_Distance(c.rg, c.m) AS dist,
         CASE WHEN (ST_X(b) - ST_X(a)) * (ST_Y(c.m) - ST_Y(a)) - (ST_Y(b) - ST_Y(a)) * (ST_X(c.m) - ST_X(a)) > 0
              THEN 'left' ELSE 'right' END AS side
  FROM cand c
  CROSS JOIN LATERAL (SELECT ST_LineLocatePoint(c.rg, c.m) AS f) ff
  CROSS JOIN LATERAL (SELECT ST_LineInterpolatePoint(c.rg, GREATEST(f - 0.02, 0)) AS a,
                             ST_LineInterpolatePoint(c.rg, LEAST(f + 0.02, 1)) AS b) ab
  WHERE c.overlap_m / NULLIF(c.ps_m, 0) > 0.15
), alloc AS (
  SELECT gid, osm_id, side, dist, overlap_m, road_m, overlap_m / sum(overlap_m) OVER (PARTITION BY gid) AS w,
         row_number() OVER (PARTITION BY gid ORDER BY share DESC, dist) = 1 AS primary_side
  FROM sided
)
SELECT ps.gid, ps.n, ps.regulation, pg_temp.regulation_class(ps.regulation) AS condition_class,
       ps.parkregel_name, ps.prm_name, ps.strasse, ps.g AS geom_utm,
       a.osm_id, a.side, a.w, a.overlap_m, a.road_m, COALESCE(a.primary_side, true) AS primary_side
FROM ps LEFT JOIN alloc a USING (gid);
CREATE INDEX parkingmap_parkseiten_geom_idx ON public.parkingmap_parkseiten USING gist (geom_utm);
CREATE INDEX parkingmap_parkseiten_way_idx ON public.parkingmap_parkseiten (osm_id, side);

-- surveyed total, dominant regulation and covered share per OSM way side
DROP TABLE IF EXISTS parkingmap_survey_side;
CREATE TEMP TABLE parkingmap_survey_side AS
SELECT osm_id, side, round(sum(n * w))::int AS survey_capacity,
       (array_agg(regulation ORDER BY n * w DESC, w DESC))[1] AS regulation,
       (array_agg(condition_class ORDER BY n * w DESC, w DESC))[1] AS condition_class,
       sum(overlap_m) / NULLIF(max(road_m), 0) AS coverage
FROM public.parkingmap_parkseiten WHERE osm_id IS NOT NULL GROUP BY 1, 2;
CREATE INDEX ON parkingmap_survey_side (osm_id, side);

-- 1) sides with OSM-derived lanes: the surveyed number and regulation win where the survey
--    covers at least half of the way side (a Parkseite ending at a cross street must not
--    override that street with a sliver)
UPDATE public.parkingmap_lanes l
SET way_capacity_survey = s.survey_capacity, way_capacity = s.survey_capacity,
    regulation = s.regulation, condition_class = s.condition_class, capacity_source = 'survey'
FROM parkingmap_survey_side s
WHERE l.osm_id = s.osm_id AND l.side = s.side AND l.source_type = 'inferred' AND s.coverage >= 0.5;

UPDATE public.parkingmap_space_points p
SET weight = s.survey_capacity::numeric / NULLIF(o.osm_capacity, 0)
FROM parkingmap_survey_side s
JOIN (SELECT osm_id, side, sum(capacity) AS osm_capacity FROM public.parkingmap_lanes
      WHERE source_type = 'inferred' GROUP BY 1, 2) o USING (osm_id, side)
WHERE p.osm_id = s.osm_id AND p.side = s.side AND p.source_type = 'inferred' AND o.osm_capacity > 0 AND s.coverage >= 0.5;

-- 2) Parkseiten whose primary side has no OSM-derived lanes become lanes themselves
INSERT INTO public.parkingmap_lanes
  (id, line_id, osm_id, side, orientation, position, capacity, estimated, length_m, highway, name,
   condition_class, vehicle_designated, source_type, way_capacity, label, regulation, capacity_source,
   way_capacity_survey, way_capacity_osm, condition_class_osm, geom)
SELECT (SELECT max(id) FROM public.parkingmap_lanes) + row_number() OVER (ORDER BY p.gid),
       NULL, p.osm_id, p.side, 'parallel', CASE WHEN p.n = 0 THEN 'no' ELSE 'lane' END, p.n, false,
       round(ST_Length(p.geom_utm))::int, r.highway, COALESCE(r.name, p.strasse),
       p.condition_class, NULL, 'parkseite',
       COALESCE(s.survey_capacity, p.n),
       row_number() OVER (PARTITION BY p.osm_id, p.side ORDER BY ST_Length(p.geom_utm) DESC, p.gid) = 1,
       p.regulation, 'survey', COALESCE(s.survey_capacity, p.n), NULL, NULL,
       ST_Transform(p.geom_utm, 3857)::geometry(LineString, 3857)
FROM public.parkingmap_parkseiten p
LEFT JOIN :"schema".source_roads r ON r.osm_id = p.osm_id
LEFT JOIN parkingmap_survey_side s ON s.osm_id = p.osm_id AND s.side = p.side
WHERE p.primary_side
  AND NOT EXISTS (SELECT 1 FROM public.parkingmap_lanes l
                  WHERE l.osm_id = p.osm_id AND l.side = p.side AND l.source_type <> 'parkseite');

-- their spaces as points for the density
INSERT INTO public.parkingmap_space_points (space_id, osm_id, side, source_type, weight, geom_utm)
SELECT 'parkseite/' || p.gid || '/' || i, p.osm_id, p.side, 'parkseite', 1.0,
       ST_LineInterpolatePoint(p.geom_utm, (i - 0.5) / p.n)
FROM public.parkingmap_parkseiten p
CROSS JOIN LATERAL generate_series(1, p.n) AS i
WHERE p.primary_side AND p.n > 0
  AND NOT EXISTS (SELECT 1 FROM public.parkingmap_lanes l
                  WHERE l.osm_id = p.osm_id AND l.side = p.side AND l.source_type <> 'parkseite');

-- 3) surveyed streets are not "no data" (the OSM-only view still shows them as such)
UPDATE public.parkingmap_nodata d SET surveyed = true
WHERE EXISTS (SELECT 1 FROM public.parkingmap_parkseiten p WHERE p.osm_id = d.osm_id);

-- 4) the survey as published, one line per Parkseite, for the "official data only" view
DROP TABLE IF EXISTS public.parkingmap_survey;
CREATE TABLE public.parkingmap_survey AS
SELECT gid AS id, n AS capacity, CASE WHEN n = 0 THEN 'no' ELSE 'lane' END AS position,
       regulation, condition_class, parkregel_name, prm_name, strasse, osm_id, side,
       ST_Transform(geom_utm, 3857)::geometry(LineString, 3857) AS geom
FROM public.parkingmap_parkseiten WHERE primary_side;
ALTER TABLE public.parkingmap_survey ADD PRIMARY KEY (id);
CREATE INDEX parkingmap_survey_geom_idx ON public.parkingmap_survey USING gist (geom);
ANALYZE public.parkingmap_survey;

DROP TABLE IF EXISTS cand; DROP TABLE IF EXISTS ps;
ANALYZE public.parkingmap_lanes; ANALYZE public.parkingmap_space_points; ANALYZE public.parkingmap_nodata;

-- Parkraumkarte: parking lanes per kerb-side segment with capacity, from the street-parking
-- generation schema (data/build_parking.sh, parking_05_points.sql). Capacity is summed over
-- lines, never over points (a line's capacity is repeated on each of its points).
-- Variables: schema (parking_<GEN>), utm_srid.

-- The obstruction cuts split one kerb side into several pieces; the map labels each way side
-- once (on its longest piece) with the total of its pieces: way_capacity, label.
DROP TABLE IF EXISTS public.parkingmap_lanes;
CREATE TABLE public.parkingmap_lanes AS
WITH pieces AS (
  SELECT l.line_id, l.osm_id, l.side, l.orientation, l.parking AS position,
         l.capacity::int AS capacity, (l.mapped_capacity IS NULL) AS estimated,
         round(l.length_m)::int AS length_m, l.highway, l.name, l.condition_class,
         l.vehicle_designated, l.source_type,
         ST_Transform(d.geom, 3857)::geometry(LineString, 3857) AS geom, ST_Length(d.geom) AS piece_m
  FROM :"schema".parking_lines l
  CROSS JOIN LATERAL ST_Dump(l.geom_utm) d
  WHERE GeometryType(d.geom) = 'LINESTRING'
)
SELECT row_number() OVER (ORDER BY line_id, piece_m DESC) AS id,
       line_id, osm_id, side, orientation, position, capacity, estimated, length_m, highway, name,
       condition_class, vehicle_designated, source_type,
       sum(capacity) OVER (PARTITION BY osm_id, side, source_type)::int AS way_capacity,
       (row_number() OVER (PARTITION BY osm_id, side, source_type ORDER BY piece_m DESC, line_id) = 1) AS label,
       NULL::text AS regulation,                                   -- survey regulation (parkingmap_01b)
       CASE WHEN estimated THEN 'estimate' ELSE 'tag' END AS capacity_source,  -- tag | estimate | survey
       NULL::int AS way_capacity_survey,
       -- the OSM-only view keeps these even after a survey overrides way_capacity / condition_class
       sum(capacity) OVER (PARTITION BY osm_id, side, source_type)::int AS way_capacity_osm,
       condition_class AS condition_class_osm,
       geom
FROM pieces;
ALTER TABLE public.parkingmap_lanes ADD PRIMARY KEY (id);
CREATE INDEX parkingmap_lanes_geom_idx ON public.parkingmap_lanes USING gist (geom);
CREATE INDEX parkingmap_lanes_way_idx ON public.parkingmap_lanes (osm_id, side, source_type);
ANALYZE public.parkingmap_lanes;

-- One point per space (helper for the density cells; not served). weight 1 = one space;
-- parkingmap_01b rescales it where a survey count exists for the way side.
DROP TABLE IF EXISTS public.parkingmap_space_points;
CREATE TABLE public.parkingmap_space_points AS
SELECT space_id, osm_id, side, source_type, 1.0::numeric AS weight,
       ST_Transform(geom, :utm_srid)::geometry(Point, :utm_srid) AS geom_utm
FROM :"schema".parking_points;
CREATE INDEX parkingmap_space_points_geom_idx ON public.parkingmap_space_points USING gist (geom_utm);
ANALYZE public.parkingmap_space_points;

-- Streets without any OSM parking tag and without derived parking: "no data", not "no parking".
-- parkingmap_01b removes the ones a survey covers.
DROP TABLE IF EXISTS public.parkingmap_nodata;
CREATE TABLE public.parkingmap_nodata AS
SELECT row_number() OVER (ORDER BY r.osm_id) AS id, r.osm_id, r.highway, r.name,
       false AS surveyed,   -- parkingmap_01b: true where a survey covers the street
       ST_Transform(r.geom_utm, 3857)::geometry(LineString, 3857) AS geom
FROM :"schema".source_roads r
WHERE r.highway IN ('primary', 'secondary', 'tertiary', 'residential', 'living_street', 'unclassified', 'road')
  AND NOT (r.tags ?| array['parking:left', 'parking:right', 'parking:both'])
  AND NOT EXISTS (SELECT 1 FROM public.parkingmap_lanes l WHERE l.osm_id = r.osm_id AND l.source_type = 'inferred')
  AND GeometryType(r.geom_utm) = 'LINESTRING';
ALTER TABLE public.parkingmap_nodata ADD PRIMARY KEY (id);
CREATE INDEX parkingmap_nodata_geom_idx ON public.parkingmap_nodata USING gist (geom);
ANALYZE public.parkingmap_nodata;
